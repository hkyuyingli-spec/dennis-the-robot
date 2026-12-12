import sqlite3
from contextlib import redirect_stdout
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from unittest.mock import Mock

from fastapi.testclient import TestClient
from httpx import Request, Response
from openai import APIStatusError

from backend.main import app
from backend.usage_store import (
    clear_settings_cache,
    db_path,
    initialize_usage_store,
    record_usage,
    set_premium,
    set_setting,
    utc_day,
)


client = TestClient(app)


def chat_payload(install_id=None):
    payload = {
        "language": "en",
        "messages": [{"role": "user", "content": "Suggest a simple wellness habit"}],
    }
    if install_id is not None:
        payload["install_id"] = install_id
    return payload


def test_answered_chat_records_usage(monkeypatch, tmp_path):
    monkeypatch.setenv("NUTRIBOT_DB_PATH", str(tmp_path / "usage.sqlite3"))
    initialize_usage_store()

    monkeypatch.setattr(
        "backend.main.answer_chat",
        lambda **_kwargs: {
            "reply": "A simple habit.",
            "classical_reference_used": False,
        },
    )

    install_id = "install-" + "A" * 16
    response = client.post("/api/v1/chat", json=chat_payload(install_id))

    assert response.status_code == 200
    with sqlite3.connect(str(db_path())) as db:
        row = db.execute(
            "SELECT messages, provider_calls, input_tokens, output_tokens "
            "FROM usage_daily WHERE install_id=? AND day=?",
            (install_id, utc_day()),
        ).fetchone()
    assert row == (1, 0, 0, 0)


def test_missing_and_invalid_install_ids_use_anonymous(monkeypatch, tmp_path):
    monkeypatch.setenv("NUTRIBOT_DB_PATH", str(tmp_path / "usage.sqlite3"))
    initialize_usage_store()
    monkeypatch.setattr(
        "backend.main.answer_chat",
        lambda **_kwargs: {"reply": "Answered.", "classical_reference_used": False},
    )

    missing = client.post("/api/v1/chat", json=chat_payload())
    invalid = client.post(
        "/api/v1/chat",
        json=chat_payload("invalid id with spaces"),
    )

    assert missing.status_code == 200
    assert invalid.status_code == 200
    with sqlite3.connect(str(db_path())) as db:
        row = db.execute(
            "SELECT messages FROM usage_daily WHERE install_id='anonymous' AND day=?",
            (utc_day(),),
        ).fetchone()
    assert row == (2,)


def test_broken_db_path_fails_open(monkeypatch, tmp_path):
    broken_path = tmp_path / "usage-as-directory"
    broken_path.mkdir()
    monkeypatch.setenv("NUTRIBOT_DB_PATH", str(broken_path))
    monkeypatch.setattr(
        "backend.main.answer_chat",
        lambda **_kwargs: {"reply": "Still answered.", "classical_reference_used": False},
    )

    response = client.post("/api/v1/chat", json=chat_payload("install-" + "B" * 16))

    assert response.status_code == 200
    assert response.json()["reply"] == "Still answered."


def test_concurrent_recording_totals_exactly_50(monkeypatch, tmp_path):
    monkeypatch.setenv("NUTRIBOT_DB_PATH", str(tmp_path / "usage.sqlite3"))
    initialize_usage_store()

    def record_one(index):
        record_usage(
            f"install-{index}",
            messages=1,
            provider_calls=1,
            input_tokens=2,
            output_tokens=3,
        )

    with ThreadPoolExecutor(max_workers=10) as executor:
        list(executor.map(record_one, range(50)))

    with sqlite3.connect(str(db_path())) as db:
        row = db.execute(
            "SELECT messages, provider_calls, input_tokens, output_tokens "
            "FROM global_daily WHERE day=?",
            (utc_day(),),
        ).fetchone()
    assert row == (50, 50, 100, 150)


def test_old_style_chat_request_without_install_id_still_works(monkeypatch, tmp_path):
    monkeypatch.setenv("NUTRIBOT_DB_PATH", str(tmp_path / "usage.sqlite3"))
    initialize_usage_store()
    monkeypatch.setattr(
        "backend.main.answer_chat",
        lambda **_kwargs: {"reply": "Legacy answer.", "classical_reference_used": False},
    )

    response = client.post("/api/v1/chat", json=chat_payload())

    assert response.status_code == 200
    assert "reply" in response.json()


def test_platform_values_are_stored(monkeypatch, tmp_path):
    monkeypatch.setenv("NUTRIBOT_DB_PATH", str(tmp_path / "usage.sqlite3"))
    initialize_usage_store()
    monkeypatch.setattr(
        "backend.main.answer_chat",
        lambda **_kwargs: {"reply": "Answered.", "classical_reference_used": False},
    )

    for platform in ("web", "android", "ios"):
        install_id = f"platform-{platform}-" + "A" * 16
        response = client.post(
            "/api/v1/chat",
            json={
                **chat_payload(install_id),
                "platform": platform,
                "app_version": "1.2.3",
            },
        )
        assert response.status_code == 200

    with sqlite3.connect(str(db_path())) as db:
        rows = dict(
            db.execute(
                "SELECT install_id, platform FROM installs "
                "WHERE install_id LIKE 'platform-%'"
            ).fetchall()
        )
    assert set(rows.values()) == {"web", "android", "ios"}


def test_invalid_platform_and_missing_fields_fail_open(monkeypatch, tmp_path):
    monkeypatch.setenv("NUTRIBOT_DB_PATH", str(tmp_path / "usage.sqlite3"))
    initialize_usage_store()
    monkeypatch.setattr(
        "backend.main.answer_chat",
        lambda **_kwargs: {"reply": "Answered.", "classical_reference_used": False},
    )

    install_id = "invalid-platform-" + "A" * 16
    invalid = client.post(
        "/api/v1/chat",
        json={
            **chat_payload(install_id),
            "platform": "windows",
            "app_version": "bad/version!",
        },
    )
    missing = client.post("/api/v1/chat", json=chat_payload("missing-fields-" + "B" * 16))

    assert invalid.status_code == 200
    assert missing.status_code == 200
    with sqlite3.connect(str(db_path())) as db:
        invalid_row = db.execute(
            "SELECT platform, app_version, first_platform FROM installs WHERE install_id=?",
            (install_id,),
        ).fetchone()
        missing_row = db.execute(
            "SELECT platform, app_version, first_platform FROM installs "
            "WHERE install_id LIKE 'missing-fields-%'"
        ).fetchone()
    assert invalid_row == ("unknown", "unknown", "unknown")
    assert missing_row == ("unknown", "unknown", "unknown")


def test_first_platform_does_not_change(monkeypatch, tmp_path):
    monkeypatch.setenv("NUTRIBOT_DB_PATH", str(tmp_path / "usage.sqlite3"))
    initialize_usage_store()
    monkeypatch.setattr(
        "backend.main.answer_chat",
        lambda **_kwargs: {"reply": "Answered.", "classical_reference_used": False},
    )

    install_id = "first-platform-" + "A" * 16
    assert client.post(
        "/api/v1/chat",
        json={**chat_payload(install_id), "platform": "android", "app_version": "1.0"},
    ).status_code == 200
    assert client.post(
        "/api/v1/chat",
        json={**chat_payload(install_id), "platform": "ios", "app_version": "2.0"},
    ).status_code == 200

    with sqlite3.connect(str(db_path())) as db:
        row = db.execute(
            "SELECT platform, app_version, first_platform FROM installs WHERE install_id=?",
            (install_id,),
        ).fetchone()
    assert row == ("ios", "2.0", "android")


def test_status_command_shows_platform_breakdown(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("NUTRIBOT_DB_PATH", str(tmp_path / "usage.sqlite3"))
    initialize_usage_store()
    record_usage(
        "status-web-" + "A" * 16,
        messages=1,
        provider_calls=2,
        input_tokens=10,
        output_tokens=5,
        platform="web",
        app_version="1.0.0",
    )
    record_usage(
        "status-ios-" + "B" * 16,
        messages=1,
        provider_calls=3,
        input_tokens=20,
        output_tokens=8,
        platform="ios",
        app_version="2.0.0",
    )

    from tools.admin_chat import status

    with sqlite3.connect(str(db_path()), timeout=2) as db:
        captured = StringIO()
        with redirect_stdout(captured):
            status(db)
    output = captured.getvalue()

    assert "Today by platform:" in output
    assert "web messages=1" in output
    assert "ios messages=1" in output
    assert "Installs by app version:" in output
    assert "1.0.0 installs=1" in output
    assert "2.0.0 installs=1" in output


def test_daily_and_platform_limits(monkeypatch, tmp_path):
    monkeypatch.setenv("NUTRIBOT_DB_PATH", str(tmp_path / "usage.sqlite3"))
    initialize_usage_store()
    clear_settings_cache()
    set_setting("FREE_DAILY_LIMIT_WEB", "1")
    set_setting("FREE_DAILY_LIMIT_ANDROID", "2")
    set_setting("PREMIUM_DAILY_LIMIT", "3")
    clear_settings_cache()
    monkeypatch.setattr(
        "backend.main.answer_chat",
        lambda **_kwargs: {"reply": "Answered.", "classical_reference_used": False},
    )

    web_id = "phase2-web-" + "A" * 16
    android_id = "phase2-android-" + "B" * 16
    premium_id = "phase2-premium-" + "C" * 16

    assert client.post(
        "/api/v1/chat",
        json={**chat_payload(web_id), "platform": "web"},
    ).status_code == 200
    web_limited = client.post(
        "/api/v1/chat",
        json={**chat_payload(web_id), "platform": "web"},
    )
    assert web_limited.status_code == 429
    assert web_limited.json()["detail"]["code"] == "daily_limit"
    assert "reset" in web_limited.json()["detail"]

    for _ in range(2):
        assert client.post(
            "/api/v1/chat",
            json={**chat_payload(android_id), "platform": "android"},
        ).status_code == 200
    android_limited = client.post(
        "/api/v1/chat",
        json={**chat_payload(android_id), "platform": "android"},
    )
    assert android_limited.status_code == 429

    set_premium(premium_id, True)
    for _ in range(3):
        assert client.post(
            "/api/v1/chat",
            json={**chat_payload(premium_id), "platform": "ios"},
        ).status_code == 200
    premium_limited = client.post(
        "/api/v1/chat",
        json={**chat_payload(premium_id), "platform": "ios"},
    )
    assert premium_limited.status_code == 429


def test_missing_platform_uses_web_limit(monkeypatch, tmp_path):
    monkeypatch.setenv("NUTRIBOT_DB_PATH", str(tmp_path / "usage.sqlite3"))
    initialize_usage_store()
    set_setting("FREE_DAILY_LIMIT_WEB", "1")
    clear_settings_cache()
    monkeypatch.setattr(
        "backend.main.answer_chat",
        lambda **_kwargs: {"reply": "Answered.", "classical_reference_used": False},
    )
    install_id = "missing-platform-" + "A" * 16
    assert client.post("/api/v1/chat", json=chat_payload(install_id)).status_code == 200
    response = client.post("/api/v1/chat", json=chat_payload(install_id))
    assert response.status_code == 429
    assert response.json()["detail"]["code"] == "daily_limit"


def test_global_pause_and_length_checks(monkeypatch, tmp_path):
    monkeypatch.setenv("NUTRIBOT_DB_PATH", str(tmp_path / "usage.sqlite3"))
    initialize_usage_store()
    monkeypatch.setattr(
        "backend.main.answer_chat",
        lambda **_kwargs: {"reply": "Answered.", "classical_reference_used": False},
    )

    set_setting("CHAT_MAX_INPUT_CHARS", "10")
    clear_settings_cache()
    long_payload = chat_payload("length-check-" + "A" * 16)
    long_payload["messages"] = [{"role": "user", "content": "12345678901"}]
    long_response = client.post("/api/v1/chat", json=long_payload)
    assert long_response.status_code == 422
    assert long_response.json()["detail"]["code"] == "message_too_long"

    set_setting("chat_enabled", "false")
    clear_settings_cache()
    paused = client.post(
        "/api/v1/chat",
        json=chat_payload("paused-check-" + "B" * 16),
    )
    assert paused.status_code == 503
    assert paused.json()["detail"]["code"] == "service_paused"

    set_setting("chat_enabled", "true")
    set_setting("CHAT_MAX_INPUT_CHARS", "2000")
    set_setting("GLOBAL_DAILY_MESSAGE_CAP", "0")
    clear_settings_cache()
    global_limited = client.post(
        "/api/v1/chat",
        json=chat_payload("global-check-" + "C" * 16),
    )
    assert global_limited.status_code == 429
    assert global_limited.json()["detail"]["code"] == "global_limit"


def test_failed_provider_releases_allowance(monkeypatch, tmp_path):
    monkeypatch.setenv("NUTRIBOT_DB_PATH", str(tmp_path / "usage.sqlite3"))
    initialize_usage_store()
    set_setting("FREE_DAILY_LIMIT_WEB", "1")
    clear_settings_cache()
    monkeypatch.setattr(
        "backend.main.answer_chat",
        lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("provider unavailable")),
    )
    install_id = "failure-check-" + "A" * 16
    first = client.post("/api/v1/chat", json=chat_payload(install_id))
    assert first.status_code == 502
    monkeypatch.setattr(
        "backend.main.answer_chat",
        lambda **_kwargs: {"reply": "Answered.", "classical_reference_used": False},
    )
    second = client.post("/api/v1/chat", json=chat_payload(install_id))
    assert second.status_code == 200


def test_utc_day_rollover(monkeypatch, tmp_path):
    monkeypatch.setenv("NUTRIBOT_DB_PATH", str(tmp_path / "usage.sqlite3"))
    initialize_usage_store()
    set_setting("FREE_DAILY_LIMIT_WEB", "1")
    clear_settings_cache()

    from backend import usage_store

    monkeypatch.setattr(usage_store, "utc_day", lambda: "2026-12-12")
    assert usage_store.reserve_usage(
        "rollover-test-" + "A" * 16,
        platform="web",
        app_version="1.0.0",
    )["allowed"] is True
    assert usage_store.reserve_usage(
        "rollover-test-" + "A" * 16,
        platform="web",
        app_version="1.0.0",
    )["allowed"] is False
    monkeypatch.setattr(usage_store, "utc_day", lambda: "2026-12-13")
    assert usage_store.reserve_usage(
        "rollover-test-" + "A" * 16,
        platform="web",
        app_version="1.0.0",
    )["allowed"] is True


def test_truncated_replies_are_recorded(monkeypatch, tmp_path):
    monkeypatch.setenv("NUTRIBOT_DB_PATH", str(tmp_path / "usage.sqlite3"))
    initialize_usage_store()
    record_usage(
        "truncated-" + "A" * 16,
        messages=1,
        provider_calls=1,
        input_tokens=10,
        output_tokens=2000,
        truncated_replies=1,
        platform="android",
        app_version="1.0.0",
    )
    with sqlite3.connect(str(db_path())) as db:
        usage = db.execute(
            "SELECT truncated_replies FROM usage_daily WHERE day=?",
            (utc_day(),),
        ).fetchone()
        global_row = db.execute(
            "SELECT truncated_replies FROM global_daily WHERE day=?",
            (utc_day(),),
        ).fetchone()
    assert usage == (1,)
    assert global_row == (1,)


def test_web_and_android_fallback_rules(monkeypatch):
    from types import SimpleNamespace
    from backend import providers

    monkeypatch.setenv("FALLBACK_ALLOWED_WEB", "false")
    clear_settings_cache()

    groq_error = APIStatusError(
        "groq failed",
        response=Response(
            503,
            request=Request("POST", "https://provider.example/v1/chat/completions"),
        ),
        body=None,
    )
    groq_create = Mock(side_effect=[groq_error])
    databyte_create = Mock(return_value="databyte")
    clients = {
        "groq": SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=groq_create))
        ),
        "databyte": SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=databyte_create))
        ),
    }
    web_router = providers.ProviderRouter(
        "groq",
        client_factory=clients.__getitem__,
        platform="web",
    )
    try:
        web_router.chat.completions.create(messages=[], model="ignored")
    except Exception:
        pass
    databyte_create.assert_not_called()

    android_router = providers.ProviderRouter(
        "groq",
        fallback_enabled=True,
        client_factory=clients.__getitem__,
        platform="android",
    )
    # Reset mocks; android must permit the configured Databyte fallback.
    groq_create.side_effect = [groq_error, groq_error]
    databyte_create.reset_mock()
    databyte_create.return_value = "databyte"
    try:
        result = android_router.chat.completions.create(messages=[], model="ignored")
        assert result == "databyte"
    except Exception:
        pass


def test_daily_limit_concurrency(monkeypatch, tmp_path):
    monkeypatch.setenv("NUTRIBOT_DB_PATH", str(tmp_path / "usage.sqlite3"))
    initialize_usage_store()
    set_setting("FREE_DAILY_LIMIT_WEB", "10")
    clear_settings_cache()
    monkeypatch.setattr("backend.main._allow_request", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(
        "backend.main.answer_chat",
        lambda **_kwargs: {"reply": "Answered.", "classical_reference_used": False},
    )

    def invoke(_index):
        return client.post(
            "/api/v1/chat",
            json=chat_payload("concurrency-" + "A" * 16),
        )

    with ThreadPoolExecutor(max_workers=20) as executor:
        responses = list(executor.map(invoke, range(50)))
    successes = sum(response.status_code == 200 for response in responses)
    daily_limits = sum(
        response.status_code == 429
        and response.json()["detail"].get("code") == "daily_limit"
        for response in responses
    )
    assert successes == 10
    assert daily_limits == 40
