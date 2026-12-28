from __future__ import annotations

from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, Depends, Request

from app.autosync import ITEMS, JOBS, MANUAL
from app.routes.dependencies import account, autosync, autosync_info, current_user, hub, orders
from app.routes.models import AutoSyncIn, OrderAddIn, OrderPriceIn, OrderSyncIn, VisitIn
from xianyu_core.errors import InvalidInput
from xianyu_core.item import yuan_to_cent
from xianyu_core.order import SOLD

SCAN_RESULTS = ("added", "updated", "skipped", "missing", "failed")

router = APIRouter(dependencies=[Depends(current_user)])


@router.get("/api/accounts/{account_id}/orders")
async def list_orders(
    request: Request, account_id: str, side: str | None = None, status: str | None = None
) -> dict[str, Any]:
    """本地库里的订单。`side` 只看卖出的（sold）或买到的（bought），不给是全部。"""
    records = orders(request).list(account(request, account_id), side=side, status=status)
    return {
        "orders": [asdict(r) for r in records],
        "last_synced_at": max((r.synced_at for r in records), default=None),
    }


@router.post("/api/accounts/{account_id}/orders")
async def add_order(request: Request, account_id: str, body: OrderAddIn) -> dict[str, Any]:
    locks = request.app.state.locks
    account_id = account(request, account_id)
    async with locks[account_id]:
        record, added = await orders(request).add(account_id, body.order)
    return {"order": asdict(record), "added": added}


@router.delete("/api/accounts/{account_id}/orders/{order_id}")
async def remove_order(request: Request, account_id: str, order_id: str) -> dict[str, Any]:
    if not orders(request).remove(account(request, account_id), order_id):
        raise InvalidInput(f"本地没有订单 {order_id}")
    return {"ok": True}


@router.post("/api/accounts/{account_id}/orders/sync")
async def sync_orders(
    request: Request, account_id: str, body: OrderSyncIn | None = None
) -> dict[str, Any]:
    """刷新一边的订单：买到的整页同步"我买到的"，卖出的见 OrderService.sync。
    不带请求体是卖出的。"""
    account_id = account(request, account_id)
    side = body.side if body else SOLD
    if side not in JOBS or side == ITEMS:
        raise InvalidInput(f"不认识的订单类型：{side}")
    result = await autosync(request).run(account_id, side, MANUAL)
    return asdict(result)


@router.post("/api/accounts/{account_id}/orders/scan")
async def scan_orders(request: Request, account_id: str) -> dict[str, Any]:
    """从本地存的消息里找订单（卖出的、买到的），逐笔拉详情记进本地库（新的交易消息
    xym serve 会自动记，这个补以前的）。本地已经结束的不再拉。

    `found` 消息里有几笔订单；每笔的结果见 OrderService.track。
    """
    locks = request.app.state.locks
    account_id = account(request, account_id)
    found = [order_id for order_id, _role in hub(request).store.order_refs(account_id)]
    async with locks[account_id]:
        results = await orders(request).track_many(account_id, found)
    return {"found": len(found), **{key: results.get(key, []) for key in SCAN_RESULTS}}


@router.get("/api/accounts/{account_id}/orders/{order_id}/detail")
async def order_detail(request: Request, account_id: str, order_id: str) -> dict[str, Any]:
    locks = request.app.state.locks
    account_id = account(request, account_id)
    async with locks[account_id]:
        detail = await orders(request).fetch_detail(account_id, order_id)
    data = asdict(detail)
    data.pop("raw")
    return data


@router.get("/api/accounts/{account_id}/orders/{order_id}/price-fields")
async def order_price_fields(request: Request, account_id: str, order_id: str) -> dict[str, Any]:
    locks = request.app.state.locks
    account_id = account(request, account_id)
    async with locks[account_id]:
        fields = await orders(request).price_fields(account_id, order_id)
    return {"fields": [asdict(f) for f in fields]}


@router.post("/api/accounts/{account_id}/orders/{order_id}/price")
async def change_order_price(
    request: Request, account_id: str, order_id: str, body: OrderPriceIn
) -> dict[str, Any]:
    locks = request.app.state.locks
    account_id = account(request, account_id)
    fees = {key: yuan_to_cent(value) for key, value in body.fees.items()}
    async with locks[account_id]:
        old, new = await orders(request).change_price(account_id, order_id, fees, force=body.force)
    return {"old_price_cent": old, "price_cent": new}


@router.get("/api/accounts/{account_id}/order-ops")
async def order_ops(
    request: Request, account_id: str, order_id: str | None = None, limit: int = 50
) -> dict[str, Any]:
    ops = orders(request).history(account(request, account_id), order_id, limit=min(limit, 500))
    return {"ops": [asdict(op) for op in ops]}


@router.get("/api/accounts/{account_id}/autosync")
async def autosync_status(request: Request, account_id: str) -> dict[str, Any]:
    """自动同步的设置和每种同步上次的结果。`active`：后台开没开自动同步；`paused`：账号现在
    为什么不自动同步（熔断、登录失效、碰到过风控），能同步时是 null。"""
    return autosync_info(request, account(request, account_id))


@router.put("/api/accounts/{account_id}/autosync/{job}")
async def configure_autosync(
    request: Request, account_id: str, job: str, body: AutoSyncIn
) -> dict[str, Any]:
    """开关一种同步（items / sold / bought）、改定时的间隔。"""
    async with request.app.state.locks[account_id]:
        account_id = account(request, account_id)
        autosync(request).configure(
            account_id,
            job,
            enabled=body.enabled,
            interval=body.interval,
            relist_mode=body.relist_mode,
        )
    return autosync_info(request, account_id)


@router.post("/api/accounts/{account_id}/autosync/visit")
async def visit_autosync(request: Request, account_id: str, body: VisitIn) -> dict[str, Any]:
    """页面打开了：这几种同步数据旧了就在后台同步一次（见 AutoSync.visit），马上返回状态。"""
    account_id = account(request, account_id)
    unknown = set(body.jobs) - set(JOBS)
    if unknown:
        raise InvalidInput(f"不认识的同步：{', '.join(sorted(unknown))}")
    autosync(request).visit(account_id, body.jobs)
    return autosync_info(request, account_id)
