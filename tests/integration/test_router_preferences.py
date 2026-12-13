"""Integration tests for persisted BYOK preferences reaching the LLM router."""

from collections.abc import AsyncGenerator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import pytest_asyncio
from fastapi import HTTPException

from thesisforge.api.app import create_app
from thesisforge.api.deps import get_db_manager, get_keystore_repository
from thesisforge.config import get_settings
from thesisforge.core.auth import LOCAL_OWNER_ID, get_current_owner
from thesisforge.core.security import LocalKeyVault
from thesisforge.models import AcademicLevel, ProjectPhase, ProjectStateDTO
from thesisforge.repository.database import DatabaseManager
from thesisforge.repository.keystore_repository import SecureKeyStoreRepository
from thesisforge.repository.project_repository import ProjectRepository


def _completion_response(content: str) -> MagicMock:
    return MagicMock(choices=[MagicMock(message=MagicMock(content=content))])


@pytest_asyncio.fixture
async def test_app(
    tmp_path: Path,
) -> AsyncGenerator[tuple[httpx.AsyncClient, DatabaseManager], None]:
    db = DatabaseManager(str(tmp_path / "preferences.db"))
    await db.initialize()

    app = create_app()
    vault = LocalKeyVault(LocalKeyVault.generate_key(), persist=False)
    app.dependency_overrides[get_db_manager] = lambda: db
    app.dependency_overrides[get_keystore_repository] = lambda: SecureKeyStoreRepository(db, vault)
    app.dependency_overrides[get_current_owner] = lambda: LOCAL_OWNER_ID

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, db

    await db.close()


@pytest.mark.asyncio
async def test_get_preferences_falls_back_to_static_defaults(
    test_app: tuple[httpx.AsyncClient, DatabaseManager],
) -> None:
    client, _ = test_app
    settings = get_settings()

    res = await client.get("/api/settings/preferences")

    assert res.status_code == 200
    assert res.json() == {
        "default_provider": settings.default_provider,
        "default_model": settings.default_model,
    }


@pytest.mark.asyncio
async def test_preferences_round_trip_normalizes_provider(
    test_app: tuple[httpx.AsyncClient, DatabaseManager],
) -> None:
    client, _ = test_app

    saved = await client.put(
        "/api/settings/preferences",
        json={"default_provider": "  OLLAMA  ", "default_model": "  llama3.1:8b  "},
    )

    assert saved.status_code == 200
    assert saved.json() == {"default_provider": "ollama", "default_model": "llama3.1:8b"}

    loaded = await client.get("/api/settings/preferences")
    assert loaded.status_code == 200
    assert loaded.json() == saved.json()


@pytest.mark.asyncio
async def test_blank_preferences_are_rejected(
    test_app: tuple[httpx.AsyncClient, DatabaseManager],
) -> None:
    client, _ = test_app

    res = await client.put(
        "/api/settings/preferences",
        json={"default_provider": "   ", "default_model": "llama3.1:8b"},
    )

    assert res.status_code == 422


@pytest.mark.asyncio
async def test_preferences_endpoints_require_owner(tmp_path: Path) -> None:
    app = create_app()

    async def deny() -> str:
        raise HTTPException(status_code=401, detail="missing token")

    app.dependency_overrides[get_current_owner] = deny

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/api/settings/preferences")).status_code == 401
        denied = await client.put(
            "/api/settings/preferences",
            json={"default_provider": "ollama", "default_model": "llama3.1:8b"},
        )
        assert denied.status_code == 401


@pytest.mark.asyncio
async def test_advisor_routes_through_saved_gemini_preference(
    test_app: tuple[httpx.AsyncClient, DatabaseManager],
) -> None:
    client, db = test_app
    repo = ProjectRepository(db, LOCAL_OWNER_ID)
    await repo.create_project(
        ProjectStateDTO(
            id="proj-pref-advisor",
            title="Estudio de preferencias de enrutamiento",
            academic_level=AcademicLevel.PREGRADO,
            phase=ProjectPhase.ORIENTATION,
        )
    )
    saved = await client.put(
        "/api/settings/preferences",
        json={"default_provider": "gemini", "default_model": "gemini-2.0-flash"},
    )
    assert saved.status_code == 200

    with patch("litellm.acompletion", new_callable=AsyncMock) as completion:
        completion.return_value = _completion_response(
            '{"refined_problem": "Problema validado", "suggested_questions": ["¿Cómo?", "¿Cuándo?"]}'
        )
        res = await client.post(
            "/api/advisor/proj-pref-advisor/step",
            json={
                "step": "problem_statement",
                "user_input": "Los estudiantes inventan citas bibliográficas.",
                "form_data": {},
            },
        )

    assert res.status_code == 200
    assert completion.await_count == 1
    assert completion.call_args.kwargs["model"] == "gemini/gemini-2.0-flash"


@pytest.mark.asyncio
async def test_draft_routes_through_saved_ollama_preference(
    test_app: tuple[httpx.AsyncClient, DatabaseManager],
) -> None:
    client, db = test_app
    repo = ProjectRepository(db, LOCAL_OWNER_ID)
    await repo.create_project(
        ProjectStateDTO(
            id="proj-pref-draft",
            title="Redacción con modelo local",
            academic_level=AcademicLevel.PREGRADO,
            phase=ProjectPhase.ORIENTATION,
        )
    )
    initialized = await client.post("/api/drafting/projects/proj-pref-draft/initialize")
    assert initialized.status_code == 200

    saved = await client.put(
        "/api/settings/preferences",
        json={"default_provider": "ollama", "default_model": "llama3.1:8b"},
    )
    assert saved.status_code == 200

    with patch("litellm.acompletion", new_callable=AsyncMock) as completion:
        completion.return_value = _completion_response("Borrador académico de prueba.")
        res = await client.post(
            "/api/drafting/projects/proj-pref-draft/sections/sec_1_1/generate",
            json={"user_instructions": "Enfoque en variables operacionales."},
        )

    assert res.status_code == 200
    assert completion.await_count == 1
    assert completion.call_args.kwargs["model"] == "ollama/llama3.1:8b"
