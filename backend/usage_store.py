from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
import time


DEFAULT_DB_PATH = "data/nutribot_usage.sqlite3"
BUSY_TIMEOUT_MS = 2000


SETTING_DEFAULTS = {
    "FREE_DAILY_LIMIT_WEB": "100",
    "FREE_DAILY_LIMIT_ANDROID": "200",
    "PREMIUM_DAILY_LIMIT": "500",
    "GLOBAL_DAILY_MESSAGE_CAP": "5000",
    "CHAT_MAX_INPUT_CHARS": "2000",
    "CHAT_MAX_OUTPUT_TOKENS": "2000",
    "chat_enabled": "true",
    "FALLBACK_ALLOWED_WEB": "false",
}
_settings_cache: dict[str, tuple[float, str]] = {}
_SETTINGS_CACHE_SECONDS = 5.0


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
                last_seen TEXT NOT NULL,
                platform TEXT NOT NULL DEFAULT 'unknown',
                app_version TEXT NOT NULL DEFAULT 'unknown',
                first_platform TEXT NOT NULL DEFAULT 'unknown'
            );
            CREATE TABLE IF NOT EXISTS usage_daily(
                install_id TEXT,
                day TEXT,
                messages INTEGER,
                provider_calls INTEGER,
                input_tokens INTEGER,
                output_tokens INTEGER,
                platform TEXT NOT NULL DEFAULT 'unknown',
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
            CREATE TABLE IF NOT EXISTS rate_limit_429(
                day TEXT NOT NULL,
                code TEXT NOT NULL,
                count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(day, code)
            );
            """
        )
        install_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(installs)").fetchall()
        }
        if "platform" not in install_columns:
            connection.execute(
                "ALTER TABLE installs ADD COLUMN platform TEXT NOT NULL DEFAULT 'unknown'"
            )
        if "app_version" not in install_columns:
            connection.execute(
                "ALTER TABLE installs ADD COLUMN app_version TEXT NOT NULL DEFAULT 'unknown'"
            )
        if "first_platform" not in install_columns:
            connection.execute(
                "ALTER TABLE installs ADD COLUMN first_platform TEXT NOT NULL DEFAULT 'unknown'"
            )
        usage_columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(usage_daily)").fetchall()
        }
        if "platform" not in usage_columns:
            connection.execute(
                "ALTER TABLE usage_daily ADD COLUMN platform TEXT NOT NULL DEFAULT 'unknown'"
            )
        global_columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(global_daily)").fetchall()
        }
        if "truncated_replies" not in usage_columns:
            connection.execute(
                "ALTER TABLE usage_daily ADD COLUMN truncated_replies INTEGER NOT NULL DEFAULT 0"
            )
        if "truncated_replies" not in global_columns:
            connection.execute(
                "ALTER TABLE global_daily ADD COLUMN truncated_replies INTEGER NOT NULL DEFAULT 0"
            )


def get_setting(key: str) -> str:
    now = time.monotonic()
    cached = _settings_cache.get(key)
    if cached and now - cached[0] < _SETTINGS_CACHE_SECONDS:
        return cached[1]

    default = SETTING_DEFAULTS[key]
    env_value = os.getenv(key)
    value = env_value if env_value is not None and env_value.strip() else default
    try:
        with connect() as connection:
            row = connection.execute(
                "SELECT value FROM settings WHERE key=?",
                (key,),
            ).fetchone()
            if row is not None:
                value = row[0]
    except Exception:
        # Settings reads fail open to environment/default values.
        pass
    _settings_cache[key] = (now, value)
    return value


def clear_settings_cache() -> None:
    _settings_cache.clear()


def set_setting(key: str, value: str) -> None:
    with connect() as connection:
        connection.execute(
            "INSERT INTO settings(key,value) VALUES (?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
    clear_settings_cache()


def set_premium(install_id: str, premium: bool) -> None:
    now = utc_now()
    with connect() as connection:
        connection.execute(
            """
            INSERT INTO installs(
                install_id, premium, created_at, last_seen,
                platform, app_version, first_platform
            ) VALUES (?, ?, ?, ?, 'unknown', 'unknown', 'unknown')
            ON CONFLICT(install_id) DO UPDATE SET premium=excluded.premium,
                last_seen=excluded.last_seen
            """,
            (install_id, 1 if premium else 0, now, now),
        )


def get_setting_int(key: str) -> int:
    try:
        return max(0, int(get_setting(key)))
    except (TypeError, ValueError):
        return max(0, int(SETTING_DEFAULTS[key]))


def get_setting_bool(key: str) -> bool:
    return get_setting(key).strip().lower() in {"1", "true", "yes", "on"}


def normalize_platform(platform: object) -> str:
    if platform in {"web", "android", "ios"}:
        return str(platform)
    return "web"


def next_utc_midnight_iso(day: str | None = None) -> str:
    day = day or utc_day()
    midnight = datetime.strptime(day, "%Y-%m-%d").replace(
        tzinfo=timezone.utc
    ) + __import__("datetime").timedelta(days=1)
    return midnight.isoformat(timespec="seconds").replace("+00:00", "Z")


def reserve_usage(
    install_id: str,
    *,
    platform: str,
    app_version: str,
) -> dict:
    initialize_usage_store()
    day = utc_day()
    normalized_platform = normalize_platform(platform)
    stored_platform = platform if platform in {"web", "android", "ios"} else "unknown"
    if install_id == "anonymous":
        normalized_platform = "web"
        stored_platform = "unknown"
    now = utc_now()
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            row = connection.execute(
                "SELECT premium FROM installs WHERE install_id=?",
                (install_id,),
            ).fetchone()
            premium = 1 if row and row[0] == 1 else 0
            if premium:
                limit = get_setting_int("PREMIUM_DAILY_LIMIT")
            elif normalized_platform == "web":
                limit = get_setting_int("FREE_DAILY_LIMIT_WEB")
            else:
                limit = get_setting_int("FREE_DAILY_LIMIT_ANDROID")
            global_limit = get_setting_int("GLOBAL_DAILY_MESSAGE_CAP")

            global_row = connection.execute(
                "SELECT messages FROM global_daily WHERE day=?",
                (day,),
            ).fetchone()
            global_used = global_row[0] if global_row else 0
            if global_used >= global_limit:
                connection.execute(
                    """
                    INSERT INTO rate_limit_429(day, code, count) VALUES (?, 'global_limit', 1)
                    ON CONFLICT(day, code) DO UPDATE SET count=count+1
                    """,
                    (day,),
                )
                connection.commit()
                return {"allowed": False, "code": "global_limit"}

            install_row = connection.execute(
                "SELECT messages FROM usage_daily WHERE install_id=? AND day=?",
                (install_id, day),
            ).fetchone()
            used = install_row[0] if install_row else 0
            if used >= limit:
                connection.execute(
                    """
                    INSERT INTO rate_limit_429(day, code, count) VALUES (?, 'daily_limit', 1)
                    ON CONFLICT(day, code) DO UPDATE SET count=count+1
                    """,
                    (day,),
                )
                connection.commit()
                return {
                    "allowed": False,
                    "code": "daily_limit",
                    "limit": limit,
                    "used": used,
                    "reset": next_utc_midnight_iso(day),
                }

            connection.execute(
                """
                INSERT INTO installs(
                    install_id, premium, created_at, last_seen,
                    platform, app_version, first_platform
                )
                VALUES (?, 0, ?, ?, ?, ?, ?)
                ON CONFLICT(install_id) DO UPDATE SET
                    last_seen=excluded.last_seen,
                    platform=excluded.platform,
                    app_version=excluded.app_version,
                    first_platform=CASE
                        WHEN installs.first_platform='unknown'
                        THEN excluded.first_platform
                        ELSE installs.first_platform
                    END
                """,
                (
                    install_id,
                    now,
                    now,
                    normalized_platform,
                    app_version,
                    stored_platform,
                ),
            )
            connection.execute(
                """
                INSERT INTO usage_daily(
                    install_id, day, messages, provider_calls, input_tokens,
                    output_tokens, platform, truncated_replies
                ) VALUES (?, ?, 1, 0, 0, 0, ?, 0)
                ON CONFLICT(install_id, day) DO UPDATE SET
                    messages=messages+1,
                    platform=excluded.platform
                """,
                (install_id, day, stored_platform),
            )
            connection.execute(
                """
                INSERT INTO global_daily(
                    day, messages, provider_calls, input_tokens, output_tokens,
                    truncated_replies
                ) VALUES (?, 1, 0, 0, 0, 0)
                ON CONFLICT(day) DO UPDATE SET messages=messages+1
                """,
                (day,),
            )
            connection.commit()
            return {"allowed": True, "limit": limit, "used": used + 1}
        except BaseException:
            connection.rollback()
            raise


def release_usage(install_id: str, *, platform: str) -> None:
    day = utc_day()
    normalized_platform = normalize_platform(platform)
    if install_id == "anonymous":
        normalized_platform = "web"
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            connection.execute(
                "UPDATE usage_daily SET messages=MAX(messages-1,0) "
                "WHERE install_id=? AND day=?",
                (install_id, day),
            )
            connection.execute(
                "UPDATE global_daily SET messages=MAX(messages-1,0) WHERE day=?",
                (day,),
            )
            connection.commit()
        except BaseException:
            connection.rollback()
            raise



def record_usage(
    install_id: str,
    *,
    messages: int,
    provider_calls: int,
    input_tokens: int,
    output_tokens: int,
    platform: str = "unknown",
    app_version: str = "unknown",
    truncated_replies: int = 0,
    day: str | None = None,
) -> None:
    day = day or utc_day()
    now = utc_now()
    initialize_usage_store()
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            connection.execute(
                """
                INSERT INTO installs(
                    install_id, premium, created_at, last_seen,
                    platform, app_version, first_platform
                )
                VALUES (?, 0, ?, ?, ?, ?, ?)
                ON CONFLICT(install_id) DO UPDATE SET
                    last_seen=excluded.last_seen,
                    platform=excluded.platform,
                    app_version=excluded.app_version,
                    first_platform=CASE
                        WHEN installs.first_platform='unknown'
                        THEN excluded.first_platform
                        ELSE installs.first_platform
                    END
                """,
                (
                    install_id,
                    now,
                    now,
                    platform,
                    app_version,
                    platform,
                ),
            )
            connection.execute(
                """
                INSERT INTO usage_daily(
                    install_id, day, messages, provider_calls, input_tokens, output_tokens,
                    platform, truncated_replies
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(install_id, day) DO UPDATE SET
                    messages=messages+excluded.messages,
                    provider_calls=provider_calls+excluded.provider_calls,
                    input_tokens=input_tokens+excluded.input_tokens,
                    output_tokens=output_tokens+excluded.output_tokens,
                    truncated_replies=truncated_replies+excluded.truncated_replies,
                    platform=excluded.platform
                """,
                (
                    install_id,
                    day,
                    messages,
                    provider_calls,
                    input_tokens,
                    output_tokens,
                    platform,
                    truncated_replies,
                ),
            )
            connection.execute(
                """
                INSERT INTO global_daily(
                    day, messages, provider_calls, input_tokens, output_tokens,
                    truncated_replies
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(day) DO UPDATE SET
                    messages=messages+excluded.messages,
                    provider_calls=provider_calls+excluded.provider_calls,
                    input_tokens=input_tokens+excluded.input_tokens,
                    output_tokens=output_tokens+excluded.output_tokens,
                    truncated_replies=truncated_replies+excluded.truncated_replies
                """,
                (
                    day,
                    messages,
                    provider_calls,
                    input_tokens,
                    output_tokens,
                    truncated_replies,
                ),
            )
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
