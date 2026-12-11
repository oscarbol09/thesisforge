"""Repository for persisted per-owner LLM routing preferences."""

from thesisforge.core.time import format_iso_utc, utc_now
from thesisforge.models import LLMPreferencesDTO
from thesisforge.repository.database import DatabaseManager


class LLMPreferencesRepository:
    """Read and update the active provider/model for a single owner."""

    def __init__(self, db_manager: DatabaseManager, owner_id: str) -> None:
        self.db = db_manager
        self.owner_id = owner_id

    async def get(self) -> LLMPreferencesDTO | None:
        """Return saved preferences, or None when the owner never saved any."""
        query = """
            SELECT default_provider, default_model FROM llm_preferences WHERE owner_id = ?
        """
        async with self.db.get_connection() as conn:
            cursor = await conn.execute(query, (self.owner_id,))
            row = await cursor.fetchone()

        if row is None:
            return None
        return LLMPreferencesDTO(
            default_provider=str(row["default_provider"]),
            default_model=str(row["default_model"]),
        )

    async def upsert(self, preferences: LLMPreferencesDTO) -> None:
        """Insert or replace the active preferences for this owner."""
        updated_at = format_iso_utc(utc_now())
        query = """
            INSERT INTO llm_preferences (owner_id, default_provider, default_model, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(owner_id) DO UPDATE SET
                default_provider = excluded.default_provider,
                default_model = excluded.default_model,
                updated_at = excluded.updated_at
        """
        async with self.db.get_connection() as conn:
            await conn.execute(
                query,
                (
                    self.owner_id,
                    preferences.default_provider,
                    preferences.default_model,
                    updated_at,
                ),
            )
            await conn.commit()
