from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from app.drafts import DraftImage
from app.pdd import draft_text
from app.routes.dependencies import account, current_user, drafts, importing_user, pdd
from app.routes.models import DraftFromIn, PddImportIn
from app.routes.views import _draft, _pdd_goods, _pdd_images
from xianyu_core.errors import InvalidInput

public = APIRouter()
router = APIRouter(dependencies=[Depends(current_user)])


@public.post("/api/pdd/goods", dependencies=[Depends(importing_user)])
async def import_pdd_goods(request: Request, body: PddImportIn) -> dict[str, Any]:
    """导入一个拼多多商品（浏览器插件推的），下载图片。已经导入过的是更新。

    返回商品、是不是新加的（added），和图片下载了几张（saved / total，同一个地址算一张）。
    """
    goods, added = await pdd(request).ingest(request.state.user.id, body.model_dump())
    return {"goods": _pdd_goods(goods, detail=True), "added": added, **_pdd_images(goods)}


@router.get("/api/pdd/goods")
async def list_pdd_goods(request: Request) -> dict[str, Any]:
    return {"goods": [_pdd_goods(g) for g in pdd(request).list(request.state.user.id)]}


@router.get("/api/pdd/goods/{goods_id}")
async def pdd_goods_detail(request: Request, goods_id: str) -> dict[str, Any]:
    return _pdd_goods(pdd(request).get(request.state.user.id, goods_id), detail=True)


@router.post("/api/pdd/goods/{goods_id}/images")
async def fetch_pdd_images(request: Request, goods_id: str) -> dict[str, Any]:
    """把上次没下载下来的图再下一次。"""
    goods = await pdd(request).fetch_images(request.state.user.id, goods_id)
    return {"goods": _pdd_goods(goods, detail=True), **_pdd_images(goods)}


@router.delete("/api/pdd/goods/{goods_id}")
async def delete_pdd_goods(request: Request, goods_id: str) -> dict[str, Any]:
    await pdd(request).delete(request.state.user.id, goods_id)
    return {"ok": True}


@router.post("/api/accounts/{account_id}/pdd/{goods_id}/draft")
async def draft_from_pdd(
    request: Request, account_id: str, goods_id: str, body: DraftFromIn | None = None
) -> dict[str, Any]:
    """照拼多多货源在这个账号建一个发布草稿：描述是标题、商品参数和可选的规格，
    图片是请求体里挑的那几张（主图、详情图、规格图都行，按挑的顺序），没挑是下载下来的主图，
    都最多 9 张；价格、邮费、分类在发布页填。不请求闲鱼。"""
    account_id = account(request, account_id)
    service = pdd(request)
    goods = service.get(request.state.user.id, goods_id)
    images = service.draft_images(goods, body.images if body else None)
    if not images:
        raise InvalidInput("主图还没下载下来，先在货源里点「重新下载图片」")
    draft = drafts(request).create(
        account_id,
        draft_text(goods),
        images=[DraftImage(img.sha, img.width or 0, img.height or 0) for img in images],
        pdd_goods_id=goods.goods_id,
    )
    return _draft(draft)
