import re
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from httpx import Request, Response
from groq import APIConnectionError as GroqAPIConnectionError
from openai import APIConnectionError, APIStatusError, APITimeoutError

from backend import providers
from backend.main import app
from backend.providers import (
    ProviderConfigurationError,
    ProviderRouter,
    select_primary_provider,
)
from scripts import test_databyte


@pytest.fixture(autouse=True)
def configured_databyte_model(monkeypatch):
    monkeypatch.setenv("DATABYTE_MODEL", "your_databyte_model")
    monkeypatch.setenv("GROQ_MODEL_FALLBACK", providers.DEFAULT_GROQ_FALLBACK_MODEL)


def api_error(status: int, body=None) -> APIStatusError:
    response = Response(
        status,
        request=Request("POST", "https://provider.example/v1/chat/completions"),
    )
    return APIStatusError("provider error", response=response, body=body)


def provider_client(create):
    return SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=create),
        ),
    )


def assert_utc_timestamp(text):
    match = re.search(r"timestamp=(\S+)", text)
    assert match
    timestamp = datetime.fromisoformat(match.group(1).replace("Z", "+00:00"))
    assert timestamp.tzinfo == timezone.utc


def test_primary_success_uses_configured_provider_model(monkeypatch):
    monkeypatch.setenv("GROQ_MODEL", "groq-model")
    groq_create = Mock(return_value="answer")
    databyte_create = Mock()
    clients = {
        "groq": provider_client(groq_create),
        "databyte": provider_client(databyte_create),
    }
    router = ProviderRouter("groq", client_factory=clients.__getitem__)

    result = router.chat.completions.create(
        model="orchestrator-model",
        messages=[{"role": "user", "content": "question"}],
    )

    assert result == "answer"
    assert groq_create.call_args.kwargs["model"] == "groq-model"
    databyte_create.assert_not_called()


def test_groq_fallback_model_is_tried_before_databyte(monkeypatch):
    monkeypatch.setenv("GROQ_MODEL", "groq-main-model")
    monkeypatch.setenv("GROQ_MODEL_FALLBACK", "groq-backup-model")
    groq_create = Mock(side_effect=[api_error(404), "groq backup answer"])
    databyte_create = Mock()
    clients = {
        "groq": provider_client(groq_create),
        "databyte": provider_client(databyte_create),
    }
    router = ProviderRouter("groq", client_factory=clients.__getitem__)

    result = router.chat.completions.create(model="ignored", messages=[])

    assert result == "groq backup answer"
    assert [call.kwargs["model"] for call in groq_create.call_args_list] == [
        "groq-main-model",
        "groq-backup-model",
    ]
    databyte_create.assert_not_called()


def test_groq_fallback_model_failure_then_uses_databyte(monkeypatch):
    monkeypatch.setenv("GROQ_MODEL", "groq-main-model")
    monkeypatch.setenv("GROQ_MODEL_FALLBACK", "groq-backup-model")
    groq_create = Mock(side_effect=[api_error(429), api_error(503)])
    databyte_create = Mock(return_value="Databyte answer")
    clients = {
        "groq": provider_client(groq_create),
        "databyte": provider_client(databyte_create),
    }
    router = ProviderRouter("groq", client_factory=clients.__getitem__)

    result = router.chat.completions.create(model="ignored", messages=[])

    assert result == "Databyte answer"
    assert [call.kwargs["model"] for call in groq_create.call_args_list] == [
        "groq-main-model",
        "groq-backup-model",
    ]
    assert databyte_create.call_args.kwargs["model"] == "your_databyte_model"


def test_groq_model_fallback_is_skipped_when_same_as_primary(monkeypatch):
    monkeypatch.setenv("GROQ_MODEL", "same-model")
    monkeypatch.setenv("GROQ_MODEL_FALLBACK", "same-model")
    groq_create = Mock(side_effect=api_error(429))
    databyte_create = Mock(return_value="Databyte answer")
    clients = {
        "groq": provider_client(groq_create),
        "databyte": provider_client(databyte_create),
    }
    router = ProviderRouter("groq", client_factory=clients.__getitem__)

    assert router.chat.completions.create(model="ignored", messages=[]) == "Databyte answer"
    groq_create.assert_called_once()
    databyte_create.assert_called_once()


def test_groq_model_fallback_defaults_to_legacy_model(monkeypatch):
    monkeypatch.delenv("GROQ_MODEL_FALLBACK", raising=False)

    router = ProviderRouter("groq", client_factory=lambda _provider: object())

    assert router.models["groq_fallback"] == "qwen/qwen3.8-27b"


def test_success_telemetry_includes_model_latency_ttft_and_usage(caplog):
    caplog.set_level("INFO", logger="nutribot.providers")
    response = SimpleNamespace(
        usage=SimpleNamespace(prompt_tokens=12, completion_tokens=4)
    )
    groq_create = Mock(return_value=response)
    router = ProviderRouter(
        "groq",
        client_factory=lambda _provider: provider_client(groq_create),
    )

    router.chat.completions.create(
        model="ignored",
        messages=[{"role": "user", "content": "sensitive user content"}],
    )

    log = caplog.text
    assert_utc_timestamp(log)
    assert "provider=groq" in log
    assert "model=openai/gpt-oss-20b" in log
    assert "status=200" in log
    assert "latency_ms=" in log
    assert "ttft_ms=unavailable" in log
    assert "token_usage=input:12,output:4" in log
    assert "fallback=false" in log
    assert "category=" not in log
    assert "sensitive user content" not in log


@pytest.mark.parametrize("configured_value", [None, "", "   "])
def test_databyte_url_and_model_defaults_apply_to_unset_or_empty_values(
    monkeypatch, configured_value
):
    if configured_value is None:
        monkeypatch.delenv("DATABYTE_BASE_URL", raising=False)
        monkeypatch.delenv("DATABYTE_MODEL", raising=False)
    else:
        monkeypatch.setenv("DATABYTE_BASE_URL", configured_value)
        monkeypatch.setenv("DATABYTE_MODEL", configured_value)
    monkeypatch.setenv("DATABYTE_API_KEY", "not-logged")
    seen = {}
    monkeypatch.setattr(
        providers,
        "OpenAI",
        lambda **options: seen.update(options) or object(),
    )

    router = ProviderRouter("databyte", client_factory=lambda _provider: object())
    providers._new_provider_client("databyte")

    assert router.models["databyte"] == providers.DEFAULT_DATABYTE_MODEL
    assert seen["base_url"] == providers.DEFAULT_DATABYTE_BASE_URL


@pytest.mark.parametrize("blank_value", ["", "   "])
def test_blank_ai_settings_use_defaults(monkeypatch, blank_value):
    monkeypatch.setenv("AI_PRIMARY_PROVIDER", blank_value)
    monkeypatch.setenv("AI_FALLBACK_ENABLED", blank_value)
    monkeypatch.setenv("AI_DATABYTE_TRAFFIC_PERCENT", blank_value)

    router = providers.build_provider_router()

    assert router.primary_provider == "groq"
    assert router.fallback_enabled is True
    assert providers._traffic_percent() == 0


def test_manual_databyte_script_defaults_url_and_model(monkeypatch, capsys):
    monkeypatch.setenv("DATABYTE_API_KEY", "do-not-print")
    monkeypatch.setenv("DATABYTE_BASE_URL", "")
    monkeypatch.setenv("DATABYTE_MODEL", "")
    request_options = {}
    chunk = SimpleNamespace(
        choices=[SimpleNamespace(delta=SimpleNamespace(content="hello"))]
    )
    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=lambda **options: request_options.update(options) or [chunk]
            )
        ),
        close=Mock(),
    )
    client_options = {}
    monkeypatch.setattr(
        test_databyte,
        "OpenAI",
        lambda **options: client_options.update(options) or client,
    )

    test_databyte.main()

    assert client_options["base_url"] == providers.DEFAULT_DATABYTE_BASE_URL
    assert request_options["model"] == providers.DEFAULT_DATABYTE_MODEL
    assert request_options["stream"] is True
    output = capsys.readouterr().out
    assert "provider=databyte" in output
    assert f"model={providers.DEFAULT_DATABYTE_MODEL}" in output
    assert "latency_ms=" in output
    assert "ttft_ms=" in output
    assert "do-not-print" not in output


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_retryable_status_falls_back_once_to_other_provider(status, caplog):
    caplog.set_level("INFO", logger="nutribot.providers")
    groq_create = Mock(side_effect=api_error(status))
    databyte_create = Mock(return_value="fallback answer")
    clients = {
        "groq": provider_client(groq_create),
        "databyte": provider_client(databyte_create),
    }
    router = ProviderRouter("groq", client_factory=clients.__getitem__)

    assert router.chat.completions.create(model="ignored", messages=[]) == "fallback answer"
    assert groq_create.call_count == 2
    assert [call.kwargs["model"] for call in groq_create.call_args_list] == [
        router.models["groq"],
        router.models["groq_fallback"],
    ]
    databyte_create.assert_called_once()
    assert databyte_create.call_args.kwargs["model"] == "your_databyte_model"
    assert "provider=groq" in caplog.text
    assert "provider=databyte" in caplog.text
    assert f"status={status}" in caplog.text
    assert "status=200" in caplog.text
    assert "latency_ms=" in caplog.text
    assert "ttft_ms=unavailable" in caplog.text
    assert "token_usage=" in caplog.text
    assert "fallback=true" in caplog.text
    assert "category=" not in caplog.text
    assert_utc_timestamp(caplog.text)


def test_timeout_falls_back_once_to_other_provider():
    timeout = APITimeoutError(
        Request("POST", "https://provider.example/v1/chat/completions")
    )
    groq_create = Mock(side_effect=timeout)
    databyte_create = Mock(return_value="fallback answer")
    clients = {
        "groq": provider_client(groq_create),
        "databyte": provider_client(databyte_create),
    }
    router = ProviderRouter("groq", client_factory=clients.__getitem__)

    assert router.chat.completions.create(model="ignored", messages=[]) == "fallback answer"
    assert groq_create.call_count == 2
    databyte_create.assert_called_once()


def test_network_failure_falls_back_once_to_other_provider():
    connection_error = APIConnectionError(
        message="provider unavailable",
        request=Request("POST", "https://provider.example/v1/chat/completions"),
    )
    groq_create = Mock(side_effect=connection_error)
    databyte_create = Mock(return_value="fallback answer")
    clients = {
        "groq": provider_client(groq_create),
        "databyte": provider_client(databyte_create),
    }
    router = ProviderRouter("groq", client_factory=clients.__getitem__)

    assert router.chat.completions.create(model="ignored", messages=[]) == "fallback answer"
    assert groq_create.call_count == 2
    databyte_create.assert_called_once()


@pytest.mark.parametrize("status", [400, 401, 403])
def test_non_retryable_statuses_do_not_fall_back(status):
    groq_create = Mock(side_effect=api_error(status))
    databyte_create = Mock()
    clients = {
        "groq": provider_client(groq_create),
        "databyte": provider_client(databyte_create),
    }
    router = ProviderRouter("groq", client_factory=clients.__getitem__)

    with pytest.raises(APIStatusError):
        router.chat.completions.create(model="ignored", messages=[])

    groq_create.assert_called_once()
    databyte_create.assert_not_called()


def test_groq_404_tries_different_fallback_model(monkeypatch):
    monkeypatch.setenv("GROQ_MODEL", "groq-main-model")
    monkeypatch.setenv("GROQ_MODEL_FALLBACK", "groq-backup-model")
    groq_create = Mock(side_effect=[api_error(404), "backup answer"])
    clients = {
        "groq": provider_client(groq_create),
        "databyte": provider_client(Mock()),
    }
    router = ProviderRouter("groq", client_factory=clients.__getitem__)

    assert router.chat.completions.create(model="ignored", messages=[]) == "backup answer"
    assert [call.kwargs["model"] for call in groq_create.call_args_list] == [
        "groq-main-model",
        "groq-backup-model",
    ]


@pytest.mark.parametrize("status", [400, 401, 403])
def test_configuration_errors_log_only_sanitized_telemetry(status, caplog):
    error = api_error(
        status,
        {"error": {"message": "provider-secret-detail", "key": "private-token"}},
    )
    groq_create = Mock(side_effect=error)
    router = ProviderRouter(
        "groq",
        client_factory=lambda _provider: provider_client(groq_create),
    )

    with pytest.raises(APIStatusError):
        router.chat.completions.create(model="ignored", messages=[])

    log = caplog.text
    assert "provider=groq" in log
    assert "model=openai/gpt-oss-20b" in log
    assert f"status={status}" in log
    assert_utc_timestamp(log)
    assert "latency_ms=" in log
    assert "ttft_ms=unavailable" in log
    assert "token_usage=unavailable" in log
    assert "fallback=false" in log
    assert "category=" not in log
    assert "provider-secret-detail" not in log
    assert "private-token" not in log


def test_databyte_402_is_critical_and_quota_error_falls_back(caplog):
    databyte_create = Mock(
        side_effect=api_error(
            402,
            {"error": {"message": "payment required", "key": "must-not-be-logged"}},
        )
    )
    groq_create = Mock(return_value="fallback answer")
    clients = {
        "groq": provider_client(groq_create),
        "databyte": provider_client(databyte_create),
    }
    router = ProviderRouter("databyte", client_factory=clients.__getitem__)

    assert router.chat.completions.create(model="ignored", messages=[]) == "fallback answer"
    assert "CRITICAL" in caplog.text
    assert "provider=databyte model=your_databyte_model status=402" in caplog.text
    assert "must-not-be-logged" not in caplog.text


def test_databyte_traffic_rollout_selects_primary_per_request(monkeypatch):
    monkeypatch.setenv("AI_PRIMARY_PROVIDER", "groq")
    monkeypatch.setenv("AI_DATABYTE_TRAFFIC_PERCENT", "25")
    monkeypatch.setattr("backend.providers.random.random", lambda: 0.1)
    assert select_primary_provider() == "databyte"

    monkeypatch.setattr("backend.providers.random.random", lambda: 0.5)
    assert select_primary_provider() == "groq"


def test_sdk_clients_use_30_second_timeout_and_disable_retries(monkeypatch):
    seen = {}

    def fake_groq(**options):
        seen["groq"] = options
        return object()

    def fake_openai(**options):
        seen["databyte"] = options
        return object()

    monkeypatch.setenv("GROQ_API_KEY", "not-logged")
    monkeypatch.setenv("DATABYTE_API_KEY", "also-not-logged")
    monkeypatch.setenv("DATABYTE_BASE_URL", "https://provider.example/v1")
    monkeypatch.setattr(providers, "Groq", fake_groq)
    monkeypatch.setattr(providers, "OpenAI", fake_openai)

    providers._new_provider_client("groq")
    providers._new_provider_client("databyte")

    assert seen["groq"]["timeout"] == 30
    assert seen["groq"]["max_retries"] == 0
    assert seen["databyte"]["timeout"] == 30
    assert seen["databyte"]["max_retries"] == 0
    assert seen["databyte"]["base_url"] == "https://provider.example/v1"


def test_both_provider_failures_return_generic_mobile_error(monkeypatch, caplog):
    groq_create = Mock(
        side_effect=api_error(
            500,
            {"error": {"message": "user payload", "key": "private-token"}},
        )
    )
    databyte_create = Mock(
        side_effect=api_error(
            503,
            {"error": {"message": "provider details", "key": "private-token"}},
        )
    )
    clients = {
        "groq": provider_client(groq_create),
        "databyte": provider_client(databyte_create),
    }
    router = ProviderRouter("groq", client_factory=clients.__getitem__)
    monkeypatch.setattr(
        "backend.main._get_ai_client",
        lambda: router,
    )

    def invoke_provider(**options):
        client = options["wrap_client"](options["get_client"](), "en")
        client.chat.completions.create(
            model="ignored",
            messages=[{"role": "user", "content": "user payload"}],
        )

    monkeypatch.setattr("backend.main.answer_chat", invoke_provider)
    response = TestClient(app).post(
        "/api/v1/chat",
        json={"messages": [{"role": "user", "content": "user payload"}]},
    )

    assert response.status_code == 502
    assert response.json() == {
        "detail": "The assistant could not complete this request. Please try again."
    }
    assert "user payload" not in caplog.text
    assert "private-token" not in caplog.text
    assert "provider details" not in caplog.text
    assert "provider=groq" in caplog.text
    assert "provider=databyte" in caplog.text
    assert "status=500" in caplog.text
    assert "status=503" in caplog.text
    assert "provider=unavailable" in caplog.text
    assert "model=unavailable" in caplog.text
    assert "latency_ms=unavailable" in caplog.text
    assert "ttft_ms=unavailable" in caplog.text
    assert "token_usage=unavailable" in caplog.text
    assert "fallback=false" in caplog.text
    assert "fallback=true" in caplog.text
    assert "category=" not in caplog.text
    assert_utc_timestamp(caplog.text)
    assert any(record.levelname == "ERROR" for record in caplog.records)
    assert groq_create.call_count == 2
    assert [call.kwargs["model"] for call in groq_create.call_args_list] == [
        router.models["groq"],
        router.models["groq_fallback"],
    ]
    assert databyte_create.call_count == 1


def test_unconfigured_fallback_after_primary_network_failure_returns_generic_502(
    monkeypatch,
):
    def client_factory(provider):
        if provider == "groq":
            def unavailable(**_options):
                raise GroqAPIConnectionError(
                    message="private network detail",
                    request=Request("POST", "https://provider.example/v1/chat/completions"),
                )

            return provider_client(unavailable)
        raise ProviderConfigurationError("Databyte credentials are unavailable")

    router = ProviderRouter("groq", client_factory=client_factory)
    monkeypatch.setattr("backend.main._get_ai_client", lambda: router)

    def invoke_provider(**options):
        wrapped = options["wrap_client"](options["get_client"](), "en")
        wrapped.chat.completions.create(
            model="ignored",
            messages=[{"role": "user", "content": "harmless question"}],
        )

    monkeypatch.setattr("backend.main.answer_chat", invoke_provider)
    response = TestClient(app).post(
        "/api/v1/chat",
        json={
            "language": "en",
            "messages": [{"role": "user", "content": "harmless question"}],
        },
    )

    assert response.status_code == 502
    assert response.json() == {
        "detail": "The assistant could not complete this request. Please try again."
    }
    response_text = response.text.lower()
    assert "groq" not in response_text
    assert "databyte" not in response_text
    assert "private network detail" not in response_text
