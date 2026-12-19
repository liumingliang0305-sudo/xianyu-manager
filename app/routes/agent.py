from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from app.agent import visible_messages
from app.drafts import DraftImage
from app.routes.dependencies import (
    account,
    agent,
    agent_chat,
    current_user,
    drafts,
    pdd,
    prompt_templates,
    sources,
    stash,
)
from app.routes.models import AgentChatIn, AgentDraftIn, AgentMessageIn
from app.routes.streams import _sse
from app.routes.views import _agent_chat, _draft, _reply_text

router = APIRouter(dependencies=[Depends(current_user)])


@router.get("/api/agent/chats")
async def list_agent_chats(request: Request) -> dict[str, Any]:
    """AI 助手的对话，最近聊过的在前。

    `model` 是用的模型；没配好时是空串，`unavailable` 说为什么。
    """
    service = agent(request)
    user_id = request.state.user.id
    chats = service.list(user_id)
    goods = pdd(request).by_ids(user_id, {c.pdd_goods_id for c in chats if c.pdd_goods_id})
    items = stash(request).by_ids(user_id, {c.stash_item_id for c in chats if c.stash_item_id})
    attached = sources(request).by_ids(user_id, {c.source_id for c in chats if c.source_id})
    templates = prompt_templates(request).by_ids(
        user_id, {c.template_id for c in chats if c.template_id is not None}
    )
    return {
        "chats": [
            _agent_chat(
                c,
                goods.get(c.pdd_goods_id),
                items.get(c.stash_item_id),
                attached.get(c.source_id),
                templates.get(c.template_id),
            )
            for c in chats
        ],
        "model": service.model_label,
        "unavailable": service.unavailable,
    }


@router.post("/api/agent/chats")
async def create_agent_chat(request: Request, body: AgentChatIn) -> dict[str, Any]:
    """开一个对话，拼多多、第三方货源、暂存和模板都可选。不调模型。"""
    chat = agent(request).create(
        request.state.user.id,
        pdd_goods_id=body.pdd_goods_id,
        stash_item_id=body.stash_item_id,
        source_id=body.source_id,
        template_id=body.template_id,
    )
    return {**agent_chat(request, chat), "messages": []}


@router.get("/api/agent/chats/{chat_id}")
async def agent_chat_detail(request: Request, chat_id: int) -> dict[str, Any]:
    chat = agent(request).get(request.state.user.id, chat_id)
    messages = [asdict(m) for m in visible_messages(chat.messages)]
    return {**agent_chat(request, chat), "messages": messages}


@router.delete("/api/agent/chats/{chat_id}")
async def delete_agent_chat(request: Request, chat_id: int) -> dict[str, Any]:
    agent(request).delete(request.state.user.id, chat_id)
    return {"ok": True}


@router.post("/api/agent/chats/{chat_id}/messages")
async def send_agent_message(
    request: Request, chat_id: int, body: AgentMessageIn
) -> StreamingResponse:
    """发一条消息，回复用 Server-Sent Events 推回来：delta（一段字）……，
    最后是 done（存下的回复）或者 error（调模型出错，这一轮不存）。

    模型没配好、对话不存在、消息是空的直接返回错误，不开始推。
    """
    events = agent(request).reply(request.state.user.id, chat_id, body.text)

    async def stream() -> AsyncIterator[str]:
        async for event in events:
            yield _sse(event)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"cache-control": "no-cache", "x-accel-buffering": "no"},
    )


@router.get("/api/agent/chats/{chat_id}/images")
async def agent_chat_images(request: Request, chat_id: int) -> dict[str, Any]:
    """把回复放进新草稿时能带的图（对话带的货源里下载好的）和默认带的那几张（selected）。"""
    found = agent(request).draft_images(request.state.user.id, chat_id)
    return {"images": [asdict(img) for img in found.images], "selected": found.selected}


@router.post("/api/accounts/{account_id}/agent/chats/{chat_id}/draft")
async def draft_from_agent_chat(
    request: Request, account_id: str, chat_id: int, body: AgentDraftIn
) -> dict[str, Any]:
    """把 AI 的回复当描述，在这个账号建一个发布草稿，图是对话带的货源里下载好的。

    描述去掉 emoji，不截断；只带暂存的同行商品、什么都没带的对话建出来没有图。不请求闲鱼。
    """
    account_id = account(request, account_id)
    found = agent(request).draft_images(request.state.user.id, chat_id)
    images = found.pick(body.images)
    draft = drafts(request).create(
        account_id,
        _reply_text(body.description),
        images=[DraftImage(img.sha, img.width, img.height) for img in images],
        pdd_goods_id=found.pdd_goods_id,
    )
    return _draft(draft)
