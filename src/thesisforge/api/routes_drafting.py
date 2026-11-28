"""REST and WebSocket API endpoints for thesis chapter drafting and streaming."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field

from thesisforge.api.deps import (
    get_draft_service,
    get_project_repository,
)
from thesisforge.core.logging import get_logger
from thesisforge.models import SectionDraftDTO

if TYPE_CHECKING:
    from thesisforge.drafting.service import DraftService
    from thesisforge.repository.project_repository import ProjectRepository

logger = get_logger(__name__)

router = APIRouter(prefix="/api/drafting", tags=["drafting"])


class GenerateDraftRequest(BaseModel):
    """Payload for triggering LLM draft generation on a section."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    user_instructions: str = Field(default="", max_length=2000)
    custom_prompt: str | None = Field(default=None, max_length=5000)


class UpdateSectionContentRequest(BaseModel):
    """Payload for manually updating section content and user feedback."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    content: str = Field(min_length=0)
    user_feedback: str | None = Field(default=None, max_length=2000)


class RefineDraftRequest(BaseModel):
    """Payload for iteratively refining a section draft."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    user_instructions: str = Field(min_length=1, max_length=3000)


@router.post("/projects/{project_id}/initialize", response_model=list[SectionDraftDTO])
async def initialize_sections(
    project_id: str,
    draft_service: DraftService = Depends(get_draft_service),
) -> list[SectionDraftDTO]:
    """Initialize canonical 5-chapter thesis sections for the project."""
    return await draft_service.initialize_thesis_sections(project_id)


@router.get("/projects/{project_id}/sections", response_model=list[SectionDraftDTO])
async def list_sections(
    project_id: str,
    project_repo: ProjectRepository = Depends(get_project_repository),
) -> list[SectionDraftDTO]:
    """Retrieve all structured section drafts belonging to a project."""
    project = await project_repo.get_project(project_id)
    return sorted(project.sections, key=lambda s: (s.chapter_number, s.order_index))


@router.get("/projects/{project_id}/sections/{section_id}", response_model=SectionDraftDTO)
async def get_section(
    project_id: str,
    section_id: str,
    draft_service: DraftService = Depends(get_draft_service),
) -> SectionDraftDTO:
    """Retrieve a single section draft by ID."""
    return await draft_service.get_section(project_id, section_id)


@router.post(
    "/projects/{project_id}/sections/{section_id}/generate", response_model=SectionDraftDTO
)
async def generate_section(
    project_id: str,
    section_id: str,
    req: GenerateDraftRequest = GenerateDraftRequest(),
    draft_service: DraftService = Depends(get_draft_service),
) -> SectionDraftDTO:
    """Generate a chapter section draft using LLM with hierarchical memory."""
    return await draft_service.generate_section_draft(
        project_id=project_id,
        section_id=section_id,
        user_guidance=req.user_instructions,
        custom_prompt=req.custom_prompt,
    )


@router.put("/projects/{project_id}/sections/{section_id}", response_model=SectionDraftDTO)
async def update_section(
    project_id: str,
    section_id: str,
    req: UpdateSectionContentRequest,
    draft_service: DraftService = Depends(get_draft_service),
) -> SectionDraftDTO:
    """Update section content directly or save draft feedback."""
    return await draft_service.update_section_content(
        project_id=project_id,
        section_id=section_id,
        content=req.content,
        user_feedback=req.user_feedback,
    )


@router.post("/projects/{project_id}/sections/{section_id}/refine", response_model=SectionDraftDTO)
async def refine_section(
    project_id: str,
    section_id: str,
    req: RefineDraftRequest,
    draft_service: DraftService = Depends(get_draft_service),
) -> SectionDraftDTO:
    """Iteratively refine an existing draft according to specific user instructions."""
    return await draft_service.revise_section_draft(
        project_id=project_id,
        section_id=section_id,
        user_feedback=req.user_instructions,
    )


@router.post("/projects/{project_id}/sections/{section_id}/approve", response_model=SectionDraftDTO)
async def approve_section(
    project_id: str,
    section_id: str,
    draft_service: DraftService = Depends(get_draft_service),
) -> SectionDraftDTO:
    """Approve a section draft, advance status to APPROVED, and synthesize memory summary."""
    return await draft_service.approve_section(
        project_id=project_id,
        section_id=section_id,
    )


@router.get("/projects/{project_id}/sections/{section_id}/quality-audit")
async def audit_section_quality(
    project_id: str,
    section_id: str,
    draft_service: DraftService = Depends(get_draft_service),
) -> dict[str, Any]:
    """Audit an individual draft for AI slop, syntactic cadence, and L3 citation anchors."""
    result = await draft_service.audit_section_quality(
        project_id=project_id,
        section_id=section_id,
    )
    return result.model_dump()


@router.websocket("/ws/{project_id}/{section_id}")
async def websocket_draft_stream(
    websocket: WebSocket,
    project_id: str,
    section_id: str,
    draft_service: DraftService = Depends(get_draft_service),
) -> None:
    """Real-time bidirectional WebSocket connection for live token streaming during generation."""
    # Pre-accept validation: verify project and section existence before accepting handshake (TF-WS-001)
    try:
        project = await draft_service.repo.get_project(project_id)
        if not any(s.section_id == section_id for s in project.sections):
            logger.warning(
                "WebSocket rejected: section '%s' not found in project '%s'.",
                section_id,
                project_id,
            )
            await websocket.close(code=1008)
            return
    except Exception as exc:
        logger.warning(
            "WebSocket rejected pre-accept: project '%s' lookup failed: %s",
            project_id,
            exc,
        )
        await websocket.close(code=1008)
        return

    # Check for WebSocket subprotocol bearer token
    subprotocol = None
    ws_protocol = websocket.headers.get("sec-websocket-protocol", "")
    if "bearer" in ws_protocol.lower():
        subprotocol = "bearer"

    await websocket.accept(subprotocol=subprotocol)

    try:
        # Wrap client reception with timeout (TF-WS-002)
        try:
            data = await asyncio.wait_for(websocket.receive_json(), timeout=120.0)
        except TimeoutError:
            logger.warning("WebSocket draft stream timed out waiting for client payload.")
            await websocket.close(code=1000)
            return

        action = data.get("action", "generate")
        instructions = str(data.get("user_instructions", ""))
        if len(instructions) > 5000:
            await websocket.send_json(
                {
                    "event": "error",
                    "error_code": "PAYLOAD_TOO_LARGE",
                    "message": "Las instrucciones de redacción exceden el límite permitido (5000 caracteres).",
                }
            )
            return

        if action == "generate":
            async for event in draft_service.stream_section_draft(
                project_id=project_id,
                section_id=section_id,
                user_guidance=instructions,
            ):
                await websocket.send_json(event)

        elif action == "refine":
            async for event in draft_service.stream_revise_section_draft(
                project_id=project_id,
                section_id=section_id,
                user_feedback=instructions,
            ):
                await websocket.send_json(event)

        else:
            await websocket.send_json(
                {
                    "event": "error",
                    "error_code": "INVALID_ACTION",
                    "message": f"Acción desconocida: {action}",
                }
            )

    except WebSocketDisconnect:
        logger.info("WebSocket client disconnected for section: %s", section_id)
    except Exception as exc:
        logger.exception("Error in draft websocket stream: %s", exc)
        with contextlib.suppress(Exception):
            error_code = "INTERNAL_ERROR"
            msg = "Error interno durante la generación de texto."
            if "LLMRouter no está configurado" in str(exc) or "LLM" in exc.__class__.__name__:
                error_code = "LLM_PROVIDER_ERROR"
                msg = "El proveedor LLM no pudo completar la solicitud."
            elif "no encontrado" in str(exc).lower():
                error_code = "NOT_FOUND"
                msg = "Recurso no encontrado."
            await websocket.send_json({"event": "error", "error_code": error_code, "message": msg})
    finally:
        with contextlib.suppress(Exception):
            await websocket.close()
