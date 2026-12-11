"""API routes for managing encrypted BYOK API keys and runtime provider configuration."""

import time

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from thesisforge.api.deps import get_keystore_repository, get_preferences_repository
from thesisforge.config import AppSettings, get_settings
from thesisforge.core.auth import get_current_owner
from thesisforge.core.logging import get_logger, sanitize_log_message
from thesisforge.llm.router import LLMRouter
from thesisforge.models import LLMPreferencesDTO
from thesisforge.repository.keystore_repository import SecureKeyStoreRepository
from thesisforge.repository.preferences_repository import LLMPreferencesRepository

logger = get_logger(__name__)

router = APIRouter(prefix="/api/settings", tags=["settings"])


class SetApiKeyRequest(BaseModel):
    """Payload for storing or updating an encrypted API key."""

    provider: str = Field(
        ...,
        min_length=1,
        max_length=50,
        description="Provider identifier, e.g. openrouter, openai, gemini",
    )
    api_key: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description="Raw API key to be encrypted in the Fernet vault",
    )


class ProviderStatusResponse(BaseModel):
    """Response indicating which providers have an active encrypted key in the vault."""

    configured_providers: list[str] = Field(
        ..., description="List of provider IDs with stored keys"
    )


@router.get(
    "/keys",
    response_model=ProviderStatusResponse,
    dependencies=[Depends(get_current_owner)],
)
async def list_configured_keys(
    keystore: SecureKeyStoreRepository = Depends(get_keystore_repository),
) -> ProviderStatusResponse:
    """List all LLM provider names that currently have an encrypted key in the vault.

    Note: The actual secret key values are never returned in plaintext.
    """
    providers = await keystore.list_configured_providers()
    return ProviderStatusResponse(configured_providers=providers)


@router.post(
    "/keys",
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(get_current_owner)],
)
async def store_api_key(
    payload: SetApiKeyRequest,
    keystore: SecureKeyStoreRepository = Depends(get_keystore_repository),
) -> dict[str, str]:
    """Encrypt and store an API key into the local Fernet vault database."""
    normalized = payload.provider.strip().lower()
    clean_key = payload.api_key.strip()
    if not clean_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="API key cannot be empty or whitespace only.",
        )

    await keystore.store_key(normalized, clean_key)
    logger.info("Encrypted API key saved for provider.", extra={"provider": normalized})
    return {
        "status": "ok",
        "provider": normalized,
        "message": "Key securely encrypted and stored in vault.",
    }


@router.delete(
    "/keys/{provider}",
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(get_current_owner)],
)
async def delete_api_key(
    provider: str,
    keystore: SecureKeyStoreRepository = Depends(get_keystore_repository),
) -> dict[str, str]:
    """Remove a stored encrypted API key from the local vault."""
    normalized = provider.strip().lower()
    deleted = await keystore.delete_key(normalized)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No key found for provider '{normalized}'.",
        )

    logger.info("Deleted encrypted API key.", extra={"provider": normalized})
    return {"status": "ok", "provider": normalized, "message": "Key removed from vault."}


class UpdateLLMPreferencesRequest(BaseModel):
    """Payload for selecting the active BYOK provider and model."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    default_provider: str = Field(..., min_length=1, max_length=50)
    default_model: str = Field(..., min_length=1, max_length=200)


@router.get(
    "/preferences",
    response_model=LLMPreferencesDTO,
    dependencies=[Depends(get_current_owner)],
)
async def get_llm_preferences(
    preferences: LLMPreferencesRepository = Depends(get_preferences_repository),
    settings: AppSettings = Depends(get_settings),
) -> LLMPreferencesDTO:
    """Return the active routing preference, falling back to static defaults."""
    saved = await preferences.get()
    if saved is not None:
        return saved
    return LLMPreferencesDTO(
        default_provider=settings.default_provider,
        default_model=settings.default_model,
    )


@router.put(
    "/preferences",
    response_model=LLMPreferencesDTO,
    dependencies=[Depends(get_current_owner)],
)
async def update_llm_preferences(
    payload: UpdateLLMPreferencesRequest,
    preferences: LLMPreferencesRepository = Depends(get_preferences_repository),
) -> LLMPreferencesDTO:
    """Persist the provider and model chosen in the BYOK settings modal."""
    selected = LLMPreferencesDTO(
        default_provider=payload.default_provider.lower(),
        default_model=payload.default_model,
    )
    await preferences.upsert(selected)
    return selected


class TestConnectionRequest(BaseModel):
    """Payload to test connection to an LLM provider and model."""

    provider: str = Field(..., min_length=1, max_length=50)
    model: str = Field(..., min_length=1, max_length=100)
    api_key: str | None = Field(default=None, max_length=500)


class TestConnectionResponse(BaseModel):
    """Result of LLM provider connectivity check."""

    status: str
    message: str
    latency_ms: float | None = None


@router.post(
    "/test-connection",
    response_model=TestConnectionResponse,
    dependencies=[Depends(get_current_owner)],
)
async def test_llm_connection(
    payload: TestConnectionRequest,
    keystore: SecureKeyStoreRepository = Depends(get_keystore_repository),
) -> TestConnectionResponse:
    """Test connection and model validity for a given provider."""
    normalized_provider = payload.provider.strip().lower()
    clean_model = payload.model.strip()

    router_instance = LLMRouter(keystore_repo=keystore)

    key = payload.api_key.strip() if payload.api_key else None
    if not key:
        key = await router_instance.resolve_api_key(normalized_provider)

    if normalized_provider != "ollama" and not key:
        return TestConnectionResponse(
            status="error",
            message=f"No se encontró clave de API configurada para el proveedor '{normalized_provider}'.",
        )

    t0 = time.monotonic()
    try:
        response_text = await router_instance.complete(
            prompt="Responde brevemente solo con 'OK'.",
            system_prompt="Eres un asistente conciso de prueba de conexión.",
            model=clean_model,
            provider=normalized_provider,
            api_key=key,
            max_tokens=15,
            temperature=0.0,
        )
        latency = round((time.monotonic() - t0) * 1000, 1)
        return TestConnectionResponse(
            status="ok",
            message=f"Conexión exitosa con '{clean_model}' ({latency} ms). Respuesta: \"{response_text.strip()[:40]}\"",
            latency_ms=latency,
        )
    except Exception as exc:
        latency = round((time.monotonic() - t0) * 1000, 1)
        logger.warning(
            "Connection test failed for provider %s model %s: %s",
            normalized_provider,
            clean_model,
            exc,
        )
        return TestConnectionResponse(
            status="error",
            message=sanitize_log_message(f"Error al conectar con '{clean_model}': {exc}"),
            latency_ms=latency,
        )
