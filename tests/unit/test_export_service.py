"""Unit tests for ExportService."""

import asyncio
import io
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from docx import Document

from thesisforge.exceptions import ExportError, ProjectNotFoundError
from thesisforge.export.service import ExportService
from thesisforge.models import (
    AcademicLevel,
    CitationDTO,
    CitationStyle,
    ExportFormat,
    ExportOptionsDTO,
    ProjectPhase,
    ProjectStateDTO,
    SectionDraftDTO,
    SectionStatus,
)
from thesisforge.repository.database import DatabaseManager
from thesisforge.repository.project_repository import ProjectRepository


@pytest.mark.asyncio
async def test_export_service_compile_project_docx(in_memory_db: DatabaseManager):
    """Verify ExportService compiles project by ID from database."""
    repo = ProjectRepository(in_memory_db, "local")
    project = ProjectStateDTO(
        id="proj-export-svc-01",
        title="Tesis de Inteligencia Artificial",
        academic_level=AcademicLevel.MAESTRIA,
        phase=ProjectPhase.DRAFTING,
        sections=[
            SectionDraftDTO(
                section_id="sec_1_1",
                chapter_number=1,
                order_index=1,
                title="Introducción",
                content="Texto introductorio riguroso.",
                status=SectionStatus.APPROVED,
            )
        ],
    )
    await repo.create_project(project)

    service = ExportService(db_manager=in_memory_db, project_repo=repo)
    docx_bytes = await service.compile_project_docx("proj-export-svc-01")

    assert isinstance(docx_bytes, bytes)
    assert len(docx_bytes) > 0


@pytest.mark.asyncio
async def test_export_service_project_not_found(in_memory_db: DatabaseManager):
    """Verify ExportService raises ProjectNotFoundError for non-existent ID."""
    repo = ProjectRepository(in_memory_db, "local")
    service = ExportService(db_manager=in_memory_db, project_repo=repo)

    with pytest.raises(ProjectNotFoundError):
        await service.compile_project_docx("non-existent-proj")


@pytest.mark.asyncio
async def test_export_service_unsupported_format(in_memory_db: DatabaseManager):
    """Verify ExportService raises ExportError when unsupported format requested."""
    repo = ProjectRepository(in_memory_db, "local")
    service = ExportService(db_manager=in_memory_db, project_repo=repo)
    project = ProjectStateDTO(id="proj-format-01", title="Test Format")

    with pytest.raises(ExportError):
        service.compile_project_state_docx(project, ExportOptionsDTO(format=ExportFormat.PDF))


@pytest.mark.asyncio
async def test_export_service_save_project_docx(in_memory_db: DatabaseManager, tmp_path: Path):
    """Verify save_project_docx writes compiled document to target filesystem path."""
    repo = ProjectRepository(in_memory_db, "local")
    project = ProjectStateDTO(
        id="proj-export-save-01",
        title="Tesis Guardada en Disco",
        academic_level=AcademicLevel.PREGRADO,
        phase=ProjectPhase.DRAFTING,
    )
    await repo.create_project(project)

    service = ExportService(db_manager=in_memory_db, project_repo=repo)
    target_file = tmp_path / "thesis_output.docx"

    saved_path = await service.save_project_docx("proj-export-save-01", target_file)

    assert saved_path == target_file
    assert target_file.exists()
    assert target_file.stat().st_size > 0


@pytest.mark.asyncio
async def test_compile_project_docx_offloads_blocking_compiler(
    in_memory_db: DatabaseManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DOCX compilation must run through asyncio.to_thread instead of the event loop."""
    repo = ProjectRepository(in_memory_db, "local")
    project = ProjectStateDTO(id="proj-export-offload-01", title="Tesis Offload")
    await repo.create_project(project)
    service = ExportService(db_manager=in_memory_db, project_repo=repo)

    captured: list[Callable[..., Any]] = []
    real_to_thread = asyncio.to_thread

    async def spy(func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        captured.append(func)
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr("thesisforge.export.service.asyncio.to_thread", spy)
    docx_bytes = await service.compile_project_docx(project.id)

    assert len(captured) == 1
    assert getattr(captured[0], "__func__", None) is ExportService.compile_project_state_docx
    assert len(docx_bytes) > 0


def test_export_service_propagates_citation_style_to_compiler() -> None:
    """The citation style selected in ExportOptionsDTO reaches the compiled document."""
    project = ProjectStateDTO(
        id="proj-export-style",
        title="Tesis con Estilo Numérico",
        sections=[
            SectionDraftDTO(
                section_id="sec-style",
                chapter_number=1,
                order_index=1,
                title="Marco",
                content="Evidencia (Turing, 1950).",
                status=SectionStatus.APPROVED,
            )
        ],
        validated_citations=[
            CitationDTO(
                id="cit-turing",
                title="Computing Machinery",
                authors=["Alan Turing"],
                year=1950,
            )
        ],
    )

    docx_bytes = ExportService().compile_project_state_docx(
        project,
        ExportOptionsDTO(citation_style=CitationStyle.IEEE),
    )

    doc = Document(io.BytesIO(docx_bytes))
    assert any("Evidencia [1]." in p.text for p in doc.paragraphs)
