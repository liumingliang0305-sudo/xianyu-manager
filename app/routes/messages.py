from __future__ import annotations

from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from app.routes.dependencies import account, current_user, hub, users
from app.routes.models import FetchIn, SendIn
from app.routes.streams import sse_events
from app.users import User
from xianyu_core.errors import InvalidInput

router = APIRouter(dependencies=[Depends(current_user)])


@router.get("/api/accounts/{account_id}/conversations")
async def list_conversations(request: Request, account_id: str) -> dict[str, Any]:
    """本地库里的会话，和即时消息的连接状态。"""
    account_id = account(request, account_id)
    records = hub(request).store.conversations(account_id)
    return {
        "conversations": [asdict(r) for r in records],
        "im": hub(request).status(account_id),
    }


@router.get("/api/accounts/{account_id}/conversations/{cid}/messages")
async def list_messages(
    request: Request, account_id: str, cid: str, limit: int = 50
) -> dict[str, Any]:
    """本地库里一个会话最新的 `limit` 条消息（按时间正序）。local_more：本地还有更早的。"""
    account_id = account(request, account_id)
    store = hub(request).store
    conversation = store.conversation(account_id, cid)
    if conversation is None:
        raise InvalidInput(f"本地没有会话 {cid}")
    records, more = store.messages(account_id, cid, limit=min(max(limit, 1), 500))
    return {
        "conversation": asdict(conversation),
        "messages": [asdict(r) for r in records],
        "local_more": more,
    }


@router.post("/api/accounts/{account_id}/conversations/{cid}/fetch")
async def fetch_messages(
    request: Request, account_id: str, cid: str, body: FetchIn
) -> dict[str, Any]:
    """通过即时消息连接向平台拉：最新的消息（补上本地缺的），或者往前翻一页。"""
    return await hub(request).fetch(account(request, account_id), cid, older=body.older)


@router.post("/api/accounts/{account_id}/conversations/{cid}/read")
async def mark_read(request: Request, account_id: str, cid: str) -> dict[str, Any]:
    """看过了：清掉平台上这个会话的红点，本地未读数清零。不给对方发已读回执。"""
    return {"cleared": await hub(request).mark_read(account(request, account_id), cid)}


@router.post("/api/accounts/{account_id}/conversations/{cid}/messages")
async def send_message(request: Request, account_id: str, cid: str, body: SendIn) -> dict[str, Any]:
    """通过即时消息连接发一条文本消息，返回存进本地库的这条。

    504 send_uncertain：请求发出去了但没等到结果，消息可能已经发出去了，别急着重发。
    """
    record = await hub(request).send(account(request, account_id), cid, body.text)
    return {"message": asdict(record)}


@router.post("/api/accounts/{account_id}/im/reconnect")
async def reconnect_im(request: Request, account_id: str) -> dict[str, Any]:
    account_id = account(request, account_id)
    hub(request).restart(account_id)
    return hub(request).status(account_id)


@router.get("/api/accounts/{account_id}/messages/stream")
async def message_stream(request: Request, account_id: str) -> StreamingResponse:
    """Server-Sent Events：连上先发一次 status，之后有新消息、补拉完、连接状态变了都发一条。

    流开着的时候用户被停用、改了密码、账号转给了别人，下一次 ping 时断开；页面重连时就进不来了。
    """
    account_id = account(request, account_id)
    user: User = request.state.user

    def allowed() -> bool:
        now = users(request).get(user.id)
        return bool(
            now
            and not now.disabled
            and now.token_version == user.token_version
            and users(request).owns(user.id, account_id)
        )

    return StreamingResponse(
        sse_events(hub(request), account_id, allowed=allowed),
        media_type="text/event-stream",
        headers={"cache-control": "no-cache", "x-accel-buffering": "no"},
    )
