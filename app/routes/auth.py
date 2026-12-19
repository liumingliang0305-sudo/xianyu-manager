from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse

from app.auth import (
    LoginFailedError,
    client_ip,
)
from app.routes.dependencies import REFRESH_COOKIE, REFRESH_PATH, current_user, session, users
from app.routes.models import PasswordIn, SignInIn
from app.users import User
from xianyu_core.errors import InvalidInput

public = APIRouter()
router = APIRouter(dependencies=[Depends(current_user)])


@public.get("/api/health")
async def health(request: Request) -> dict[str, Any]:
    """不用登录：发版脚本用它确认后台起来了。"""
    revision = request.app.state.revision
    return {"ok": True, **({"revision": revision} if revision else {})}


@public.post("/api/auth/login")
async def sign_in(request: Request, response: Response, body: SignInIn) -> dict[str, Any]:
    """用户名密码登录。15 分钟里同一个用户名输错 5 次、或者同一个 IP 输错 20 次，
    要等到这 15 分钟过去。"""
    limiter = request.app.state.limiter
    ip_limiter = request.app.state.ip_limiter
    username = body.username.strip().lower()
    ip = client_ip(request.client.host if request.client else None)
    # 用户名最多 32 个字，限频键也要有长度上限。
    with limiter.attempt(username[:33], reset_on_success=True), ip_limiter.attempt(ip):
        if len(username) > 32:
            raise LoginFailedError("用户名或密码不对")
        user = await users(request).authenticate(username, body.password)
        if user is None:
            raise LoginFailedError("用户名或密码不对")
    return session(request, response, user, users(request).new_refresh_token(user.id))


@public.post("/api/auth/refresh")
async def refresh(request: Request, response: Response) -> Any:
    """拿 cookie 里的刷新令牌换一个新的访问令牌。刷新令牌没了、过期了时 401，要重新登录。"""
    token = request.cookies.get(REFRESH_COOKIE)
    user = users(request).use_refresh_token(token) if token else None
    if user is None:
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
    if await users(request).authenticate(user.username, body.old_password) is None:
        raise InvalidInput("原密码不对")
    user = await users(request).set_password(user.id, body.new_password)
    return session(request, response, user, users(request).new_refresh_token(user.id))


@router.get("/api/auth/plugin-token")
async def plugin_token_info(request: Request) -> dict[str, Any]:
    """有没有生成过插件令牌。令牌本身只在生成时给一次。"""
    return {"created_at": request.state.user.plugin_token_at}


@router.post("/api/auth/plugin-token")
async def new_plugin_token(request: Request) -> dict[str, Any]:
    """生成浏览器插件用的令牌，之前的作废。"""
    token, created_at = users(request).new_plugin_token(request.state.user.id)
    return {"token": token, "created_at": created_at}


@router.delete("/api/auth/plugin-token")
async def drop_plugin_token(request: Request) -> dict[str, Any]:
    users(request).drop_plugin_token(request.state.user.id)
    return {"ok": True}
