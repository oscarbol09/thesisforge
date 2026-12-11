"""Unit tests for LLMRouter and BYOK provider management."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from thesisforge.config import AppSettings
from thesisforge.exceptions import LLMProviderError
from thesisforge.llm.router import LLMRouter
from thesisforge.models import LLMPreferencesDTO
from thesisforge.repository.database import DatabaseManager
from thesisforge.repository.keystore_repository import SecureKeyStoreRepository


def test_normalize_model_name():
    """Test model routing prefix resolution."""
    router = LLMRouter()
    assert (
        router._normalize_model_name("claude-3.5-sonnet", "openrouter")
        == "openrouter/claude-3.5-sonnet"
    )
    assert router._normalize_model_name("gemini-2.0-flash", "gemini") == "gemini/gemini-2.0-flash"
    assert router._normalize_model_name("custom/model", "any") == "custom/model"


def test_normalize_nvidia_nim_model_name():
    """Test NVIDIA NIM model prefixing is applied only once."""
    router = LLMRouter()

    assert (
        router._normalize_model_name("meta/llama-3.1-70b-instruct", "nvidia_nim")
        == "nvidia_nim/meta/llama-3.1-70b-instruct"
    )
    assert (
        router._normalize_model_name("nvidia_nim/meta/llama-3.1-70b-instruct", "nvidia_nim")
        == "nvidia_nim/meta/llama-3.1-70b-instruct"
    )


def test_default_provider_remains_openrouter():
    """Test the default provider is unchanged by NVIDIA NIM routing support."""
    assert AppSettings.model_fields["default_provider"].default == "openrouter"
    assert AppSettings.model_fields["default_model"].default == "anthropic/claude-3.5-sonnet"


@pytest.mark.asyncio
async def test_resolve_api_key_from_settings():
    """Test resolving API key from AppSettings."""
    settings = AppSettings(
        OPENROUTER_API_KEY="mock-openrouter-env-key",
        GEMINI_API_KEY="mock-gemini-env-key",
    )
    router = LLMRouter(settings=settings)

    assert await router.resolve_api_key("openrouter") == "mock-openrouter-env-key"
    assert await router.resolve_api_key("gemini") == "mock-gemini-env-key"
    assert await router.resolve_api_key("unknown_provider") is None


@pytest.mark.asyncio
async def test_resolve_nvidia_nim_api_key_from_environment(monkeypatch: pytest.MonkeyPatch):
    """Test resolving the NVIDIA NIM key from the NVIDIA_NIM_API_KEY environment variable."""
    monkeypatch.setenv("NVIDIA_NIM_API_KEY", "mock-nvidia-env-key")
    router = LLMRouter(settings=AppSettings())

    assert await router.resolve_api_key("nvidia_nim") == "mock-nvidia-env-key"


@pytest.mark.asyncio
async def test_resolve_api_key_from_keystore_priority(
    in_memory_db: DatabaseManager, vault: MagicMock
):
    """Test that keystore repository takes priority over static settings."""
    keystore = SecureKeyStoreRepository(in_memory_db, vault)
    await keystore.store_key("openrouter", "mock-openrouter-database-key")

    settings = AppSettings(OPENROUTER_API_KEY="mock-openrouter-env-fallback")
    router = LLMRouter(settings=settings, keystore_repo=keystore)

    resolved = await router.resolve_api_key("openrouter")
    assert resolved == "mock-openrouter-database-key"


@pytest.mark.asyncio
async def test_resolve_nvidia_nim_api_key_from_keystore(
    in_memory_db: DatabaseManager, vault: MagicMock
):
    """Test the vault-stored nvidia_nim key takes priority over the environment fallback."""
    keystore = SecureKeyStoreRepository(in_memory_db, vault)
    await keystore.store_key("nvidia_nim", "mock-nvidia-vault-key")

    settings = AppSettings(NVIDIA_NIM_API_KEY="mock-nvidia-env-fallback")
    router = LLMRouter(settings=settings, keystore_repo=keystore)

    assert await router.resolve_api_key("nvidia_nim") == "mock-nvidia-vault-key"


@pytest.mark.asyncio
async def test_explicit_provider_and_model_override_saved_preferences():
    """Connection tests pass their target explicitly and must not consult saved preferences."""
    preferences = MagicMock()
    preferences.get = AsyncMock(
        return_value=LLMPreferencesDTO(default_provider="ollama", default_model="llama3.1:8b")
    )
    router = LLMRouter(preferences_repo=preferences)
    mock_resp = MagicMock()
    mock_resp.choices = [MagicMock(message=MagicMock(content="OK"))]

    with patch("litellm.acompletion", new_callable=AsyncMock) as mock_acompletion:
        mock_acompletion.return_value = mock_resp
        await router.complete(
            "Hola",
            provider="gemini",
            model="gemini-2.0-flash",
            api_key="mock-gemini-key",
        )

    assert mock_acompletion.call_args.kwargs["model"] == "gemini/gemini-2.0-flash"
    preferences.get.assert_not_awaited()


@pytest.mark.asyncio
async def test_complete_nvidia_nim_uses_prefixed_model_and_api_base():
    """Test nvidia_nim completions target the NVIDIA API base with a prefixed model."""
    router = LLMRouter()
    mock_resp = MagicMock()
    mock_resp.choices = [MagicMock(message=MagicMock(content="OK"))]

    with patch("litellm.acompletion", new_callable=AsyncMock) as mock_acompletion:
        mock_acompletion.return_value = mock_resp
        result = await router.complete(
            "Hola",
            model="mistralai/mixtral-8x22b-instruct",
            provider="nvidia_nim",
            api_key="mock-nvidia-key",
        )

    assert result == "OK"
    call_kwargs = mock_acompletion.call_args.kwargs
    assert call_kwargs["model"] == "nvidia_nim/mistralai/mixtral-8x22b-instruct"
    assert call_kwargs["api_base"] == "https://integrate.api.nvidia.com/v1"
    assert call_kwargs["api_key"] == "mock-nvidia-key"


@pytest.mark.asyncio
async def test_complete_json_success():
    """Test successful JSON completion parsing."""
    router = LLMRouter()

    mock_resp = MagicMock()
    mock_choice = MagicMock()
    mock_choice.message.content = (
        '```json\n{"refined_problem": "Problema formalizado", "is_viable": true}\n```'
    )
    mock_resp.choices = [mock_choice]

    with patch("litellm.acompletion", new_callable=AsyncMock) as mock_acompletion:
        mock_acompletion.return_value = mock_resp
        data = await router.complete_json("Prompt de prueba")

        assert data["refined_problem"] == "Problema formalizado"
        assert data["is_viable"] is True


@pytest.mark.asyncio
async def test_complete_json_with_conversational_preamble():
    """Test JSON completion parsing when response includes surrounding conversation."""
    router = LLMRouter()

    mock_resp = MagicMock()
    mock_choice = MagicMock()
    mock_choice.message.content = (
        "Claro, a continuación presento el JSON solicitado:\n"
        '```json\n{"verdict": "aprobado", "score": 92.5}\n```\n'
        "Espero que te sea de utilidad."
    )
    mock_resp.choices = [mock_choice]

    with patch("litellm.acompletion", new_callable=AsyncMock) as mock_acompletion:
        mock_acompletion.return_value = mock_resp
        data = await router.complete_json("Prompt con preámbulo")

        assert data["verdict"] == "aprobado"
        assert data["score"] == 92.5


@pytest.mark.asyncio
async def test_complete_llm_error_handling():
    """Test LLM exception is wrapped into sanitized LLMProviderError without leaking raw secrets or URLs (TF-LLM-001)."""
    router = LLMRouter()

    with patch("litellm.acompletion", new_callable=AsyncMock) as mock_acompletion:
        mock_acompletion.side_effect = RuntimeError(
            "Connection refused to https://api.internal.corp:8443/v1/models with auth header Bearer secret_123"
        )

        with pytest.raises(LLMProviderError) as exc_info:
            await router.complete("Hola")

        # The public error message must be sanitized and must NOT leak sensitive endpoints or secrets
        assert "secret_123" not in str(exc_info.value)
        assert "https://api.internal.corp:8443" not in str(exc_info.value)
        assert "El proveedor LLM no pudo completar la solicitud" in str(exc_info.value)
