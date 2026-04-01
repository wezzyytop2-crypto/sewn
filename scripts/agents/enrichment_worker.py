#!/usr/bin/env python3
"""
Catalog Enrichment Worker — extracts colors from images (PIL),
and optionally enriches with Claude API (style tags, fit, occasion, material).

Usage:
  python3 scripts/agents/enrichment_worker.py --colors          # extract colors only (no API needed)
  python3 scripts/agents/enrichment_worker.py --full            # full enrichment via Claude API
  python3 scripts/agents/enrichment_worker.py --colors --batch-size 5000
"""
import os
import sys
import json
import time
import argparse
from pathlib import Path
from collections import Counter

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

# Named color palette for matching
NAMED_COLORS = {
    "black":    (0, 0, 0),
    "white":    (255, 255, 255),
    "grey":     (128, 128, 128),
    "red":      (200, 30, 30),
    "blue":     (30, 60, 180),
    "navy":     (20, 30, 80),
    "green":    (30, 130, 50),
    "yellow":   (220, 200, 30),
    "orange":   (220, 120, 20),
    "pink":     (220, 100, 140),
    "purple":   (120, 40, 160),
    "brown":    (120, 70, 30),
    "beige":    (200, 180, 150),
    "cream":    (240, 230, 210),
    "olive":    (100, 110, 40),
    "burgundy": (120, 20, 40),
    "teal":     (0, 128, 128),
    "coral":    (240, 128, 100),
    "gold":     (200, 170, 50),
    "silver":   (180, 180, 190),
    "multicolor": None,  # special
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


def extract_dominant_colors(img_path, n=5):
    """Extract top N dominant colors as [[r,g,b], ...] (0-1 floats)."""
    try:
        img = Image.open(img_path).convert("RGB")
        small = img.resize((64, 64), Image.LANCZOS)
        pixels = list(small.getdata())
        if not pixels:
            return [], []

        # Quantize
        quantized = [(r // 8 * 8, g // 8 * 8, b // 8 * 8) for r, g, b in pixels]
        counter = Counter(quantized)

        # Filter near-white and near-black (often background)
        filtered = {
            c: cnt for c, cnt in counter.items()
            if not (c[0] > 240 and c[1] > 240 and c[2] > 240)
            and not (c[0] < 15 and c[1] < 15 and c[2] < 15)
        }
        if not filtered:
            filtered = dict(counter)

        top = sorted(filtered.items(), key=lambda x: -x[1])[:n]
        colors_float = [[r / 255.0, g / 255.0, b / 255.0] for (r, g, b), _ in top]
        colors_hex = [f"#{r:02x}{g:02x}{b:02x}" for (r, g, b), _ in top]
        return colors_float, colors_hex
    except Exception:
        return [], []


def closest_named_color(rgb_float):
    """Map [r,g,b] (0-1) to closest named color."""
    r, g, b = int(rgb_float[0] * 255), int(rgb_float[1] * 255), int(rgb_float[2] * 255)
    best_name = "black"
    best_dist = 999999
    for name, ref in NAMED_COLORS.items():
        if ref is None:
            continue
        dist = (r - ref[0])**2 + (g - ref[1])**2 + (b - ref[2])**2
        if dist < best_dist:
            best_dist = dist
            best_name = name
    return best_name


def run_color_extraction(batch_size=5000):
    conn = get_conn()
    cur = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)

    # Get products without enrichment
    cur.execute("""
        SELECT lp.id, lp.source, lp.color_norm
        FROM legal_products lp
        LEFT JOIN product_enrichment pe ON pe.product_id = lp.id
        WHERE pe.product_id IS NULL
        ORDER BY lp.id
        LIMIT %s
    """, (batch_size,))

    rows = cur.fetchall()
    if not rows:
        print("No products to enrich.")
        return 0

    print(f"Extracting colors for {len(rows)} products...")
    t0 = time.time()

    insert_sql = """
        INSERT INTO product_enrichment (product_id, dominant_colors, dominant_colors_hex, enriched_by)
        VALUES (%s, %s, %s, 'color_extraction')
        ON CONFLICT (product_id) DO UPDATE SET
            dominant_colors = EXCLUDED.dominant_colors,
            dominant_colors_hex = EXCLUDED.dominant_colors_hex,
            enriched_at = CURRENT_TIMESTAMP
    """

    update_color_sql = """
        UPDATE legal_products SET color_norm = %s WHERE id = %s AND (color_norm = '' OR color_norm IS NULL)
    """

    processed = 0
    colors_filled = 0

    for row in rows:
        pid = row["id"]
        source = row["source"]
        existing_color = row["color_norm"] or ""

        img_path = find_image(pid, source)
        if not img_path:
            # No image — save empty enrichment
            cur.execute(insert_sql, (pid, json.dumps([]), "{}"))
            processed += 1
            continue

        colors_float, colors_hex = extract_dominant_colors(img_path)
        cur.execute(insert_sql, (pid, json.dumps(colors_float), colors_hex))

        # If no color_norm, fill from dominant color
        if not existing_color and colors_float:
            primary_color = closest_named_color(colors_float[0])
            cur.execute(update_color_sql, (primary_color, pid))
            colors_filled += 1

        processed += 1
        if processed % 2000 == 0:
            conn.commit()
            elapsed = time.time() - t0
            print(f"  [{processed}/{len(rows)}] {processed/elapsed:.0f}/sec | colors_filled={colors_filled}")

    conn.commit()
    elapsed = time.time() - t0
    print(f"\nDone in {elapsed:.1f}s — {processed} products enriched, {colors_filled} colors filled from images")
    cur.close()
    conn.close()
    return processed


def run_full_enrichment(batch_size=100):
    """Full enrichment via Claude API — requires ANTHROPIC_API_KEY."""
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        print("ERROR: Set ANTHROPIC_API_KEY environment variable")
        sys.exit(1)

    try:
        import anthropic
    except ImportError:
        print("ERROR: pip install anthropic")
        sys.exit(1)

    client = anthropic.Anthropic(api_key=api_key)
    conn = get_conn()
    cur = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)

    # Get products with only color enrichment (no style tags yet)
    cur.execute("""
        SELECT lp.id, lp.name, lp.brand, lp.category_norm, lp.color_norm,
               lp.price, lp.source, lp.image_url
        FROM legal_products lp
        JOIN product_enrichment pe ON pe.product_id = lp.id
        WHERE pe.style_tags = '{}'
        ORDER BY lp.id
        LIMIT %s
    """, (batch_size,))

    rows = cur.fetchall()
    if not rows:
        print("No products to enrich with Claude.")
        return 0

    print(f"Enriching {len(rows)} products with Claude API...")
    t0 = time.time()

    update_sql = """
        UPDATE product_enrichment SET
            style_tags = %s,
            fit = %s,
            occasion = %s,
            material_impression = %s,
            enriched_by = 'claude',
            enriched_at = CURRENT_TIMESTAMP
        WHERE product_id = %s
    """

    processed = 0
    for row in rows:
        prompt = f"""Analyze this fashion product and return ONLY a JSON object:
Product: {row['name']}
Brand: {row['brand']}
Category: {row['category_norm']}
Color: {row['color_norm']}
Price: {row['price']}

Return JSON:
{{"style_tags": ["streetwear"|"minimalist"|"casual"|"formal"|"sporty"|"luxury"|"vintage"|"bohemian"|"preppy"|"avant-garde"],
  "fit": "oversized"|"regular"|"slim"|"relaxed"|"cropped",
  "occasion": ["everyday"|"work"|"party"|"sport"|"beach"|"formal"],
  "material_impression": "cotton"|"denim"|"leather"|"synthetic"|"wool"|"silk"|"linen"|"mixed"}}

Only include tags that clearly apply. Be conservative."""

        try:
            resp = client.messages.create(
                model="claude-haiku-4-5-20251001",
                max_tokens=200,
                messages=[{"role": "user", "content": prompt}],
            )
            text = resp.content[0].text.strip()
            # Extract JSON
            if "{" in text:
                text = text[text.index("{"):text.rindex("}") + 1]
            data = json.loads(text)

            cur.execute(update_sql, (
                data.get("style_tags", []),
                data.get("fit", ""),
                data.get("occasion", []),
                data.get("material_impression", ""),
                row["id"],
            ))
            processed += 1

            if processed % 20 == 0:
                conn.commit()
                elapsed = time.time() - t0
                print(f"  [{processed}/{len(rows)}] {processed/elapsed:.1f}/sec")

        except Exception as e:
            print(f"  Error on {row['id']}: {e}")

    conn.commit()
    elapsed = time.time() - t0
    print(f"\nDone in {elapsed:.1f}s — {processed} products enriched via Claude")
    cur.close()
    conn.close()
    return processed


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--colors", action="store_true", help="Extract dominant colors (no API needed)")
    parser.add_argument("--full", action="store_true", help="Full enrichment via Claude API")
    parser.add_argument("--batch-size", type=int, default=50000)
    args = parser.parse_args()

    if not args.colors and not args.full:
        args.colors = True

    if args.colors:
        total = 0
        while True:
            n = run_color_extraction(args.batch_size)
            total += n
            if n < args.batch_size:
                break
        print(f"Total color-enriched: {total:,}")

    if args.full:
        total = 0
        while True:
            n = run_full_enrichment(min(args.batch_size, 200))
            total += n
            if n < min(args.batch_size, 200):
                break
        print(f"Total Claude-enriched: {total:,}")
