"""发布商品：先在本地存草稿，改好了再发到闲鱼。编辑已有的商品也是一个草稿，表单一样。

草稿的图片存在本机（app/images.py），发布时才传到闲鱼，传过的地址记在草稿里，发布失败重试时不再传。
分类和属性用平台的推荐（xianyu_core/publish.py）：先按描述推荐一次，改了哪一项再推荐一次，
推荐结果原样存在草稿里。发布成功以后草稿留着，记下商品 ID，商品先记进本地商品表。
每次发布（成功失败都算）记进 item_ops，action 是 publish。

编辑已有商品（`edit_item`）：拿一次编辑页的表单初值（editDetail，卖家自己的接口）存成草稿，
原样记在 `origin` 里。闲鱼上已有的图片不下载，草稿里只记地址。改好了提交（edit 接口），请求体照
origin 改，表单里没有的（数量、服务……）原样带回。提交记进 item_ops，action 是 edit。
编辑草稿不在发布页的列表里。

描述不截断：超过闲鱼的字数上限（MAX_DESC）也照样存（照货源建草稿时正文整段带过来），发布页把超出的
部分标红让卖家自己删；发布、提交编辑时在本地就拦下，不请求平台。推荐分类只拿前 MAX_DESC 个字去推荐。

重新上架（`relist_item`）：网页端没有让下架、卖掉的商品回到在售的接口，这里是照原商品再发一个新商品。
建草稿和编辑一样拿一次 editDetail 存进 origin，草稿在发布页的列表里，改好了发布。
请求体照 origin 拼，和编辑的一样（原来的图不重传，属性、服务、App 里设的运费模板原样带上），
去掉 itemId、数量改成 1 件，调发布接口。发出去的商品 ID 是新的，原来的商品不动。
记进 item_ops 的 action 是 relist。

网页端发不了的商品（图书、要填证书编号之类的分类）：建重新上架的草稿前和发布页一样按类目推荐查一遍，
发不了的不建草稿，直接报 WebUnsupportedError。没查出来、到发布或编辑时平台才说的，平台的错误也是
WebUnsupportedError，草稿留着、原因记在上面（和别的发布失败一样）。这几种失败的改动记录都标上
web_unsupported，商品页据此不再让点重新上架、编辑（见 app/items.py）。

违规词（`check_words`）分两种：本地词表（app/wordcheck.py）只提醒，每次给页面草稿时现查；
平台的违禁词接口编辑时由页面在描述停下以后调一次，结果连同描述的哈希记在草稿上，描述没变不再查。
账号熔断、登录失效时不查，查失败了只记下原因。发布、提交编辑时照样再查一次，命中就不发。
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Iterable, Sequence
from contextlib import nullcontext
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

import httpx

from app import wordcheck
from app.accounts import Accounts
from app.db import Database, Row
from app.images import (
    ImageLayout,
    ImageStore,
    StoredImage,
    drop_unused,
    image_transaction,
    publish_images,
    stage_images,
)
from app.items import ONLINE, WEB_UNSUPPORTED, ItemService
from app.stash import StashedItem, fetch_stash_image
from app.webpage import public_client
from xianyu_core.errors import InvalidInput, MtopError, WebUnsupportedError, XianyuError
from xianyu_core.item import (
    ItemApi,
    ItemCard,
    build_edit_payload,
    image_from_detail,
    post_fee_from_detail,
)
from xianyu_core.mtop import LEGACY_WEB_UNSUPPORTED_TEXT, WEB_UNSUPPORTED_TEXT
from xianyu_core.publish import (
    BADWORDS_API,
    CATEGORY,
    KEEP_POST,
    MAX_DESC,
    MAX_IMAGES,
    NORMAL_CARD,
    POST_MODES,
    PublishApi,
    UploadedImage,
    WordsCheck,
    address_from_poi,
    build_publish_payload,
    check_desc,
    check_listing,
    choose,
    image_info,
    labels_from_cards,
    post_fee,
    post_mode_from,
    strip_emoji,
    submit_payload,
    unsupported_cards,
)

log = logging.getLogger(__name__)

# 编辑时顺手查平台违禁词是可有可无的读请求：
# 这一分钟读接口的名额（30 次）剩不到这么多就不查，留给要紧的
WORDS_RESERVE = 10
ADDRESS_KEYS = ("area", "city", "divisionId", "gps", "poiId", "poiName", "prov")
TITLE_LENGTH = 30  # 发布后先记进商品表的标题取描述的前多少个字，同步时换成平台截的
# 草稿描述最多存多少字。闲鱼只收 MAX_DESC 字，多出来的留给卖家自己删；这个上限只防误贴一大段，
# 比第三方货源的正文（app/source_parsers.py 最多 5 万字）加标题长，照货源建草稿时不用截
MAX_DRAFT_DESC = 60000
# 编辑提交时比较的几块请求体 → 改动记录里的名字
EDIT_FIELDS = {
    "itemTextDTO": "描述",
    "imageInfoDOList": "图片",
    "itemPriceDTO": "价格",
    "itemCatDTO": "分类",
    "itemLabelExtList": "属性",
    "itemPostFeeDTO": "邮费",
    "itemAddrDTO": "发货地",
}


class DraftNotFoundError(LookupError):
    pass


@dataclass
class DraftImage:
    sha: str
    width: int
    height: int
    url: str | None = None  # 传到闲鱼以后的地址，还没传是 None


class SavedImage(Protocol):
    """货源里的一张图（拼多多、第三方货源）：下载下来以后有 sha 和宽高，没下载下来 sha 是 None。"""

    sha: str | None
    width: int | None
    height: int | None


def pick_images[T: SavedImage](images: Iterable[T], shas: Sequence[str]) -> list[T]:
    """照货源建草稿时用户挑的图：按挑的顺序返回货源里的那几张。

    要 1–9 张、不能重复，每张都得是这个货源下载下来的图（同一张图在货源里出现几次算一张）。
    不合要求抛 ValueError（接口返回 400）。
    """
    if not shas:
        raise InvalidInput("至少选一张图片")
    if len(shas) > MAX_IMAGES:
        raise InvalidInput(f"最多选 {MAX_IMAGES} 张图片")
    if len(set(shas)) != len(shas):
        raise InvalidInput("同一张图片选了两次")
    saved: dict[str, T] = {}
    for img in images:
        if img.sha:
            saved.setdefault(img.sha, img)
    if any(sha not in saved for sha in shas):
        raise InvalidInput("选的图片不在这个货源里，或者还没下载下来，刷新一下再选")
    return [saved[sha] for sha in shas]


@dataclass
class Draft:
    id: int
    account_id: str
    description: str
    price_cent: int | None
    orig_price_cent: int | None
    post_mode: str
    post_price_cent: int | None
    take_self: bool
    images: list[DraftImage]
    cards: list[dict[str, Any]] = field(repr=False)
    category: dict[str, Any] | None
    address: dict[str, Any] | None
    item_id: str | None
    error: str | None
    created_at: float
    updated_at: float
    published_at: float | None
    edit_item_id: str | None  # 编辑已有商品的草稿：改的是哪个商品
    origin: dict[str, Any] | None = field(repr=False)  # 建草稿时的 editDetail
    relist_item_id: str | None  # 重新上架的草稿：照哪个商品抄的
    pdd_goods_id: str | None  # 照拼多多货源建的草稿：哪个拼多多商品
    # 上次查平台违禁词的结果：{hash, checked_at, ok, words, forbid, blocked, msg}，
    # 查失败了是 {hash, checked_at, ok: false, error}
    words_check: dict[str, Any] | None = field(repr=False)

    @classmethod
    def from_row(cls, row: Row) -> Draft:
        return cls(
            **{
                **row,
                "images": [DraftImage(**img) for img in json.loads(row["images"])],
                "cards": json.loads(row["cards"]),
                "category": json.loads(row["category"]) if row["category"] else None,
                "address": json.loads(row["address"]) if row["address"] else None,
                "origin": json.loads(row["origin"]) if row["origin"] else None,
                "words_check": json.loads(row["words_check"]) if row["words_check"] else None,
            }
        )

    def word_hits(self) -> list[wordcheck.Hit]:
        """本地词表查描述，不请求平台。"""
        return wordcheck.check(self.description)

    def words_stale(self) -> bool:
        """描述有内容、还没按现在的描述查过平台违禁词。

        编辑的商品描述和闲鱼上的一样时不用查：提交时也只在描述改了才查。
        """
        if not self.description.strip():
            return False
        if self.origin and self.edit_item_id:
            if self.description == (self.origin.get("itemTextDTO") or {}).get("desc"):
                return False
        return (self.words_check or {}).get("hash") != _hash(self.description)

    def platform_words(self) -> dict[str, Any]:
        """给页面的平台检查情况：`needed` 要不要查，`result` 上次的结果。

        `result.current` 是上次查的是不是现在的描述。
        """
        check = self.words_check
        result = None
        if check:
            result = {k: v for k, v in check.items() if k != "hash"}
            result["current"] = check.get("hash") == _hash(self.description)
        return {"needed": self.words_stale(), "result": result}

    def current_labels(self) -> list[dict[str, str]]:
        """编辑（重新上架）的商品、还没重新推荐时，商品现在的属性（不含分类）：[{name, value}]。"""
        if self.cards or not self.origin:
            return []
        result = []
        for label in self.origin.get("itemLabelExtList") or []:
            # "属性ID##属性名:值ID##值名"
            prop, _, value = str(label.get("properties") or "").partition(":")
            prop_id, _, prop_name = prop.partition("##")
            if prop_id != CATEGORY and prop_name:
                result.append(
                    {"name": prop_name, "value": label.get("text") or value.partition("##")[2]}
                )
        return result

    def can_keep_post(self) -> bool:
        """编辑、重新上架的商品原来的邮费对不上四种选法（比如 App 里设的运费模板），可以沿用。"""
        post = (self.origin or {}).get("itemPostFeeDTO") or {}
        return bool(self.origin) and post_mode_from(post)[0] == KEEP_POST

    def properties(self) -> list[dict[str, Any]]:
        """推荐出来的分类和属性，给页面选。

        [{id, name, multiple, options: [{key, name}], selected: [key]}]
        """
        result = []
        for card in self.cards:
            data = card.get("cardData") or {}
            values = data.get("valuesList") or []
            if card.get("cardType") != NORMAL_CARD or not values:
                continue
            is_cat = data.get("propertyId") == CATEGORY
            options = [
                {
                    "key": str(v.get("channelCatId" if is_cat else "valueId")),
                    "name": v.get("catName" if is_cat else "valueName") or "",
                }
                for v in values
            ]
            result.append(
                {
                    "id": data.get("propertyId"),
                    "name": data.get("propertyName") or "",
                    "multiple": data.get("isMultiple") in (True, "true"),
                    "options": options,
                    "selected": [
                        opt["key"]
                        for opt, v in zip(options, values, strict=True)
                        if v.get("isClicked") == "1"
                    ],
                }
            )
        return result

    @property
    def web_unsupported(self) -> bool:
        return self.error in (WEB_UNSUPPORTED_TEXT, LEGACY_WEB_UNSUPPORTED_TEXT)

    def unsupported(self) -> list[str]:
        return unsupported_cards(self.cards)


class DraftService:
    def __init__(self, db: Database, accounts: Accounts, items: ItemService, images: ImageStore):
        self._db = db
        self._accounts = accounts
        self._items = items
        self._images = images

    # ---- 本地 ----

    def list(self, account_id: str) -> list[Draft]:
        """发新商品的草稿，还没发布的在前，各自按最近改动排。编辑已有商品的不在里面。"""
        rows = self._db.execute(
            "SELECT * FROM drafts WHERE account_id = %s AND edit_item_id IS NULL"
            " ORDER BY item_id IS NOT NULL, updated_at DESC",
            (account_id,),
        )
        return [Draft.from_row(r) for r in rows]

    def pending(self, account_id: str) -> list[Draft]:
        """还没发布（编辑的是还没提交）的草稿，编辑已有商品的也在里面，最近改过的在前。"""
        rows = self._db.execute(
            "SELECT * FROM drafts WHERE account_id = %s AND item_id IS NULL"
            " ORDER BY updated_at DESC, id DESC",
            (account_id,),
        )
        return [Draft.from_row(r) for r in rows]

    def get(self, account_id: str, draft_id: int) -> Draft:
        row = self._db.execute(
            "SELECT * FROM drafts WHERE account_id = %s AND id = %s", (account_id, draft_id)
        ).fetchone()
        if row is None:
            raise DraftNotFoundError(f"找不到草稿 {draft_id}")
        return Draft.from_row(row)

    def create(
        self,
        account_id: str,
        description: str = "",
        *,
        images: list[DraftImage] | None = None,
        pdd_goods_id: str | None = None,
        price_cent: int | None = None,
    ) -> Draft:
        """新建一个草稿，默认是空的。发货地沿用这个账号最近一个选过发货地的草稿。

        `images` 是已经存在本机的图（照拼多多货源建草稿时用货源下载下来的图），
        `pdd_goods_id` 记下照哪个货源建的。
        """
        images = images or []
        if len(images) > MAX_IMAGES:
            raise InvalidInput(f"最多 {MAX_IMAGES} 张图片")
        with image_transaction(self._db) if images else nullcontext():
            if any(not self._images.path(img.sha).is_file() for img in images):
                raise InvalidInput("选的图片已经删除，刷新一下再选")
            last = self._db.execute(
                "SELECT address FROM drafts WHERE account_id = %s AND address IS NOT NULL"
                " AND edit_item_id IS NULL ORDER BY updated_at DESC LIMIT 1",
                (account_id,),
            ).fetchone()
            now = time.time()
            row = self._db.execute(
                "INSERT INTO drafts (account_id, description, images, address, pdd_goods_id,"
                " price_cent, created_at, updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
                " RETURNING *",
                (
                    account_id,
                    _description(description),
                    _images_json(images),
                    last["address"] if last else None,
                    pdd_goods_id,
                    price_cent,
                    now,
                    now,
                ),
            ).fetchone()
        return Draft.from_row(row)

    async def create_from_stash(
        self, account_id: str, item: StashedItem, urls: list[str], layout: ImageLayout
    ) -> Draft:
        available = item.images or ([item.pic_url] if item.pic_url else [])
        if not 1 <= len(urls) <= MAX_IMAGES or len(set(urls)) != len(urls):
            raise InvalidInput("请选择 1 到 9 张不同的图片")
        if not set(urls) <= set(available):
            raise InvalidInput("图片不在这件暂存商品里，请刷新后重新选择")
        images = []
        with stage_images(self._images) as staged:
            async with public_client() as client:
                for index, url in enumerate(urls, 1):
                    try:
                        data = await fetch_stash_image(client, url)
                        stored = await staged.save_async(data, layout)
                    except (httpx.HTTPError, InvalidInput) as exc:
                        raise InvalidInput(f"第 {index} 张图片无法导入，请重试或换一张") from exc
                    if any(img.sha == stored.sha for img in images):
                        raise InvalidInput(f"第 {index} 张图片内容重复，请去掉后重试")
                    images.append(DraftImage(stored.sha, stored.width, stored.height))
            with image_transaction(self._db):
                publish_images(staged, self._images)
                return self.create(
                    account_id,
                    item.description or item.title,
                    images=images,
                    price_cent=item.price_cent if item.price_cent > 0 else None,
                )

    def update(
        self,
        account_id: str,
        draft_id: int,
        *,
        description: str,
        price_cent: int | None,
        orig_price_cent: int | None,
        post_mode: str,
        post_price_cent: int | None,
        take_self: bool,
        image_order: list[str],
        address: dict[str, Any] | None,
    ) -> Draft:
        """保存页面上的表单（整个提交）。`image_order` 是图片的新顺序，图片本身另外加删。"""
        draft = self._editable(account_id, draft_id)
        if post_mode not in POST_MODES and not (post_mode == KEEP_POST and draft.can_keep_post()):
            raise InvalidInput(f"不认识的邮费方式：{post_mode}")
        for name, value in (
            ("售价", price_cent),
            ("原价", orig_price_cent),
            ("邮费", post_price_cent),
        ):
            if value is not None and value < 0:
                raise InvalidInput(f"{name}不能是负数")
        by_sha = {img.sha: img for img in draft.images}
        if sorted(image_order) != sorted(by_sha):
            raise InvalidInput("图片和草稿里的对不上，刷新页面再试")
        images = [by_sha[sha] for sha in image_order]
        self._db.execute(
            "UPDATE drafts SET description = %s, price_cent = %s, orig_price_cent = %s,"
            " post_mode = %s, post_price_cent = %s, take_self = %s, images = %s, address = %s,"
            " updated_at = %s WHERE id = %s",
            (
                _description(description),
                price_cent,
                orig_price_cent,
                post_mode,
                post_price_cent if post_mode == "fixed" else None,
                take_self,
                _images_json(images),
                json.dumps(_clean_address(address), ensure_ascii=False) if address else None,
                time.time(),
                draft_id,
            ),
        )
        return self.get(account_id, draft_id)

    def set_description(self, account_id: str, draft_id: int, description: str) -> Draft:
        """只换描述，别的不动（把 AI 助手写的文案放进已有的草稿）。不截断，超过字数的在发布页改。"""
        self._editable(account_id, draft_id)
        self._db.execute(
            "UPDATE drafts SET description = %s, updated_at = %s WHERE id = %s",
            (_description(description), time.time(), draft_id),
        )
        return self.get(account_id, draft_id)

    async def upload_image(self, account_id: str, draft_id: int, data: bytes) -> Draft:
        self._editable(account_id, draft_id)
        with stage_images(self._images) as staged:
            stored = await staged.save_async(data)
            with image_transaction(self._db):
                draft = self._attach_image(account_id, draft_id, stored)
                publish_images(staged, self._images)
                return draft

    def add_image(self, account_id: str, draft_id: int, data: bytes) -> Draft:
        with stage_images(self._images) as staged:
            stored = staged.save(data)
            with image_transaction(self._db):
                draft = self._attach_image(account_id, draft_id, stored)
                publish_images(staged, self._images)
                return draft

    def _attach_image(self, account_id: str, draft_id: int, stored: StoredImage) -> Draft:
        draft = self._editable(account_id, draft_id)
        if len(draft.images) >= MAX_IMAGES:
            raise InvalidInput(f"最多 {MAX_IMAGES} 张图片")
        if any(img.sha == stored.sha for img in draft.images):
            raise InvalidInput("这张图片已经加过了")
        images = [*draft.images, DraftImage(stored.sha, stored.width, stored.height)]
        self._save_images(draft_id, images)
        return self.get(account_id, draft_id)

    def remove_image(self, account_id: str, draft_id: int, sha: str) -> Draft:
        draft = self._editable(account_id, draft_id)
        images = [img for img in draft.images if img.sha != sha]
        if len(images) == len(draft.images):
            raise DraftNotFoundError("草稿里没有这张图片")
        self._save_images(draft_id, images)
        self._drop_unused([sha])
        return self.get(account_id, draft_id)

    def image(self, account_id: str, draft_id: int, sha: str) -> bytes:
        draft = self.get(account_id, draft_id)
        if all(img.sha != sha for img in draft.images):
            raise DraftNotFoundError("草稿里没有这张图片")
        try:
            return self._images.read(sha)
        except FileNotFoundError:
            # 编辑的商品在闲鱼上原有的图，只记了地址
            raise DraftNotFoundError("这张图在闲鱼上，本机没有") from None

    def delete(self, account_id: str, draft_id: int) -> None:
        """删掉草稿和只有它用的图片。已经发布的商品不受影响。"""
        draft = self.get(account_id, draft_id)
        self._db.execute("DELETE FROM drafts WHERE id = %s", (draft_id,))
        self._drop_unused([img.sha for img in draft.images])

    # ---- 要请求平台的 ----

    async def recommend(self, account_id: str, draft_id: int) -> Draft:
        """按描述推荐分类和属性。已经推荐过的，带上之前的选择一起推荐（和网页端一样）。

        描述超过闲鱼的字数上限时只拿前 MAX_DESC 个字推荐（改选项再推荐也是，见 `_recommend`）：
        网页端的描述最多这么长，平台不会收到比网页端长的描述；卖什么写在开头，推荐主要看开头。
        超出的部分不挡推荐，卖家可以先定分类再慢慢删。
        """
        draft = self._editable(account_id, draft_id)
        if not draft.description.strip():
            raise InvalidInput("先写描述再推荐分类")
        # 网页发布被拒后按描述重新推荐，避免一直继承上次手选的错误分类。
        return await self._recommend(
            draft, [] if draft.web_unsupported and not draft.origin else draft.cards
        )

    async def choose(
        self, account_id: str, draft_id: int, property_id: str, keys: list[str]
    ) -> Draft:
        """改一项分类或属性的选择，再推荐一次刷新别的属性（网页端改了选项也是这样）。"""
        draft = self._editable(account_id, draft_id)
        return await self._recommend(draft, choose(draft.cards, property_id, keys))

    async def addresses(self, account_id: str) -> list[dict[str, Any]]:
        """可选的发货地：上次用的排第一，后面是常用地址。"""
        async with self._accounts.mtop(account_id) as mtop:
            selected, common = await PublishApi(mtop).addresses()
        result: list[dict[str, Any]] = []
        for poi in [selected, *common] if selected else common:
            if poi and all(r["key"] != str(poi.get("poiId")) for r in result):
                result.append(address_option(poi))
        return result

    async def check_words(
        self, account_id: str, draft_id: int, *, force: bool = False
    ) -> tuple[Draft, str | None]:
        """编辑时查一次平台的违禁词，结果记在草稿上。返回 (草稿, 没查的原因)。

        描述没变（哈希一样）不再查，`force` 是用户点了"再查一次"。账号熔断、登录失效、
        这一分钟请求快满了都不查，返回原因。查失败了把错误记在草稿上，不抛错：发布时还会再查。
        """
        draft = self._editable(account_id, draft_id)
        if not draft.description.strip():
            return draft, "描述是空的"
        if not force and not draft.words_stale():
            return draft, None
        reason = self._accounts.unavailable(account_id)
        guard = self._accounts.guard
        if not reason and guard and guard.remaining(account_id, BADWORDS_API) < WORDS_RESERVE:
            reason = "这一分钟请求比较多"
        if reason:
            return draft, reason
        try:
            async with self._accounts.mtop(account_id) as mtop:
                await self._check_words(PublishApi(mtop), draft)
        except (XianyuError, httpx.HTTPError) as exc:
            self._save_words(draft, {"ok": False, "error": str(exc) or type(exc).__name__})
        return self.get(account_id, draft_id), None

    async def edit_item(self, account_id: str, item_id: str) -> Draft:
        """编辑已经在闲鱼上的商品：拿一次编辑页的表单初值（editDetail）存成草稿。

        这个商品有还没提交的编辑草稿就接着用，不请求平台；以前提交过的删掉。
        """
        row = self._db.execute(
            "SELECT * FROM drafts WHERE account_id = %s AND edit_item_id = %s AND item_id IS NULL"
            " ORDER BY id DESC LIMIT 1",
            (account_id, item_id),
        ).fetchone()
        if row:
            return Draft.from_row(row)
        async with self._accounts.mtop(account_id) as mtop:
            detail = await ItemApi(mtop).edit_detail(item_id)
        if detail.get("itemSkuList"):
            raise InvalidInput("多规格商品网页端不支持编辑，请在闲鱼 App 里改")

        for old in self._db.execute(
            "SELECT id FROM drafts WHERE account_id = %s AND edit_item_id = %s",
            (account_id, item_id),
        ).fetchall():
            self.delete(account_id, old["id"])
        return self._insert_from_detail(account_id, detail, edit_item_id=item_id)

    async def relist_item(self, account_id: str, item_id: str, *, automatic: bool = False) -> Draft:
        """重新上架一个下架或卖掉的商品：照它在闲鱼上的样子（editDetail）抄一个发新商品的草稿。

        发布出去是一个新商品（新的商品 ID，想要、浏览从零算），原来的商品不动。
        这个商品有还没发的重新上架草稿就接着用，不请求平台；发过的留着，再上架就再抄一个。
        抄之前按原商品的类目推荐一次（发布页、编辑页也是这样），网页端发不了的分类不建草稿，
        记一条失败的重新上架，抛 WebUnsupportedError。
        """
        record = self._items.get(account_id, item_id)
        if record and record.on_platform and record.status == ONLINE:
            raise InvalidInput("这个商品还在卖，不用重新上架（App 里下架了的话先同步一次）")
        # 手动接手后，即使只建了草稿，也不再替用户提交。
        if record and record.relist_at is not None:
            self._items.cancel_relist(account_id, item_id)
        price = record.price_cent if record else None
        try:
            row = self._db.execute(
                "SELECT * FROM drafts WHERE account_id = %s AND relist_item_id = %s"
                " AND item_id IS NULL ORDER BY id DESC LIMIT 1",
                (account_id, item_id),
            ).fetchone()
            if row:
                if automatic:
                    raise InvalidInput("已有未发布的上架草稿，请在发布页确认后手动发布")
                return Draft.from_row(row)
            async with self._accounts.mtop(account_id) as mtop:
                detail = await ItemApi(mtop).edit_detail(item_id)
                price = _int_or_none((detail.get("itemPriceDTO") or {}).get("priceInCent"))
                if detail.get("itemSkuList"):
                    raise InvalidInput("多规格商品网页端发不了，请在闲鱼 App 里重新上架")
                unsupported = await _web_unsupported(PublishApi(mtop), detail)
            if unsupported:
                cards = "、".join(unsupported)
                raise WebUnsupportedError(
                    f"这个商品的分类网页端发不了（要填{cards}），请到闲鱼 App 里重新上架"
                )
            return self._insert_from_detail(account_id, detail, relist_item_id=item_id)
        except Exception as exc:
            if automatic or isinstance(exc, WebUnsupportedError):
                info = {"price": price, "from_item": item_id}
                if automatic:
                    info["automatic"] = True
                if isinstance(exc, WebUnsupportedError):
                    info[WEB_UNSUPPORTED] = True
                self._items.log_op(
                    account_id, "", "relist", info, error=str(exc) or type(exc).__name__
                )
            raise

    def _insert_from_detail(
        self,
        account_id: str,
        detail: dict[str, Any],
        *,
        edit_item_id: str | None = None,
        relist_item_id: str | None = None,
    ) -> Draft:
        """editDetail → 一个新草稿，原样记在 origin 里。闲鱼上的图不下载，只记地址。"""
        price = detail.get("itemPriceDTO") or {}
        post = detail.get("itemPostFeeDTO") or {}
        post_mode, post_price = post_mode_from(post)
        images = [
            DraftImage(
                sha=hashlib.sha256(img["url"].encode()).hexdigest(),
                width=_int_or_none(img.get("widthSize")) or 0,
                height=_int_or_none(img.get("heightSize")) or 0,
                url=img["url"],
            )
            for img in detail.get("imageInfoDOList") or []
            if img.get("url")
        ]
        category = detail.get("itemCatDTO")
        address = detail.get("itemAddrDTO")
        now = time.time()
        row = self._db.execute(
            "INSERT INTO drafts (account_id, edit_item_id, relist_item_id, origin, description,"
            " price_cent, orig_price_cent, post_mode, post_price_cent, take_self, images, category,"
            " address, created_at, updated_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *",
            (
                account_id,
                edit_item_id,
                relist_item_id,
                json.dumps(detail, ensure_ascii=False),
                strip_emoji((detail.get("itemTextDTO") or {}).get("desc") or ""),
                _int_or_none(price.get("priceInCent")) or None,
                _int_or_none(price.get("origPriceInCent")) or None,
                post_mode,
                post_price,
                post.get("onlyTakeSelf") in (True, "true"),
                _images_json(images),
                json.dumps(category, ensure_ascii=False) if category else None,
                json.dumps({key: address.get(key) for key in ADDRESS_KEYS}, ensure_ascii=False)
                if address
                else None,
                now,
                now,
            ),
        ).fetchone()
        return Draft.from_row(row)

    async def publish(
        self, account_id: str, draft_id: int, *, force: bool = False, automatic: bool = False
    ) -> Draft:
        """发到闲鱼。先在本地把能查的都查一遍（不请求平台），再查发布限制和违禁词、传图、发布。

        编辑已有商品的草稿是把改动提交上去（`_submit_edit`），`force` 是改价超过保护线也提交。
        重新上架的草稿也是发新商品，只是请求体照原商品拼（见 `_publish_payload`）。
        """
        draft = self._editable(account_id, draft_id)
        if draft.edit_item_id:
            return await self._submit_edit(draft, force=force)
        # 本地检查，图还没传，地址先空着
        action = "relist" if draft.relist_item_id else "publish"
        detail: dict[str, Any] = {"draft_id": draft.id, "price": draft.price_cent}
        if draft.relist_item_id:
            detail["from_item"] = draft.relist_item_id
            if not automatic:
                self._items.cancel_relist(account_id, draft.relist_item_id)
        if automatic:
            detail["automatic"] = True
        validated = False
        try:
            if draft.relist_item_id:
                self._edit_payload(draft)
            else:
                self._payload(
                    draft, [UploadedImage("", img.width, img.height) for img in draft.images]
                )
            validated = True
            async with self._accounts.mtop(account_id) as mtop:
                api = PublishApi(mtop)
                await api.check_limit()
                (await self._check_words(api, draft)).raise_if_blocked()
                await self._upload(api, draft)
                item_id = await api.publish(await self._publish_payload(api, draft))
        except Exception as exc:
            if not validated and not automatic:
                raise  # 手动发布时，本地表单错误仍直接交给页面
            message = str(exc) or type(exc).__name__
            if isinstance(exc, WebUnsupportedError):
                detail[WEB_UNSUPPORTED] = True
            self._items.log_op(account_id, "", action, detail, error=message)
            self._db.execute("UPDATE drafts SET error = %s WHERE id = %s", (message, draft.id))
            raise
        self._items.log_op(account_id, item_id, action, detail, error=None)
        now = time.time()
        self._db.execute(
            "UPDATE drafts SET item_id = %s, error = NULL, published_at = %s, updated_at = %s"
            " WHERE id = %s",
            (item_id, now, now, draft.id),
        )
        self._items.add_published(
            account_id,
            ItemCard(
                item_id=item_id,
                title=_title(draft.description),
                price_cent=draft.price_cent or 0,
                status=0,
                category_id=_int_or_none((draft.category or {}).get("catId")),
                pic_url=draft.images[0].url or "",
                post_info="",
                want_count=None,
            ),
        )
        return self.get(account_id, draft.id)

    # ---- 内部 ----

    def _editable(self, account_id: str, draft_id: int) -> Draft:
        draft = self.get(account_id, draft_id)
        if draft.item_id:
            done = "这些改动已经提交到闲鱼了" if draft.edit_item_id else "这个草稿已经发布了"
            raise InvalidInput(f"{done}，不能再改")
        # 以前保存过的草稿也要清理，推荐分类、检查违禁词、发布都只使用清理后的描述。
        description = strip_emoji(draft.description)
        if description != draft.description:
            draft.description, draft.updated_at = description, time.time()
            self._db.execute(
                "UPDATE drafts SET description = %s, updated_at = %s WHERE id = %s",
                (description, draft.updated_at, draft.id),
            )
        return draft

    async def _check_words(self, api: PublishApi, draft: Draft) -> WordsCheck:
        """查平台违禁词，结果记在草稿上，页面在描述旁边列出来。"""
        result = await api.check_words(draft.description, draft.account_id)
        self._save_words(draft, {"ok": True, **asdict(result), "blocked": result.blocked})
        return result

    def _save_words(self, draft: Draft, check: dict[str, Any]) -> None:
        check = {"hash": _hash(draft.description), "checked_at": time.time(), **check}
        self._db.execute(
            "UPDATE drafts SET words_check = %s WHERE id = %s",
            (json.dumps(check, ensure_ascii=False), draft.id),
        )

    async def _upload(self, api: PublishApi, draft: Draft) -> None:
        """把还没传过的图传到闲鱼。传一张记一张，失败重试时不用再传。"""
        for img in draft.images:
            if img.url:
                continue
            content = self._images.read(img.sha)
            img.url = (await api.upload(content, f"{img.sha[:16]}.jpg")).url
            self._save_images(draft.id, draft.images)

    async def _submit_edit(self, draft: Draft, *, force: bool) -> Draft:
        """把编辑草稿提交到闲鱼。

        先在本地查一遍、看改了哪几块，什么都没改就不提交。描述改了才查违禁词，分类换了才重新查服务。
        """
        account_id, item_id = draft.account_id, draft.edit_item_id or ""
        origin = draft.origin or {}
        changed = _changed(origin, self._edit_payload(draft))
        if not changed:
            raise InvalidInput("和闲鱼上的一样，没有要提交的改动")
        old_price = _int_or_none((origin.get("itemPriceDTO") or {}).get("priceInCent")) or 0
        detail: dict[str, Any] = {"draft_id": draft.id, "fields": changed}
        if "价格" in changed:
            if not force:
                self._items.check_price(old_price, draft.price_cent or 0)
            detail.update({"from": old_price, "to": draft.price_cent})
        try:
            async with self._accounts.mtop(account_id) as mtop:
                api = PublishApi(mtop)
                if "描述" in changed:
                    (await self._check_words(api, draft)).raise_if_blocked()
                await self._upload(api, draft)
                payload = self._edit_payload(draft)
                if "分类" in changed:
                    payload["userRightsProtocols"] = await api.services(payload, draft.cards)
                await ItemApi(mtop).submit(payload)
        except Exception as exc:
            message = str(exc) or type(exc).__name__
            if isinstance(exc, WebUnsupportedError):
                detail[WEB_UNSUPPORTED] = True
            self._items.log_op(account_id, item_id, "edit", detail, error=message)
            self._db.execute("UPDATE drafts SET error = %s WHERE id = %s", (message, draft.id))
            raise
        self._items.log_op(account_id, item_id, "edit", detail, error=None)
        now = time.time()
        self._db.execute(
            "UPDATE drafts SET item_id = %s, error = NULL, published_at = %s, updated_at = %s"
            " WHERE id = %s",
            (item_id, now, now, draft.id),
        )
        self._items.update_listing(
            account_id,
            item_id,
            title=_title(draft.description),
            price_cent=draft.price_cent or 0,
            pic_url=draft.images[0].url or "",
        )
        return self.get(account_id, draft.id)

    async def _publish_payload(self, api: PublishApi, draft: Draft) -> dict[str, Any]:
        """图传完以后的发布请求体，和网页端发布页的一样。

        重新上架的照原商品的 editDetail 拼，和编辑的一样，去掉 itemId 就是发新商品（网页端的发布
        和编辑请求体就差这一项）；数量和发布页一样是 1 件，原来的可能是卖完的 0 件。
        换了分类才重新查服务。
        """
        if not draft.relist_item_id:
            uploaded = [UploadedImage(img.url or "", img.width, img.height) for img in draft.images]
            payload = self._payload(draft, uploaded)
            payload["userRightsProtocols"] = await api.services(payload, draft.cards)
            return submit_payload(payload)
        payload = self._edit_payload(draft)
        del payload["itemId"]
        if "分类" in _changed(draft.origin or {}, payload):
            payload["userRightsProtocols"] = await api.services(payload, draft.cards)
        return {**payload, "quantity": "1", "defaultPrice": False}

    def _edit_payload(self, draft: Draft) -> dict[str, Any]:
        """编辑（重新上架）草稿 → edit 的请求体。还没传的图地址是空的，只用来检查和比较。"""
        if draft.price_cent is None:
            raise InvalidInput("还没填售价")
        if not draft.address:
            raise InvalidInput("还没选发货地")
        check_listing(
            desc=draft.description,
            image_count=len(draft.images),
            price_cent=draft.price_cent,
            orig_price_cent=draft.orig_price_cent,
            category=draft.category or {},
            cards=draft.cards,
        )
        origin = draft.origin or {}
        # 闲鱼上原有的图照 editDetail 带回去，新加的按发布页的写法
        known = {img.get("url"): img for img in origin.get("imageInfoDOList") or []}
        images = [
            {**image_from_detail(known[img.url]), "major": index == 0}
            if img.url in known
            else image_info(UploadedImage(img.url or "", img.width, img.height), index == 0)
            for index, img in enumerate(draft.images)
        ]
        # 邮费没换就照 editDetail 带回去（网页端编辑页也是这样，包邮时也带着 templateId）
        same_post = post_mode_from(origin.get("itemPostFeeDTO") or {})
        if draft.post_mode == KEEP_POST or (draft.post_mode, draft.post_price_cent) == same_post:
            post = {**post_fee_from_detail(origin), "onlyTakeSelf": draft.take_self}
        else:
            post = post_fee(draft.post_mode, draft.post_price_cent, draft.take_self)
        return build_edit_payload(
            origin,
            price_cent=draft.price_cent,
            orig_price_cent=draft.orig_price_cent or 0,
            desc=draft.description,
            images=images,
            labels=labels_from_cards(draft.cards) if draft.cards else None,
            category=draft.category,
            post=post,
            address=draft.address,
        )

    def _payload(self, draft: Draft, images: list[UploadedImage]) -> dict[str, Any]:
        check_desc(draft.description)
        if draft.price_cent is None:
            raise InvalidInput("还没填售价")
        if not draft.address:
            raise InvalidInput("还没选发货地")
        return build_publish_payload(
            desc=draft.description,
            images=images,
            cards=draft.cards,
            category=draft.category or {},
            price_cent=draft.price_cent,
            orig_price_cent=draft.orig_price_cent,
            post_mode=draft.post_mode,
            post_price_cent=draft.post_price_cent,
            take_self=draft.take_self,
            address=draft.address,
        )

    async def _recommend(self, draft: Draft, cards: list[dict[str, Any]]) -> Draft:
        # 编辑的商品第一次推荐时还没有卡片，带上它现在的标签和类目
        labels = None
        if draft.origin and not cards:
            labels = draft.origin.get("itemLabelExtList") or []
        async with self._accounts.mtop(draft.account_id) as mtop:
            # 超过闲鱼字数上限的描述只拿前面这些字推荐，见 recommend
            result = await PublishApi(mtop).recommend(
                draft.description[:MAX_DESC],
                cards,
                labels=labels,
                category=draft.category if labels is not None else None,
            )
        changed = any(
            str((draft.category or {}).get(key)) != str(result.category.get(key))
            for key in ("catId", "channelCatId")
        )
        self._db.execute(
            "UPDATE drafts SET cards = %s, category = %s,"
            " error = CASE WHEN %s THEN NULL ELSE error END, updated_at = %s WHERE id = %s",
            (
                json.dumps(result.cards, ensure_ascii=False),
                json.dumps(result.category, ensure_ascii=False),
                draft.web_unsupported and changed,
                time.time(),
                draft.id,
            ),
        )
        return self.get(draft.account_id, draft.id)

    def _save_images(self, draft_id: int, images: list[DraftImage]) -> None:
        self._db.execute(
            "UPDATE drafts SET images = %s, updated_at = %s WHERE id = %s",
            (_images_json(images), time.time(), draft_id),
        )

    def _drop_unused(self, shas: list[str]) -> None:
        """别的草稿、拼多多货源都没用到的图片文件删掉。"""
        drop_unused(self._db, self._images, shas)


def address_option(poi: dict[str, Any]) -> dict[str, Any]:
    """闲鱼 poi.get 格式的一个地址（高德搜出来的也转成这个格式）→ 页面上的一个选项。

    `address` 是 itemAddrDTO，页面选中后原样放进草稿。
    """
    dto = address_from_poi(poi)
    parts = [str(poi.get(key) or "") for key in ("prov", "city", "area", "address")]
    if parts[0] == parts[1]:  # 直辖市：北京市北京市东城区
        del parts[1]
    key = str(poi.get("poiId"))
    return {"key": key, "name": dto["poiName"], "detail": "".join(parts), "address": dto}


async def _web_unsupported(api: PublishApi, detail: dict[str, Any]) -> list[str]:
    """照商品现在的描述、标签和类目推荐一次，返回网页端发不了的卡片名（和发新商品一样按
    `unsupported_cards` 查），能发是空列表。推荐出的结果不存，草稿还是照原商品的标签和类目。

    推荐接口报一般的错不拦着：发布时平台还会再查（WebUnsupportedError）。
    """
    desc = strip_emoji((detail.get("itemTextDTO") or {}).get("desc") or "")
    if not desc.strip():
        return []
    try:
        result = await api.recommend(
            desc,
            labels=detail.get("itemLabelExtList") or [],
            category=detail.get("itemCatDTO") or {},
        )
    except MtopError as exc:
        log.warning("查分类网页端能不能发时推荐失败，先不拦：%s", exc)
        return []
    return unsupported_cards(result.cards)


def _changed(origin: dict[str, Any], payload: dict[str, Any]) -> list[str]:
    """编辑的请求体和闲鱼上原来的比，改了哪几块（EDIT_FIELDS 里的名字）。"""
    base = build_edit_payload(origin)
    return [
        name
        for key, name in EDIT_FIELDS.items()
        if _comparable(key, payload.get(key)) != _comparable(key, base.get(key))
    ]


def _comparable(key: str, value: Any) -> Any:
    """比较时不管数字是数还是字符串；标签只比选了什么（重新推荐以后字段会多几个）。"""
    if key == "itemLabelExtList":
        return sorted(str(label.get("properties")) for label in value or [])
    return json.loads(json.dumps(value), parse_int=str)


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _images_json(images: list[DraftImage]) -> str:
    return json.dumps([asdict(img) for img in images])


def _description(text: str) -> str:
    """要存的描述：去掉 emoji。超过闲鱼的字数上限也存，只挡住长得离谱的。"""
    text = strip_emoji(text)
    if len(text) > MAX_DRAFT_DESC:
        raise InvalidInput(f"描述最多存 {MAX_DRAFT_DESC} 字，闲鱼上最多 {MAX_DESC} 字")
    return text


def _clean_address(address: dict[str, Any]) -> dict[str, Any]:
    """页面传回来的发货地只留 itemAddrDTO 的几项。"""
    missing = [key for key in ("city", "divisionId", "gps", "poiId") if not address.get(key)]
    if missing:
        raise InvalidInput("发货地不完整，重新选一个")
    return {key: address.get(key) for key in ADDRESS_KEYS}


def _title(desc: str) -> str:
    first = desc.strip().splitlines()[0] if desc.strip() else ""
    return first[:TITLE_LENGTH]


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
