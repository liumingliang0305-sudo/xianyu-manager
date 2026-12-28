from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from typing import Any

from app.messages import CLOSING, MessageHub

SSE_PING = 15.0


async def sse_events(
    hub: MessageHub,
    account_id: str,
    *,
    ping: float = SSE_PING,
    allowed: Callable[[], bool] | None = None,
) -> AsyncIterator[str]:
    """每次推送和空闲心跳都检查权限，持续有消息时也能及时断开。"""
    with hub.subscribe(account_id) as queue:
        event = {"type": "status", **hub.status(account_id)}
        while event is not CLOSING and (allowed is None or allowed()):
            yield _sse(event) if event is not None else ": ping\n\n"
            try:
                event = await asyncio.wait_for(queue.get(), ping)
            except TimeoutError:
                event = None


def _sse(event: dict[str, Any]) -> str:
    return f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
