"""Unit tests for project bundle export and import (.thesisforge format)."""

import asyncio
import io
import json
import struct
import tracemalloc
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from thesisforge.core.time import format_iso_utc, utc_now
from thesisforge.exceptions import ExportError, ProjectNotFoundError
from thesisforge.export.bundle import ProjectBundleService
from thesisforge.models import (
    AcademicLevel,
    CitationDTO,
    MethodologyDTO,
    ProjectStateDTO,
    ResearchApproach,
    SectionDraftDTO,
    SectionStatus,
)
from thesisforge.rag.service import RAGService
from thesisforge.repository.database import DatabaseManager
from thesisforge.repository.project_repository import ProjectRepository


@pytest.fixture
async def db_manager(tmp_path: Path):
    db_file = tmp_path / "test_bundle.db"
    mgr = DatabaseManager(f"sqlite+aiosqlite:///{db_file}")
    await mgr.initialize()
    yield mgr
    await mgr.close()


@pytest.fixture
def project_repo(db_manager: DatabaseManager) -> ProjectRepository:
    return ProjectRepository(db_manager, "local")


@pytest.fixture
def bundle_service(project_repo: ProjectRepository) -> ProjectBundleService:
    return ProjectBundleService(project_repo)


@pytest.mark.asyncio
async def test_export_and_import_bundle_in_memory(
    project_repo: ProjectRepository,
    bundle_service: ProjectBundleService,
) -> None:
    """Test full cycle of exporting to bytes and importing back into database."""
    # 1. Create a rich project
    project = ProjectStateDTO(
        id="proj-bundle-test-01",
        title="Estudio de Redes Neuronales en Diagnóstico Clínico",
        academic_level=AcademicLevel.MAESTRIA,
        field_of_study="Ciencias de la Computación",
        methodology=MethodologyDTO(approach=ResearchApproach.CUANTITATIVO),
        sections=[
            SectionDraftDTO(
                section_id="sec_1_1",
                chapter_number=1,
                order_index=1,
                title="Planteamiento del Problema",
                status=SectionStatus.APPROVED,
                content="Contenido de prueba de la sección 1.1.",
                word_count=7,
            )
        ],
        validated_citations=[
            CitationDTO(
                id="cit-001",
                paper_id="paper-001",
                title="Deep Convolutional Networks in Radiology",
                authors=["LeCun, Yann", "Bengio, Yoshua"],
                year=2023,
                doi="10.1016/j.rad.2023.01",
                source="semantic_scholar",
            )
        ],
    )
    await project_repo.create_project(project)

    # 2. Export bundle to bytes
    bundle_bytes = await bundle_service.export_bundle_bytes(project.id)
    assert len(bundle_bytes) > 0

    # 3. Import bundle into new project ID
    imported_project = await bundle_service.import_bundle_bytes(
        bundle_bytes,
        new_project_id="proj-restored-01",
    )
    assert imported_project.id == "proj-restored-01"
    assert imported_project.title == project.title
    assert imported_project.methodology.approach == ResearchApproach.CUANTITATIVO

    # Verify restored sections
    restored = await project_repo.get_project("proj-restored-01")
    assert restored is not None
    assert len(restored.sections) == 1
    assert restored.sections[0].section_id == "sec_1_1"
    assert restored.sections[0].content == "Contenido de prueba de la sección 1.1."

    # Verify restored citations
    assert len(restored.validated_citations) == 1
    assert restored.validated_citations[0].doi == "10.1016/j.rad.2023.01"


@pytest.mark.asyncio
async def test_export_and_import_bundle_file(
    project_repo: ProjectRepository,
    bundle_service: ProjectBundleService,
    tmp_path: Path,
) -> None:
    """Test exporting to a file on disk and importing from that file."""
    project = ProjectStateDTO(
        id="proj-disk-test",
        title="Investigación de Archivo",
        academic_level=AcademicLevel.DOCTORADO,
        methodology=MethodologyDTO(approach=ResearchApproach.CUALITATIVO),
    )
    await project_repo.create_project(project)

    target_file = tmp_path / "backup.thesisforge"
    saved_path = await bundle_service.export_bundle_file(project.id, str(target_file))
    assert saved_path.exists()
    assert saved_path.stat().st_size > 0

    imported = await bundle_service.import_bundle_file(
        str(saved_path), new_project_id="proj-imported-file"
    )
    assert imported.id == "proj-imported-file"
    assert imported.academic_level.value == "doctorado"


@pytest.mark.asyncio
async def test_export_nonexistent_project_raises_error(
    bundle_service: ProjectBundleService,
) -> None:
    """Exporting a non-existent project raises ProjectNotFoundError."""
    with pytest.raises(ProjectNotFoundError):
        await bundle_service.export_bundle_bytes("non-existent-id")


@pytest.mark.asyncio
async def test_import_corrupted_bundle_rejected(
    bundle_service: ProjectBundleService,
) -> None:
    """Importing random non-zip bytes raises ExportError."""
    corrupted_data = b"This is not a valid zip archive."
    with pytest.raises(ExportError) as exc_info:
        await bundle_service.import_bundle_bytes(corrupted_data)
    assert "no tiene un formato ZIP válido" in str(exc_info.value) or "no es un archivo ZIP" in str(
        exc_info.value
    )


@pytest.mark.asyncio
async def test_import_tampered_payload_rejected(
    project_repo: ProjectRepository,
    bundle_service: ProjectBundleService,
) -> None:
    """Importing a zip where project.json was tampered after manifest hashing raises ExportError."""
    project = ProjectStateDTO(
        id="proj-tamper-test",
        title="Proyecto Original",
        academic_level=AcademicLevel.PREGRADO,
    )
    await project_repo.create_project(project)
    bundle_bytes = await bundle_service.export_bundle_bytes(project.id)

    # Tamper with the zip: modify project.json without updating manifest checksum
    in_mem_in = io.BytesIO(bundle_bytes)
    in_mem_out = io.BytesIO()

    with zipfile.ZipFile(in_mem_in, "r") as zin, zipfile.ZipFile(in_mem_out, "w") as zout:
        for item in zin.infolist():
            content = zin.read(item.filename)
            if item.filename == "project.json":
                proj_data = json.loads(content.decode("utf-8"))
                proj_data["title"] = "Proyecto Alterado Maliciosamente"
                content = json.dumps(proj_data).encode("utf-8")
            zout.writestr(item, content)

    tampered_bytes = in_mem_out.getvalue()
    with pytest.raises(ExportError) as exc_info:
        await bundle_service.import_bundle_bytes(tampered_bytes)
    assert "Fallo de integridad" in str(exc_info.value)


@pytest.mark.asyncio
async def test_import_manifest_structural_incoherence_rejected(
    project_repo: ProjectRepository,
    bundle_service: ProjectBundleService,
) -> None:
    """Importing a bundle where manifest counters do not match project.json raises ExportError (TF-EXPORT-001)."""

    project = ProjectStateDTO(
        id="proj-struct-test",
        title="Proyecto de Integridad",
        academic_level=AcademicLevel.MAESTRIA,
        sections=[
            SectionDraftDTO(
                section_id="sec_1",
                chapter_number=1,
                order_index=1,
                title="Intro",
                content="Texto",
            )
        ],
    )
    await project_repo.create_project(project)
    bundle_bytes = await bundle_service.export_bundle_bytes(project.id)

    # Tamper with manifest section_count to not match project sections
    in_mem_in = io.BytesIO(bundle_bytes)
    in_mem_out = io.BytesIO()

    with zipfile.ZipFile(in_mem_in, "r") as zin, zipfile.ZipFile(in_mem_out, "w") as zout:
        for item in zin.infolist():
            content = zin.read(item.filename)
            if item.filename == "manifest.json":
                manifest_data = json.loads(content.decode("utf-8"))
                manifest_data["section_count"] = 999  # Incoherent count
                content = json.dumps(manifest_data).encode("utf-8")
            zout.writestr(item, content)

    tampered_manifest_bytes = in_mem_out.getvalue()
    with pytest.raises(ExportError) as exc_info:
        await bundle_service.import_bundle_bytes(tampered_manifest_bytes)
    assert "Incoherencia estructural" in str(exc_info.value)


@pytest.mark.asyncio
async def test_import_unsupported_format_version_rejected(
    project_repo: ProjectRepository,
    bundle_service: ProjectBundleService,
) -> None:
    """Importing a bundle with unsupported major format_version raises ExportError (TF-EXPORT-001)."""
    project = ProjectStateDTO(
        id="proj-ver-test",
        title="Proyecto Version",
        academic_level=AcademicLevel.PREGRADO,
    )
    await project_repo.create_project(project)
    bundle_bytes = await bundle_service.export_bundle_bytes(project.id)

    in_mem_in = io.BytesIO(bundle_bytes)
    in_mem_out = io.BytesIO()
    with zipfile.ZipFile(in_mem_in, "r") as zin, zipfile.ZipFile(in_mem_out, "w") as zout:
        for item in zin.infolist():
            content = zin.read(item.filename)
            if item.filename == "manifest.json":
                m_data = json.loads(content.decode("utf-8"))
                m_data["format_version"] = "9.0.0"
                content = json.dumps(m_data).encode("utf-8")
            zout.writestr(item, content)

    with pytest.raises(ExportError, match="Versión de formato no soportada"):
        await bundle_service.import_bundle_bytes(in_mem_out.getvalue())


@pytest.mark.asyncio
async def test_import_tampered_section_file_rejected(
    project_repo: ProjectRepository,
    bundle_service: ProjectBundleService,
) -> None:
    """Importing a bundle where an individual section .md file diverges from project.json raises ExportError (TF-EXPORT-001)."""
    project = ProjectStateDTO(
        id="proj-sec-tamper",
        title="Proyecto Seccion",
        academic_level=AcademicLevel.MAESTRIA,
        sections=[
            SectionDraftDTO(
                section_id="sec_1_1",
                chapter_number=1,
                order_index=1,
                title="Capítulo Uno",
                content="Contenido original certificado.",
            )
        ],
    )
    await project_repo.create_project(project)
    bundle_bytes = await bundle_service.export_bundle_bytes(project.id)

    in_mem_in = io.BytesIO(bundle_bytes)
    in_mem_out = io.BytesIO()
    with zipfile.ZipFile(in_mem_in, "r") as zin, zipfile.ZipFile(in_mem_out, "w") as zout:
        for item in zin.infolist():
            content = zin.read(item.filename)
            if item.filename == "sections/01_sec_1_1.md":
                content = b"Contenido alterado clandestinamente."
            zout.writestr(item, content)

    with pytest.raises(ExportError, match="Incoherencia de contenido en sección"):
        await bundle_service.import_bundle_bytes(in_mem_out.getvalue())


@pytest.mark.asyncio
async def test_export_and_import_signed_bundle_hmac_success(
    project_repo: ProjectRepository,
    bundle_service: ProjectBundleService,
) -> None:
    """Exporting a signed bundle with HMAC and importing with matching key succeeds (TF-EXPORT-001-R1)."""
    project = ProjectStateDTO(
        id="proj-hmac-ok",
        title="Tesis Firmada Criptográficamente",
        academic_level=AcademicLevel.DOCTORADO,
    )
    await project_repo.create_project(project)

    signing_key = "secret-signing-key-12345"
    bundle_bytes = await bundle_service.export_bundle_bytes(project.id, signing_key=signing_key)

    # Import with matching verification key
    restored = await bundle_service.import_bundle_bytes(
        bundle_bytes,
        new_project_id="proj-hmac-restored",
        verification_key=signing_key,
    )
    assert restored.id == "proj-hmac-restored"
    assert restored.title == "Tesis Firmada Criptográficamente"


@pytest.mark.asyncio
async def test_import_signed_bundle_hmac_mismatch_rejected(
    project_repo: ProjectRepository,
    bundle_service: ProjectBundleService,
) -> None:
    """Importing an HMAC-signed bundle with an incorrect verification key fails (TF-EXPORT-001-R1)."""
    project = ProjectStateDTO(
        id="proj-hmac-fail",
        title="Tesis con Firma Dispar",
        academic_level=AcademicLevel.PREGRADO,
    )
    await project_repo.create_project(project)

    bundle_bytes = await bundle_service.export_bundle_bytes(
        project.id, signing_key="correct-key-abc"
    )

    with pytest.raises(ExportError, match="La firma digital HMAC-SHA256 del paquete es inválida"):
        await bundle_service.import_bundle_bytes(
            bundle_bytes,
            verification_key="wrong-key-xyz",
        )


@pytest.mark.asyncio
async def test_import_unsigned_bundle_when_key_required_rejected(
    project_repo: ProjectRepository,
    bundle_service: ProjectBundleService,
) -> None:
    """Importing an unsigned bundle when verification_key is provided raises ExportError (TF-EXPORT-001-R1)."""
    project = ProjectStateDTO(
        id="proj-unsigned",
        title="Tesis sin Firma",
        academic_level=AcademicLevel.PREGRADO,
    )
    await project_repo.create_project(project)

    # Export without signing key
    unsigned_bytes = await bundle_service.export_bundle_bytes(project.id)

    with pytest.raises(ExportError, match="El paquete no incluye una firma digital HMAC-SHA256"):
        await bundle_service.import_bundle_bytes(
            unsigned_bytes,
            verification_key="expected-signing-key",
        )


@pytest.mark.asyncio
async def test_import_forged_zip_headers_do_not_balloon_memory(
    bundle_service: ProjectBundleService,
) -> None:
    """Entries whose headers understate their size are rejected without decompressing them whole."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", b"0" * (20 * 1024 * 1024))
        zf.writestr("project.json", b"{}")
    raw = bytearray(buffer.getvalue())
    for signature, offset in ((b"PK\x03\x04", 22), (b"PK\x01\x02", 24)):
        index = raw.index(signature)
        raw[index + offset : index + offset + 4] = struct.pack("<I", 10)

    tracemalloc.start()
    try:
        with pytest.raises(ExportError):
            await bundle_service.import_bundle_bytes(bytes(raw))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert peak < 15 * 1024 * 1024


@pytest.mark.asyncio
async def test_import_overwrite_restores_older_bundle_over_newer_project(
    project_repo: ProjectRepository,
    bundle_service: ProjectBundleService,
) -> None:
    """A stale bundle only replaces a newer project when overwrite=True is explicit."""
    project = ProjectStateDTO(
        id="proj-overwrite-01",
        title="Versión Original",
        academic_level=AcademicLevel.MAESTRIA,
    )
    await project_repo.create_project(project)
    bundle_bytes = await bundle_service.export_bundle_bytes(project.id)

    current = await project_repo.get_project(project.id)
    for title in ("Versión Dos", "Versión Tres", "Versión Cuatro"):
        current.title = title
        current = await project_repo.update_project(current)
    assert current.version == 4

    # Default mode stays conservative and refuses to clobber newer work.
    with pytest.raises(ExportError):
        await bundle_service.import_bundle_bytes(bundle_bytes)

    restored = await bundle_service.import_bundle_bytes(bundle_bytes, overwrite=True)
    assert restored.title == "Versión Original"
    assert restored.version == 5

    stored = await project_repo.get_project(project.id)
    assert stored.title == "Versión Original"
    assert stored.version == 5


@pytest.mark.asyncio
async def test_import_tampered_document_state_rejected(
    project_repo: ProjectRepository,
    bundle_service: ProjectBundleService,
) -> None:
    """The manifest checksum protects document_chunks.json against silent tampering."""
    project = ProjectStateDTO(
        id="proj-rag-tamper",
        title="Proyecto con Estado RAG",
        academic_level=AcademicLevel.PREGRADO,
    )
    await project_repo.create_project(project)
    bundle_bytes = await bundle_service.export_bundle_bytes(project.id)

    in_mem_in = io.BytesIO(bundle_bytes)
    in_mem_out = io.BytesIO()
    with zipfile.ZipFile(in_mem_in, "r") as zin, zipfile.ZipFile(in_mem_out, "w") as zout:
        for item in zin.infolist():
            content = zin.read(item.filename)
            if item.filename == "document_chunks.json":
                content = b'[{"id": "forged-chunk"}]'
            zout.writestr(item, content)

    with pytest.raises(ExportError, match="document_chunks.json"):
        await bundle_service.import_bundle_bytes(in_mem_out.getvalue())


@pytest.mark.asyncio
async def test_import_legacy_bundle_without_document_state(
    project_repo: ProjectRepository,
    bundle_service: ProjectBundleService,
) -> None:
    """Bundles created before RAG state was packaged must remain importable."""
    project = ProjectStateDTO(
        id="proj-legacy-source",
        title="Proyecto Legado",
        academic_level=AcademicLevel.DOCTORADO,
    )
    await project_repo.create_project(project)
    bundle_bytes = await bundle_service.export_bundle_bytes(project.id)

    in_mem_in = io.BytesIO(bundle_bytes)
    in_mem_out = io.BytesIO()
    with zipfile.ZipFile(in_mem_in, "r") as zin, zipfile.ZipFile(in_mem_out, "w") as zout:
        for item in zin.infolist():
            if item.filename in {"document_chunks.json", "document_index_status.json"}:
                continue
            content = zin.read(item.filename)
            if item.filename == "manifest.json":
                manifest_data = json.loads(content.decode("utf-8"))
                for key in (
                    "chunk_count",
                    "index_status_count",
                    "chunks_sha256",
                    "index_status_sha256",
                ):
                    manifest_data.pop(key, None)
                content = json.dumps(manifest_data).encode("utf-8")
            zout.writestr(item, content)

    imported = await bundle_service.import_bundle_bytes(
        in_mem_out.getvalue(), new_project_id="proj-legacy-restored"
    )
    assert imported.id == "proj-legacy-restored"
    assert imported.title == "Proyecto Legado"


@pytest.mark.asyncio
async def test_export_import_preserves_rag_state_and_rebuilds_vectors(
    db_manager: DatabaseManager,
    project_repo: ProjectRepository,
    bundle_service: ProjectBundleService,
) -> None:
    """Exported chunks/index status survive import and are reindexed into ChromaDB."""
    project = ProjectStateDTO(
        id="proj-rag-bundle",
        title="Tesis con Estado Vectorial",
        academic_level=AcademicLevel.MAESTRIA,
    )
    await project_repo.create_project(project)

    timestamp = format_iso_utc(utc_now())
    chunk_text = "La recuperación semántica mejora la precisión de las citas académicas."
    metadata = json.dumps(
        {
            "title": "Recuperación Semántica en Bibliotecas Digitales",
            "doi": "10.1234/rag.bundle.2024",
            "authors": ["Lovelace, Ada"],
            "year": 2024,
            "category": "general",
            "char_start": 0,
            "char_end": len(chunk_text),
        },
        ensure_ascii=False,
    )
    async with db_manager.get_connection() as conn:
        await conn.execute(
            """
            INSERT INTO document_chunks
                (id, project_id, document_id, chunk_index, page_number,
                 section_name, text, metadata_json, created_at)
            VALUES (?, ?, ?, 0, 1, 'body', ?, ?, ?)
            """,
            (
                "proj-rag-bundle_doc-rag-01_p1_c0_deadbeef",
                project.id,
                "doc-rag-01",
                chunk_text,
                metadata,
                timestamp,
            ),
        )
        await conn.execute(
            """
            INSERT INTO document_index_status
                (document_id, project_id, status, chunk_count, title, doi,
                 category, error_msg, created_at, updated_at)
            VALUES (?, ?, 'indexed', 1, ?, ?, 'general', NULL, ?, ?)
            """,
            (
                "doc-rag-01",
                project.id,
                "Recuperación Semántica en Bibliotecas Digitales",
                "10.1234/rag.bundle.2024",
                timestamp,
                timestamp,
            ),
        )
        await conn.commit()

    bundle_bytes = await bundle_service.export_bundle_bytes(project.id)
    with zipfile.ZipFile(io.BytesIO(bundle_bytes)) as zf:
        assert "document_chunks.json" in zf.namelist()
        assert "document_index_status.json" in zf.namelist()

    rag = RAGService(db_manager=db_manager, project_repo=project_repo, is_memory=True)
    try:
        restore_service = ProjectBundleService(project_repo, vector_index=rag)
        with patch.object(
            rag,
            "rebuild_chroma_from_sqlite",
            new=AsyncMock(wraps=rag.rebuild_chroma_from_sqlite),
        ) as rebuild_mock:
            restored = await restore_service.import_bundle_bytes(
                bundle_bytes, new_project_id="proj-rag-restored"
            )
        rebuild_mock.assert_awaited_once_with("proj-rag-restored", purge_existing=True)

        async with db_manager.get_connection() as conn:
            chunk_cursor = await conn.execute(
                "SELECT count(*) AS cnt FROM document_chunks WHERE project_id = ?",
                (restored.id,),
            )
            chunk_row = await chunk_cursor.fetchone()
            status_cursor = await conn.execute(
                """
                SELECT status, title, doi, chunk_count, category
                FROM document_index_status
                WHERE project_id = ?
                """,
                (restored.id,),
            )
            status_row = await status_cursor.fetchone()

        assert chunk_row["cnt"] == 1
        assert status_row["status"] == "indexed"
        assert status_row["title"] == "Recuperación Semántica en Bibliotecas Digitales"
        assert status_row["doi"] == "10.1234/rag.bundle.2024"
        assert status_row["chunk_count"] == 1
        assert status_row["category"] == "general"

        results = await rag.query_relevant_chunks(
            restored.id, "recuperación semántica de documentos", top_k=3
        )
        assert [chunk.text for chunk in results] == [chunk_text]
    finally:
        await rag.close()


@pytest.mark.asyncio
async def test_export_bundle_offloads_zip_building(
    project_repo: ProjectRepository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bundle serialization must run through asyncio.to_thread, not the event loop."""
    project = ProjectStateDTO(
        id="proj-offload-bundle",
        title="Proyecto Offload",
        academic_level=AcademicLevel.PREGRADO,
    )
    await project_repo.create_project(project)

    captured: list[Callable[..., Any]] = []
    real_to_thread = asyncio.to_thread

    async def spy(func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        captured.append(func)
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr("thesisforge.export.bundle.asyncio.to_thread", spy)
    bundle_bytes = await ProjectBundleService(project_repo).export_bundle_bytes(project.id)

    assert any(getattr(func, "__name__", "") == "_build_bundle_bytes" for func in captured)
    assert len(bundle_bytes) > 0
