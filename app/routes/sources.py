from __future__ import annotations

from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse

from app.drafts import DraftImage
from app.routes.dependencies import account, current_user, drafts, sources
from app.routes.models import DraftFromIn, SourceDetectIn, SourceImportIn
from app.routes.views import _draft, _source
from app.source_parsers import PARSERS
from xianyu_core.publish import strip_emoji

router = APIRouter(dependencies=[Depends(current_user)])


@router.get("/api/sources/parsers")
async def source_parsers() -> dict[str, Any]:
    return {"parsers": [asdict(parser) for parser in PARSERS]}


@router.post("/api/sources/detect")
async def detect_source(request: Request, body: SourceDetectIn) -> dict[str, Any]:
    return (await sources(request).detect(body.url)).public()


@router.post("/api/sources")
async def import_source(request: Request, body: SourceImportIn) -> dict[str, Any]:
    source, added = await sources(request).ingest(request.state.user.id, body.url, body.parser)
    return {"source": _source(source, detail=True), "added": added}


@router.get("/api/sources")
async def list_sources(request: Request) -> dict[str, Any]:
    return {"sources": [_source(s) for s in sources(request).list(request.state.user.id)]}


@router.get("/api/sources/{source_id}")
async def source_detail(request: Request, source_id: str) -> dict[str, Any]:
    return _source(sources(request).get(request.state.user.id, source_id), detail=True)


@router.post("/api/sources/{source_id}/images")
async def fetch_source_images(request: Request, source_id: str) -> dict[str, Any]:
    source = await sources(request).fetch_images(request.state.user.id, source_id)
    return _source(source, detail=True)


@router.get("/api/sources/{source_id}/images/{sha}")
async def source_image(request: Request, source_id: str, sha: str) -> FileResponse:
    path = sources(request).image_path(request.state.user.id, source_id, sha)
    return FileResponse(
        path, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"}
    )


@router.delete("/api/sources/{source_id}")
async def delete_source(request: Request, source_id: str) -> dict[str, Any]:
    await sources(request).delete(request.state.user.id, source_id)
    return {"ok": True}


@router.post("/api/accounts/{account_id}/sources/{source_id}/draft")
async def draft_from_source(
    request: Request, account_id: str, source_id: str, body: DraftFromIn | None = None
) -> dict[str, Any]:
    """照第三方货源建发布草稿：描述是标题和正文，图片是请求体里挑的（按挑的顺序，最多 9 张），
    没挑是下载下来的前 9 张。不请求闲鱼。"""
    account_id = account(request, account_id)
    source = sources(request).get(request.state.user.id, source_id)
    images = source.draft_images(body.images if body else None)
    draft = drafts(request).create(
        account_id,
        strip_emoji(f"{source.title}\n\n{source.content}"),
        images=[DraftImage(img.sha, img.width or 0, img.height or 0) for img in images],
    )
    return _draft(draft)
