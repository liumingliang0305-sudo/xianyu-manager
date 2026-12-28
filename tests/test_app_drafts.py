import asyncio
import io
import json
import time

import httpx
import pytest
from fakes import POI_HOME, UNB, png
from PIL import Image

from app.accounts import Accounts, LoginState, LoginStatus
from app.drafts import MAX_DRAFT_DESC, DraftNotFoundError, DraftService
from app.images import ImageStore, normalize
from app.items import ItemService, PriceGuardError
from xianyu_core.errors import WebUnsupportedError
from xianyu_core.guard import Guard
from xianyu_core.publish import MAX_DESC, PublishBlockedError


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def store(tmp_path):
    return ImageStore(tmp_path / "images")


@pytest.fixture
def items(accounts, database):
    return ItemService(database, accounts, interval=0)


@pytest.fixture
def service(accounts, database, items, store):
    return DraftService(database, accounts, items, store)


def fill(service, draft, **overrides):
    """把草稿填到能发布：描述、售价、发货地。"""
    fields = {
        "description": "宜家落地灯，九成新",
        "price_cent": 4900,
        "orig_price_cent": None,
        "post_mode": "free",
        "post_price_cent": None,
        "take_self": False,
        "image_order": [img.sha for img in service.get(UNB, draft.id).images],
        "address": {
            "area": "光明区",
            "city": "深圳",
            "divisionId": 440311,
            "gps": "22.7,113.9",
            "poiId": "B0F",
            "poiName": "光谷苑",
            "prov": "广东",
            "extra": "丢掉",
        },
    }
    return service.update(UNB, draft.id, **(fields | overrides))


def edit_form(draft, **overrides):
    """编辑草稿现在的表单，`overrides` 是要改的。"""
    fields = {
        "description": draft.description,
        "price_cent": draft.price_cent,
        "orig_price_cent": draft.orig_price_cent,
        "post_mode": draft.post_mode,
        "post_price_cent": draft.post_price_cent,
        "take_self": draft.take_self,
        "image_order": [img.sha for img in draft.images],
        "address": draft.address,
    }
    return fields | overrides


def ready(service, images=1):
    draft = service.create(UNB)
    for i in range(images):
        service.add_image(UNB, draft.id, png(color=(i * 20, 0, 0)))
    fill(service, draft)
    return run(service.recommend(UNB, draft.id))


# ---- 图片 ----


def test_normalize_converts_to_jpeg_and_flattens_alpha():
    content, width, height = normalize(png(color=(0, 0, 0, 0), mode="RGBA"))
    with Image.open(io.BytesIO(content)) as img:
        assert (img.format, img.mode, img.size) == ("JPEG", "RGB", (80, 60))
        assert img.getpixel((0, 0)) == (255, 255, 255)  # 透明铺白
    assert (width, height) == (80, 60)


def test_normalize_shrinks_large_and_rotates_by_exif():
    out = io.BytesIO()
    exif = Image.Exif()
    exif[0x0112] = 6  # 拍的时候横着拿，要顺时针转 90 度
    Image.new("RGB", (4000, 1000)).save(out, "JPEG", exif=exif)
    _, width, height = normalize(out.getvalue())
    assert (width, height) == (512, 2048)


@pytest.mark.parametrize("data", [b"not an image", b""])
def test_normalize_rejects_non_images(data):
    with pytest.raises(ValueError, match="不是能识别的图片"):
        normalize(data)


def test_store_dedups_by_content(store):
    a = store.save(png())
    assert store.save(png()) == a
    assert store.read(a.sha)[:2] == b"\xff\xd8"
    with pytest.raises(ValueError):
        store.path("../../etc/passwd")


# ---- 本地草稿 ----


def test_create_update_and_list(service):
    draft = service.create(UNB)
    assert (draft.description, draft.post_mode, draft.address) == ("", "free", None)
    service.add_image(UNB, draft.id, png("red"))
    updated = fill(service, draft, post_mode="fixed", post_price_cent=800)
    assert updated.price_cent == 4900
    assert updated.post_price_cent == 800
    assert "extra" not in updated.address
    # 不是一口价时邮费不存
    assert fill(service, draft, post_price_cent=800).post_price_cent is None
    # 新草稿沿用上一个选过的发货地
    assert service.create(UNB).address["poiId"] == "B0F"
    assert [d.id for d in service.list(UNB)][1] == draft.id


def test_new_and_saved_drafts_remove_emoji(service):
    draft = service.create(UNB, "🏡民宿✅\n16房30床，🏊‍♀️泳池")
    assert draft.description == "民宿\n16房30床，泳池"
    draft = fill(service, draft, description="👨‍👩‍👧‍👦家庭团建👍🏽\n🇨🇳价格200元")
    assert draft.description == "家庭团建\n价格200元"
    assert service.get(UNB, draft.id).description == draft.description


def test_description_over_xianyu_limit_is_kept(service):
    """超过闲鱼字数上限的描述照样存，不截，让卖家自己删；长得离谱的才不收。"""
    long = "宜家落地灯\n" + "好" * MAX_DESC
    draft = service.create(UNB, long)
    assert draft.description == long
    draft = fill(service, draft, description=long + "再多一句")
    assert service.get(UNB, draft.id).description == long + "再多一句"
    most = "好" * MAX_DRAFT_DESC
    assert fill(service, draft, description=most).description == most
    with pytest.raises(ValueError, match=f"最多存 {MAX_DRAFT_DESC} 字"):
        fill(service, draft, description="好" * (MAX_DRAFT_DESC + 1))
    with pytest.raises(ValueError, match=f"最多存 {MAX_DRAFT_DESC} 字"):
        service.create(UNB, "好" * (MAX_DRAFT_DESC + 1))
    assert service.get(UNB, draft.id).description == most


def test_old_draft_is_cleaned_before_checks_and_publish(service, database, platform):
    draft = ready(service)
    database.execute("UPDATE drafts SET description = %s WHERE id = %s", ("灯✅\n包邮🚚", draft.id))
    published = run(service.publish(UNB, draft.id))
    assert published.description == "灯\n包邮"
    assert platform.published[-1]["itemTextDTO"]["desc"] == "灯\n包邮"
    checked = [
        data for api, data in platform.calls if api == "mtop.taobao.idleitem.badwords.prepubcheck"
    ]
    assert checked and "✅" not in json.dumps(checked, ensure_ascii=False)


def test_emoji_only_old_draft_fails_as_empty_before_platform_request(service, database, platform):
    draft = ready(service)
    database.execute("UPDATE drafts SET description = %s WHERE id = %s", ("🏡✅🏊‍♀️", draft.id))
    calls = len(platform.calls)
    with pytest.raises(ValueError, match="描述不能为空"):
        run(service.publish(UNB, draft.id))
    assert len(platform.calls) == calls


def test_edit_and_relist_drafts_remove_emoji_from_imported_text(service, platform, items):
    platform.items["1001"]["desc"] = "洗衣机✅\n全自动10公斤🚚"
    draft = run(service.edit_item(UNB, "1001"))
    assert draft.description == "洗衣机\n全自动10公斤"
    assert draft.origin["itemTextDTO"]["desc"] == "洗衣机✅\n全自动10公斤🚚"
    platform.items["1001"]["status"] = 1
    run(items.sync(UNB))
    draft = run(service.relist_item(UNB, "1001"))
    assert draft.description == "洗衣机\n全自动10公斤"


def test_images_add_reorder_remove(service, store):
    draft = service.create(UNB)
    service.add_image(UNB, draft.id, png("red"))
    draft = service.add_image(UNB, draft.id, png("blue"))
    red, blue = (img.sha for img in draft.images)
    with pytest.raises(ValueError, match="已经加过了"):
        service.add_image(UNB, draft.id, png("red"))
    assert [i.sha for i in fill(service, draft, image_order=[blue, red]).images] == [blue, red]
    with pytest.raises(ValueError, match="对不上"):
        fill(service, draft, image_order=[blue])

    other = service.create(UNB)
    service.add_image(UNB, other.id, png("red"))
    service.remove_image(UNB, draft.id, red)
    assert store.path(red).exists()  # 别的草稿还在用
    service.remove_image(UNB, draft.id, blue)
    assert not store.path(blue).exists()
    with pytest.raises(DraftNotFoundError):
        service.image(UNB, draft.id, red)
    service.delete(UNB, other.id)
    assert not store.path(red).exists()


def test_at_most_nine_images(service):
    draft = service.create(UNB)
    for i in range(9):
        service.add_image(UNB, draft.id, png(color=(i * 25, 0, 0)))
    with pytest.raises(ValueError, match="最多 9 张"):
        service.add_image(UNB, draft.id, png("white"))


def test_other_accounts_drafts_are_not_found(service):
    draft = service.create(UNB)
    with pytest.raises(DraftNotFoundError):
        service.get("999", draft.id)


# ---- 推荐分类 ----


def test_recommend_then_choose_keeps_selection(service, platform):
    draft = service.create(UNB)
    with pytest.raises(ValueError, match="先写描述"):
        run(service.recommend(UNB, draft.id))
    fill(service, draft)
    draft = run(service.recommend(UNB, draft.id))
    assert draft.category["catName"] == "落地灯"
    brand = next(p for p in draft.properties() if p["id"] == "20000")
    assert (brand["name"], brand["selected"]) == ("品牌", ["6277054"])

    draft = run(service.choose(UNB, draft.id, "-10000", ["126858404"]))
    assert draft.category["catName"] == "台灯"
    api, data = platform.calls[-1]
    assert api == "mtop.taobao.idle.kgraph.property.recommend"
    assert (data["catId"], data["catName"]) == ("50025404", "台灯")
    assert data["selectedList"][0]["properties"] == "-10000##分类:126858404##台灯"
    # 再推荐一次（比如改了描述），之前的选择带着
    assert run(service.recommend(UNB, draft.id)).category["catName"] == "台灯"


def test_recommend_uses_only_what_fits_on_xianyu(service, platform):
    """描述超过字数上限时推荐照样能用，只拿前 MAX_DESC 个字去推荐，选项改了再推荐也一样。"""
    draft = service.create(UNB)
    long = "宜家落地灯，九成新\n" + "好" * MAX_DESC
    fill(service, draft, description=long)
    draft = run(service.recommend(UNB, draft.id))
    assert draft.category["catName"] == "落地灯"
    run(service.choose(UNB, draft.id, "-10000", ["126858404"]))
    sent = [data for api, data in platform.calls if api.endswith("property.recommend")]
    assert len(sent) == 2
    for data in sent:
        assert data["description"] == data["title"] == long[:MAX_DESC]
    assert service.get(UNB, draft.id).description == long


def test_addresses_put_last_used_first(service):
    addresses = run(service.addresses(UNB))
    assert [a["name"] for a in addresses] == ["光谷苑", "万达广场"]
    assert addresses[0]["address"]["gps"] == f"{POI_HOME['latitude']},{POI_HOME['longitude']}"
    assert addresses[0]["detail"] == "广东深圳光明区同业路340号"


# ---- 发布 ----


def test_publish_uploads_images_and_records_item(service, platform, items):
    draft = ready(service, images=2)
    draft = run(service.publish(UNB, draft.id))

    assert draft.item_id == "9001"
    assert draft.published_at and draft.error is None
    assert len(platform.uploads) == 2
    [body] = platform.published
    assert [img["url"] for img in body["imageInfoDOList"]] == [
        "https://img.example/up1.jpg",
        "https://img.example/up2.jpg",
    ]
    assert body["userRightsProtocols"] == [
        {"enable": True, "serviceCode": "SVC"},
        {"enable": False, "serviceCode": "AI_SALE"},
    ]
    assert body["sourceId"] == "pcMainPublish"
    apis = [api for api, _ in platform.calls]
    assert apis[-4:] == [
        "mtop.idle.pc.idleitem.prepublish.check",
        "mtop.taobao.idleitem.badwords.prepubcheck",
        "mtop.idle.item.publish.service.cards.list",
        "mtop.idle.pc.idleitem.publish",
    ]
    item = items.get(UNB, "9001")
    assert (item.title, item.price_cent, item.pic_url) == (
        "宜家落地灯，九成新",
        4900,
        "https://img.example/up1.jpg",
    )
    [op] = items.history(UNB, "9001")
    assert (op.action, op.ok, op.detail) == ("publish", True, {"draft_id": draft.id, "price": 4900})
    with pytest.raises(ValueError, match="已经发布了"):
        run(service.publish(UNB, draft.id))


def test_failed_publish_keeps_uploads_for_retry(service, platform, items):
    draft = ready(service, images=2)
    platform.fail["mtop.idle.pc.idleitem.publish"] = "FAIL_BIZ_X::类目不对"
    with pytest.raises(Exception, match="类目不对"):
        run(service.publish(UNB, draft.id))
    draft = service.get(UNB, draft.id)
    assert "类目不对" in draft.error
    assert all(img.url for img in draft.images)
    [op] = items.history(UNB)
    assert (op.action, op.ok, op.item_id) == ("publish", False, "")

    del platform.fail["mtop.idle.pc.idleitem.publish"]
    assert run(service.publish(UNB, draft.id)).item_id == "9001"
    assert len(platform.uploads) == 2  # 重试时没再传


def test_local_checks_happen_before_any_request(service, platform):
    draft = service.create(UNB)
    service.add_image(UNB, draft.id, png())
    fill(service, draft)
    with pytest.raises(ValueError, match="先推荐分类"):
        run(service.publish(UNB, draft.id))
    fill(service, draft, address=None)
    with pytest.raises(ValueError, match="发货地"):
        run(service.publish(UNB, draft.id))
    fill(service, draft, description="充电宝 10000 毫安")
    run(service.recommend(UNB, draft.id))
    with pytest.raises(ValueError, match="3C证书编号"):
        run(service.publish(UNB, draft.id))
    calls = len(platform.calls)
    assert service.get(UNB, draft.id).error is None
    assert calls == len(platform.calls)


def test_over_limit_description_is_stopped_before_any_request(service, platform, items):
    """描述超出闲鱼的字数上限时发布在本地就拦下：不查限制、不查违禁词、不传图、不记失败。"""
    draft = service.create(UNB)
    service.add_image(UNB, draft.id, png())
    draft = fill(service, draft, description="宜家落地灯，九成新")
    run(service.recommend(UNB, draft.id))
    fill(service, draft, description="宜家落地灯" + "好" * MAX_DESC)
    calls = len(platform.calls)
    with pytest.raises(ValueError, match=f"最多 {MAX_DESC} 个字，现在超出 5 个字"):
        run(service.publish(UNB, draft.id))
    assert len(platform.calls) == calls
    assert (platform.uploads, platform.published) == ([], [])
    assert service.get(UNB, draft.id).error is None
    assert items.history(UNB) == []

    # 删到上限以内就能发
    fill(service, draft, description="好" * MAX_DESC)
    assert run(service.publish(UNB, draft.id)).item_id == "9001"


@pytest.mark.parametrize(
    ("setup", "message"),
    [
        (lambda p: setattr(p, "publish_limited", True), "发布受限"),
        (lambda p: p.bad_words.append("代购"), "含违禁词：代购"),
    ],
)
def test_platform_blocks_before_uploading(service, platform, setup, message):
    draft = ready(service)
    setup(platform)
    with pytest.raises(PublishBlockedError, match=message):
        run(service.publish(UNB, draft.id))
    assert platform.uploads == []
    assert message.split("：")[0] in service.get(UNB, draft.id).error


# ---- 违规词 ----

BADWORDS = "mtop.taobao.idleitem.badwords.prepubcheck"


def badword_calls(platform):
    return sum(1 for api, _ in platform.calls if api == BADWORDS)


def test_draft_checks_local_words_without_platform(service, platform):
    draft = service.create(UNB, "全新，加我微信，全网最低")
    assert [(h.text, h.level) for h in draft.word_hits()] == [
        ("加我微信", "strong"),
        ("全网最低", "weak"),
    ]
    assert platform.calls == []


def test_platform_words_checked_once_per_description(service, platform):
    draft = service.create(UNB, "宜家落地灯")
    assert draft.platform_words() == {"needed": True, "result": None}

    draft, skipped = run(service.check_words(UNB, draft.id))
    assert skipped is None
    result = draft.platform_words()["result"]
    assert (result["ok"], result["current"], result["words"], result["blocked"]) == (
        True,
        True,
        [],
        False,
    )
    assert draft.platform_words()["needed"] is False

    run(service.check_words(UNB, draft.id))  # 描述没变，不再查
    assert badword_calls(platform) == 1
    run(service.check_words(UNB, draft.id, force=True))  # 点了"再查一次"
    assert badword_calls(platform) == 2

    platform.bad_words.append("代购")
    draft = fill(service, draft, description="代购 宜家落地灯")
    assert draft.platform_words()["needed"] is True
    assert draft.platform_words()["result"]["current"] is False
    draft, _ = run(service.check_words(UNB, draft.id))
    result = draft.platform_words()["result"]
    assert (result["words"], result["forbid"], result["blocked"], result["msg"]) == (
        ["代购"],
        True,
        True,
        "含违禁词",
    )
    assert badword_calls(platform) == 3


def test_platform_hint_without_forbid_still_blocks_publish(service, platform):
    # 平台返回了命中的词、但 forbidPublish 为假：页面上分得出来，发布照样拦（没线上证据前不放宽）
    draft = ready(service)
    platform.bad_words.append("代购")
    platform.bad_words_forbid = False
    draft, _ = run(service.check_words(UNB, draft.id))
    result = draft.platform_words()["result"]
    assert (result["forbid"], result["blocked"]) == (False, True)
    with pytest.raises(PublishBlockedError, match="代购"):
        run(service.publish(UNB, draft.id))
    assert platform.uploads == []


def test_publish_records_platform_words_on_draft(service, platform):
    draft = ready(service)
    platform.bad_words.append("代购")
    with pytest.raises(PublishBlockedError):
        run(service.publish(UNB, draft.id))
    draft = service.get(UNB, draft.id)
    assert draft.platform_words()["result"]["words"] == ["代购"]
    assert draft.platform_words()["needed"] is False


def test_platform_words_skipped_when_account_cannot_request(
    tmp_path, database, items, store, platform
):
    guard = Guard()
    accounts = Accounts(tmp_path, transport=httpx.MockTransport(platform), guard=guard)
    service = DraftService(database, accounts, items, store)
    draft = service.create(UNB, "宜家落地灯")

    guard.trip(UNB, "FAIL_SYS_USER_VALIDATE")
    draft, skipped = run(service.check_words(UNB, draft.id))
    assert "暂停" in skipped
    guard.unblock(UNB)

    accounts._status[UNB] = LoginStatus(state=LoginState.EXPIRED, checked_at=time.time() + 1)
    draft, skipped = run(service.check_words(UNB, draft.id))
    assert skipped == "闲鱼登录已失效"
    del accounts._status[UNB]

    for _ in range(21):  # 读接口这一分钟只剩 9 次，留给要紧的
        run(guard.acquire(UNB, "mtop.some.read"))
    draft, skipped = run(service.check_words(UNB, draft.id))
    assert "请求比较多" in skipped

    assert badword_calls(platform) == 0
    assert draft.platform_words() == {"needed": True, "result": None}


def test_platform_words_failure_recorded_quietly(service, platform):
    platform.fail[BADWORDS] = "FAIL_BIZ_X::系统繁忙"
    draft = service.create(UNB, "宜家落地灯")
    draft, skipped = run(service.check_words(UNB, draft.id))
    assert skipped is None
    result = draft.platform_words()["result"]
    assert result["ok"] is False and "系统繁忙" in result["error"]
    # 同一段描述不自动再查，免得一直失败一直查
    assert draft.platform_words()["needed"] is False


def test_platform_words_not_needed_for_empty_or_unchanged_description(service):
    draft = service.create(UNB)
    assert draft.platform_words()["needed"] is False
    assert run(service.check_words(UNB, draft.id))[1] == "描述是空的"

    draft = run(service.edit_item(UNB, "1001"))
    assert draft.platform_words()["needed"] is False  # 和闲鱼上的一样
    draft = service.update(UNB, draft.id, **edit_form(draft, description="洗衣机 九成新"))
    assert draft.platform_words()["needed"] is True


# ---- 编辑已有商品 ----


def test_edit_item_loads_form_once(service, platform):
    draft = run(service.edit_item(UNB, "1001"))
    assert draft.edit_item_id == "1001" and draft.item_id is None
    assert (draft.description, draft.price_cent, draft.orig_price_cent) == ("洗衣机", 35800, None)
    assert (draft.post_mode, draft.post_price_cent, draft.take_self) == ("free", None, False)
    assert [(img.url, img.width, img.height) for img in draft.images] == [
        ("http://img.example/1001.jpg", 800, 600)
    ]
    assert draft.category["catName"] == "洗衣机"
    assert draft.address["poiName"] == "某广场"
    assert draft.current_labels() == [{"name": "成色", "value": "几乎全新"}]
    assert draft.can_keep_post() is False
    assert service.list(UNB) == []  # 不在发布页的列表里

    calls = len(platform.calls)
    assert run(service.edit_item(UNB, "1001")).id == draft.id  # 接着改，不再请求平台
    assert len(platform.calls) == calls
    assert [api for api, _ in platform.calls] == ["mtop.idle.pc.idleitem.editDetail"]


def test_submit_edit_changes_only_what_was_edited(service, platform, items):
    run(items.sync(UNB))
    draft = run(service.edit_item(UNB, "1001"))
    draft = service.add_image(UNB, draft.id, png("red"))
    old, new = (img.sha for img in draft.images)
    draft = service.update(
        UNB, draft.id, **edit_form(draft, description="洗衣机 九成新", image_order=[new, old])
    )
    draft = run(service.publish(UNB, draft.id))

    assert draft.item_id == "1001" and draft.error is None
    [body] = platform.edited
    assert body["itemTextDTO"]["desc"] == "洗衣机 九成新"
    first, second = body["imageInfoDOList"]
    assert (first["url"], first["major"]) == ("https://img.example/up1.jpg", True)
    # 原来的图照 editDetail 带回去，只是不再是首图
    assert (second["url"], second["major"], second["templateIndex"]) == (
        "http://img.example/1001.jpg",
        False,
        "27923_1",
    )
    # 没改的照原样：邮费带着 templateId，服务没重新查
    assert body["itemPostFeeDTO"]["templateId"] == "0"
    assert body["userRightsProtocols"] == [{"enable": True, "serviceCode": "OLD"}]
    assert body["itemPriceDTO"] == {"priceInCent": "35800"}
    assert [api for api, _ in platform.calls][-2:] == [
        "mtop.taobao.idleitem.badwords.prepubcheck",
        "mtop.idle.pc.idleitem.edit",
    ]
    [op] = items.history(UNB, "1001")
    assert (op.action, op.ok, op.detail) == (
        "edit",
        True,
        {"draft_id": draft.id, "fields": ["描述", "图片"]},
    )
    item = items.get(UNB, "1001")
    assert (item.title, item.pic_url) == ("洗衣机 九成新", "https://img.example/up1.jpg")
    with pytest.raises(ValueError, match="已经提交到闲鱼"):
        service.update(UNB, draft.id, **edit_form(draft))

    # 再编辑就按闲鱼上现在的样子重新建，提交过的删掉
    again = run(service.edit_item(UNB, "1001"))
    assert again.id != draft.id and again.description == "洗衣机 九成新"
    with pytest.raises(DraftNotFoundError):
        service.get(UNB, draft.id)


def test_submit_edit_checks_before_requesting(service, platform, items):
    draft = run(service.edit_item(UNB, "1001"))
    calls = len(platform.calls)
    with pytest.raises(ValueError, match="没有要提交的改动"):
        run(service.publish(UNB, draft.id))
    service.update(UNB, draft.id, **edit_form(draft, price_cent=358))  # 少输了两个 0
    with pytest.raises(PriceGuardError):
        run(service.publish(UNB, draft.id))
    assert len(platform.calls) == calls
    assert items.history(UNB) == []

    run(service.publish(UNB, draft.id, force=True))
    assert platform.items["1001"]["price"] == 358
    [op] = items.history(UNB)
    assert op.detail == {"draft_id": draft.id, "fields": ["价格"], "from": 35800, "to": 358}


def test_over_limit_edit_is_stopped_before_any_request(service, platform, items):
    """编辑草稿的描述超出字数上限时，保存到闲鱼也在本地拦下，不查违禁词、不提交。"""
    draft = run(service.edit_item(UNB, "1001"))
    long = "洗衣机" + "好" * MAX_DESC
    draft = service.update(UNB, draft.id, **edit_form(draft, description=long))
    assert len(draft.description) == MAX_DESC + 3
    calls = len(platform.calls)
    with pytest.raises(ValueError, match="现在超出 3 个字"):
        run(service.publish(UNB, draft.id))
    assert len(platform.calls) == calls
    assert (platform.edited, platform.uploads) == ([], [])
    assert service.get(UNB, draft.id).error is None
    assert items.history(UNB) == []


def test_failed_edit_is_logged_and_can_retry(service, platform, items):
    draft = run(service.edit_item(UNB, "1001"))
    service.update(UNB, draft.id, **edit_form(draft, post_mode="fixed", post_price_cent=800))
    platform.fail["mtop.idle.pc.idleitem.edit"] = "FAIL_BIZ_ITEM_STATUS_ERROR::宝贝状态不允许编辑"
    with pytest.raises(Exception, match="不允许编辑"):
        run(service.publish(UNB, draft.id))
    assert "不允许编辑" in service.get(UNB, draft.id).error
    [op] = items.history(UNB, "1001")
    assert (op.action, op.ok, op.detail["fields"]) == ("edit", False, ["邮费"])

    del platform.fail["mtop.idle.pc.idleitem.edit"]
    run(service.publish(UNB, draft.id))
    post = platform.edited[-1]["itemPostFeeDTO"]
    assert post == {
        "canFreeShipping": False,
        "supportFreight": True,
        "templateId": "0",
        "onlyTakeSelf": False,
        "postPriceInCent": "800",
    }


def test_edit_keeps_post_template_from_app(service, platform):
    template = {"canFreeShipping": "false", "supportFreight": "true", "templateId": "778"}
    platform.items["1001"]["post"] = {**template, "onlyTakeSelf": "false"}
    draft = run(service.edit_item(UNB, "1001"))
    assert (draft.post_mode, draft.can_keep_post()) == ("keep", True)
    service.update(UNB, draft.id, **edit_form(draft, take_self=True))
    run(service.publish(UNB, draft.id))
    post = platform.edited[-1]["itemPostFeeDTO"]
    assert (post["templateId"], post["onlyTakeSelf"]) == ("778", True)

    other = service.create(UNB)  # 发新商品的草稿没有原来的邮费可以沿用
    with pytest.raises(ValueError, match="邮费方式"):
        fill(service, other, post_mode="keep")


def test_edit_recommend_starts_from_current_labels(service, platform):
    draft = run(service.edit_item(UNB, "1001"))
    draft = run(service.recommend(UNB, draft.id))
    _, data = platform.calls[-1]
    assert data["currentCardList"] == []
    assert [label["text"] for label in data["selectedList"]] == ["洗衣机", "几乎全新"]
    assert (data["catId"], data["catName"]) == ("50025413", "洗衣机")
    assert draft.current_labels() == [] and draft.properties()

    # 换了分类：属性按推荐的带，服务重新查
    draft = run(service.choose(UNB, draft.id, "-10000", ["126858404"]))
    run(service.publish(UNB, draft.id))
    body = platform.edited[-1]
    assert body["itemCatDTO"]["catName"] == "台灯"
    assert body["userRightsProtocols"][0]["serviceCode"] == "SVC"
    assert "mtop.idle.item.publish.service.cards.list" in [api for api, _ in platform.calls]


def test_multi_sku_items_cannot_be_edited(service, platform):
    platform.items["1001"]["sku"] = [{"priceInCent": "100"}]
    with pytest.raises(ValueError, match="多规格"):
        run(service.edit_item(UNB, "1001"))


# ---- 重新上架 ----


def test_relist_copies_item_into_publish_draft(service, platform, items):
    run(items.sync(UNB))
    run(items.downshelf(UNB, "1001"))
    calls = len(platform.calls)
    draft = run(service.relist_item(UNB, "1001"))

    assert (draft.relist_item_id, draft.edit_item_id, draft.item_id) == ("1001", None, None)
    assert (draft.description, draft.price_cent, draft.post_mode) == ("洗衣机", 35800, "free")
    assert [img.url for img in draft.images] == ["http://img.example/1001.jpg"]
    assert draft.category["catName"] == "洗衣机"
    assert draft.address["poiName"] == "某广场"
    assert draft.current_labels() == [{"name": "成色", "value": "几乎全新"}]
    assert [d.id for d in service.list(UNB)] == [draft.id]  # 在发布页的列表里
    # 拉表单，再照原来的标签、类目推荐一次，查这个分类网页端能不能发；推荐结果不存
    assert [api for api, _ in platform.calls[calls:]] == [
        "mtop.idle.pc.idleitem.editDetail",
        "mtop.taobao.idle.kgraph.property.recommend",
    ]
    _, data = platform.calls[-1]
    assert [label["text"] for label in data["selectedList"]] == ["洗衣机", "几乎全新"]
    assert (data["catId"], data["description"]) == ("50025413", "洗衣机")
    assert draft.cards == []

    calls = len(platform.calls)
    assert run(service.relist_item(UNB, "1001")).id == draft.id  # 接着改，不再请求平台
    assert len(platform.calls) == calls


def test_relist_publishes_a_new_item_shaped_like_the_old_one(service, platform, items):
    run(items.sync(UNB))
    run(items.downshelf(UNB, "1001"))
    draft = run(service.relist_item(UNB, "1001"))
    draft = run(service.publish(UNB, draft.id))

    assert draft.item_id == "9001" and draft.error is None
    [body] = platform.published
    assert "itemId" not in body
    assert (body["quantity"], body["defaultPrice"], body["sourceId"]) == (
        "1",
        False,
        "pcMainPublish",
    )
    assert body["uniqueCode"]
    # 原来的图不重传，照 editDetail 带上；属性、服务、邮费也照原来的
    [img] = body["imageInfoDOList"]
    assert (img["url"], img["major"], img["templateIndex"]) == (
        "http://img.example/1001.jpg",
        True,
        "27923_1",
    )
    assert [label["text"] for label in body["itemLabelExtList"]] == ["洗衣机", "几乎全新"]
    assert body["userRightsProtocols"] == [{"enable": True, "serviceCode": "OLD"}]
    assert body["itemPostFeeDTO"]["templateId"] == "0"
    assert body["itemCatDTO"]["catName"] == "洗衣机"
    assert platform.uploads == []
    assert [api for api, _ in platform.calls][-3:] == [
        "mtop.idle.pc.idleitem.prepublish.check",
        "mtop.taobao.idleitem.badwords.prepubcheck",
        "mtop.idle.pc.idleitem.publish",
    ]

    new, old = items.get(UNB, "9001"), items.get(UNB, "1001")
    assert (new.title, new.price_cent, new.pic_url) == (
        "洗衣机",
        35800,
        "http://img.example/1001.jpg",
    )
    assert old.on_platform is False  # 原来的商品不动
    [op] = items.history(UNB, "9001")
    assert (op.action, op.ok, op.detail) == (
        "relist",
        True,
        {"draft_id": draft.id, "price": 35800, "from_item": "1001"},
    )
    # 再上架一次就再抄一个
    assert run(service.relist_item(UNB, "1001")).id != draft.id


def test_relist_sold_item_with_edits_and_new_category(service, platform, items):
    run(items.sync(UNB))
    draft = run(service.relist_item(UNB, "1002"))  # 已卖出的
    draft = service.add_image(UNB, draft.id, png("red"))
    old, new = (img.sha for img in draft.images)
    draft = service.update(
        UNB, draft.id, **edit_form(draft, price_cent=120000, image_order=[new, old])
    )
    draft = run(service.recommend(UNB, draft.id))
    draft = run(service.choose(UNB, draft.id, "-10000", ["126858404"]))
    run(service.publish(UNB, draft.id))

    body = platform.published[-1]
    first, second = body["imageInfoDOList"]
    assert (first["url"], first["major"]) == ("https://img.example/up1.jpg", True)
    assert (second["url"], second["major"]) == ("http://img.example/1002.jpg", False)
    assert body["itemPriceDTO"] == {"priceInCent": "120000"}
    assert body["itemCatDTO"]["catName"] == "台灯"
    assert body["userRightsProtocols"][0]["serviceCode"] == "SVC"  # 换了分类，服务重新查


def test_over_limit_relist_is_stopped_before_any_request(service, platform, items):
    run(items.sync(UNB))
    run(items.downshelf(UNB, "1001"))
    draft = run(service.relist_item(UNB, "1001"))
    service.update(UNB, draft.id, **edit_form(draft, description="好" * (MAX_DESC + 1)))
    calls, ops = len(platform.calls), len(items.history(UNB))
    with pytest.raises(ValueError, match="现在超出 1 个字"):
        run(service.publish(UNB, draft.id))
    assert len(platform.calls) == calls
    assert (platform.published, platform.uploads) == ([], [])
    assert len(items.history(UNB)) == ops


def test_relist_keeps_post_template_from_app(service, platform, items):
    template = {"canFreeShipping": "false", "supportFreight": "true", "templateId": "778"}
    platform.items["1002"]["post"] = {**template, "onlyTakeSelf": "false"}
    draft = run(service.relist_item(UNB, "1002"))
    assert (draft.post_mode, draft.can_keep_post()) == ("keep", True)
    run(service.publish(UNB, draft.id))
    assert platform.published[-1]["itemPostFeeDTO"]["templateId"] == "778"


def test_relist_refuses_items_still_on_sale(service, platform, items):
    run(items.sync(UNB))
    with pytest.raises(ValueError, match="还在卖"):
        run(service.relist_item(UNB, "1001"))
    platform.items["1002"]["sku"] = [{"priceInCent": "100"}]
    with pytest.raises(ValueError, match="多规格"):
        run(service.relist_item(UNB, "1002"))


def test_failed_relist_is_logged_and_can_retry(service, platform, items):
    run(items.sync(UNB))
    platform.items["1002"]["status"] = -1
    run(items.sync(UNB))
    draft = run(service.relist_item(UNB, "1002"))
    assert [it.item_id for it in items.list(UNB, include_gone=True)] == ["1001", "1002"]
    platform.fail["mtop.idle.pc.idleitem.publish"] = "FAIL_BIZ_X::类目不对"
    with pytest.raises(Exception, match="类目不对"):
        run(service.publish(UNB, draft.id))
    assert "类目不对" in service.get(UNB, draft.id).error
    [op] = items.history(UNB)
    assert (op.action, op.ok, op.item_id, op.detail["from_item"]) == ("relist", False, "", "1002")
    assert [it.item_id for it in items.list(UNB, include_gone=True)] == ["1001", "1002"]

    del platform.fail["mtop.idle.pc.idleitem.publish"]
    assert run(service.publish(UNB, draft.id)).item_id == "9001"
    assert {it.item_id for it in items.list(UNB, include_gone=True)} == {"1001", "9001"}


# ---- 网页端发不了的商品 ----

WEB_UNSUPPORTED = "FAIL_BIZ_PC_NOT_SUPPORT_PUBLISH_OR_EDIT::该商品暂不支持网页发布，请到闲鱼APP发布"


def test_relist_of_book_is_refused_before_any_draft_or_write(service, platform, items):
    run(items.sync(UNB))
    platform.items["1002"]["desc"] = "考研数学 图书 全套"
    message = "网页端发不了（要填书名），请到闲鱼 App 里重新上架"
    with pytest.raises(WebUnsupportedError, match=message):
        run(service.relist_item(UNB, "1002"))

    assert service.list(UNB) == []  # 不建草稿
    assert platform.published == []
    assert [api for api, _ in platform.calls][-2:] == [
        "mtop.idle.pc.idleitem.editDetail",
        "mtop.taobao.idle.kgraph.property.recommend",
    ]
    [op] = items.history(UNB)
    assert (op.action, op.ok, op.item_id) == ("relist", False, "")
    assert op.detail == {"price": 140000, "from_item": "1002", "web_unsupported": True}
    # 记住了：商品列表里这件带上原因，别的不受影响
    listed = {it.item_id: it.web_blocked for it in items.list(UNB)}
    assert listed == {"1001": None, "1002": op.error}


def test_recommend_failure_does_not_block_relist(service, platform, items):
    platform.fail["mtop.taobao.idle.kgraph.property.recommend"] = "FAIL_BIZ_X::推荐服务忙"
    draft = run(service.relist_item(UNB, "1002"))
    assert draft.relist_item_id == "1002"
    assert items.history(UNB) == []


def test_platform_refusing_relist_is_a_clear_error_and_remembered(service, platform, items):
    """推荐没查出来、发布时平台才说网页端发不了：说清楚去 App，草稿和原因留着，商品记下来。"""
    run(items.sync(UNB))
    draft = run(service.relist_item(UNB, "1002"))
    platform.fail["mtop.idle.pc.idleitem.publish"] = WEB_UNSUPPORTED
    with pytest.raises(WebUnsupportedError, match="闲鱼 App") as exc_info:
        run(service.publish(UNB, draft.id))
    reason = str(exc_info.value)
    assert "FAIL_BIZ" not in reason

    assert service.get(UNB, draft.id).error == reason
    [op] = items.history(UNB)
    assert (op.action, op.ok, op.detail["from_item"], op.detail["web_unsupported"]) == (
        "relist",
        False,
        "1002",
        True,
    )
    assert {it.item_id: it.web_blocked for it in items.list(UNB)}["1002"] == reason

    # 别的原因失败的不算；后来真的发出去了（比如平台改了规矩）就不再记着
    platform.fail["mtop.idle.pc.idleitem.publish"] = "FAIL_BIZ_X::类目不对"
    with pytest.raises(Exception, match="类目不对"):
        run(service.publish(UNB, draft.id))
    assert items.web_blocked(UNB) == {"1002": reason}
    del platform.fail["mtop.idle.pc.idleitem.publish"]
    run(service.publish(UNB, draft.id))
    assert items.web_blocked(UNB) == {}


def test_platform_refusing_edit_is_remembered(service, platform, items):
    run(items.sync(UNB))
    draft = run(service.edit_item(UNB, "1001"))
    service.update(UNB, draft.id, **edit_form(draft, description="洗衣机 九成新"))
    platform.fail["mtop.idle.pc.idleitem.edit"] = WEB_UNSUPPORTED
    with pytest.raises(WebUnsupportedError):
        run(service.publish(UNB, draft.id))

    assert "闲鱼 App" in service.get(UNB, draft.id).error  # 编辑草稿留着，原因记在上面
    [op] = items.history(UNB, "1001")
    assert (op.action, op.ok, op.detail["web_unsupported"]) == ("edit", False, True)
    assert items.web_blocked(UNB) == {"1001": op.error}


def test_platform_refusing_price_change_is_remembered(platform, items):
    run(items.sync(UNB))
    platform.fail["mtop.idle.pc.idleitem.edit"] = WEB_UNSUPPORTED
    with pytest.raises(WebUnsupportedError):
        run(items.change_price(UNB, "1001", 30000))
    [op] = items.history(UNB, "1001")
    assert op.detail == {"from": 35800, "to": 30000, "web_unsupported": True}
    assert set(items.web_blocked(UNB)) == {"1001"}

    del platform.fail["mtop.idle.pc.idleitem.edit"]
    run(items.change_price(UNB, "1001", 30000))
    assert items.web_blocked(UNB) == {}
