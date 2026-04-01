"""
Normalize product categories in catalog.db and prepare clean input for vector generation.

Outputs:
- Updates products table with:
  - category_norm
  - vector_group
  - dino_prompt
  - norm_confidence
- data/items_for_vectors.csv
- data/reports/category_norm_counts.csv
- data/reports/vector_group_counts.csv
- data/reports/unmapped_examples.csv
"""

from __future__ import annotations

import argparse
import csv
import re
import sqlite3
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "catalog.db"
OUT_CSV = ROOT / "data" / "items_for_vectors.csv"
REPORTS_DIR = ROOT / "data" / "reports"


def _clean(text: str | None) -> str:
    if not text:
        return ""
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    text = text.lower()
    text = text.replace("-", " ").replace("_", " ")
    text = re.sub(r"[^a-z0-9\s]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _compile_patterns(patterns: Iterable[tuple[str, str]]) -> list[tuple[str, re.Pattern[str]]]:
    return [(label, re.compile(pattern, re.IGNORECASE)) for label, pattern in patterns]


PATTERNS = _compile_patterns(
    [
        ("sneakers", r"\b(sneakers?|trainers?|low top|high top)\b"),
        ("boots", r"\b(boots?|stiefel|ankle boots?|knee high|bottines?)\b"),
        ("heels", r"\b(heels?|pumps?|stiletto|court shoes?)\b"),
        ("sandals", r"\b(sandals?|sandale[n]?|slides?|flip flops?|espadrilles?)\b"),
        ("loafers", r"\b(loafers?|moccasins?)\b"),
        ("flats", r"\b(flats?|ballet flats?)\b"),
        ("shoes", r"\b(shoe|shoes|footwear|schuh|schuhe|chaussure)\b"),
        ("bag", r"\b(bags?|sacs?|tasche|taschen|tote|clutch|cross body|crossbody|shoulder bag|mini bag|bucket bag|pouch|backpack)\b"),
        ("wallet", r"\b(wallet|portemonnaie|coin purse|muenztasche|geldborse)\b"),
        ("jacket", r"\b(jackets?|veste|vestes|gilet|gilets|bomber|windbreaker|anorak|overshirt|coach jacket|cazadora|chaqueta|sobrecamisa|jeansjacke)\b"),
        ("coat", r"\b(coats?|manteau|manteaux|regenmantel|trench|trenchcoat|overcoat|parkas?|gabardina|abrigo|duffle|mantel)\b"),
        ("blazer", r"\b(blazers?|suit jacket)\b"),
        ("hoodie", r"\b(hoodies?|sweatshirts?|fleece|sudadera)\b"),
        ("sweater", r"\b(sweaters?|jumpers?|pullovers?|strick|knitwear|knit|jersey|cardigans?|turtleneck)\b"),
        ("tshirt", r"\b(t shirts?|tees?|tshirts?|camisetas?|graphic tee)\b"),
        ("shirt", r"\b(shirts?|hemd|hemden|chemise|camisa|camisas|polo|button down|blouse|blouses)\b"),
        ("top", r"\b(tops?|tank|tanktop|cami|bodysuits?)\b"),
        ("jeans", r"\b(jean|denim)\b"),
        ("pants", r"\b(pant|pants|hose|hosen|trouser|trousers|pantalon|wide leg|straight leg|skinny|flared|tapered|jogginghose)\b"),
        ("shorts", r"\b(short|shorts|bermuda|bermudas)\b"),
        ("skirt", r"\b(skirt|skirts|rock|roecke)\b"),
        ("dress", r"\b(dress|dresses|robe|robes|kleid|kleider|gown|gowns|vestido|midi dress|maxi dress|mini dress)\b"),
        ("jumpsuit", r"\b(jumpsuit|jumpsuits|playsuit|playsuits|romper|rompers)\b"),
        ("underwear", r"\b(underwear|briefs?|boxers?|bralette|bras?|lingerie)\b"),
        ("swimwear", r"\b(swim|swimwear|bikini|bikinis|one piece|trunks?|bano)\b"),
        ("activewear", r"\b(legging|track pant|training|gym|sport)\b"),
        ("socks", r"\b(sock|socks|hosiery)\b"),
        ("hat", r"\b(cap|caps|hat|hats|beanie|beanies|bucket hat)\b"),
        ("scarf", r"\b(scarf|scarves)\b"),
        ("belt", r"\b(belt|belts|gurtel)\b"),
        ("sunglasses", r"\b(sunglass|sunglasses|aviator|round frame|square frame)\b"),
        ("jewelry", r"\b(jewelry|jewellery|ring|rings|necklace|necklaces|earring|earrings|bracelet|bracelets|chain|chains)\b"),
        ("watch", r"\b(watch|watches)\b"),
        ("tie", r"\b(tie|ties|bow tie|fliege)\b"),
    ]
)


VECTOR_GROUP_MAP = {
    "sneakers": "shoes",
    "boots": "shoes",
    "heels": "shoes",
    "sandals": "shoes",
    "loafers": "shoes",
    "flats": "shoes",
    "shoes": "shoes",
    "bag": "bag",
    "wallet": "bag",
    "jacket": "outerwear",
    "coat": "outerwear",
    "blazer": "outerwear",
    "hoodie": "top",
    "sweater": "top",
    "tshirt": "top",
    "shirt": "top",
    "top": "top",
    "jeans": "bottom",
    "pants": "bottom",
    "shorts": "bottom",
    "skirt": "bottom",
    "dress": "dress",
    "jumpsuit": "dress",
    "underwear": "underwear",
    "swimwear": "swimwear",
    "activewear": "activewear",
    "socks": "accessory",
    "hat": "accessory",
    "scarf": "accessory",
    "belt": "accessory",
    "sunglasses": "accessory",
    "jewelry": "accessory",
    "watch": "accessory",
    "tie": "accessory",
}


PROMPT_MAP = {
    "top": "top clothing item",
    "outerwear": "jacket or coat clothing item",
    "bottom": "pants or jeans or skirt clothing item",
    "dress": "dress clothing item",
    "shoes": "shoe item",
    "bag": "bag item",
    "accessory": "fashion accessory item",
    "underwear": "underwear item",
    "swimwear": "swimwear item",
    "activewear": "activewear clothing item",
    "unknown": "fashion clothing item",
}


def classify(row: sqlite3.Row) -> tuple[str, str, str, float]:
    source = _clean(row["source"])
    category = _clean(row["category"])
    product_type = _clean(row["product_type"])
    name = _clean(row["name"])
    subtitle = _clean(row["subtitle"])
    description = _clean(row["description"])
    url = _clean(row["url"])

    text = " ".join([category, product_type, name, subtitle, description, url, source]).strip()
    if not text:
        return ("unknown", "unknown", PROMPT_MAP["unknown"], 0.0)

    hit_scores: dict[str, int] = {}
    for label, rx in PATTERNS:
        count = len(rx.findall(text))
        if count > 0:
            hit_scores[label] = count

    if hit_scores:
        # prioritize with score first, then deterministic label order (pattern order)
        best = max(hit_scores.items(), key=lambda kv: kv[1])[0]
        confidence = min(1.0, 0.55 + 0.12 * hit_scores[best])
    else:
        # fallback from coarse category/product_type
        coarse = f"{category} {product_type}"
        if "shoe" in coarse or "footwear" in coarse:
            best = "shoes"
            confidence = 0.5
        elif "bag" in coarse:
            best = "bag"
            confidence = 0.5
        elif "dress" in coarse:
            best = "dress"
            confidence = 0.5
        elif "accessor" in coarse:
            best = "hat"
            confidence = 0.4
        elif "apparel" in coarse or "clothing" in coarse or "tops" in coarse:
            best = "top"
            confidence = 0.35
        elif "pants" in coarse:
            best = "pants"
            confidence = 0.45
        else:
            best = "unknown"
            confidence = 0.0

    vector_group = VECTOR_GROUP_MAP.get(best, "unknown")
    prompt = PROMPT_MAP[vector_group]
    return best, vector_group, prompt, confidence


def ensure_columns(conn: sqlite3.Connection) -> None:
    existing = {r[1] for r in conn.execute("PRAGMA table_info(products)").fetchall()}
    wanted = {
        "category_norm": "TEXT",
        "vector_group": "TEXT",
        "dino_prompt": "TEXT",
        "norm_confidence": "REAL",
    }
    for col, coltype in wanted.items():
        if col not in existing:
            conn.execute(f"ALTER TABLE products ADD COLUMN {col} {coltype}")


def normalize_catalog(conn: sqlite3.Connection) -> tuple[int, Counter[str], Counter[str], int]:
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT id, source, category, product_type, name, subtitle, description, url
        FROM products
        """
    ).fetchall()

    category_counts: Counter[str] = Counter()
    group_counts: Counter[str] = Counter()
    unknown_count = 0
    updates = []

    for row in rows:
        category_norm, vector_group, dino_prompt, conf = classify(row)
        if category_norm == "unknown":
            unknown_count += 1
        category_counts[category_norm] += 1
        group_counts[vector_group] += 1
        updates.append((category_norm, vector_group, dino_prompt, conf, row["id"]))

    conn.executemany(
        """
        UPDATE products
        SET category_norm = ?, vector_group = ?, dino_prompt = ?, norm_confidence = ?
        WHERE id = ?
        """,
        updates,
    )
    conn.commit()
    return len(rows), category_counts, group_counts, unknown_count


def export_items_for_vectors(conn: sqlite3.Connection, out_csv: Path, include_unknown: bool) -> int:
    # Export all rows from product_images; fallback to products.image_url only if no product_images exists.
    pi_rows = conn.execute(
        """
        SELECT
          p.id AS product_id,
          COALESCE(pi.position, 0) AS image_position,
          pi.image_url AS image_url,
          p.category_norm,
          p.vector_group,
          p.dino_prompt,
          p.norm_confidence,
          p.source,
          p.name,
          p.brand
        FROM products p
        JOIN product_images pi ON pi.product_id = p.id
        WHERE pi.image_url IS NOT NULL
        """
    ).fetchall()
    fallback_rows = conn.execute(
        """
        SELECT
          p.id AS product_id,
          0 AS image_position,
          p.image_url AS image_url,
          p.category_norm,
          p.vector_group,
          p.dino_prompt,
          p.norm_confidence,
          p.source,
          p.name,
          p.brand
        FROM products p
        WHERE p.image_url IS NOT NULL
          AND NOT EXISTS (
            SELECT 1
            FROM product_images pi
            WHERE pi.product_id = p.id
          )
        """
    ).fetchall()
    rows = list(pi_rows) + list(fallback_rows)

    out_csv.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    seen: set[tuple[str, str]] = set()
    with out_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "id",
                "product_id",
                "image_position",
                "image_url",
                "category",
                "vector_group",
                "dino_prompt",
                "norm_confidence",
                "source",
                "name",
                "brand",
            ]
        )
        for row in rows:
            product_id = row[0]
            image_position = int(row[1] or 0)
            image_url = row[2] or ""
            if not image_url.strip():
                continue
            if image_url.lower().endswith(".svg"):
                continue
            dedupe_key = (str(product_id), image_url.strip())
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            category_norm = row[3] or "unknown"
            if not include_unknown and category_norm == "unknown":
                continue
            image_item_id = f"{product_id}__img{image_position}"
            w.writerow(
                [
                    image_item_id,
                    product_id,
                    image_position,
                    image_url,
                    row[3],  # category_norm
                    row[4],  # vector_group
                    row[5],  # dino_prompt
                    row[6],  # norm_confidence
                    row[7],  # source
                    row[8],  # name
                    row[9],  # brand
                ]
            )
            written += 1
    return written


def write_reports(
    category_counts: Counter[str],
    group_counts: Counter[str],
    conn: sqlite3.Connection,
) -> None:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    with (REPORTS_DIR / "category_norm_counts.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["category_norm", "count"])
        for k, v in category_counts.most_common():
            w.writerow([k, v])

    with (REPORTS_DIR / "vector_group_counts.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["vector_group", "count"])
        for k, v in group_counts.most_common():
            w.writerow([k, v])

    rows = conn.execute(
        """
        SELECT id, source, category, product_type, name, subtitle
        FROM products
        WHERE category_norm = 'unknown'
        ORDER BY source, id
        LIMIT 1000
        """
    ).fetchall()
    with (REPORTS_DIR / "unmapped_examples.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["id", "source", "category", "product_type", "name", "subtitle"])
        w.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=DB_PATH, help="Path to catalog.db")
    parser.add_argument(
        "--out",
        type=Path,
        default=OUT_CSV,
        help="Output CSV for vector pipeline (id,image_url,category,...)",
    )
    parser.add_argument(
        "--include-unknown",
        action="store_true",
        help="Include rows with category_norm='unknown' into vector CSV (default: excluded).",
    )
    args = parser.parse_args()

    if not args.db.exists():
        raise FileNotFoundError(f"Database not found: {args.db}")

    conn = sqlite3.connect(str(args.db))
    try:
        ensure_columns(conn)
        total, category_counts, group_counts, unknown_count = normalize_catalog(conn)
        exported = export_items_for_vectors(conn, args.out, include_unknown=args.include_unknown)
        write_reports(category_counts, group_counts, conn)
    finally:
        conn.close()

    print(f"Total products: {total}")
    print(f"Unknown normalized category: {unknown_count}")
    print(f"Exported items for vectors: {exported}")
    print(f"Vector CSV: {args.out}")
    print(f"Reports dir: {REPORTS_DIR}")


if __name__ == "__main__":
    main()
