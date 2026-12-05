"""Integration tests for FastAPI literature and RAG endpoints."""

import io

import fitz
import pytest
import respx
from httpx import ASGITransport, AsyncClient, Response

import thesisforge.api.app as app_module
from thesisforge.api.app import create_app
from thesisforge.api.deps import get_db_manager, get_key_vault, get_keystore_repository
from thesisforge.config import AppSettings, get_settings
from thesisforge.core.auth import get_current_owner
from thesisforge.core.security import LocalKeyVault
from thesisforge.models import AcademicLevel, ProjectPhase, ProjectStateDTO
from thesisforge.repository.database import DatabaseManager
from thesisforge.repository.keystore_repository import SecureKeyStoreRepository
from thesisforge.repository.project_repository import ProjectRepository


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("vault_key", "settings_key", "expected_key"),
    [
        ("vault-test-key", "settings-test-key", "vault-test-key"),
        (None, "settings-test-key", "settings-test-key"),
        (None, None, None),
    ],
)
@respx.mock
async def test_api_search_uses_semantic_scholar_key_precedence(
    in_memory_db: DatabaseManager,
    vault: LocalKeyVault,
    vault_key: str | None,
    settings_key: str | None,
    expected_key: str | None,
) -> None:
    keystore = SecureKeyStoreRepository(in_memory_db, vault)
    if vault_key:
        await keystore.store_key("semantic_scholar", vault_key)

    app = create_app()
    app.dependency_overrides[get_db_manager] = lambda: in_memory_db
    app.dependency_overrides[get_key_vault] = lambda: vault
    app.dependency_overrides[get_keystore_repository] = lambda: keystore
    app.dependency_overrides[get_settings] = lambda: AppSettings(
        environment="test",
        SEMANTIC_SCHOLAR_API_KEY=settings_key,
    )

    semantic_route = respx.get("https://api.semanticscholar.org/graph/v1/paper/search").mock(
        return_value=Response(200, json={"total": 0, "data": []})
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(
            "/api/literature/search?q=Key%20injection&source=semantic_scholar"
        )

    assert response.status_code == 200
    assert response.json() == []
    request = semantic_route.calls[0].request
    if expected_key:
        assert request.headers["x-api-key"] == expected_key
    else:
        assert "x-api-key" not in request.headers


@pytest.mark.asyncio
@respx.mock
async def test_api_search_and_verify_doi(in_memory_db: DatabaseManager, vault: LocalKeyVault):
    """Test /api/literature/search and /api/literature/verify-doi endpoints."""
    app = create_app()
    app.dependency_overrides[get_db_manager] = lambda: in_memory_db
    app.dependency_overrides[get_key_vault] = lambda: vault

    # Mock Semantic Scholar Search
    s2_data = {
        "total": 1,
        "data": [
            {
                "paperId": "s2_api_01",
                "title": "Attention Is All You Need",
                "authors": [{"name": "Ashish Vaswani"}],
                "year": 2017,
                "externalIds": {"DOI": "10.5555/attention2017"},
                "citationCount": 50000,
            }
        ],
    }
    respx.get("https://api.semanticscholar.org/graph/v1/paper/search").respond(
        status_code=200, json=s2_data
    )

    # Mock CrossRef DOI resolution
    cr_data = {
        "message": {
            "DOI": "10.5555/attention2017",
            "title": ["Attention Is All You Need"],
            "author": [{"given": "Ashish", "family": "Vaswani"}],
            "published-print": {"date-parts": [[2017, 6, 12]]},
        }
    }
    respx.get("https://api.crossref.org/works/10.5555%2Fattention2017").respond(
        status_code=200, json=cr_data
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Search literature
        search_resp = await client.get(
            "/api/literature/search?q=Transformers&source=semantic_scholar&limit=2"
        )
        assert search_resp.status_code == 200
        search_json = search_resp.json()
        assert len(search_json) == 1
        assert search_json[0]["title"] == "Attention Is All You Need"

        # 2. Verify DOI
        doi_resp = await client.post(
            "/api/literature/verify-doi", json={"doi": "10.5555/attention2017"}
        )
        assert doi_resp.status_code == 200
        doi_json = doi_resp.json()
        assert doi_json["is_valid"] is True
        assert doi_json["metadata"]["doi"] == "10.5555/attention2017"

        # 3. Format APA
        cit_payload = {
            "title": "Attention Is All You Need",
            "authors": ["Vaswani, Ashish", "Shazeer, Noam"],
            "year": 2017,
            "journal": "Advances in Neural Information Processing Systems",
            "doi": "10.5555/attention2017",
        }
        apa_resp = await client.post("/api/literature/format-apa", json=cit_payload)
        assert apa_resp.status_code == 200
        apa_json = apa_resp.json()
        assert apa_json["parenthetical"] == "(Vaswani & Shazeer, 2017)"
        assert apa_json["narrative"] == "Vaswani y Shazeer (2017)"
        assert "https://doi.org/10.5555/attention2017" in apa_json["reference_entry"]


@pytest.mark.asyncio
async def test_api_index_pdf_and_query_context(
    in_memory_db: DatabaseManager,
    vault: LocalKeyVault,
    monkeypatch: pytest.MonkeyPatch,
):
    """Test /api/literature/index-pdf and /api/literature/query-context endpoints."""
    monkeypatch.setattr(app_module, "get_db_manager", lambda: in_memory_db)
    app = create_app()
    app.dependency_overrides[get_db_manager] = lambda: in_memory_db
    app.dependency_overrides[get_key_vault] = lambda: vault

    repo = ProjectRepository(in_memory_db, "local")
    proj = ProjectStateDTO(
        id="proj-api-rag-01",
        title="Estudio RAG API",
        academic_level=AcademicLevel.PREGRADO,
        phase=ProjectPhase.CONTEXT,
    )
    await repo.create_project(proj)

    # Create dummy PDF
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text(
        (50, 50),
        "Introducción\n\nEl procesamiento de lenguaje natural ha avanzado con modelos RAG.",
    )
    pdf_bytes = doc.write()
    doc.close()

    transport = ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=transport, base_url="http://test") as client,
    ):
        # Upload & Index PDF
        files = {"file": ("paper.pdf", io.BytesIO(pdf_bytes), "application/pdf")}
        data = {"project_id": "proj-api-rag-01", "title": "Paper RAG"}
        index_resp = await client.post("/api/literature/index-pdf", data=data, files=files)
        assert index_resp.status_code == 201
        chunks_json = index_resp.json()
        assert len(chunks_json) >= 1

        # Query Context
        query_payload = {
            "project_id": "proj-api-rag-01",
            "query": "modelos RAG",
            "top_k": 3,
        }
        query_resp = await client.post("/api/literature/query-context", json=query_payload)
        assert query_resp.status_code == 200
        query_json = query_resp.json()
        assert len(query_json) >= 1
        assert "lenguaje natural" in query_json[0]["text"]


@pytest.mark.asyncio
async def test_api_academic_api_error_returns_502(
    in_memory_db: DatabaseManager, vault: LocalKeyVault
) -> None:
    """AcademicAPIError in an academic client endpoint returns 502 with structured error response."""
    from unittest.mock import AsyncMock, patch

    from thesisforge.exceptions import AcademicAPIError

    app = create_app()
    app.dependency_overrides[get_db_manager] = lambda: in_memory_db
    app.dependency_overrides[get_key_vault] = lambda: vault

    transport = ASGITransport(app=app)
    with patch(
        "thesisforge.rag.service.RAGService.search_literature",
        new_callable=AsyncMock,
        side_effect=AcademicAPIError(
            "Servicio upstream no disponible", details={"source": "crossref"}
        ),
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/api/literature/search?q=Transformers")
            assert resp.status_code == 502
            body = resp.json()
            assert body["error"] == "ACADEMIC_API_ERROR"
            assert "upstream no disponible" in body["message"]
            assert body["details"] == {"source": "crossref"}


@pytest.mark.asyncio
async def test_api_ssrf_blocked_error_returns_403(
    in_memory_db: DatabaseManager, vault: LocalKeyVault
) -> None:
    """SSRFBlockedError returns 403 Forbidden with structured error response."""
    from unittest.mock import AsyncMock, patch

    from thesisforge.exceptions import SSRFBlockedError

    app = create_app()
    app.dependency_overrides[get_db_manager] = lambda: in_memory_db
    app.dependency_overrides[get_key_vault] = lambda: vault

    transport = ASGITransport(app=app)
    with patch(
        "thesisforge.rag.service.RAGService.search_literature",
        new_callable=AsyncMock,
        side_effect=SSRFBlockedError("Host no autorizado para peticiones académicas"),
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/api/literature/search?q=Transformers")
            assert resp.status_code == 403
            body = resp.json()
            assert body["error"] == "SSRF_BLOCKED"
            assert "Host no autorizado" in body["message"]


LITERATURE_RAG_ENDPOINTS = [
    ("/api/literature/query-context", {"query": "modelos RAG"}),
    ("/api/literature/verify-claim", {"claim": "Los modelos RAG reducen las alucinaciones."}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("url", "payload"), LITERATURE_RAG_ENDPOINTS)
async def test_api_rag_endpoints_return_404_for_nonexistent_project(
    in_memory_db: DatabaseManager,
    vault: LocalKeyVault,
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    payload: dict[str, str],
):
    """A project_id that does not exist must produce 404, not 200."""
    monkeypatch.setattr(app_module, "get_db_manager", lambda: in_memory_db)
    app = create_app()
    app.dependency_overrides[get_db_manager] = lambda: in_memory_db
    app.dependency_overrides[get_key_vault] = lambda: vault

    transport = ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=transport, base_url="http://test") as client,
    ):
        response = await client.post(url, json={"project_id": "proj-does-not-exist", **payload})

    assert response.status_code == 404
    assert response.json()["error"] == "PROJECT_NOT_FOUND"


@pytest.mark.asyncio
@pytest.mark.parametrize(("url", "payload"), LITERATURE_RAG_ENDPOINTS)
async def test_api_rag_endpoints_return_404_for_other_owners_project(
    in_memory_db: DatabaseManager,
    vault: LocalKeyVault,
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    payload: dict[str, str],
):
    """owner_b must get 404 for a project that belongs to owner_a."""
    monkeypatch.setattr(app_module, "get_db_manager", lambda: in_memory_db)
    app = create_app()
    app.dependency_overrides[get_db_manager] = lambda: in_memory_db
    app.dependency_overrides[get_key_vault] = lambda: vault
    app.dependency_overrides[get_current_owner] = lambda: "owner_b"

    await ProjectRepository(in_memory_db, "owner_a").create_project(
        ProjectStateDTO(
            id="proj-secret-a",
            title="Proyecto privado",
            academic_level=AcademicLevel.PREGRADO,
            phase=ProjectPhase.CONTEXT,
        )
    )

    transport = ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=transport, base_url="http://test") as client,
    ):
        response = await client.post(url, json={"project_id": "proj-secret-a", **payload})

    assert response.status_code == 404
    assert response.json()["error"] == "PROJECT_NOT_FOUND"
