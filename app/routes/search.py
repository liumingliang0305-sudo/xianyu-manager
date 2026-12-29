from __future__ import annotations

from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, Depends, Request

from app.routes.dependencies import account, current_user, drafts, stash
from app.routes.models import ItemLinkIn, SearchIn, StashDetailIn, StashDraftIn, StashIn
from app.routes.views import _draft, _stashed, _yuan_or_none
from app.stash import StashedItem, StashNotFoundError
from app.stash_links import resolve_item_link
from xianyu_core.search import SearchQuery

router = APIRouter(dependencies=[Depends(current_user)])


@router.post("/api/accounts/{account_id}/search")
async def search(request: Request, account_id: str, body: SearchIn) -> dict[str, Any]:
    """用这个账号搜闲鱼上的商品，一次一页（30 条），结果不进本地库。"""
    locks = request.app.state.locks
    searcher = request.app.state.searcher
    account_id = account(request, account_id)
    query = SearchQuery(
        keyword=body.keyword,
        sort=body.sort,
        publish_days=body.publish_days,
        price_min_cent=_yuan_or_none(body.min_price),
        price_max_cent=_yuan_or_none(body.max_price),
        filters=tuple(body.filters),
    )
    async with locks[account_id]:
        result = await searcher.search(account_id, query, body.page)
    items = [asdict(card) for card in result.items]
    for item in items:
        item.pop("raw")
    return {
        "items": items,
        "page": body.page,
        "has_next": result.has_next,
        "total": result.total,
    }


@router.get("/api/search/stash")
async def list_stash(request: Request) -> dict[str, Any]:
    """暂存的商品，最近暂存的在前。"""
    return {"items": [_stashed(it) for it in stash(request).list(request.state.user.id)]}


@router.post("/api/search/stash")
async def save_stash(request: Request, body: StashIn) -> dict[str, Any]:
    """暂存搜索结果里的一条，不请求闲鱼。已经暂存过的更新成这次的样子。"""
    item, added = stash(request).save(request.state.user.id, StashedItem.clean(body.model_dump()))
    return {"item": _stashed(item), "added": added}


@router.post("/api/search/stash/{item_id}/detail")
async def save_stash_detail(request: Request, item_id: str, body: StashDetailIn) -> dict[str, Any]:
    """存浏览器插件拿到的商品详情，不请求闲鱼。返回更新后的这一件。"""
    return _stashed(stash(request).save_detail(request.state.user.id, item_id, body.item))


@router.delete("/api/search/stash/{item_id}")
async def remove_stash(request: Request, item_id: str) -> dict[str, Any]:
    """移出暂存。本来就不在的也算成功（连点两下不报错）。"""
    return {"removed": stash(request).remove(request.state.user.id, item_id)}


@router.post("/api/search/link")
async def resolve_link(request: Request, body: ItemLinkIn) -> dict[str, Any]:
    item_id = await resolve_item_link(body.text)
    saved = stash(request).find(request.state.user.id, item_id)
    return {"item_id": item_id, "item": _stashed(saved) if saved else None}


@router.post("/api/search/stash/{item_id}/import")
async def import_link(request: Request, item_id: str, body: StashDetailIn) -> dict[str, Any]:
    return _stashed(stash(request).import_detail(request.state.user.id, item_id, body.item))


@router.post("/api/accounts/{account_id}/search/stash/{item_id}/draft")
async def draft_from_stash(
    request: Request, account_id: str, item_id: str, body: StashDraftIn
) -> dict[str, Any]:
    account_id = account(request, account_id)
    item = stash(request).find(request.state.user.id, item_id)
    if item is None:
        raise StashNotFoundError("暂存里没有这件商品")
    return _draft(
        await drafts(request).create_from_stash(account_id, item, body.images, body.layout)
    )
