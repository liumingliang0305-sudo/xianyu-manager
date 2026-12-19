from __future__ import annotations

from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse

from app.feedback import issue_draft
from app.routes.dependencies import (
    current_user,
    feedback,
    feedback_viewer,
    read_body_limited,
    require_admin,
)
from app.routes.models import FeedbackIn, FeedbackStatusIn, IssueIn
from app.routes.views import _feedback

router = APIRouter(dependencies=[Depends(current_user)])


@router.get("/api/feedback")
async def list_feedback(request: Request, scope: str = "mine") -> dict[str, Any]:
    """scope=mine 自己提交的；scope=all 所有人的，只有管理员能看，带上 GitHub 配好了没有。
    新提交的在前。"""
    service = feedback(request)
    if scope == "all":
        require_admin(request)
        return {
            "feedback": [_feedback(f) for f in service.list(None)],
            "github": {"repo": service.github.repo, "missing": service.github.missing},
        }
    return {"feedback": [_feedback(f) for f in service.list(request.state.user.id)]}


@router.post("/api/feedback")
async def create_feedback(request: Request, body: FeedbackIn) -> dict[str, Any]:
    """提交反馈。顺带记下浏览器和后台的版本，排查问题用。"""
    created = feedback(request).create(
        request.state.user.id,
        **body.model_dump(),
        user_agent=request.headers.get("user-agent", ""),
    )
    return _feedback(created)


@router.post("/api/feedback/images")
async def add_feedback_image(request: Request) -> dict[str, Any]:
    """先传一张截图（请求体就是图片文件，不是表单），提交反馈时带上返回的 sha。"""
    stored = await feedback(request).save_image(
        request.state.user.id, await read_body_limited(request)
    )
    return asdict(stored)


@router.get("/api/feedback/{feedback_id}/images/{sha}")
async def feedback_image(request: Request, feedback_id: int, sha: str) -> FileResponse:
    path = feedback(request).image_path(feedback_id, sha, feedback_viewer(request))
    # 文件名就是内容的哈希，内容不会变
    return FileResponse(
        path,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=31536000, immutable"},
    )


@router.get("/api/feedback/{feedback_id}")
async def feedback_detail(request: Request, feedback_id: int) -> dict[str, Any]:
    return _feedback(feedback(request).get(feedback_id, feedback_viewer(request)))


@router.delete("/api/feedback/{feedback_id}")
async def delete_feedback(request: Request, feedback_id: int) -> dict[str, Any]:
    """删掉反馈：自己提交的，管理员谁的都能删。推到 GitHub 的 issue 不跟着删。"""
    feedback(request).delete(feedback_id, feedback_viewer(request))
    return {"ok": True}


@router.put("/api/feedback/{feedback_id}/status")
async def set_feedback_status(
    request: Request, feedback_id: int, body: FeedbackStatusIn
) -> dict[str, Any]:
    require_admin(request)
    return _feedback(feedback(request).set_status(feedback_id, body.status))


@router.get("/api/feedback/{feedback_id}/issue")
async def feedback_issue_draft(request: Request, feedback_id: int) -> dict[str, Any]:
    """推到 GitHub 的默认标题、正文、标签，和推到哪个仓库、没配好时缺什么。"""
    require_admin(request)
    service = feedback(request)
    draft = issue_draft(service.get(feedback_id))
    return {**asdict(draft), "repo": service.github.repo, "missing": service.github.missing}


@router.post("/api/feedback/{feedback_id}/issue")
async def push_feedback_issue(request: Request, feedback_id: int, body: IssueIn) -> dict[str, Any]:
    """推成 GitHub issue，一条只推一次（推过的 409 already_pushed）。
    勾上的截图先传到 GitHub，接在正文最后；哪张传不上就不建 issue（502 github_error）。"""
    require_admin(request)
    pushed = await feedback(request).push(
        feedback_id, title=body.title, body=body.body, images=body.images
    )
    return _feedback(pushed)
