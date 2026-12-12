import pytest


@pytest.fixture(autouse=True)
def isolate_usage_database(monkeypatch, tmp_path):
    monkeypatch.setenv("NUTRIBOT_DB_PATH", str(tmp_path / "usage.sqlite3"))
    try:
        from backend.main import _request_times

        _request_times.clear()
    except Exception:
        pass
