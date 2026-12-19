from __future__ import annotations

from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, Depends, Request

from app.autosync import ITEMS, MANUAL
from app.routes.dependencies import account, autosync, current_user, drafts, items
from app.routes.models import ItemStatsIn, PriceIn, RelistIn
from app.routes.views import _draft
from xianyu_core.item import yuan_to_cent

router = APIRouter(dependencies=[Depends(current_user)])


@router.get("/api/accounts/{account_id}/items")
async def list_items(
    request: Request, account_id: str, status: int | None = None, include_gone: bool = False
) -> dict[str, Any]:
    records = items(request).list(
        account(request, account_id), status=status, include_gone=include_gone
    )
    return {
        "items": [asdict(r) for r in records],
        "last_synced_at": max((r.synced_at for r in records), default=None),
    }


@router.post("/api/accounts/{account_id}/items/sync")
async def sync_items(request: Request, account_id: str) -> dict[str, Any]:
    """把主页上的商品列表同步到本地库。浏览数、收藏数不在列表里，不拉。"""
    account_id = account(request, account_id)
    result = await autosync(request).run(account_id, ITEMS, MANUAL)
    return asdict(result)


@router.get("/api/accounts/{account_id}/items/{item_id}/detail")
async def item_detail(request: Request, account_id: str, item_id: str) -> dict[str, Any]:
    """这个商品现在的描述、图片、价格、库存（请求一次 editDetail）。

    不调买家看的商品详情接口（pc.detail）：从后台调会被要滑块、账号熔断。
    浏览、想要、收藏看商品列表里本地存的。
    """
    locks = request.app.state.locks
    account_id = account(request, account_id)
    async with locks[account_id]:
        form = await items(request).fetch_detail(account_id, item_id)
    return asdict(form)


@router.post("/api/accounts/{account_id}/items/{item_id}/stats")
async def save_item_stats(
    request: Request, account_id: str, item_id: str, body: ItemStatsIn
) -> dict[str, Any]:
    """存浏览器插件拿到的想要、浏览、收藏数，记下拿到的时间（stats_at），不请求闲鱼。返回更新后的本地记录。"""
    record = items(request).save_stats(account(request, account_id), item_id, body.item)
    return asdict(record)


@router.post("/api/accounts/{account_id}/items/{item_id}/price")
async def change_price(
    request: Request, account_id: str, item_id: str, body: PriceIn
) -> dict[str, Any]:
    locks = request.app.state.locks
    account_id = account(request, account_id)
    price = yuan_to_cent(body.price)
    orig = yuan_to_cent(body.orig_price) if body.orig_price else None
    async with locks[account_id]:
        old = await items(request).change_price(
            account_id, item_id, price, orig_price_cent=orig, force=body.force
        )
    return {"old_price_cent": old, "price_cent": price}


@router.post("/api/accounts/{account_id}/items/{item_id}/edit")
async def edit_item(request: Request, account_id: str, item_id: str) -> dict[str, Any]:
    """这个商品的编辑草稿，没有就按闲鱼上现在的样子建一个（请求一次 editDetail）。"""
    locks = request.app.state.locks
    account_id = account(request, account_id)
    async with locks[account_id]:
        draft = await drafts(request).edit_item(account_id, item_id)
    return _draft(draft)


@router.post("/api/accounts/{account_id}/items/{item_id}/relist")
async def relist_item(
    request: Request, account_id: str, item_id: str, body: RelistIn | None = None
) -> dict[str, Any]:
    """照这个商品抄一个发新商品的草稿，有没发的就接着用。

    新抄的请求一次 editDetail，再按类目推荐一次：分类网页端发不了的不建草稿，
    409 web_unsupported。`publish` 是抄完直接发；发失败了草稿留在发布页的列表里，原因记在上面。
    """
    locks = request.app.state.locks
    account_id = account(request, account_id)
    async with locks[account_id]:
        draft = await drafts(request).relist_item(account_id, item_id)
        if body and body.publish:
            draft = await drafts(request).publish(account_id, draft.id)
    return _draft(draft)


@router.post("/api/accounts/{account_id}/items/{item_id}/downshelf")
async def downshelf(request: Request, account_id: str, item_id: str) -> dict[str, Any]:
    locks = request.app.state.locks
    account_id = account(request, account_id)
    async with locks[account_id]:
        await items(request).downshelf(account_id, item_id)
    return {"ok": True}


@router.delete("/api/accounts/{account_id}/items/{item_id}")
async def delete_item(request: Request, account_id: str, item_id: str) -> dict[str, Any]:
    locks = request.app.state.locks
    account_id = account(request, account_id)
    async with locks[account_id]:
        await items(request).delete(account_id, item_id)
    return {"ok": True}


@router.get("/api/accounts/{account_id}/item-ops")
async def item_ops(
    request: Request, account_id: str, item_id: str | None = None, limit: int = 50
) -> dict[str, Any]:
    ops = items(request).history(account(request, account_id), item_id, limit=min(limit, 500))
    return {"ops": [asdict(op) for op in ops]}
