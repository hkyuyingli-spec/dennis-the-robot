from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


DEFAULT_DB_PATH = "data/nutribot_usage.sqlite3"
BUSY_TIMEOUT_MS = 2000


def utc_day() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def db_path() -> Path:
    return Path(os.getenv("NUTRIBOT_DB_PATH", DEFAULT_DB_PATH)).expanduser()


def connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(
        str(path),
        timeout=BUSY_TIMEOUT_MS / 1000,
        isolation_level=None,
    )
    connection.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA synchronous=NORMAL")
    return connection


def initialize_usage_store() -> None:
    with connect() as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS installs(
                install_id TEXT PRIMARY KEY,
                premium INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                last_seen TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS usage_daily(
                install_id TEXT,
                day TEXT,
                messages INTEGER,
                provider_calls INTEGER,
                input_tokens INTEGER,
                output_tokens INTEGER,
                PRIMARY KEY(install_id, day)
            );
            CREATE TABLE IF NOT EXISTS global_daily(
                day TEXT PRIMARY KEY,
                messages INTEGER,
                provider_calls INTEGER,
                input_tokens INTEGER,
                output_tokens INTEGER
            );
            CREATE TABLE IF NOT EXISTS settings(
                key TEXT PRIMARY KEY,
                value TEXT
            );
            """
        )


def record_usage(
    install_id: str,
    *,
    messages: int,
    provider_calls: int,
    input_tokens: int,
    output_tokens: int,
    day: str | None = None,
) -> None:
    day = day or utc_day()
    now = utc_now()
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            connection.execute(
                """
                INSERT INTO installs(install_id, premium, created_at, last_seen)
                VALUES (?, 0, ?, ?)
                ON CONFLICT(install_id) DO UPDATE SET last_seen=excluded.last_seen
                """,
                (install_id, now, now),
            )
            connection.execute(
                """
                INSERT INTO usage_daily(
                    install_id, day, messages, provider_calls, input_tokens, output_tokens
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(install_id, day) DO UPDATE SET
                    messages=messages+excluded.messages,
                    provider_calls=provider_calls+excluded.provider_calls,
                    input_tokens=input_tokens+excluded.input_tokens,
                    output_tokens=output_tokens+excluded.output_tokens
                """,
                (
                    install_id,
                    day,
                    messages,
                    provider_calls,
                    input_tokens,
                    output_tokens,
                ),
            )
            connection.execute(
                """
                INSERT INTO global_daily(
                    day, messages, provider_calls, input_tokens, output_tokens
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(day) DO UPDATE SET
                    messages=messages+excluded.messages,
                    provider_calls=provider_calls+excluded.provider_calls,
                    input_tokens=input_tokens+excluded.input_tokens,
                    output_tokens=output_tokens+excluded.output_tokens
                """,
                (day, messages, provider_calls, input_tokens, output_tokens),
            )
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
