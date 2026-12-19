from __future__ import annotations

from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, Depends, Request

from app.routes.dependencies import current_user, prompt_templates
from app.routes.models import PromptTemplateIn

router = APIRouter(dependencies=[Depends(current_user)])


@router.get("/api/prompt-templates")
async def list_prompt_templates(request: Request) -> dict[str, Any]:
    return {
        "templates": [
            asdict(template) for template in prompt_templates(request).list(request.state.user.id)
        ]
    }


@router.post("/api/prompt-templates")
async def create_prompt_template(request: Request, body: PromptTemplateIn) -> dict[str, Any]:
    return asdict(prompt_templates(request).create(request.state.user.id, **body.model_dump()))


@router.get("/api/prompt-templates/{template_id}")
async def prompt_template_detail(request: Request, template_id: int) -> dict[str, Any]:
    return asdict(prompt_templates(request).get(request.state.user.id, template_id))


@router.put("/api/prompt-templates/{template_id}")
async def update_prompt_template(
    request: Request, template_id: int, body: PromptTemplateIn
) -> dict[str, Any]:
    return asdict(
        prompt_templates(request).update(request.state.user.id, template_id, **body.model_dump())
    )


@router.delete("/api/prompt-templates/{template_id}")
async def delete_prompt_template(request: Request, template_id: int) -> dict[str, Any]:
    prompt_templates(request).delete(request.state.user.id, template_id)
    return {"ok": True}
