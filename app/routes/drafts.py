from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request, Response

from app.drafts import address_option
from app.routes.dependencies import account, current_user, drafts, read_body_limited
from app.routes.models import ChooseIn, DescriptionIn, DraftIn, PublishIn, WordsIn
from app.routes.views import _draft, _reply_text, _yuan_or_none
from xianyu_core.errors import InvalidInput

router = APIRouter(dependencies=[Depends(current_user)])


@router.get("/api/accounts/{account_id}/drafts")
async def list_drafts(request: Request, account_id: str, pending: bool = False) -> dict[str, Any]:
    """发布页的草稿。`pending=true` 只要还没发布、提交的，编辑商品的草稿也在里面。"""
    service, account_id = drafts(request), account(request, account_id)
    found = service.pending(account_id) if pending else service.list(account_id)
    return {"drafts": [_draft(d) for d in found]}


@router.post("/api/accounts/{account_id}/drafts")
async def create_draft(request: Request, account_id: str) -> dict[str, Any]:
    return _draft(drafts(request).create(account(request, account_id)))


@router.get("/api/accounts/{account_id}/drafts/{draft_id}")
async def get_draft(request: Request, account_id: str, draft_id: int) -> dict[str, Any]:
    return _draft(drafts(request).get(account(request, account_id), draft_id))


@router.put("/api/accounts/{account_id}/drafts/{draft_id}")
async def update_draft(
    request: Request, account_id: str, draft_id: int, body: DraftIn
) -> dict[str, Any]:
    draft = drafts(request).update(
        account(request, account_id),
        draft_id,
        description=body.description,
        price_cent=_yuan_or_none(body.price),
        orig_price_cent=_yuan_or_none(body.orig_price),
        post_mode=body.post_mode,
        post_price_cent=_yuan_or_none(body.post_price),
        take_self=body.take_self,
        image_order=body.images,
        address=body.address,
    )
    return _draft(draft)


@router.put("/api/accounts/{account_id}/drafts/{draft_id}/description")
async def set_draft_description(
    request: Request, account_id: str, draft_id: int, body: DescriptionIn
) -> dict[str, Any]:
    """只换描述，别的不动（AI 助手的回复放进已有的草稿）。去掉 emoji，不截断；
    已经发布、提交到闲鱼的草稿不能改。"""
    account_id = account(request, account_id)
    draft = drafts(request).set_description(account_id, draft_id, _reply_text(body.description))
    return _draft(draft)


@router.delete("/api/accounts/{account_id}/drafts/{draft_id}")
async def delete_draft(request: Request, account_id: str, draft_id: int) -> dict[str, Any]:
    drafts(request).delete(account(request, account_id), draft_id)
    return {"ok": True}


@router.post("/api/accounts/{account_id}/drafts/{draft_id}/images")
async def add_draft_image(request: Request, account_id: str, draft_id: int) -> dict[str, Any]:
    """请求体就是图片文件本身（不是表单）。"""
    account_id = account(request, account_id)
    return _draft(
        await drafts(request).upload_image(account_id, draft_id, await read_body_limited(request))
    )


@router.get("/api/accounts/{account_id}/drafts/{draft_id}/images/{sha}")
async def draft_image(request: Request, account_id: str, draft_id: int, sha: str) -> Response:
    content = drafts(request).image(account(request, account_id), draft_id, sha)
    # 文件名就是内容的哈希，内容不会变
    headers = {"cache-control": "private, max-age=31536000, immutable"}
    return Response(content, media_type="image/jpeg", headers=headers)


@router.delete("/api/accounts/{account_id}/drafts/{draft_id}/images/{sha}")
async def remove_draft_image(
    request: Request, account_id: str, draft_id: int, sha: str
) -> dict[str, Any]:
    return _draft(drafts(request).remove_image(account(request, account_id), draft_id, sha))


@router.post("/api/accounts/{account_id}/drafts/{draft_id}/recommend")
async def recommend_category(request: Request, account_id: str, draft_id: int) -> dict[str, Any]:
    """按描述推荐分类和属性（请求平台）。"""
    locks = request.app.state.locks
    account_id = account(request, account_id)
    async with locks[account_id]:
        draft = await drafts(request).recommend(account_id, draft_id)
    return _draft(draft)


@router.put("/api/accounts/{account_id}/drafts/{draft_id}/labels")
async def choose_label(
    request: Request, account_id: str, draft_id: int, body: ChooseIn
) -> dict[str, Any]:
    """改一项分类或属性，平台按新的选择刷新别的属性。"""
    locks = request.app.state.locks
    account_id = account(request, account_id)
    async with locks[account_id]:
        draft = await drafts(request).choose(account_id, draft_id, body.property_id, body.keys)
    return _draft(draft)


@router.post("/api/accounts/{account_id}/drafts/{draft_id}/words")
async def check_draft_words(
    request: Request, account_id: str, draft_id: int, body: WordsIn | None = None
) -> dict[str, Any]:
    """编辑时查一次平台违禁词（请求平台），描述没变不再查。

    `skipped` 是没查的原因（账号熔断、登录失效……），查了是 null；查失败了记在草稿上，不报错。
    """
    locks = request.app.state.locks
    account_id = account(request, account_id)
    force = body.force if body else False
    async with locks[account_id]:
        draft, skipped = await drafts(request).check_words(account_id, draft_id, force=force)
    return {"draft": _draft(draft), "skipped": skipped}


@router.post("/api/accounts/{account_id}/drafts/{draft_id}/publish")
async def publish_draft(
    request: Request, account_id: str, draft_id: int, body: PublishIn | None = None
) -> dict[str, Any]:
    """发布新商品；编辑草稿是把改动提交到闲鱼。"""
    locks = request.app.state.locks
    account_id = account(request, account_id)
    force = body.force if body else False
    async with locks[account_id]:
        draft = await drafts(request).publish(account_id, draft_id, force=force)
    return _draft(draft)


@router.get("/api/accounts/{account_id}/publish/addresses")
async def publish_addresses(request: Request, account_id: str) -> dict[str, Any]:
    """可选的发货地（上次用的、常用地址），选好的 address 原样放进草稿。

    `search`：能不能按名字搜（配了高德 key 没有）。
    """
    locks = request.app.state.locks
    places = request.app.state.places
    account_id = account(request, account_id)
    async with locks[account_id]:
        addresses = await drafts(request).addresses(account_id)
    return {"addresses": addresses, "search": places.enabled}


@router.get("/api/publish/places")
async def search_places(request: Request, q: str, city: str = "") -> dict[str, Any]:
    """按名字搜发货地（高德），最多 10 个，格式和常用地址一样。不请求闲鱼。"""
    places = request.app.state.places
    if len(q) > 50:
        raise InvalidInput("搜索词太长")
    return {"places": [address_option(poi) for poi in await places.search(q, city)]}
