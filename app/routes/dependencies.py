from __future__ import annotations

import contextlib
import functools
from dataclasses import asdict
from typing import Any

from fastapi import Request, Response

from app import images as image_store
from app.accounts import AccountNotFoundError, LoginState
from app.agent import (
    AgentChat,
    AgentService,
)
from app.auth import NotSignedInError
from app.autosync import INTERVAL_CHOICES, AutoSync
from app.drafts import DraftService
from app.feedback import (
    FeedbackService,
    NotAdminError,
)
from app.items import ItemService
from app.login import WebLogin
from app.matrix import AccountMatrix, AccountStats
from app.messages import MessageHub
from app.orders import OrderService
from app.pdd import PddGoodsNotFoundError, PddService
from app.prompt_templates import PromptTemplateService
from app.routes.views import _agent_chat, _block
from app.sources import SourceService
from app.stash import StashService
from app.users import PLUGIN_TOKEN_PREFIX, REFRESH_IDLE, User, Users
from xianyu_core.errors import InvalidInput

REFRESH_COOKIE = "xym_refresh"
REFRESH_PATH = "/api/auth"


async def read_body_limited(request: Request) -> bytes:
    limit = image_store.MAX_BYTES
    length = request.headers.get("content-length")
    if length is not None and (not length.isascii() or not length.isdecimal()):
        raise InvalidInput("请求体长度无效")
    if length and (
        len(length.lstrip("0")) > len(str(limit)) or int(length.lstrip("0") or "0") > limit
    ):
        raise InvalidInput(f"图片太大，最大 {limit // 1024 // 1024} MB")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > limit:
            raise InvalidInput(f"图片太大，最大 {limit // 1024 // 1024} MB")
        data.extend(chunk)
    return bytes(data)


def _bearer(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise NotSignedInError("还没有登录")
    return token.strip()


def users(request: Request) -> Users:
    return request.app.state.users


def items(request: Request) -> ItemService:
    return request.app.state.items


def orders(request: Request) -> OrderService:
    return request.app.state.orders


def drafts(request: Request) -> DraftService:
    return request.app.state.drafts


def pdd(request: Request) -> PddService:
    return request.app.state.pdd


def stash(request: Request) -> StashService:
    return request.app.state.stash


def sources(request: Request) -> SourceService:
    return request.app.state.sources


def prompt_templates(request: Request) -> PromptTemplateService:
    return request.app.state.prompt_templates


def feedback(request: Request) -> FeedbackService:
    return request.app.state.feedback


def require_admin(request: Request) -> None:
    if not request.state.user.is_admin:
        raise NotAdminError("只有管理员能做这个")


def feedback_viewer(request: Request) -> int | None:
    """管理员看得到所有人的反馈（None），别人只看得到自己的。"""
    user: User = request.state.user
    return None if user.is_admin else user.id


def hub(request: Request) -> MessageHub:
    return request.app.state.messages


def agent(request: Request) -> AgentService:
    return request.app.state.agent


def agent_chat(request: Request, chat: AgentChat) -> dict[str, Any]:
    """对话给页面的样子：带的货源、暂存、模板的概况（删掉了是 null，id 还在）。"""
    user_id = request.state.user.id
    goods = stash_item = None
    if chat.pdd_goods_id:
        with contextlib.suppress(PddGoodsNotFoundError):
            goods = pdd(request).get(user_id, chat.pdd_goods_id)
    if chat.stash_item_id:
        stash_item = stash(request).find(user_id, chat.stash_item_id)
    source = sources(request).find(user_id, chat.source_id) if chat.source_id else None
    template = (
        prompt_templates(request).find(user_id, chat.template_id)
        if chat.template_id is not None
        else None
    )
    return _agent_chat(chat, goods, stash_item, source, template)


def matrix(request: Request) -> AccountMatrix:
    return request.app.state.matrix


def autosync(request: Request) -> AutoSync:
    return request.app.state.autosync


def autosync_info(request: Request, account_id: str) -> dict[str, Any]:
    service = autosync(request)
    return {
        "active": service.active,
        "paused": service.paused(account_id),
        "intervals": list(INTERVAL_CHOICES),
        "jobs": [asdict(s) for s in service.statuses(account_id)],
    }


async def current_user(request: Request) -> User:
    """请求头里的访问令牌对应的用户。没带、过期、作废（改了密码、停用了）都是 401。"""
    tokens = request.app.state.tokens
    user_id, version = tokens.verify(_bearer(request))
    user = users(request).get(user_id)
    if (
        user is None
        or user.disabled
        or user.token_version != version
        or (request.app.state.require_totp and not user.totp_secret)
    ):
        raise NotSignedInError("登录已经失效，重新登录")
    request.state.user = user
    return user


async def importing_user(request: Request) -> User:
    """推登录的用户：浏览器插件带插件令牌，管理后台页面里粘贴的带访问令牌。"""
    token = _bearer(request)
    if not token.startswith(PLUGIN_TOKEN_PREFIX):
        return await current_user(request)
    user = users(request).by_plugin_token(token)
    if user is None or (request.app.state.require_totp and not user.totp_secret):
        raise NotSignedInError("插件令牌已到期或无效，请到管理后台生成新令牌并重新绑定")
    request.state.user = user
    return user


def account(request: Request, account_id: str) -> str:
    """当前用户名下的账号。别人的账号和不存在的一样，都是 404，不让人知道别人有没有这个号。"""
    accounts = request.app.state.accounts
    if not users(request).owns(request.state.user.id, account_id):
        raise AccountNotFoundError(f"找不到账号 {account_id}")
    return accounts.resolve(account_id)


def web_login(request: Request) -> WebLogin:
    logins = request.app.state.logins
    save_login = request.app.state.save_login
    transport = request.app.state.transport
    login_poll_interval = request.app.state.login_poll_interval
    user_id = request.state.user.id
    if user_id not in logins:
        logins[user_id] = WebLogin(
            functools.partial(save_login, user_id=user_id),
            transport=transport,
            poll_interval=login_poll_interval,
        )
    return logins[user_id]


def session(request: Request, response: Response, user: User, refresh: str) -> dict[str, Any]:
    """登录成功：刷新令牌写进 cookie（顺延有效期），返回访问令牌。"""
    tokens = request.app.state.tokens
    response.set_cookie(
        REFRESH_COOKIE,
        refresh,
        max_age=int(REFRESH_IDLE),
        path=REFRESH_PATH,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
    )
    return {
        "access_token": tokens.issue(user),
        "expires_in": tokens.ttl,
        "user": {
            "id": user.id,
            "username": user.username,
            "is_admin": user.is_admin,
            "totp_enabled": bool(user.totp_secret),
            "min_password": user.min_password,
        },
    }


async def account_info(
    request: Request,
    account_id: str,
    *,
    recheck: bool = False,
    stats: AccountStats | None = None,
    added_at: float | None = None,
) -> dict[str, Any]:
    """账号、登录态，和账号矩阵里显示的资料、备注、概况、即时消息状态。

    记下的登录态还能用就不请求平台。登录有效、资料该拉了（见 AccountMatrix.profile_due），
    或者是手动重新检查（recheck）时，顺带拉一次资料。
    """
    accounts = request.app.state.accounts
    locks = request.app.state.locks
    book = matrix(request)
    status = None if recheck else accounts.login_status(account_id)
    if status is None:
        async with locks[account_id]:
            status = None if recheck else accounts.login_status(account_id)
            status = status or await accounts.check(account_id)
    if status.state is LoginState.VALID and (recheck or book.profile_due(account_id)):
        async with locks[account_id]:
            if recheck or book.profile_due(account_id):
                await book.refresh_profile(account_id)
    if stats is None:
        stats = book.stats([account_id])[account_id]
    if added_at is None:
        added_at = users(request).accounts_added(request.state.user.id).get(account_id)
    profile = book.profile(account_id)
    guard = accounts.guard
    return {
        "id": account_id,
        "saved_at": accounts.load(account_id).saved_at,
        "added_at": added_at,
        "login": asdict(status),
        "block": _block(guard.block(account_id)) if guard else None,
        "profile": {
            "nick": profile.nick,
            "avatar": profile.avatar,
            "ip_location": profile.ip_location,
            "seller_credit": profile.seller_credit,
            "followers": profile.followers,
            "fetched_at": profile.fetched_at,
        },
        "remark": profile.remark,
        "stats": asdict(stats),
        "im": hub(request).status(account_id),
    }
