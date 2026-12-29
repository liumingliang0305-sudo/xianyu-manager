from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.images import ImageLayout


class SignInIn(BaseModel):
    username: str
    password: str
    code: str = ""


class TotpSetupIn(BaseModel):
    password: str


class TotpConfirmIn(BaseModel):
    ticket: str
    code: str


class PasswordIn(BaseModel):
    old_password: str
    new_password: str
    code: str = ""


class PriceIn(BaseModel):
    price: str
    orig_price: str | None = None
    force: bool = False


class PublishIn(BaseModel):
    force: bool = False  # 编辑草稿改价超过保护线也提交


class RelistIn(BaseModel):
    publish: bool = False  # True 抄完直接发到闲鱼，False 只抄成草稿，在发布页改好了再发


class OrderAddIn(BaseModel):
    order: str  # 订单号，或者订单详情页的链接


class OrderSyncIn(BaseModel):
    side: str = "sold"  # sold 卖出的，bought 买到的


class AutoSyncIn(BaseModel):
    enabled: bool | None = None
    interval: float | None = None  # 秒，只能是 INTERVAL_CHOICES 里的
    relist_mode: str | None = None


class VisitIn(BaseModel):
    jobs: list[str]


class RemarkIn(BaseModel):
    remark: str


class CookieImportIn(BaseModel):
    cookie: str  # 浏览器开发者工具里复制的 Cookie 请求头


class PddImportIn(BaseModel):
    # 拼多多商品页 store.initDataObj 里插件挑出来的字段（见 extension/pdd.js）
    goods: dict[str, Any]
    mall: dict[str, Any] | None = None


class DraftFromIn(BaseModel):
    # 照货源建草稿时挑的图（sha），按顺序，1–9 张；不传是默认的那几张
    images: list[str] | None = None


class OrderPriceIn(BaseModel):
    fees: dict[str, str]  # 价格项 key → 新金额（元），没传的项保持原值
    force: bool = False


class FetchIn(BaseModel):
    older: bool = False  # True 往前翻一页，False 拉最新的


class SendIn(BaseModel):
    text: str


class SearchIn(BaseModel):
    keyword: str
    page: int = 1
    sort: str = ""  # 见 xianyu_core/search.py 的 SORTS，空是综合
    publish_days: int | None = None
    min_price: str | None = None  # 元，空表示不限
    max_price: str | None = None
    filters: list[str] = []  # 见 QUICK_FILTERS


class ItemLinkIn(BaseModel):
    text: str = Field(max_length=4096)


class StashDraftIn(BaseModel):
    images: list[str] = Field(min_length=1, max_length=9)
    layout: ImageLayout = "original"


class StashIn(BaseModel):
    # 搜索接口返回的一条（字段一样，没有 url），加上用哪个词搜到的
    item_id: str
    title: str
    price_cent: int
    orig_price_cent: int | None = None
    pic_url: str = ""
    area: str = ""
    seller_nick: str = ""
    want_count: int | None = None
    published_at: float | None = None
    free_ship: bool = False
    tags: list[str] = []
    seller_tags: list[str] = []
    keyword: str = ""


class StashDetailIn(BaseModel):
    # 浏览器插件从商品页拿到的 pc.detail 的 itemDO（只挑了要用的字段，见 extension/goofish.js）
    item: dict[str, Any]


class ItemStatsIn(BaseModel):
    # 同上，自己的商品：只存里面的想要、浏览、收藏数
    item: dict[str, Any]


class AgentChatIn(BaseModel):
    pdd_goods_id: str | None = None  # 带哪个拼多多货源
    source_id: str | None = None  # 带哪个第三方货源
    stash_item_id: str | None = None  # 带哪件暂存
    template_id: int | None = None  # 带哪个提示词模板，都可不带


class AgentMessageIn(BaseModel):
    text: str


class AgentDraftIn(BaseModel):
    description: str  # AI 的回复，卖家可能删改过；超过闲鱼字数上限也照存，在发布页改
    # 带哪几张图（sha，按顺序，最多 9 张），只能是对话带的货源里下载好的；不给是默认的那几张
    images: list[str] | None = None


class DescriptionIn(BaseModel):
    description: str


class SourceImportIn(BaseModel):
    url: str
    parser: str = "auto"  # auto：按识别结果；否则是手动选的方案 id


class SourceDetectIn(BaseModel):
    url: str


class PromptTemplateIn(BaseModel):
    name: str
    content: str


class FeedbackIn(BaseModel):
    kind: str  # bug 问题、idea 建议、other 其他
    title: str
    content: str
    page: str = ""  # 在哪个页面提交的（前端路由）
    images: list[str] = []  # 截图：POST /api/feedback/images 返回的 sha


class FeedbackStatusIn(BaseModel):
    status: str  # open 待处理、done 已处理


class IssueIn(BaseModel):
    # 推到 GitHub 的标题和正文，不给就用默认的（GET .../issue 返回的那份）
    title: str | None = None
    body: str | None = None
    images: list[str] | None = None  # 一起推的截图，不给就是全部


class DraftIn(BaseModel):
    description: str = ""
    price: str | None = None  # 元，空是还没填
    orig_price: str | None = None
    post_mode: str = "free"  # 见 xianyu_core/publish.py 的 POST_MODES
    post_price: str | None = None  # 一口价的邮费，元
    take_self: bool = False
    images: list[str] = []  # 图片的新顺序（sha）
    address: dict[str, Any] | None = None  # .../publish/addresses 返回的 address


class WordsIn(BaseModel):
    force: bool = False  # 描述没变也再查一次（用户点了"再查一次"）


class ChooseIn(BaseModel):
    property_id: str
    keys: list[str]
