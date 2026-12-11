"""Tests for the owner-scoped LLM preferences repository and schema migration."""

import pytest

from thesisforge.models import LLMPreferencesDTO
from thesisforge.repository.database import DatabaseManager
from thesisforge.repository.preferences_repository import LLMPreferencesRepository


@pytest.mark.asyncio
async def test_preferences_round_trip(in_memory_db: DatabaseManager) -> None:
    repo = LLMPreferencesRepository(in_memory_db, "local")
    assert await repo.get() is None

    selected = LLMPreferencesDTO(default_provider="ollama", default_model="llama3.1:8b")
    await repo.upsert(selected)

    assert await repo.get() == selected


@pytest.mark.asyncio
async def test_preferences_are_owner_scoped_and_updated(in_memory_db: DatabaseManager) -> None:
    local = LLMPreferencesRepository(in_memory_db, "local")
    other = LLMPreferencesRepository(in_memory_db, "other")

    await local.upsert(
        LLMPreferencesDTO(default_provider="gemini", default_model="gemini-2.0-flash")
    )
    assert await other.get() is None

    await local.upsert(LLMPreferencesDTO(default_provider="ollama", default_model="llama3.1:8b"))
    stored = await local.get()
    assert stored is not None
    assert stored.default_provider == "ollama"
    assert stored.default_model == "llama3.1:8b"


@pytest.mark.asyncio
async def test_migration_creates_preferences_table(in_memory_db: DatabaseManager) -> None:
    async with in_memory_db.get_connection() as conn:
        cursor = await conn.execute("PRAGMA table_info(llm_preferences);")
        columns = [str(row[1]) for row in await cursor.fetchall()]

    assert columns == ["owner_id", "default_provider", "default_model", "updated_at"]
