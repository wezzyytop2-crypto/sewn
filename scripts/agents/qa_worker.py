#!/usr/bin/env python3
"""
Data QA Worker — batch rules-based quality checks.
Finds: broken images, too-small images, duplicates (perceptual hash),
category mismatches, non-fashion items.

Usage: python3 scripts/agents/qa_worker.py [--batch-size 1000]
"""
import os
import sys
import time
import hashlib
import argparse
from pathlib import Path
from io import BytesIO
from collections import defaultdict

import psycopg2
import psycopg2.extras
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

DB_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://fashion_user:Aeu53WRTsFyKpSdPerNXEeGM@127.0.0.1:5432/fashion_search",
)
IMAGES_CACHE = ROOT / "data" / "images_cache"
IMAGES_DIR = ROOT / "data" / "images"

MIN_IMAGE_SIZE = 50  # pixels
MIN_FILE_SIZE = 500  # bytes

# Non-fashion keywords in product names
NOT_FASHION_KEYWORDS = [
    "candle", "mug", "plate", "bowl", "vase", "frame", "pillow",
    "blanket", "towel", "rug", "plant", "book", "puzzle", "game",
    "sticker", "poster", "print", "phone case", "airpod", "charger",
    "cable", "speaker", "headphone", "earphone", "keyboard", "mouse",
    "dog", "cat", "pet", "leash", "collar", "bowl",
    "incense", "diffuser", "soap", "shampoo", "conditioner",
    "cream", "serum", "cleanser", "toner", "moisturizer",
]

# Valid fashion categories
VALID_CATEGORIES = {
    "tops", "bottoms", "outerwear", "shoes", "accessories",
    "knitwear", "dresses", "clothing", "activewear", "swimwear",
    "underwear", "bags", "jewelry", "homeware",
}


def get_conn():
    return psycopg2.connect(DB_URL)


def find_image(product_id, source):
    p1 = IMAGES_CACHE / f"{product_id}__0.jpg"
    if p1.exists() and p1.stat().st_size > 100:
        return p1
    p2 = IMAGES_DIR / source / f"{product_id}.jpg"
    if p2.exists() and p2.stat().st_size > 100:
        return p2
    return None


def perceptual_hash(img: Image.Image, hash_size=8) -> str:
    """Simple average-hash for duplicate detection."""
    small = img.convert("L").resize((hash_size, hash_size), Image.LANCZOS)
    pixels = list(small.getdata())
    avg = sum(pixels) / len(pixels)
    bits = "".join("1" if p > avg else "0" for p in pixels)
    return hex(int(bits, 2))[2:].zfill(hash_size * hash_size // 4)


def hamming_distance(h1: str, h2: str) -> int:
    if len(h1) != len(h2):
        return 999
    return sum(c1 != c2 for c1, c2 in zip(h1, h2))


def check_image(product_id, source):
    """Returns (is_broken, is_too_small, phash)."""
    img_path = find_image(product_id, source)
    if not img_path:
        return True, False, None

    try:
        if img_path.stat().st_size < MIN_FILE_SIZE:
            return True, False, None

        img = Image.open(img_path)
        img.load()
        w, h = img.size

        if w < MIN_IMAGE_SIZE or h < MIN_IMAGE_SIZE:
            return False, True, None

        phash = perceptual_hash(img)
        return False, False, phash
    except Exception:
        return True, False, None


def check_not_fashion(name: str) -> bool:
    name_lower = name.lower()
    return any(kw in name_lower for kw in NOT_FASHION_KEYWORDS)


def check_category(category_norm: str, name: str) -> tuple[bool, str]:
    """Check if category seems wrong based on name."""
    if not category_norm:
        return False, ""

    name_lower = name.lower()
    shoe_words = ["sneaker", "boot", "shoe", "loafer", "sandal", "heel",
                  "pump", "slipper", "trainer", "runner", "slide", "mule"]
    top_words = ["shirt", "t-shirt", "tee", "polo", "blouse", "hoodie",
                 "sweatshirt", "tank", "top", "jersey"]
    bottom_words = ["pant", "jean", "trouser", "short", "skirt", "legging"]
    outer_words = ["jacket", "coat", "blazer", "parka", "puffer", "bomber",
                   "vest", "cardigan", "anorak", "gilet"]

    detected = None
    for word in shoe_words:
        if word in name_lower:
            detected = "shoes"
            break
    if not detected:
        for word in top_words:
            if word in name_lower:
                detected = "tops"
                break
    if not detected:
        for word in bottom_words:
            if word in name_lower:
                detected = "bottoms"
                break
    if not detected:
        for word in outer_words:
            if word in name_lower:
                detected = "outerwear"
                break

    if detected and detected != category_norm:
        return True, detected
    return False, ""


def run_qa(batch_size=1000):
    conn = get_conn()
    cur = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)

    # Get products not yet QA'd
    cur.execute("""
        SELECT lp.id, lp.name, lp.category_norm, lp.source, lp.fingerprint
        FROM legal_products lp
        LEFT JOIN product_qa qa ON qa.product_id = lp.id
        WHERE qa.product_id IS NULL
        ORDER BY lp.id
        LIMIT %s
    """, (batch_size,))

    rows = cur.fetchall()
    if not rows:
        print("No products to QA.")
        return 0

    print(f"QA checking {len(rows)} products...")

    # Phase 1: image checks + phash
    phash_map = defaultdict(list)  # phash -> [product_id, ...]
    results = []
    t0 = time.time()

    for i, row in enumerate(rows):
        pid = row["id"]
        name = row["name"]
        cat = row["category_norm"] or ""
        source = row["source"]
        fingerprint = row["fingerprint"] or ""

        is_broken, is_too_small, phash = check_image(pid, source)
        is_nf = check_not_fashion(name)
        cat_mismatch, suggested_cat = check_category(cat, name)

        if phash:
            phash_map[phash].append(pid)

        results.append({
            "product_id": pid,
            "is_broken_image": is_broken,
            "is_too_small": is_too_small,
            "is_not_fashion": is_nf,
            "category_mismatch": cat_mismatch,
            "suggested_category": suggested_cat,
            "phash": phash,
        })

        if (i + 1) % 1000 == 0:
            elapsed = time.time() - t0
            print(f"  [{i+1}/{len(rows)}] {(i+1)/elapsed:.0f}/sec")

    # Phase 2: find duplicates by phash
    dup_groups = {h: pids for h, pids in phash_map.items() if len(pids) > 1}
    dup_set = {}
    for phash, pids in dup_groups.items():
        canonical = pids[0]
        for pid in pids[1:]:
            dup_set[pid] = canonical

    # Phase 3: write results
    stats = {"broken": 0, "small": 0, "not_fashion": 0, "cat_mismatch": 0, "duplicate": 0}

    insert_sql = """
        INSERT INTO product_qa
            (product_id, is_duplicate, duplicate_of, is_broken_image,
             is_too_small, is_not_fashion, category_mismatch,
             suggested_category, qa_score)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (product_id) DO UPDATE SET
            is_duplicate = EXCLUDED.is_duplicate,
            duplicate_of = EXCLUDED.duplicate_of,
            is_broken_image = EXCLUDED.is_broken_image,
            is_too_small = EXCLUDED.is_too_small,
            is_not_fashion = EXCLUDED.is_not_fashion,
            category_mismatch = EXCLUDED.category_mismatch,
            suggested_category = EXCLUDED.suggested_category,
            qa_score = EXCLUDED.qa_score,
            checked_at = CURRENT_TIMESTAMP
    """

    for r in results:
        pid = r["product_id"]
        is_dup = pid in dup_set
        dup_of = dup_set.get(pid, None)

        # QA score: 1.0 = perfect, lower = worse
        score = 1.0
        if r["is_broken_image"]:
            score = 0.0
            stats["broken"] += 1
        elif r["is_too_small"]:
            score *= 0.3
            stats["small"] += 1
        if r["is_not_fashion"]:
            score *= 0.1
            stats["not_fashion"] += 1
        if r["category_mismatch"]:
            score *= 0.7
            stats["cat_mismatch"] += 1
        if is_dup:
            score *= 0.5
            stats["duplicate"] += 1

        cur.execute(insert_sql, (
            pid, is_dup, dup_of, r["is_broken_image"],
            r["is_too_small"], r["is_not_fashion"], r["category_mismatch"],
            r["suggested_category"], round(score, 3),
        ))

    conn.commit()
    elapsed = time.time() - t0

    print(f"\nDone in {elapsed:.1f}s — {len(rows)} products checked:")
    print(f"  broken images:    {stats['broken']}")
    print(f"  too small:        {stats['small']}")
    print(f"  not fashion:      {stats['not_fashion']}")
    print(f"  category mismatch:{stats['cat_mismatch']}")
    print(f"  duplicates:       {stats['duplicate']}")
    print(f"  clean:            {len(rows) - sum(stats.values())}")

    cur.close()
    conn.close()
    return len(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch-size", type=int, default=50000)
    args = parser.parse_args()

    total = 0
    while True:
        n = run_qa(args.batch_size)
        total += n
        if n < args.batch_size:
            break
        print(f"  ... processed {total:,} so far, continuing...")

    print(f"\nTotal QA'd: {total:,}")
