"""Extract dataset archive and build metadata.csv."""

import csv
import re
import sys
import zipfile
from pathlib import Path

ARCHIVE_PATH = Path.home() / "Downloads" / "archive.zip"
DATASET_DIR = Path("data/dataset")
METADATA_PATH = Path("data/metadata.csv")
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}

# Only scan folders with real photos; skip segmentation/annotation folders
PHOTO_FOLDERS = {"train_images", "test_images"}
SKIP_FOLDERS = {"segm", "densepose", "texture_ann", "shape_ann"}


def extract_archive() -> None:
    if DATASET_DIR.exists() and any(DATASET_DIR.rglob("*")):
        print(f"Dataset already extracted at {DATASET_DIR}, skipping extraction.")
        return

    if not ARCHIVE_PATH.exists():
        print(f"Dataset archive not found at {ARCHIVE_PATH}")
        sys.exit(1)

    print(f"Extracting {ARCHIVE_PATH} -> {DATASET_DIR} ...")
    DATASET_DIR.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(ARCHIVE_PATH, "r") as zf:
            zf.extractall(DATASET_DIR)
    except zipfile.BadZipFile:
        print("Extraction failed: archive is corrupted or not a valid zip file.")
        sys.exit(1)
    print("Extraction complete.")


def _extract_category(filename: str) -> str | None:
    """Extract category from filenames like 'MEN-Denim-id_00000080-01_7_additional'."""
    m = re.match(r"^(?:MEN|WOMEN)-(.+?)-id_", filename)
    if m:
        return m.group(1).replace("_", " ")
    return None


def build_metadata() -> None:
    print("Scanning for images...")
    rows: list[dict[str, str]] = []
    idx = 0

    for img_path in sorted(DATASET_DIR.rglob("*")):
        if img_path.suffix.lower() not in IMAGE_EXTENSIONS:
            continue
        # Skip segmentation/annotation folders
        if any(part in SKIP_FOLDERS for part in img_path.parts):
            continue

        # Try to extract category from filename pattern like "MEN-Denim-id_..."
        name = img_path.stem
        category = _extract_category(name)
        if not category:
            rel = img_path.relative_to(DATASET_DIR)
            parts = rel.parts
            category = parts[0] if len(parts) > 1 else "unknown"

        rows.append({
            "id": str(idx),
            "image_path": str(img_path.as_posix()),
            "category": category,
        })
        idx += 1

    if not rows:
        print("No images found in dataset directory.")
        sys.exit(1)

    METADATA_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(METADATA_PATH, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["id", "image_path", "category"])
        writer.writeheader()
        writer.writerows(rows)

    print(f"Metadata saved to {METADATA_PATH} ({len(rows)} images)")


def main() -> None:
    extract_archive()
    build_metadata()


if __name__ == "__main__":
    main()
