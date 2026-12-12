import sqlite3
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from backend.main import app
from backend.usage_store import db_path, initialize_usage_store, record_usage, utc_day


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
