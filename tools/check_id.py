import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DATA_PATH = ROOT / "frontend/src/data/herbal_kitchen.json"
STOP_WORDS = {"dan", "atau", "yang", "untuk", "dengan", "tidak"}
SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])\s+")
PLACEHOLDER = re.compile(r"\?{2,}|\ufffd")
WORD = re.compile(r"\b[\w]+\b", re.UNICODE)


def walk_language_text(value, path=()):
    if isinstance(value, dict):
        if isinstance(value.get("en"), str):
            yield path, value
            return
        for key, child in value.items():
            if isinstance(child, (dict, list)):
                yield from walk_language_text(child, path + (key,))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            if isinstance(child, (dict, list)):
                yield from walk_language_text(child, path + (str(index),))


def sentence_count(text):
    if not isinstance(text, str) or not text.strip():
        return 0
    return sum(
        1 for sentence in SENTENCE_BOUNDARY.split(text.strip()) if sentence.strip()
    )


def field_name(path):
    return ".".join("[]" if part.isdigit() else part for part in path)


def print_examples(title, items, render, limit=12):
    if not items:
        return
    print(f"  {title}: {len(items)}")
    for item in items[:limit]:
        print(f"    {render(item)}")
    if len(items) > limit:
        print(f"    ... {len(items) - limit} additional heuristic warnings")


def main():
    try:
        data = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        print(f"ERROR: Cannot read valid UTF-8 JSON: {error}")
        return 2

    errors = 0
    missing_total = 0
    sentence_gaps = 0
    heuristic_total = 0

    for record_type in ("herbs", "dishes"):
        counts = Counter()
        missing = []
        invalid = []
        identical = []
        no_stop_word = []
        caution_gaps = []
        by_field = defaultdict(Counter)

        for record in data.get(record_type, []):
            record_id = record.get("id", "<missing id>")
            for path, text in walk_language_text(record):
                name = field_name(path)
                english = text["en"]
                indonesian = text.get("id")

                if not isinstance(indonesian, str) or not indonesian.strip():
                    counts["MISSING"] += 1
                    missing.append((record_id, name))
                    continue

                counts["PRESENT"] += 1
                tokens = {word.casefold() for word in WORD.findall(indonesian)}
                if PLACEHOLDER.search(indonesian):
                    counts["INVALID"] += 1
                    invalid.append((record_id, name))
                if indonesian.strip().casefold() == english.strip().casefold():
                    counts["IDENTICAL"] += 1
                    identical.append((record_id, name, indonesian))
                if not tokens.intersection(STOP_WORDS):
                    counts["NO_STOP_WORD"] += 1
                    no_stop_word.append((record_id, name, indonesian))

                by_field[name]["PRESENT"] += 1
                if name.split(".")[-1] == "caution":
                    english_count = sentence_count(english)
                    indonesian_count = sentence_count(indonesian)
                    if indonesian_count < english_count:
                        caution_gaps.append(
                            (record_id, name, english_count, indonesian_count)
                        )

        print(
            f"{record_type}: PRESENT={counts['PRESENT']} "
            f"MISSING={counts['MISSING']} INVALID={counts['INVALID']} "
            f"IDENTICAL={counts['IDENTICAL']} "
            f"NO_STOP_WORD={counts['NO_STOP_WORD']}"
        )
        for name in sorted(by_field):
            print(f"  {name}: PRESENT={by_field[name]['PRESENT']}")

        if missing:
            print("  MISSING FIELDS:")
            for record_id, name in missing:
                print(f"    {record_id}.{name}")
        if invalid:
            print("  INVALID PLACEHOLDER FIELDS:")
            for record_id, name in invalid:
                print(f"    {record_id}.{name}")
        print_examples(
            "IDENTICAL EN/ID HEURISTIC WARNINGS",
            identical,
            lambda item: f"{item[0]}.{item[1]}: {item[2]}",
        )
        print_examples(
            "NO COMMON STOP WORD HEURISTIC WARNINGS "
            "(may include valid short labels)",
            no_stop_word,
            lambda item: f"{item[0]}.{item[1]}: {item[2]}",
        )
        if caution_gaps:
            print("  CAUTION SENTENCE COUNT GAPS:")
            for record_id, name, english_count, indonesian_count in caution_gaps:
                print(
                    f"    {record_id}.{name}: "
                    f"en={english_count} id={indonesian_count}"
                )
        else:
            print("  CAUTION SENTENCE COUNT GAPS: none")

        errors += counts["MISSING"] + counts["INVALID"] + len(caution_gaps)
        missing_total += counts["MISSING"]
        sentence_gaps += len(caution_gaps)
        heuristic_total += counts["IDENTICAL"] + counts["NO_STOP_WORD"]

    print(
        f"TOTAL: errors={errors} missing={missing_total} "
        f"caution_sentence_gaps={sentence_gaps} "
        f"heuristic_warnings={heuristic_total}"
    )
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
