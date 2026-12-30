"""管理后台的 HTTP 接口（FastAPI）。

登录鉴权（app/auth.py、app/users.py）：
- /api/auth/login 用户名密码登录，返回访问令牌（JWT，15 分钟），刷新令牌放进 HttpOnly cookie；
  访问令牌过期了 POST /api/auth/refresh 换新的；
- 别的接口都要带 `Authorization: Bearer <访问令牌>`，没带、过期、作废返回 401 unauthenticated。
  默认要登录：接口挂在 `authed` 上，只有登录本身、插件推登录和 /api/health 挂在 app 上；
- 数据隔离：每个用户只看得到自己名下的闲鱼账号，/api/accounts/{id}/... 碰到别人的账号
  和不存在的一样，404；
- 浏览器插件推登录（/api/login/import）、导入拼多多商品（POST /api/pdd/goods）用插件令牌，
  只能做这两件事、推到自己名下。

约定：
- 金额：响应里一律是分（`*_cent`，整数）；请求里的价格是元的字符串（"49"、"12.5"），服务端校验换算；
- 出错时返回 `{"code": ..., "message": ...}`，`code` 见 ERRORS；
- 同一个账号的平台请求串行执行，避免并发改动和凭证文件互相覆盖；
- 每个账号有限流和风控熔断（xianyu_core/guard.py），熔断状态存在文件里，重启后还在；
- 消息：`messages=True` 时每个账号连一条即时消息长连接（app/messages.py），新消息通过
  GET .../messages/stream（Server-Sent Events）通知页面；回复也走这条连接；
- 发布：先存草稿（app/drafts.py），图片传到 .../drafts/{id}/images（请求体就是图片文件），
  存在本机 data/images；点发布时才传到闲鱼。发货地按名字搜用自己的高德 key（app/places.py）；
  草稿带着本地词表查描述的结果（word_hits），.../drafts/{id}/words 查平台违禁词；
- 编辑商品：POST .../items/{id}/edit 拿到这个商品的编辑草稿，之后和发布一样用
  .../drafts/{id}/... 改，.../drafts/{id}/publish 提交到闲鱼；
- 重新上架：POST .../items/{id}/relist 照下架、卖掉的商品抄一个发新商品的草稿，在发布页改好了发；
  请求体 {"publish": true} 是抄完直接发；
- 闲鱼说网页端发布、编辑不了的商品（图书这类分类）：重新上架、编辑、改价返回 409 web_unsupported，
  商品列表里这件带上 `web_blocked`（原因），页面不再让点重新上架、编辑；
- 账号矩阵（app/matrix.py）：GET /api/accounts 每个账号带上昵称头像、备注、
  在售 / 待发货 / 未读几个数和即时消息状态；PUT .../remark 改备注，
  DELETE /api/accounts/{id} 移除账号（删凭证和归属，本地数据留着）；
- 商品详情：GET .../items/{id}/detail 用卖家自己的 editDetail 拉描述、图片、价格、库存。
  买家看的商品详情接口（pc.detail）后台不调，自己的商品也会被要滑块；只有它里面有的浏览数、收藏数
  由浏览器插件在用户自己的 Chrome 里拿到交给页面，页面发到 POST .../items/{id}/stats（不请求闲鱼）；
- 自动同步（app/autosync.py）：`auto_sync=True` 时商品、订单按交易消息、打开页面、定时三条路
  自动同步，.../autosync 看状态、改设置；手动同步（.../items/sync、.../orders/sync）也记在一起。
  同步开始、结束都通过消息的推送流发一条 sync 事件。
- 拼多多货源（app/pdd.py）：浏览器插件在拼多多商品页上读出商品推到 POST /api/pdd/goods，
  按用户存（不跟闲鱼账号走），图片下载到本机；POST /api/accounts/{id}/pdd/{goods_id}/draft
  照它在这个账号建一个发布草稿，请求体 {"images": [sha, ...]} 是挑的图和顺序，不带是主图前 9 张。
- 第三方货源（app/sources.py）：POST /api/sources/detect 识别链接属于哪个网站、该用哪个
  解析方案，GET /api/sources/parsers 列出可手动选的方案；POST /api/sources 按识别或手动选的
  方案提取正文和图片，按用户保存，GET /api/sources/{source_id} 查看详情，本地图片鉴权后读取；
  可建草稿（挑图和拼多多一样）或带进 AI 对话。
- 搜索暂存（app/stash.py）：搜索页上点「暂存」把搜索结果里的一条存下来（POST /api/search/stash），
  按用户存、名下账号共用。商品详情后台不拉（pc.detail 看别人的商品一调就要滑块），浏览器插件在用户
  自己的 Chrome 里拿到交给页面，页面发到 POST /api/search/stash/{item_id}/detail。
  POST /api/search/link 识别商品链接，首次从链接暂存由插件提供详情（.../{item_id}/import）。
  POST /api/accounts/{id}/search/stash/{item_id}/draft 按选择的顺序和版式导入图片，生成同款草稿。
- AI 助手（app/agent.py）：/api/agent/chats 开对话时可选带上一个拼多多货源、一个第三方货源、
  一件暂存和一个提示词模板，
  POST .../chats/{id}/messages 发一条，回复用 Server-Sent Events 一段段推回来（delta），
  完了推 done，出错推 error；一轮完整收到了才存。模型没配好时 503 agent_unavailable。
  回复（卖家删改过的）可以放进发布草稿：PUT .../drafts/{id}/description 替换没发布的草稿的描述，
  POST /api/accounts/{id}/agent/chats/{chat_id}/draft 新建一个，图只能是对话带的货源里下载好的
  （GET .../chats/{id}/images 列出能带哪些、默认带哪些）。都不截断、不请求闲鱼。
- 提示词模板（app/prompt_templates.py）：/api/prompt-templates 增删改查，按用户保存。
- 问题反馈（app/feedback.py）：POST /api/feedback 谁都能提交，GET /api/feedback 看自己提交的；
  截图先一张张 POST /api/feedback/images（请求体就是图片文件），提交时带上返回的 sha。
  管理员（users.is_admin）?scope=all 看所有人的，PUT .../{id}/status 标记处理，
  POST .../{id}/issue 推成 GitHub issue（勾上的截图一起传到 GitHub）。不是管理员 403 forbidden，
  没配 GitHub 503 github_unavailable。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import psycopg
import websockets
from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import auth, db, keepalive
from app import images as image_store
from app.accounts import DEFAULT_DIR, AccountNotFoundError, Accounts, make_guard
from app.agent import (
    AgentChatNotFoundError,
    AgentService,
    AgentUnavailableError,
)
from app.auth import (
    MAX_FAILURES_PER_IP,
    AccessTokens,
    LoginFailedError,
    LoginLimiter,
    NotSignedInError,
    TooManyAttemptsError,
    TotpRequiredError,
)
from app.autosync import ITEMS, AutoSync
from app.delivery import Delivery
from app.drafts import DraftNotFoundError, DraftService
from app.feedback import (
    AlreadyPushedError,
    FeedbackNotFoundError,
    FeedbackService,
    GitHubError,
    GitHubIssues,
    GitHubUnavailableError,
    NotAdminError,
)
from app.items import ItemService, PriceGuardError
from app.locks import KeyedLocks
from app.login import (
    LoginNotFoundError,
    WebLogin,
)
from app.matrix import AccountMatrix
from app.messages import ImOfflineError, MessageHub, MessageStore
from app.orders import OrderFeed, OrderRecord, OrderService
from app.pdd import PddGoodsNotFoundError, PddService
from app.places import PlaceSearch, PlacesUnavailableError
from app.prompt_templates import (
    PromptTemplateNotFoundError,
    PromptTemplateService,
)
from app.routes import accounts as accounts_routes
from app.routes import agent as agent_routes
from app.routes import auth as auth_routes
from app.routes import delivery as delivery_routes
from app.routes import drafts as drafts_routes
from app.routes import feedback as feedback_routes
from app.routes import items as items_routes
from app.routes import messages as messages_routes
from app.routes import orders as orders_routes
from app.routes import pdd as pdd_routes
from app.routes import search as search_routes
from app.routes import sources as sources_routes
from app.routes import templates as templates_routes
from app.routes.dependencies import REFRESH_COOKIE as REFRESH_COOKIE
from app.routes.dependencies import REFRESH_PATH as REFRESH_PATH

# 旧调用方可以继续从 app.api 导入请求模型。
from app.routes.models import (  # noqa: F401
    AgentChatIn,
    AgentDraftIn,
    AgentMessageIn,
    AutoSyncIn,
    ChooseIn,
    CookieImportIn,
    DescriptionIn,
    DraftFromIn,
    DraftIn,
    FeedbackIn,
    FeedbackStatusIn,
    FetchIn,
    IssueIn,
    ItemStatsIn,
    OrderAddIn,
    OrderPriceIn,
    OrderSyncIn,
    PasswordIn,
    PddImportIn,
    PriceIn,
    PromptTemplateIn,
    PublishIn,
    RelistIn,
    RemarkIn,
    SearchIn,
    SendIn,
    SignInIn,
    SourceDetectIn,
    SourceImportIn,
    StashDetailIn,
    StashIn,
    VisitIn,
    WordsIn,
)
from app.routes.orders import SCAN_RESULTS as SCAN_RESULTS
from app.routes.streams import SSE_PING as SSE_PING
from app.routes.streams import sse_events as sse_events
from app.search import SearchService
from app.sources import SourceNotFoundError, SourceService
from app.stash import StashNotFoundError, StashService
from app.totp import Totp
from app.users import AccountTakenError, Users
from xianyu_core.credential import Credential, CredentialStoreError, check_credential_files
from xianyu_core.errors import (
    AuthRequiredError,
    CircuitOpenError,
    ImSendUncertainError,
    InvalidInput,
    PublishBlockedError,
    RateLimitedError,
    RiskControlError,
    WebUnsupportedError,
    XianyuError,
)
from xianyu_core.guard import Guard
from xianyu_core.order import SOLD

WEB_DIST = Path(__file__).resolve().parent.parent / "web" / "dist"
REVISION_FILE = Path(__file__).resolve().parent.parent / "REVISION"
# 页面只加载自己的脚本和样式（不认注入进来的脚本），不让别的网站用 iframe 嵌进去。
# 商品图、聊天图在阿里的 CDN 上，图片放开 https；商品图的地址是 http 的，
# upgrade-insecure-requests 让浏览器换成 https。草稿的图片要带访问令牌取，取回来是 blob: 地址。
# 样式要 'unsafe-inline'：提示框（sonner）、主题切换（next-themes）会插 <style>。
CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob: https:",
        "font-src 'self' data:",
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
        "upgrade-insecure-requests",
    ]
)

SECURITY_HEADERS = [
    (b"content-security-policy", CONTENT_SECURITY_POLICY.encode()),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
]

# 异常 → (HTTP 状态码, code)。按顺序匹配，子类要排在父类前面
ERRORS: list[tuple[type[Exception], int, str]] = [
    (NotSignedInError, 401, "unauthenticated"),
    (LoginFailedError, 401, "login_failed"),
    (TotpRequiredError, 401, "totp_required"),
    (TooManyAttemptsError, 429, "too_many_attempts"),
    (AccountTakenError, 409, "account_taken"),
    (CredentialStoreError, 503, "credential_store_error"),
    (PriceGuardError, 409, "price_guard"),
    (AccountNotFoundError, 404, "account_not_found"),
    (DraftNotFoundError, 404, "draft_not_found"),
    (PddGoodsNotFoundError, 404, "pdd_goods_not_found"),
    (SourceNotFoundError, 404, "source_not_found"),
    (PromptTemplateNotFoundError, 404, "prompt_template_not_found"),
    (FeedbackNotFoundError, 404, "feedback_not_found"),
    (NotAdminError, 403, "forbidden"),
    (AlreadyPushedError, 409, "already_pushed"),
    (GitHubUnavailableError, 503, "github_unavailable"),
    (GitHubError, 502, "github_error"),
    (AgentChatNotFoundError, 404, "agent_chat_not_found"),
    (AgentUnavailableError, 503, "agent_unavailable"),
    (StashNotFoundError, 404, "stash_not_found"),
    (LoginNotFoundError, 404, "login_not_found"),
    (ImOfflineError, 503, "im_offline"),
    (AuthRequiredError, 401, "auth_required"),
    (RiskControlError, 503, "risk_control"),
    (CircuitOpenError, 503, "circuit_open"),
    (RateLimitedError, 429, "rate_limited"),
    (ImSendUncertainError, 504, "send_uncertain"),
    (WebUnsupportedError, 409, "web_unsupported"),
    (PublishBlockedError, 409, "publish_blocked"),
    (PlacesUnavailableError, 503, "places_unavailable"),
    (XianyuError, 502, "platform_error"),
    (InvalidInput, 400, "invalid"),
]


def create_app(
    *,
    database_url: str | None = None,
    accounts_dir: str | Path = DEFAULT_DIR,
    images_dir: str | Path = image_store.DEFAULT_DIR,
    amap_key: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    interval: float = 1.5,
    web_dist: Path | None = WEB_DIST,
    guard: Guard | None = None,
    login_poll_interval: float = 2.0,
    login_check_interval: float | None = None,
    messages: bool = False,
    im_connect: Callable[..., Awaitable[Any]] = websockets.connect,
    im_options: dict[str, Any] | None = None,
    auth_key: str | Path | None = None,
    auto_sync: bool = False,
    auto_sync_options: dict[str, Any] | None = None,
    agent_model: Any = None,
    github_token: str | None = None,
    github_repo: str | None = None,
) -> FastAPI:
    """`database_url`：数据库连接串，不给时用 db.default_url()（环境变量 DATABASE_URL）。
    `guard`：限流和熔断，不给时用 data/guard.json 里的熔断状态。
    `login_check_interval`：定时确认登录态的间隔（秒，见 app/keepalive.py），None 时不定时查。
    `auth_key`：访问令牌的签名密钥文件，不给时用 data/auth.key，没有就生成。
    `images_dir`：草稿图片放哪，默认 data/images。
    `amap_key`：高德"Web 服务"的 key，发货地按名字搜用；没有时只能从常用地址里选
    （见 app/places.py）。

    `messages`：连不连即时消息。不连时消息接口只能看本地库里已有的。
    `im_connect`、`im_options` 给测试换假的服务端、调快节奏（见 MessageHub）。

    `auto_sync`：开不开自动同步（app/autosync.py）。不开时手动同步照样记结果。
    `auto_sync_options` 给测试调快节奏（见 AutoSync）。

    `agent_model`：AI 助手用的模型，PydanticAI 的模型名（"openai:gpt-6.1-sol"）或者
    Model 对象（测试换 FunctionModel）；None 时对话能看、发不了消息（见 app/agent.py）。

    `github_token`、`github_repo`：问题反馈推成 GitHub issue 用的 token 和仓库（owner/name），
    没有时反馈照样能提交、处理，只是推不了（见 app/feedback.py）。
    """
    accounts = Accounts(accounts_dir, transport=transport, guard=guard or make_guard())
    check_credential_files(accounts.credential_files())
    # 启动时固定版本，不能每次读磁盘：部署复制了新代码但旧进程仍在时，健康检查要能区分。
    revision = REVISION_FILE.read_text().strip() if REVISION_FILE.is_file() else ""
    searcher = SearchService(accounts)
    places = PlaceSearch(amap_key, transport=transport)
    locks: KeyedLocks[str] = KeyedLocks()
    key_path = Path(auth_key or auth.KEY_PATH)
    tokens = AccessTokens(auth.load_key(key_path))
    require_totp = os.environ.get("XYM_REQUIRE_TOTP", "0")
    if require_totp not in ("0", "1"):
        raise ValueError("XYM_REQUIRE_TOTP 只能是 0 或 1")
    limiter = LoginLimiter()
    ip_limiter = LoginLimiter(max_failures=MAX_FAILURES_PER_IP)

    async def save_login(credential: Credential, user_id: int) -> None:
        # 等这个账号手上的平台请求做完再写，免得请求结束时把旧 cookie 写回来，盖掉刚扫到的凭证
        async with locks[credential.unb]:
            # 归别人的账号不写凭证，免得扫码就把别人名下账号的登录换掉
            app.state.users.claim(credential.unb, user_id)
            credential.save(accounts.path(credential.unb))
        app.state.messages.resume(credential.unb)

    # 每个用户一个扫码会话，互不干扰；进度只有发起的用户查得到
    logins: dict[int, WebLogin] = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        conn = db.connect(database_url)
        app.state.users = Users(conn)
        app.state.totp = Totp(conn, key_path.with_name("totp.key"))
        app.state.matrix = AccountMatrix(conn, accounts)
        app.state.items = ItemService(conn, accounts, interval=interval)
        app.state.orders = OrderService(conn, accounts, interval=interval)
        images = image_store.ImageStore(images_dir)

        async def clean_uploads():
            while True:
                try:
                    image_store.expire_uploads(conn, images)
                except (psycopg.Error, OSError):
                    logging.getLogger(__name__).exception("回收过期截图失败，下次再试")
                await asyncio.sleep(3600)

        app.state.drafts = DraftService(conn, accounts, app.state.items, images)
        app.state.pdd = PddService(conn, images, transport=transport)
        app.state.sources = SourceService(conn, images, transport=transport)
        app.state.stash = StashService(conn)
        app.state.prompt_templates = PromptTemplateService(conn)
        app.state.feedback = FeedbackService(
            conn,
            GitHubIssues(github_token, github_repo, transport=transport),
            images,
            revision=revision,
        )
        app.state.agent = AgentService(
            conn,
            app.state.pdd,
            app.state.stash,
            agent_model,
            sources=app.state.sources,
            templates=app.state.prompt_templates,
        )
        # 同步开始、结束推给页面（hub 在下面建，回调时才用到）
        autosync = AutoSync(
            conn,
            accounts,
            locks,
            app.state.items,
            app.state.orders,
            app.state.drafts,
            publish=lambda account_id, event: hub.publish(account_id, event),
            **(auto_sync_options or {}),
        )
        app.state.autosync = autosync

        def order_status_changed(account_id: str, order: OrderRecord) -> None:
            # 卖出的订单新记下、状态变了，商品多半也变了（卖掉了、退款后回到在售）
            if order.side == SOLD:
                autosync.later(account_id, ITEMS, item_id=order.item_id)

        # 交易消息里的订单自动记进本地库，记下了推给页面
        feed = OrderFeed(
            app.state.orders,
            locks,
            interval=interval,
            on_change=lambda account_id: hub.publish(account_id, {"type": "orders"}),
            on_status=order_status_changed,
        )
        hub = MessageHub(
            MessageStore(conn),
            accounts,
            locks,
            connect=im_connect,
            on_order=feed.notify,
            **(im_options or {}),
        )
        app.state.messages = hub
        app.state.delivery = Delivery(
            conn,
            images,
            auth.load_key(key_path.with_name("delivery.key")),
            accounts,
            app.state.orders,
            hub,
        )
        if messages:
            await hub.start()
        if auto_sync:
            autosync.start()
        keeper = None
        if login_check_interval:
            keeper = asyncio.create_task(
                keepalive.run_forever(accounts, locks, interval=login_check_interval)
            )
        cleaner = asyncio.create_task(clean_uploads())
        try:
            yield
        finally:
            cleaner.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await cleaner
            if keeper:
                keeper.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await keeper
            await autosync.aclose()
            await hub.aclose()
            await feed.aclose()
            for login in logins.values():
                await login.aclose()
            conn.close()

    # 接口文档页（/docs、/openapi.json）不开：对公网开放以后，不给别人一份现成的接口清单
    app = FastAPI(
        title="闲鱼管理系统", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.add_middleware(SecurityHeaders)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # 默认 422 会带上输入内容，认证和导入接口不能回显密码、验证码或 Cookie。
        if request.url.path.startswith(("/api/auth/", "/api/login/import")):
            return JSONResponse({"code": "invalid", "message": "请检查输入格式"}, status_code=422)
        return await request_validation_exception_handler(request, exc)

    for exc_type, status, code in ERRORS:
        app.add_exception_handler(exc_type, _error_handler(status, code))

    app.state.accounts = accounts
    app.state.locks = locks
    app.state.searcher = searcher
    app.state.places = places
    app.state.limiter = limiter
    app.state.ip_limiter = ip_limiter
    app.state.require_totp = require_totp == "1"
    app.state.revision = revision
    app.state.tokens = tokens
    app.state.logins = logins
    app.state.save_login = save_login
    app.state.transport = transport
    app.state.login_poll_interval = login_poll_interval

    app.include_router(auth_routes.public)
    app.include_router(auth_routes.router)
    app.include_router(accounts_routes.public)
    app.include_router(accounts_routes.router)
    app.include_router(pdd_routes.public)
    app.include_router(pdd_routes.router)
    app.include_router(sources_routes.router)
    app.include_router(items_routes.router)
    app.include_router(search_routes.router)
    app.include_router(templates_routes.router)
    app.include_router(feedback_routes.router)
    app.include_router(agent_routes.router)
    app.include_router(delivery_routes.router)
    app.include_router(drafts_routes.router)
    app.include_router(orders_routes.router)
    app.include_router(messages_routes.router)
    if web_dist and (web_dist / "index.html").is_file():
        _mount_web(app, web_dist)
    return app


class SecurityHeaders:
    """每个响应都加上安全相关的响应头（见 SECURITY_HEADERS）。纯 ASGI，不碍着消息推送的流式响应。"""

    def __init__(self, app: Any):
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Any) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [*message.get("headers", []), *SECURITY_HEADERS]
            await send(message)

        await self.app(scope, receive, send_with_headers)


def _error_handler(status: int, code: str):
    async def handle(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"code": code, "message": str(exc)}, status_code=status)

    return handle


def _mount_web(app: FastAPI, dist: Path) -> None:
    """生产环境用：前端打包产物（web/dist）由这里直接托管，前端路由都回落到 index.html。"""
    dist = dist.resolve()
    if (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str) -> FileResponse:
        if path.startswith("api/"):
            raise HTTPException(status_code=404)
        file = (dist / path).resolve()
        if path and file.is_file() and dist in file.parents:
            return FileResponse(file)
        return FileResponse(dist / "index.html")
