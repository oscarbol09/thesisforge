"""Integration tests for thesis export API endpoints."""

import io
import zipfile

import pytest
from docx import Document
from httpx import ASGITransport, AsyncClient

from thesisforge.api.app import app
from thesisforge.api.deps import get_db_manager
from thesisforge.models import (
    AcademicLevel,
    ProjectPhase,
    ProjectStateDTO,
    SectionDraftDTO,
    SectionStatus,
)
from thesisforge.repository.database import DatabaseManager
from thesisforge.repository.project_repository import ProjectRepository


@pytest.fixture
def override_db(in_memory_db: DatabaseManager):
    app.dependency_overrides[get_db_manager] = lambda: in_memory_db
    yield in_memory_db
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_api_export_project_docx(override_db: DatabaseManager):
    """Verify POST /api/export/projects/{id}/docx returns valid Word file attachment."""
    repo = ProjectRepository(override_db, "local")
    project = ProjectStateDTO(
        id="proj-export-api-01",
        title="Tesis de Exportación APA 7",
        academic_level=AcademicLevel.PREGRADO,
        phase=ProjectPhase.DRAFTING,
        sections=[
            SectionDraftDTO(
                section_id="sec_1_1",
                chapter_number=1,
                order_index=1,
                title="Planteamiento",
                content="Contenido de prueba para exportación.",
                status=SectionStatus.APPROVED,
            )
        ],
    )
    await repo.create_project(project)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/export/projects/proj-export-api-01/docx",
            json={
                "author_name": "Ana Gómez",
                "institution_name": "Universidad Central",
                "advisor_name": "Dr. Fernando Ruiz",
            },
        )
        assert resp.status_code == 200
        assert (
            resp.headers["content-type"]
            == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
        assert (
            'attachment; filename="tesis_proj-export-api-01.docx"'
            in resp.headers["content-disposition"]
        )

        # Parse returned bytes as valid docx
        doc = Document(io.BytesIO(resp.content))
        assert doc.core_properties.title == "Tesis de Exportación APA 7"
        assert doc.core_properties.author == "Ana Gómez"


@pytest.mark.asyncio
async def test_api_export_project_latex(override_db: DatabaseManager):
    """Verify POST /api/export/projects/{id}/latex returns a valid LaTeX ZIP attachment."""
    repo = ProjectRepository(override_db, "local")
    project = ProjectStateDTO(
        id="proj-latex-api-01",
        title="Tesis LaTeX para Overleaf",
        language="es",
        sections=[
            SectionDraftDTO(
                section_id="sec-1",
                chapter_number=1,
                order_index=0,
                title="Introducción",
                content="Contenido con **negrita**.",
                status=SectionStatus.APPROVED,
            )
        ],
        validated_citations=[
            {
                "title": "Attention Is All You Need",
                "authors": ["Ashish Vaswani"],
                "year": 2017,
                "journal": "NeurIPS",
            }
        ],
    )
    await repo.create_project(project)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/export/projects/proj-latex-api-01/latex",
            json={"author_name": "Ana Gómez", "format": "docx"},
        )
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "application/zip"
        assert (
            'attachment; filename="tesis_proj-latex-api-01_latex.zip"'
            in resp.headers["content-disposition"]
        )

        assert zipfile.is_zipfile(io.BytesIO(resp.content))
        with zipfile.ZipFile(io.BytesIO(resp.content)) as bundle:
            assert bundle.testzip() is None
            names = bundle.namelist()
            assert "main.tex" in names
            assert "references.bib" in names
            assert any(name.startswith("chapters/") for name in names)
            assert "Ana Gómez" in bundle.read("main.tex").decode("utf-8")


@pytest.mark.asyncio
async def test_api_export_project_latex_not_found(override_db: DatabaseManager):
    """Verify LaTeX export returns 404 for a non-existent project."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/api/export/projects/missing-latex/latex")
        assert resp.status_code == 404
        assert resp.json()["error"] == "PROJECT_NOT_FOUND"


@pytest.mark.asyncio
async def test_api_export_project_not_found(override_db: DatabaseManager):
    """Verify 404 response for non-existent project export."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/api/export/projects/non-existent-proj/docx")
        assert resp.status_code == 404
        assert resp.json()["error"] == "PROJECT_NOT_FOUND"


@pytest.mark.asyncio
async def test_api_export_and_import_project_bundle(override_db: DatabaseManager):
    """Verify GET /api/export/projects/{id}/bundle and POST /api/export/bundle/import."""
    repo = ProjectRepository(override_db, "local")
    project = ProjectStateDTO(
        id="proj-bundle-api-01",
        title="Tesis para Backup Completo",
        academic_level=AcademicLevel.MAESTRIA,
        sections=[
            SectionDraftDTO(
                section_id="sec_1_1",
                chapter_number=1,
                order_index=1,
                title="Introducción General",
                content="Contenido archivado.",
                status=SectionStatus.APPROVED,
            )
        ],
    )
    await repo.create_project(project)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Export bundle
        get_resp = await client.get("/api/export/projects/proj-bundle-api-01/bundle")
        assert get_resp.status_code == 200
        assert get_resp.headers["content-type"] == "application/zip"
        assert (
            'filename="proyecto_proj-bundle-api-01.thesisforge"'
            in get_resp.headers["content-disposition"]
        )
        bundle_content = get_resp.content

        # 2. Import bundle with a new project ID
        files = {"file": ("backup.thesisforge", bundle_content, "application/zip")}
        post_resp = await client.post("/api/export/bundle/import", files=files)
        assert post_resp.status_code == 200
        imported_data = post_resp.json()
        assert imported_data["id"] == "proj-bundle-api-01"
        assert imported_data["title"] == "Tesis para Backup Completo"


@pytest.mark.asyncio
async def test_api_export_bundle_not_found(override_db: DatabaseManager):
    """Verify 404 on exporting nonexistent project bundle."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/export/projects/non-existent-bundle-id/bundle")
        assert resp.status_code == 404
        assert resp.json()["error"] == "PROJECT_NOT_FOUND"


@pytest.mark.asyncio
async def test_api_import_bundle_invalid_file(override_db: DatabaseManager):
    """Verify 400 on importing corrupted/invalid bundle file."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        files = {"file": ("corrupt.thesisforge", b"not-a-valid-zip-bundle", "application/zip")}
        resp = await client.post("/api/export/bundle/import", files=files)
        assert resp.status_code == 400
        assert resp.json()["error"] == "EXPORT_ERROR"
