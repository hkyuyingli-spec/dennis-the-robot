from __future__ import annotations

import json
import logging
import os
import random
from datetime import datetime, timezone
from time import monotonic
from typing import Callable

from groq import (
    APIConnectionError as GroqAPIConnectionError,
    APIStatusError as GroqAPIStatusError,
    APITimeoutError as GroqAPITimeoutError,
    Groq,
)
from openai import (
    APIConnectionError as OpenAIAPIConnectionError,
    APIStatusError as OpenAIAPIStatusError,
    APITimeoutError as OpenAIAPITimeoutError,
    OpenAI,
)


logger = logging.getLogger("nutribot.providers")
REQUEST_TIMEOUT_SECONDS = 30
DEFAULT_DATABYTE_BASE_URL = "https://ai.databyte.co.id/gateway/v1"
DEFAULT_DATABYTE_MODEL = "deepseek/deepseek-v4.1-flash-1017:cloudflare"
PROVIDERS = ("groq", "databyte")
RETRYABLE_STATUSES = {429, 500, 502, 503, 504}
NON_RETRYABLE_STATUSES = {400, 401, 403}
NETWORK_ERRORS = (
    GroqAPIConnectionError,
    GroqAPITimeoutError,
    OpenAIAPIConnectionError,
    OpenAIAPITimeoutError,
)
STATUS_ERRORS = (GroqAPIStatusError, OpenAIAPIStatusError)
PROVIDER_ERRORS = STATUS_ERRORS + NETWORK_ERRORS
QUOTA_MARKERS = (
    "quota",
    "insufficient_quota",
    "billing_hard_limit",
    "credits exhausted",
    "credit balance",
    "usage limit",
)


class ProviderConfigurationError(RuntimeError):
    """Raised when a configured provider cannot be initialized."""


class ProviderFallbackUnavailableError(RuntimeError):
    """Raised when a retryable primary failure cannot reach its fallback."""


def _read_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ProviderConfigurationError("Invalid provider configuration")


def _traffic_percent() -> float:
    configured = (os.getenv("AI_DATABYTE_TRAFFIC_PERCENT") or "").strip() or "0"
    try:
        percent = float(configured)
    except ValueError as error:
        raise ProviderConfigurationError("Invalid provider configuration") from error
    if not 0 <= percent <= 100:
        raise ProviderConfigurationError("Invalid provider configuration")
    return percent


def select_primary_provider() -> str:
    configured_primary = (os.getenv("AI_PRIMARY_PROVIDER") or "").strip().lower() or "groq"
    if configured_primary not in PROVIDERS:
        raise ProviderConfigurationError("Invalid provider configuration")

    percent = _traffic_percent()
    if configured_primary == "groq" and percent and random.random() * 100 < percent:
        return "databyte"
    return configured_primary


def _new_provider_client(provider: str):
    if provider == "groq":
        api_key = os.getenv("GROQ_API_KEY")
        if not api_key:
            raise ProviderConfigurationError("Provider credentials are not configured")
        return Groq(
            api_key=api_key,
            timeout=REQUEST_TIMEOUT_SECONDS,
            max_retries=0,
        )

    api_key = os.getenv("DATABYTE_API_KEY")
    base_url = (os.getenv("DATABYTE_BASE_URL") or "").strip()
    if not api_key:
        raise ProviderConfigurationError("Provider credentials are not configured")
    return OpenAI(
        api_key=api_key,
        base_url=base_url or DEFAULT_DATABYTE_BASE_URL,
        timeout=REQUEST_TIMEOUT_SECONDS,
        max_retries=0,
    )


def _status_code(error: Exception) -> int | None:
    status = getattr(error, "status_code", None)
    return status if isinstance(status, int) else None


def format_utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def _is_quota_error(error: Exception) -> bool:
    if _status_code(error) == 402:
        return True
    body = getattr(error, "body", None)
    try:
        searchable = json.dumps(body, ensure_ascii=True).lower()
    except (TypeError, ValueError):
        return False
    return any(marker in searchable for marker in QUOTA_MARKERS)


def _should_fallback(error: Exception) -> bool:
    status = _status_code(error)
    if status in NON_RETRYABLE_STATUSES:
        return False
    if isinstance(error, NETWORK_ERRORS):
        return True
    return status in RETRYABLE_STATUSES or _is_quota_error(error)


class ProviderRouter:
    """OpenAI-compatible completion facade with one primary and one fallback."""

    def __init__(
        self,
        primary_provider: str,
        fallback_enabled: bool = True,
        client_factory: Callable[[str], object] | None = None,
    ):
        if primary_provider not in PROVIDERS:
            raise ProviderConfigurationError("Invalid provider configuration")
        self.primary_provider = primary_provider
        self.fallback_enabled = fallback_enabled
        self.client_factory = client_factory or _new_provider_client
        self.clients = {}
        databyte_model = (os.getenv("DATABYTE_MODEL") or "").strip()
        self.models = {
            "groq": os.getenv("GROQ_MODEL", "openai/gpt-oss-20b"),
            "databyte": databyte_model or DEFAULT_DATABYTE_MODEL,
        }

    def _client(self, provider: str):
        if provider not in self.clients:
            self.clients[provider] = self.client_factory(provider)
        return self.clients[provider]

    @staticmethod
    def _usage_count(usage, *names: str) -> int | str:
        for name in names:
            value = usage.get(name) if isinstance(usage, dict) else getattr(usage, name, None)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                return value
        return "unavailable"

    def _log_telemetry(
        self,
        *,
        provider: str,
        model: str,
        status: int | str,
        latency_ms: int | str,
        usage=None,
        fallback: bool,
        critical: bool = False,
    ) -> None:
        if critical:
            level = logging.CRITICAL
        elif status in NON_RETRYABLE_STATUSES:
            level = logging.ERROR
        elif status == 200:
            level = logging.INFO
        else:
            level = logging.WARNING
        input_tokens = self._usage_count(usage, "prompt_tokens", "input_tokens")
        output_tokens = self._usage_count(usage, "completion_tokens", "output_tokens")
        token_usage = (
            f"input:{input_tokens},output:{output_tokens}"
            if input_tokens != "unavailable" or output_tokens != "unavailable"
            else "unavailable"
        )
        logger.log(
            level,
            "timestamp=%s provider=%s model=%s status=%s latency_ms=%s "
            "ttft_ms=unavailable fallback=%s token_usage=%s",
            format_utc_timestamp(),
            provider,
            model or "unavailable",
            status,
            latency_ms,
            str(fallback).lower(),
            token_usage,
        )

    def _attempt(self, provider: str, options: dict, fallback: bool):
        model = self.models[provider]
        started = monotonic()
        try:
            if not model:
                raise ProviderConfigurationError("Provider model is not configured")
            request_options = dict(options)
            request_options["model"] = model
            response = self._client(provider).chat.completions.create(**request_options)
        except ProviderConfigurationError:
            self._log_telemetry(
                provider=provider,
                model=model,
                status="unavailable",
                latency_ms=round((monotonic() - started) * 1000),
                fallback=fallback,
            )
            raise
        except PROVIDER_ERRORS as error:
            status = _status_code(error)
            self._log_telemetry(
                provider=provider,
                model=model,
                status=status if status is not None else "unavailable",
                latency_ms=round((monotonic() - started) * 1000),
                fallback=fallback,
                critical=provider == "databyte" and status == 402,
            )
            raise
        usage = getattr(response, "usage", None)
        self._log_telemetry(
            provider=provider,
            model=model,
            status=200,
            latency_ms=round((monotonic() - started) * 1000),
            usage=usage,
            fallback=fallback,
        )
        return response

    def _create_completion(self, **options):
        primary = self.primary_provider
        try:
            return self._attempt(primary, options, fallback=False)
        except PROVIDER_ERRORS as error:
            alternate = "databyte" if primary == "groq" else "groq"
            if not self.fallback_enabled or not _should_fallback(error):
                raise

            self._log_telemetry(
                provider=alternate,
                model=self.models[alternate],
                status="unavailable",
                latency_ms="unavailable",
                fallback=True,
            )
            try:
                return self._attempt(alternate, options, fallback=True)
            except ProviderConfigurationError as fallback_error:
                raise ProviderFallbackUnavailableError(
                    "AI fallback provider is unavailable"
                ) from fallback_error

    @property
    def chat(self):
        return _ChatNamespace(self)


class _ChatNamespace:
    def __init__(self, router: ProviderRouter):
        self.completions = _CompletionsNamespace(router)


class _CompletionsNamespace:
    def __init__(self, router: ProviderRouter):
        self.create = router._create_completion


def build_provider_router() -> ProviderRouter:
    primary = select_primary_provider()
    fallback_enabled = _read_bool("AI_FALLBACK_ENABLED", True)
    return ProviderRouter(primary, fallback_enabled=fallback_enabled)
