from __future__ import annotations

import asyncio
from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, Depends, Request

from app.autosync import ITEMS
from app.login import (
    imported_text,
    parse_cookie_header,
    same_login,
)
from app.routes.dependencies import (
    account,
    account_info,
    autosync,
    current_user,
    hub,
    importing_user,
    matrix,
    users,
    web_login,
)
from app.routes.models import CookieImportIn, RemarkIn
from app.users import AccountTakenError
from xianyu_core.credential import Credential

public = APIRouter()
router = APIRouter(dependencies=[Depends(current_user)])


@router.get("/api/accounts")
async def list_accounts(request: Request) -> dict[str, Any]:
    """当前用户名下的账号，先归到名下的在前。凭证文件不在了的不列。"""
    accounts = request.app.state.accounts
    added = users(request).accounts_added(request.state.user.id)
    present = set(accounts.ids())
    ids = [a for a in added if a in present]
    stats = matrix(request).stats(ids)
    return {
        "accounts": await asyncio.gather(
            *(account_info(request, a, stats=stats[a], added_at=added[a]) for a in ids)
        )
    }


@router.post("/api/accounts/{account_id}/check")
async def check_account(request: Request, account_id: str) -> dict[str, Any]:
    """马上确认一次登录态（会话过期时会先试免密续期），登录有效时顺带重拉资料。"""
    return await account_info(request, account(request, account_id), recheck=True)


@router.put("/api/accounts/{account_id}/remark")
async def set_remark(request: Request, account_id: str, body: RemarkIn) -> dict[str, Any]:
    """给账号写个备注（最多 20 个字），空字符串是清掉。只存在这里，平台上看不到。"""
    account_id = account(request, account_id)
    matrix(request).set_remark(account_id, body.remark)
    return await account_info(request, account_id)


@router.delete("/api/accounts/{account_id}")
async def remove_account(request: Request, account_id: str) -> dict[str, Any]:
    """移除账号：删掉保存的登录凭证，不再归当前用户，断开即时消息，资料和备注一起删。

    本地记下的商品、订单、消息、草稿留着（按账号存的），重新登录这个账号以后还在；
    熔断状态也留着。闲鱼上的东西一样不动。
    """
    accounts = request.app.state.accounts
    locks = request.app.state.locks
    account_id = account(request, account_id)
    # 等这个账号手上的平台请求做完再删，免得请求结束时把凭证写回来
    async with locks[account_id]:
        autosync(request).configure(account_id, ITEMS, relist_mode="off")
        accounts.remove(account_id)
        users(request).release(account_id, request.state.user.id)
        matrix(request).forget(account_id)
    await hub(request).stop(account_id)
    return {"ok": True}


@router.delete("/api/accounts/{account_id}/block")
async def unblock_account(request: Request, account_id: str) -> dict[str, Any]:
    """手动解除熔断。应该先在闲鱼 App 或网页上完成验证再解除。

    记下的"风控"登录态一并忘掉，下次拉账号列表时重新确认一次。
    """
    accounts = request.app.state.accounts
    account_id = account(request, account_id)
    accounts.forget_login(account_id)
    ok = bool(accounts.guard and accounts.guard.unblock(account_id))
    hub(request).resume(account_id)
    return {"ok": ok}


@router.post("/api/login")
async def start_login(request: Request) -> dict[str, Any]:
    """扫码登录：取一张新二维码（这个用户上一张没扫完的作废），之后轮询 GET /api/login/{id}。

    扫到的账号归当前用户；已经归别人的，进度是 failed，凭证不保存。
    """
    progress, svg = await web_login(request).start()
    return asdict(progress) | {"qr_svg": svg.decode()}


@router.get("/api/login/{session_id}")
async def login_progress(request: Request, session_id: str) -> dict[str, Any]:
    """扫码进度。登录成功（phase=done）时凭证已经保存好了。"""
    return asdict(web_login(request).progress(session_id))


@router.delete("/api/login/{session_id}")
async def cancel_login(request: Request, session_id: str) -> dict[str, Any]:
    """关掉扫码弹窗时取消，后台不再替这张二维码轮询。"""
    return {"ok": await web_login(request).cancel(session_id)}


@public.post("/api/login/import", dependencies=[Depends(importing_user)])
async def import_login(request: Request, body: CookieImportIn) -> dict[str, Any]:
    """导入浏览器的登录（整串 Cookie 请求头）：管理后台里粘贴的，和浏览器插件自动同步的。

    账号已经归别人的直接拒绝（409），不请求平台。
    和已保存的是同一份登录就直接返回（changed=false），不请求平台；
    不一样时先向平台确认能用再保存。过期的不续期、直接拒绝，不会拿失效的 cookie 盖掉现有凭证。
    cookie 里没有 unb 时先找出是哪个账号（Accounts.identify），已保存的登录里找不到才问平台。
    """
    accounts = request.app.state.accounts
    locks = request.app.state.locks
    credential = parse_cookie_header(body.cookie)
    verified = False
    if not credential.unb:
        credential, verified = await accounts.identify(credential)
    user_id = request.state.user.id
    path = accounts.path(credential.unb)
    async with locks[credential.unb]:
        if users(request).owner(credential.unb) not in (None, user_id):
            raise AccountTakenError(credential.unb)
        changed = not (path.exists() and same_login(credential, Credential.load(path)))
        if changed and not verified:
            credential = await accounts.verify(credential)
        users(request).claim(credential.unb, user_id)
        if changed:
            credential.save(path)
        else:
            credential = Credential.load(path)
    if changed:
        hub(request).resume(credential.unb)
    return {
        "account_id": credential.unb,
        "changed": changed,
        "keep_login_until": credential.keep_login_until,
        "message": imported_text(credential),
    }
