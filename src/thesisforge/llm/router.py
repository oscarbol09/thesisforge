"""LLM Router for BYOK multi-provider orchestration using LiteLLM and tenacity."""

import json
import os
import re
from collections.abc import AsyncGenerator
from typing import Any

import litellm
from pydantic import BaseModel, ValidationError
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
    wait_none,
    wait_random_exponential,
)

from thesisforge.config import AppSettings, get_settings
from thesisforge.core.logging import get_logger
from thesisforge.exceptions import LLMProviderError
from thesisforge.repository.keystore_repository import SecureKeyStoreRepository
from thesisforge.repository.preferences_repository import LLMPreferencesRepository

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
os.environ["LITELLM_TELEMETRY"] = "False"

litellm.telemetry = False
litellm.suppress_debug_info = True
litellm.drop_params = True

logger = get_logger(__name__)


# LiteLLM resolves this default internally, but pinning it keeps nvidia_nim routing
# deterministic if provider defaults drift between releases.
_API_BASE_OVERRIDES: dict[str, str] = {
    "nvidia_nim": "https://integrate.api.nvidia.com/v1",
}


def _is_retryable_llm_error(exc: BaseException) -> bool:
    """Determine whether an LLM exception is a transient failure worthy of retrying."""
    non_retryable_types = (
        getattr(litellm, "AuthenticationError", ()),
        getattr(litellm, "BadRequestError", ()),
        getattr(litellm, "NotFoundError", ()),
        getattr(litellm, "PermissionDeniedError", ()),
        getattr(litellm, "InvalidRequestError", ()),
    )
    non_retryable_tuple = tuple(t for t in non_retryable_types if isinstance(t, type))
    if non_retryable_tuple and isinstance(exc, non_retryable_tuple):
        return False

    status_code = getattr(exc, "status_code", None)
    return not (isinstance(status_code, int) and status_code in (400, 401, 403, 404, 422))


class LLMRouter:
    """Orchestrates LLM calls across multiple providers with automatic retries and BYOK."""

    def __init__(
        self,
        settings: AppSettings | None = None,
        keystore_repo: SecureKeyStoreRepository | None = None,
        preferences_repo: LLMPreferencesRepository | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.keystore_repo = keystore_repo
        self.preferences_repo = preferences_repo

    async def _resolve_target(self, provider: str | None, model: str | None) -> tuple[str, str]:
        """Resolve explicit arguments, persisted preferences, then static defaults."""
        requested_provider = provider.strip().lower() if provider and provider.strip() else None
        requested_model = model.strip() if model and model.strip() else None
        if requested_provider is not None and requested_model is not None:
            return requested_provider, requested_model

        saved = await self.preferences_repo.get() if self.preferences_repo is not None else None
        selected_provider = (
            requested_provider
            or (saved.default_provider if saved else None)
            or self.settings.default_provider
        )
        selected_model = (
            requested_model
            or (saved.default_model if saved else None)
            or self.settings.default_model
        )
        return selected_provider.strip().lower(), selected_model.strip()

    async def resolve_api_key(self, provider: str) -> str | None:
        """Resolve API key from keystore database, falling back to environment settings."""
        normalized = provider.strip().lower()

        # 1. Try keystore repository if available
        if self.keystore_repo is not None:
            db_key = await self.keystore_repo.get_key(normalized)
            if db_key:
                return db_key

        # 2. Fall back to settings / env variables
        if normalized in ("openrouter", "openrouter_api_key"):
            return self.settings.openrouter_api_key
        if normalized in ("gemini", "google", "gemini_api_key"):
            return self.settings.gemini_api_key
        if normalized in ("openai", "openai_api_key"):
            return self.settings.openai_api_key
        if normalized in ("groq", "groq_api_key"):
            return self.settings.groq_api_key
        if normalized in ("nvidia", "nim", "nvidia_nim", "nvidia_nim_api_key"):
            return self.settings.nvidia_nim_api_key

        return None

    def _normalize_model_name(self, model: str, provider: str) -> str:
        """Normalize model identifier for LiteLLM routing."""
        normalized_provider = provider.strip().lower()

        if normalized_provider == "openrouter":
            prefix = "openrouter/"
            return model if model.startswith(prefix) else f"{prefix}{model}"
        if normalized_provider == "gemini":
            prefix = "gemini/"
            return model if model.startswith(prefix) else f"{prefix}{model}"
        if normalized_provider == "groq":
            prefix = "groq/"
            return model if model.startswith(prefix) else f"{prefix}{model}"
        if normalized_provider == "ollama":
            prefix = "ollama/"
            return model if model.startswith(prefix) else f"{prefix}{model}"
        if normalized_provider == "nvidia_nim":
            prefix = "nvidia_nim/"
            return model if model.startswith(prefix) else f"{prefix}{model}"
        return model

    def _resolve_api_base(self, provider: str) -> str | None:
        """Return the provider-specific API base URL, if one is pinned."""
        return _API_BASE_OVERRIDES.get(provider.strip().lower())

    async def _execute_completion(
        self,
        model: str,
        messages: list[dict[str, str]],
        temperature: float,
        api_key: str | None,
        response_format: dict[str, str] | None = None,
        api_base: str | None = None,
        **kwargs: Any,
    ) -> Any:
        """Internal wrapped completion with dynamic tenacity retry logic."""
        params: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "timeout": self.settings.timeout_seconds,
            **kwargs,
        }
        if api_key:
            params["api_key"] = api_key
        if response_format:
            params["response_format"] = response_format
        if api_base:
            params["api_base"] = api_base

        is_test = self.settings.environment == "test"
        wait_strategy = wait_none() if is_test else wait_random_exponential(min=1, max=8)
        attempts = 1 if is_test else self.settings.max_retries

        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(attempts),
            wait=wait_strategy,
            retry=retry_if_exception(_is_retryable_llm_error),
            reraise=True,
        ):
            with attempt:
                return await litellm.acompletion(**params)

    async def complete(
        self,
        prompt: str,
        system_prompt: str | None = None,
        model: str | None = None,
        provider: str | None = None,
        temperature: float = 0.3,
        json_mode: bool = False,
        *,
        api_key: str | None = None,
        **kwargs: Any,
    ) -> str:
        """Execute a text completion, optionally with a request-scoped API key."""
        target_provider, raw_model = await self._resolve_target(provider, model)
        resolved_model = self._normalize_model_name(raw_model, target_provider)
        api_base: str | None = kwargs.pop("api_base", None)
        if api_base is None:
            api_base = self._resolve_api_base(target_provider)
        if api_key is None:
            api_key = await self.resolve_api_key(target_provider)

        messages: list[dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        response_format = {"type": "json_object"} if json_mode else None

        try:
            logger.info(
                "Dispatching LLM completion request.",
                extra={
                    "model": resolved_model,
                    "provider": target_provider,
                    "json_mode": json_mode,
                },
            )
            response = await self._execute_completion(
                model=resolved_model,
                messages=messages,
                temperature=temperature,
                api_key=api_key,
                response_format=response_format,
                api_base=api_base,
                **kwargs,
            )
            content = str(response.choices[0].message.content or "")
            return content
        except Exception as err:
            logger.exception(
                "LLM completion failed.", extra={"model": resolved_model, "error": str(err)}
            )
            raise LLMProviderError(
                f"El proveedor LLM no pudo completar la solicitud para el modelo '{resolved_model}'.",
                details={"model": resolved_model, "provider": target_provider},
            ) from err

    from typing import TypeVar

    T = TypeVar("T", bound=BaseModel)

    async def complete_pydantic(
        self,
        response_model: type[T],
        prompt: str,
        system_prompt: str | None = None,
        model: str | None = None,
        provider: str | None = None,
        temperature: float = 0.2,
        **kwargs: Any,
    ) -> T:
        """Execute completion and parse result into a Pydantic model."""
        parsed = await self.complete_json(
            prompt=prompt,
            system_prompt=system_prompt,
            model=model,
            provider=provider,
            temperature=temperature,
            **kwargs,
        )
        try:
            return response_model.model_validate(parsed)
        except ValidationError as e:
            logger.error(f"LLM Response failed Pydantic validation: {e}")
            raise LLMProviderError(f"El esquema JSON del modelo es incorrecto: {e}") from e

    async def complete_json(
        self,
        prompt: str,
        system_prompt: str | None = None,
        model: str | None = None,
        provider: str | None = None,
        temperature: float = 0.2,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Execute completion and parse result strictly as JSON dict."""
        raw_text = await self.complete(
            prompt=prompt,
            system_prompt=system_prompt,
            model=model,
            provider=provider,
            temperature=temperature,
            json_mode=True,
            **kwargs,
        )

        cleaned = raw_text.strip()
        # Robust regex extraction for JSON block wrapped in markdown or surrounded by commentary
        json_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
        if json_match:
            candidate = json_match.group(1).strip()
        else:
            brace_match = re.search(r"(\{.*\})", cleaned, re.DOTALL)
            candidate = brace_match.group(1).strip() if brace_match else cleaned

        try:
            parsed = json.loads(candidate)
            if not isinstance(parsed, dict):
                parsed = {"data": parsed}
        except json.JSONDecodeError:
            try:
                parsed = json.loads(cleaned)
                if not isinstance(parsed, dict):
                    parsed = {"data": parsed}
            except json.JSONDecodeError as err:
                logger.warning(
                    "JSON decode failed on LLM response, attempting fallback extraction.",
                )
                raise LLMProviderError(f"El modelo no retornó un JSON válido: {err}") from err
        return parsed

    async def stream_completion(
        self,
        prompt: str,
        system_prompt: str | None = None,
        model: str | None = None,
        provider: str | None = None,
        temperature: float = 0.3,
        **kwargs: Any,
    ) -> AsyncGenerator[str, None]:
        """Stream completion tokens asynchronously.

        Retries are only attempted before the first token is yielded.
        Once streaming has started, a mid-stream failure raises LLMProviderError
        immediately — retrying after partial output would produce duplicate content.
        """
        target_provider, raw_model = await self._resolve_target(provider, model)
        resolved_model = self._normalize_model_name(raw_model, target_provider)
        api_key = await self.resolve_api_key(target_provider)
        api_base: str | None = kwargs.pop("api_base", None)
        if api_base is None:
            api_base = self._resolve_api_base(target_provider)

        messages: list[dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        is_test = self.settings.environment == "test"
        wait_strategy = wait_none() if is_test else wait_random_exponential(min=1, max=8)
        attempts = 1 if is_test else self.settings.max_retries

        if api_base is not None:
            kwargs["api_base"] = api_base

        # Retry loop covers only the connection / first-token phase.
        response = None
        last_err: Exception | None = None
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(attempts),
            wait=wait_strategy,
            retry=retry_if_exception(_is_retryable_llm_error),
            reraise=False,
        ):
            with attempt:
                try:
                    response = await litellm.acompletion(
                        model=resolved_model,
                        messages=messages,
                        temperature=temperature,
                        api_key=api_key,
                        stream=True,
                        timeout=self.settings.timeout_seconds,
                        **kwargs,
                    )
                except Exception as err:
                    last_err = err
                    logger.warning(
                        "LLM stream connection failed, retrying.",
                        extra={"model": resolved_model, "error": str(err)},
                    )
                    raise

        if response is None:
            raise LLMProviderError(
                f"El proveedor LLM no pudo iniciar la conexión de streaming para el modelo '{resolved_model}'.",
                details={"model": resolved_model, "provider": target_provider},
            ) from last_err

        # Streaming phase — no retries after the first token.
        try:
            async for chunk in response:
                delta = chunk.choices[0].delta.content or ""
                if delta:
                    yield delta
        except Exception as err:
            logger.exception(
                "LLM stream interrupted after first token.",
                extra={"model": resolved_model, "error": str(err)},
            )
            raise LLMProviderError(
                f"Stream interrumpido en proveedor LLM para el modelo '{resolved_model}'.",
                details={"model": resolved_model, "provider": target_provider},
            ) from err
