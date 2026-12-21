from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse

from app.auth import (
    LoginFailedError,
    TotpRequiredError,
    client_ip,
)
from app.routes.dependencies import REFRESH_COOKIE, REFRESH_PATH, current_user, session, users
from app.routes.models import PasswordIn, SignInIn, TotpConfirmIn, TotpSetupIn
from app.users import PLUGIN_TOKEN_MAX_AGE, User
from xianyu_core.errors import InvalidInput

public = APIRouter()
router = APIRouter(dependencies=[Depends(current_user)])


@public.get("/api/health")
async def health(request: Request) -> dict[str, Any]:
    """不用登录：发版脚本用它确认后台起来了。"""
    revision = request.app.state.revision
    return {"ok": True, **({"revision": revision} if revision else {})}


@contextmanager
def _attempt(request: Request, username: str, *, login: bool = False) -> Iterator[None]:
    """密码和验证码共用次数，只有完成整次登录才清空用户名下的失败记录。"""
    limiter = request.app.state.limiter
    ip_limiter = request.app.state.ip_limiter
    ip = client_ip(request.client.host if request.client else None)
    with limiter.attempt(username[:33], reset_on_success=login), ip_limiter.attempt(ip):
        yield


@public.post("/api/auth/login")
async def sign_in(request: Request, response: Response, body: SignInIn) -> dict[str, Any]:
    username = body.username.strip().lower()
    with _attempt(request, username, login=True):
        if len(username) > 32:
            raise LoginFailedError("用户名或密码不对")
        user = await users(request).authenticate(username, body.password)
        if user is None:
            raise LoginFailedError("用户名或密码不对")
        if request.app.state.require_totp and not user.totp_secret:
            raise LoginFailedError("此后台要求动态验证码，请联系管理员绑定验证器")
        if user.totp_secret and not body.code:
            raise TotpRequiredError("请输入验证器中的动态验证码或一次性恢复码")
        request.app.state.totp.verify(user, body.code, allow_recovery=True)
    return session(request, response, user, users(request).new_refresh_token(user.id))


@public.post("/api/auth/refresh")
async def refresh(request: Request, response: Response) -> Any:
    """拿 cookie 里的刷新令牌换一个新的访问令牌。刷新令牌没了、过期了时 401，要重新登录。"""
    token = request.cookies.get(REFRESH_COOKIE)
    user = users(request).use_refresh_token(token) if token else None
    if user is None or (request.app.state.require_totp and not user.totp_secret):
        resp = JSONResponse(
            {"code": "unauthenticated", "message": "登录过期了，重新登录"}, status_code=401
        )
        resp.delete_cookie(REFRESH_COOKIE, path=REFRESH_PATH)
        return resp
    return session(request, response, user, token)


@public.post("/api/auth/logout")
async def sign_out(request: Request, response: Response) -> dict[str, Any]:
    """退出登录：删掉这个浏览器的刷新令牌。页面自己丢掉访问令牌。"""
    token = request.cookies.get(REFRESH_COOKIE)
    if token:
        users(request).drop_refresh_token(token)
    response.delete_cookie(REFRESH_COOKIE, path=REFRESH_PATH)
    return {"ok": True}


@router.post("/api/auth/password")
async def change_password(request: Request, response: Response, body: PasswordIn) -> dict[str, Any]:
    """改密码。别处的登录全部作废，这个浏览器换一套新令牌，不用重新登录。"""
    user: User = request.state.user
    with _attempt(request, user.username):
        if await users(request).authenticate(user.username, body.old_password) is None:
            raise InvalidInput("原密码不对")
        request.app.state.totp.verify(user, body.code)
    user = await users(request).set_password(user.id, body.new_password)
    return session(request, response, user, users(request).new_refresh_token(user.id))


@router.post("/api/auth/totp/setup")
async def setup_totp(request: Request, response: Response, body: TotpSetupIn) -> dict[str, str]:
    user: User = request.state.user
    if user.totp_secret:
        raise InvalidInput("已绑定验证器，更换设备请联系管理员")
    with _attempt(request, user.username):
        if await users(request).authenticate(user.username, body.password) is None:
            raise LoginFailedError("密码不对")
    response.headers["Cache-Control"] = "no-store"
    return request.app.state.totp.setup(user)


@router.post("/api/auth/totp/confirm")
async def confirm_totp(request: Request, response: Response, body: TotpConfirmIn):
    user: User = request.state.user
    if user.totp_secret:
        raise InvalidInput("已绑定验证器，更换设备请联系管理员")
    with _attempt(request, user.username):
        user, recovery = request.app.state.totp.bind(user, body.ticket, body.code)
    response.headers["Cache-Control"] = "no-store"
    return {
        **session(request, response, user, users(request).new_refresh_token(user.id)),
        "recovery_code": recovery,
    }


@router.get("/api/auth/plugin-token")
async def plugin_token_info(request: Request) -> dict[str, float | None]:
    """仅返回签发和到期时间，令牌本身只在生成时给一次。"""
    created_at = request.state.user.plugin_token_at
    return {
        "created_at": created_at,
        "expires_at": created_at + PLUGIN_TOKEN_MAX_AGE if created_at is not None else None,
    }


@router.post("/api/auth/plugin-token")
async def new_plugin_token(request: Request, response: Response) -> dict[str, str | float]:
    """生成浏览器插件用的令牌，之前的作废。"""
    token, created_at = users(request).new_plugin_token(request.state.user.id)
    response.headers["Cache-Control"] = "no-store"
    return {
        "token": token,
        "created_at": created_at,
        "expires_at": created_at + PLUGIN_TOKEN_MAX_AGE,
    }


@router.delete("/api/auth/plugin-token")
async def drop_plugin_token(request: Request) -> dict[str, Any]:
    users(request).drop_plugin_token(request.state.user.id)
    return {"ok": True}
