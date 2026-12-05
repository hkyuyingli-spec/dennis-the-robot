import argparse
import json
import sys
from pathlib import Path

from PIL import Image, ImageOps


ROOT = Path(__file__).resolve().parent.parent
DATA_PATH = ROOT / "frontend" / "src" / "data" / "herbal_kitchen.json"
OUTPUT_DIR = ROOT / "frontend" / "public" / "images"
SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


def main():
    parser = argparse.ArgumentParser(
        description="Resize and import Herbal Kitchen photos by dish or herb ID."
    )
    parser.add_argument(
        "source",
        nargs="?",
        default=r"C:\photos_raw",
        help=r"Folder containing source photos (default: C:\photos_raw)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing output images.",
    )
    args = parser.parse_args()

    source_dir = Path(args.source)
    if not source_dir.is_dir():
        parser.error(f"source folder does not exist: {source_dir}")

    with DATA_PATH.open(encoding="utf-8") as data_file:
        data = json.load(data_file)
    known_ids = {
        record["id"]
        for record in data.get("dishes", []) + data.get("herbs", [])
    }

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    imported = 0
    skipped = 0
    unmatched = 0
    errors = 0

    for source_path in sorted(source_dir.iterdir()):
        if not source_path.is_file() or source_path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            continue

        if source_path.stem not in known_ids:
            print(f"WARNING: unmatched photo filename: {source_path.name}")
            unmatched += 1
            continue

        output_path = OUTPUT_DIR / f"{source_path.stem}.jpg"
        if output_path.exists() and not args.force:
            print(f"SKIP: {source_path.name} -> {output_path.name} already exists")
            skipped += 1
            continue

        try:
            with Image.open(source_path) as source_image:
                image = ImageOps.exif_transpose(source_image)
                if image.width > 800:
                    height = round(image.height * 800 / image.width)
                    image = image.resize((800, height), Image.Resampling.LANCZOS)

                if image.mode in ("RGBA", "LA") or "transparency" in image.info:
                    rgba = image.convert("RGBA")
                    background = Image.new("RGB", rgba.size, "white")
                    background.paste(rgba, mask=rgba.getchannel("A"))
                    image = background
                else:
                    image = image.convert("RGB")

                image.save(output_path, "JPEG", quality=80, optimize=True)
        except OSError as error:
            print(f"ERROR: could not process {source_path}: {error}", file=sys.stderr)
            errors += 1
            continue

        imported += 1
        size = output_path.stat().st_size
        print(f"IMPORTED: {source_path.name} -> {output_path.name} ({size:,} bytes)")
        if size > 150 * 1024:
            print(f"WARNING: output exceeds 150 KB: {output_path.name}")

    print(
        f"Summary: imported={imported}, skipped={skipped}, "
        f"unmatched={unmatched}, errors={errors}"
    )
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
