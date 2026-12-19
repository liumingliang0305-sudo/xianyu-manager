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
    """`allowed`：每次 ping 前确认一下还有没有权限看这个账号，没有了就结束。"""
    with hub.subscribe(account_id) as queue:
        yield _sse({"type": "status", **hub.status(account_id)})
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), ping)
            except TimeoutError:
                if allowed and not allowed():
                    return
                yield ": ping\n\n"
                continue
            if event is CLOSING:
                return
            yield _sse(event)


def _sse(event: dict[str, Any]) -> str:
    return f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
