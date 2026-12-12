import argparse
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.usage_store import db_path, initialize_usage_store, utc_day


def status(db: sqlite3.Connection) -> None:
    day = utc_day()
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
    args = parser.parse_args()

    if args.command == "status":
        initialize_usage_store()
        with sqlite3.connect(str(db_path()), timeout=2) as db:
            db.execute("PRAGMA busy_timeout=2000")
            status(db)


if __name__ == "__main__":
    main()
