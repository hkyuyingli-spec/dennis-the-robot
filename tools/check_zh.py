import argparse
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DATA_PATH = Path("frontend/src/data/herbal_kitchen.json")
CJK = re.compile(r"[\u3400-\u9fff]")
QUESTION_RUN = re.compile(r"\?{2,}")
EN_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])\s+")
ZH_SENTENCE_ENDINGS = tuple(chr(codepoint) for codepoint in (0x3002, 0xFF01, 0xFF1F))


def remove_zh_keys(value):
    if isinstance(value, dict):
        return {
            key: remove_zh_keys(child)
            for key, child in value.items()
            if key != "zh"
        }
    if isinstance(value, list):
        return [remove_zh_keys(child) for child in value]
    return value


def classify(field):
    value = field.get("zh")
    if not isinstance(value, str) or not value.strip():
        return "MISSING"
    if QUESTION_RUN.search(value) or "\ufffd" in value or not CJK.search(value):
        return "CORRUPTED"
    return "OK"


def sentence_count(text, language):
    if not isinstance(text, str) or not text.strip():
        return 0
    if language == "en":
        return sum(1 for part in EN_SENTENCE_BOUNDARY.split(text.strip()) if part.strip())
    ending_count = sum(text.count(ending) for ending in ZH_SENTENCE_ENDINGS)
    ends_with_sentence_punctuation = text.rstrip().endswith(ZH_SENTENCE_ENDINGS)
    return ending_count + (0 if ends_with_sentence_punctuation else 1)


def normalized_path(path):
    return ".".join("[]" if segment.isdigit() else segment for segment in path)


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


def run():
    parser = argparse.ArgumentParser(
        description="Check Chinese translations in Herbal Kitchen data."
    )
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--herbs", action="store_true", help="Check herbs only.")
    scope.add_argument("--dishes", action="store_true", help="Check dishes only.")
    args = parser.parse_args()
    selected = ["herbs"] if args.herbs else ["dishes"] if args.dishes else ["herbs", "dishes"]

    data_file = ROOT / DATA_PATH
    try:
        raw = data_file.read_bytes()
        text = raw.decode("utf-8")
        data = json.loads(text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        print(f"ERROR: Cannot read valid UTF-8 JSON at {DATA_PATH}: {error}")
        return 2

    failures = 0
    sentence_warnings = 0
    for record_type in selected:
        counts = Counter()
        by_field = defaultdict(Counter)
        offending = defaultdict(lambda: defaultdict(list))
        shorter_zh = []
        caution_sentence_failures = []
        for record in data.get(record_type, []):
            record_id = record.get("id", "<missing id>")
            for path, field in walk_language_text(record):
                status = classify(field)
                counts[status] += 1
                field_name = normalized_path(path) or "(record)"
                by_field[field_name][status] += 1
                if status != "OK":
                    offending[status][record_id].append(field_name)
                english_sentences = sentence_count(field.get("en"), "en")
                chinese_sentences = sentence_count(field.get("zh"), "zh")
                if chinese_sentences < english_sentences:
                    shortage = (
                        record_id,
                        field_name,
                        english_sentences,
                        chinese_sentences,
                    )
                    shorter_zh.append(shortage)
                    sentence_warnings += 1
                    if field_name.split(".")[-1] == "caution":
                        caution_sentence_failures.append(shortage)

        print(
            f"{record_type}: "
            f"OK={counts['OK']} CORRUPTED={counts['CORRUPTED']} "
            f"MISSING={counts['MISSING']}"
        )
        for field_name in sorted(by_field):
            field_counts = by_field[field_name]
            print(
                f"  {field_name}: OK={field_counts['OK']} "
                f"CORRUPTED={field_counts['CORRUPTED']} "
                f"MISSING={field_counts['MISSING']}"
            )
        for status in ("CORRUPTED", "MISSING"):
            records = offending[status]
            failures += sum(len(fields) for fields in records.values())
            print(f"  {status} records:")
            if records:
                for record_id in sorted(records):
                    print(f"    {record_id}: {', '.join(records[record_id])}")
            else:
                print("    none")
        if shorter_zh:
            print("  SENTENCE COUNT WARNINGS (zh fewer than en):")
            for record_id, field_name, english_count, chinese_count in shorter_zh:
                print(
                    f"    {record_id}.{field_name}: "
                    f"en={english_count} zh={chinese_count}"
                )
        else:
            print("  SENTENCE COUNT WARNINGS: none")
        if caution_sentence_failures:
            print("  CAUTION SENTENCE COUNT FAILURES:")
            for record_id, field_name, english_count, chinese_count in caution_sentence_failures:
                print(
                    f"    {record_id}.{field_name}: "
                    f"en={english_count} zh={chinese_count}"
                )
                failures += 1

    baseline = subprocess.run(
        ["git", "show", f"HEAD:{DATA_PATH.as_posix()}"],
        cwd=ROOT,
        capture_output=True,
        check=False,
    )
    if baseline.returncode:
        print("ERROR: Could not read the JSON baseline from git HEAD.")
        if baseline.stderr:
            print(baseline.stderr.decode("utf-8", errors="replace").strip())
        return 2

    try:
        baseline_data = json.loads(baseline.stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        print(f"ERROR: The git HEAD JSON baseline is invalid: {error}")
        return 2

    current_without_zh = json.dumps(
        remove_zh_keys(data), ensure_ascii=False, indent=2
    )
    baseline_without_zh = json.dumps(
        remove_zh_keys(baseline_data), ensure_ascii=False, indent=2
    )
    if current_without_zh != baseline_without_zh:
        print("NON-ZH DIFF: FAIL (non-zh JSON content differs from git HEAD)")
        return 1
    print("NON-ZH DIFF: PASS (JSON is unchanged after removing all zh keys)")

    print(f"SENTENCE COUNT WARNINGS: {sentence_warnings}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(run())
