from typing import Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel

from app.delivery import Library
from app.routes.dependencies import account, current_user, read_body_limited

router = APIRouter(
    prefix="/api/accounts/{account_id}/items/{item_id}/delivery",
    dependencies=[Depends(current_user)],
)


class MaterialIn(BaseModel):
    kind: Literal["code", "text"]
    content: str


class SendMaterialIn(BaseModel):
    order_id: str
    peer_id: str


def library(request: Request, account_id: str, item_id: str) -> Library:
    return request.app.state.delivery.library(
        request.state.user.id, account(request, account_id), item_id
    )


@router.get("")
async def materials(
    request: Request, account_id: str, item_id: str, order_id: str | None = None
) -> dict[str, Any]:
    return library(request, account_id, item_id).list(order_id)


@router.post("")
async def add_material(request: Request, account_id: str, item_id: str, body: MaterialIn):
    return {"added": library(request, account_id, item_id).add(body.kind, body.content)}


@router.post("/images")
async def upload(request: Request, account_id: str, item_id: str):
    account(request, account_id)
    data = await read_body_limited(request)
    await library(request, account_id, item_id).add_image(data)
    return {"added": 1}


@router.get("/{material_id}/image")
async def image(request: Request, account_id: str, item_id: str, material_id: int):
    store = library(request, account_id, item_id)
    return Response(
        store.image(store.get(material_id)),
        media_type="image/jpeg",
        headers={"Cache-Control": "private, no-store"},
    )


@router.delete("/{material_id}")
async def remove(request: Request, account_id: str, item_id: str, material_id: int):
    account(request, account_id)
    async with request.app.state.locks[account_id]:
        library(request, account_id, item_id).remove(material_id)
    return {"ok": True}


@router.post("/{material_id}/send")
async def send(
    request: Request, account_id: str, item_id: str, material_id: int, body: SendMaterialIn
):
    account(request, account_id)
    async with request.app.state.locks[account_id]:
        await library(request, account_id, item_id).send(body.order_id, material_id, body.peer_id)
    return {"ok": True}
