import argparse
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.usage_store import (
    db_path,
    initialize_usage_store,
    utc_day,
    get_setting,
    clear_settings_cache,
    set_setting,
    set_premium,
)


def status(db: sqlite3.Connection) -> None:
    day = utc_day()
    print("Current settings:")
    for key in (
        "FREE_DAILY_LIMIT_WEB",
        "FREE_DAILY_LIMIT_ANDROID",
        "PREMIUM_DAILY_LIMIT",
        "GLOBAL_DAILY_MESSAGE_CAP",
        "CHAT_MAX_INPUT_CHARS",
        "CHAT_MAX_OUTPUT_TOKENS",
        "chat_enabled",
        "FALLBACK_ALLOWED_WEB",
    ):
        print(f"  {key}={get_setting(key)}")
    totals = db.execute(
        """
        SELECT COALESCE(SUM(messages), 0),
               COALESCE(SUM(provider_calls), 0),
               COALESCE(SUM(input_tokens), 0),
               COALESCE(SUM(output_tokens), 0),
               COUNT(DISTINCT install_id)
        FROM usage_daily
        WHERE day = ?
        """,
        (day,),
    ).fetchone()

    print(
        f"Today {day}: messages={totals[0]}, provider_calls={totals[1]}, "
        f"input_tokens={totals[2]}, output_tokens={totals[3]}, "
        f"distinct_installs={totals[4]}"
    )
    truncated = db.execute(
        "SELECT COALESCE(SUM(truncated_replies),0) FROM usage_daily WHERE day=?",
        (day,),
    ).fetchone()
    print(f"Today's truncated replies: {truncated[0]}")
    print("429s today:")
    try:
        limit_rows = db.execute(
            "SELECT code, count FROM rate_limit_429 WHERE day=? ORDER BY code",
            (day,),
        ).fetchall()
    except sqlite3.Error:
        limit_rows = []
    if not limit_rows:
        print("  none")
    for code, count in limit_rows:
        print(f"  {code}={count}")
    print("Today by platform:")
    platform_rows = db.execute(
        """
        SELECT platform,
               SUM(messages), SUM(provider_calls),
               SUM(input_tokens), SUM(output_tokens),
               COUNT(DISTINCT install_id)
        FROM usage_daily
        WHERE day = ?
        GROUP BY platform
        ORDER BY platform
        """,
        (day,),
    ).fetchall()
    if not platform_rows:
        print("  no usage")
    for row in platform_rows:
        print(
            f"  {row[0]} messages={row[1]} provider_calls={row[2]} "
            f"input_tokens={row[3]} output_tokens={row[4]} "
            f"distinct_installs={row[5]}"
        )

    print("Last 7 days:")
    rows = db.execute(
        """
        SELECT day, messages, provider_calls,
               input_tokens, output_tokens
        FROM global_daily
        WHERE day <= ?
        ORDER BY day DESC
        LIMIT 7
        """,
        (day,),
    ).fetchall()
    if not rows:
        print("  no usage")
    for row in rows:
        print(
            f"  {row[0]} messages={row[1]} provider_calls={row[2]} "
            f"input_tokens={row[3]} output_tokens={row[4]}"
        )
        day_platform_rows = db.execute(
            """
            SELECT platform,
                   SUM(messages), SUM(provider_calls),
                   SUM(input_tokens), SUM(output_tokens),
                   COUNT(DISTINCT install_id)
            FROM usage_daily
            WHERE day = ?
            GROUP BY platform
            ORDER BY platform
            """,
            (row[0],),
        ).fetchall()
        for platform_row in day_platform_rows:
            print(
                f"    {platform_row[0]} messages={platform_row[1]} "
                f"provider_calls={platform_row[2]} "
                f"input_tokens={platform_row[3]} "
                f"output_tokens={platform_row[4]} "
                f"distinct_installs={platform_row[5]}"
            )

    print("Installs by app version:")
    version_rows = db.execute(
        """
        SELECT app_version, COUNT(*)
        FROM installs
        GROUP BY app_version
        ORDER BY app_version
        """
    ).fetchall()
    if not version_rows:
        print("  no installs")
    for version, count in version_rows:
        print(f"  {version} installs={count}")

    print("Top 10 installs today:")
    top = db.execute(
        """
        SELECT install_id, messages
        FROM usage_daily
        WHERE day = ?
        ORDER BY messages DESC
        LIMIT 10
        """,
        (day,),
    ).fetchall()
    if not top:
        print("  no usage")
    for install_id, messages in top:
        print(f"  {install_id[:6]} messages={messages}")


def main() -> None:
    parser = argparse.ArgumentParser(description="NutriBot usage administration")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("status", help="Show today's usage and recent totals")
    subparsers.add_parser("pause", help="Pause chat service")
    subparsers.add_parser("resume", help="Resume chat service")
    set_limit = subparsers.add_parser("set-limit", help="Set a cost-control limit")
    set_limit.add_argument("target", choices=["web", "android", "premium", "global"])
    set_limit.add_argument("value", type=int)
    set_premium_parser = subparsers.add_parser("set-premium", help="Set install premium status")
    set_premium_parser.add_argument("install_id")
    set_premium_parser.add_argument("mode", choices=["on", "off"])
    args = parser.parse_args()

    if args.command == "status":
        initialize_usage_store()
        with sqlite3.connect(str(db_path()), timeout=2) as db:
            db.execute("PRAGMA busy_timeout=2000")
            status(db)
    elif args.command == "pause":
        initialize_usage_store()
        set_setting("chat_enabled", "false")
        print("Chat paused")
    elif args.command == "resume":
        initialize_usage_store()
        set_setting("chat_enabled", "true")
        print("Chat resumed")
    elif args.command == "set-limit":
        initialize_usage_store()
        keys = {
            "web": "FREE_DAILY_LIMIT_WEB",
            "android": "FREE_DAILY_LIMIT_ANDROID",
            "premium": "PREMIUM_DAILY_LIMIT",
            "global": "GLOBAL_DAILY_MESSAGE_CAP",
        }
        if args.value < 0:
            raise SystemExit("Limit must be non-negative")
        set_setting(keys[args.target], str(args.value))
        print(f"{args.target} limit set to {args.value}")
    elif args.command == "set-premium":
        initialize_usage_store()
        set_premium(args.install_id, args.mode == "on")
        print(f"{args.install_id} premium={args.mode}")


if __name__ == "__main__":
    main()
