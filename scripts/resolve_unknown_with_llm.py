"""
Third-pass category normalization for rows where category_norm='unknown' using OpenAI.

What it does:
1) Reads unknown products from catalog.db
2) Sends rows in batches to an LLM classifier
3) Updates products.category_norm/vector_group/dino_prompt/norm_confidence
4) Rebuilds:
   - data/items_for_vectors.csv (unknown excluded)
   - data/reports/category_norm_counts.csv
   - data/reports/vector_group_counts.csv
   - data/reports/unmapped_examples.csv

Usage:
  python scripts/resolve_unknown_with_llm.py --model gpt-4.1-mini --limit 5000
  python scripts/resolve_unknown_with_llm.py --resume --batch-size 30
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sqlite3
import time
from collections import Counter
from pathlib import Path
from typing import Any, TypeVar

from openai import OpenAI


ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "catalog.db"
OUT_CSV = ROOT / "data" / "items_for_vectors.csv"
REPORTS_DIR = ROOT / "data" / "reports"
PROGRESS_JSONL = REPORTS_DIR / "llm_unknown_progress.jsonl"

CATEGORY_CHOICES = [
    "sneakers",
    "boots",
    "heels",
    "sandals",
    "loafers",
    "flats",
    "shoes",
    "bag",
    "wallet",
    "jacket",
    "coat",
    "blazer",
    "hoodie",
    "sweater",
    "tshirt",
    "shirt",
    "top",
    "jeans",
    "pants",
    "shorts",
    "skirt",
    "dress",
    "jumpsuit",
    "underwear",
    "swimwear",
    "activewear",
    "socks",
    "hat",
    "scarf",
    "belt",
    "sunglasses",
    "jewelry",
    "watch",
    "tie",
    "unknown",
]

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
    "unknown": "unknown",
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


def get_unknown_rows(conn: sqlite3.Connection, limit: int | None, offset: int) -> list[sqlite3.Row]:
    conn.row_factory = sqlite3.Row
    sql = """
      SELECT id, source, category, product_type, name, subtitle, description, url
      FROM products
      WHERE category_norm = 'unknown'
      ORDER BY id
    """
    params: list[Any] = []
    if limit is not None:
        sql += " LIMIT ? OFFSET ?"
        params.extend([limit, offset])
    elif offset > 0:
        sql += " LIMIT -1 OFFSET ?"
        params.append(offset)
    return conn.execute(sql, params).fetchall()


def load_progress() -> set[str]:
    if not PROGRESS_JSONL.exists():
        return set()
    done: set[str] = set()
    with PROGRESS_JSONL.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                # Only successful records are treated as completed.
                # Failed attempts include "error" and must be retried on --resume.
                if "id" in obj and "error" not in obj:
                    done.add(str(obj["id"]))
            except json.JSONDecodeError:
                continue
    return done


def append_progress(records: list[dict[str, Any]]) -> None:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    with PROGRESS_JSONL.open("a", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


T = TypeVar("T")


def chunked(arr: list[T], size: int) -> list[list[T]]:
    return [arr[i : i + size] for i in range(0, len(arr), size)]


def _make_user_payload(batch: list[sqlite3.Row]) -> str:
    items = []
    for row in batch:
        items.append(
            {
                "id": row["id"],
                "source": row["source"] or "",
                "category": row["category"] or "",
                "product_type": row["product_type"] or "",
                "name": row["name"] or "",
                "subtitle": row["subtitle"] or "",
                "description": (row["description"] or "")[:280],
                "url": row["url"] or "",
            }
        )
    return json.dumps({"items": items}, ensure_ascii=False)


def classify_batch(
    client: OpenAI,
    model: str,
    batch: list[sqlite3.Row],
    retries: int = 4,
) -> list[dict[str, Any]]:
    system = (
        "You are a strict fashion product classifier. "
        "Classify each item into exactly one category_norm from this list: "
        + ", ".join(CATEGORY_CHOICES)
        + ". "
        "Return JSON only with shape: "
        '{"items":[{"id":"...","category_norm":"...","confidence":0.0-1.0}]} '
        "Use unknown only if category cannot be inferred."
    )
    user = _make_user_payload(batch)

    delay = 1.0
    for attempt in range(retries):
        try:
            resp = client.chat.completions.create(
                model=model,
                temperature=0,
                response_format={"type": "json_object"},
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            )
            content = resp.choices[0].message.content or "{}"
            data = json.loads(content)
            items = data.get("items", [])
            out: list[dict[str, Any]] = []
            by_id = {str(x["id"]): x for x in items if isinstance(x, dict) and "id" in x}

            for row in batch:
                rid = str(row["id"])
                pred = by_id.get(rid, {})
                cat = str(pred.get("category_norm", "unknown")).strip().lower()
                conf_raw = pred.get("confidence", 0.0)
                try:
                    conf = float(conf_raw)
                except Exception:
                    conf = 0.0
                if cat not in CATEGORY_CHOICES:
                    cat = "unknown"
                    conf = 0.0
                out.append({"id": rid, "category_norm": cat, "confidence": max(0.0, min(conf, 1.0))})
            return out
        except Exception:
            if attempt == retries - 1:
                raise
            time.sleep(delay)
            delay *= 2.0
    return []


def update_rows(conn: sqlite3.Connection, records: list[dict[str, Any]]) -> None:
    updates = []
    for r in records:
        category_norm = r["category_norm"]
        vector_group = VECTOR_GROUP_MAP.get(category_norm, "unknown")
        prompt = PROMPT_MAP[vector_group]
        conf = float(r["confidence"])
        updates.append((category_norm, vector_group, prompt, conf, r["id"]))

    conn.executemany(
        """
        UPDATE products
        SET category_norm = ?, vector_group = ?, dino_prompt = ?, norm_confidence = ?
        WHERE id = ?
        """,
        updates,
    )
    conn.commit()


def export_items_for_vectors(conn: sqlite3.Connection, out_csv: Path) -> int:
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
        WHERE p.category_norm != 'unknown'
          AND pi.image_url IS NOT NULL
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
        WHERE p.category_norm != 'unknown'
          AND p.image_url IS NOT NULL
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


def write_reports(conn: sqlite3.Connection) -> None:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    cat_rows = conn.execute(
        "SELECT category_norm, COUNT(*) FROM products GROUP BY category_norm ORDER BY COUNT(*) DESC"
    ).fetchall()
    with (REPORTS_DIR / "category_norm_counts.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["category_norm", "count"])
        w.writerows(cat_rows)

    grp_rows = conn.execute(
        "SELECT vector_group, COUNT(*) FROM products GROUP BY vector_group ORDER BY COUNT(*) DESC"
    ).fetchall()
    with (REPORTS_DIR / "vector_group_counts.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["vector_group", "count"])
        w.writerows(grp_rows)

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
    parser.add_argument("--db", type=Path, default=DB_PATH)
    parser.add_argument("--model", type=str, default="gpt-4.1-mini")
    parser.add_argument("--batch-size", type=int, default=30)
    parser.add_argument("--limit", type=int, default=5000)
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if not args.db.exists():
        raise FileNotFoundError(f"Database not found: {args.db}")

    if not args.dry_run and not os.getenv("OPENAI_API_KEY"):
        raise RuntimeError("OPENAI_API_KEY is not set")

    conn = sqlite3.connect(str(args.db))
    try:
        rows = get_unknown_rows(conn, args.limit, args.offset)
        if args.resume:
            done = load_progress()
            rows = [r for r in rows if str(r["id"]) not in done]
        print(f"Unknown rows selected: {len(rows)}")
        if not rows:
            exported = export_items_for_vectors(conn, OUT_CSV)
            write_reports(conn)
            print(f"Nothing to classify. Exported vectors CSV rows: {exported}")
            return

        if args.dry_run:
            print("Dry run mode, no API calls.")
            return

        client = OpenAI()
        processed = 0
        changed = 0
        errors = 0
        pred_counts: Counter[str] = Counter()

        for batch in chunked(rows, args.batch_size):
            try:
                records = classify_batch(client, args.model, batch)
                update_rows(conn, records)
                append_progress(records)
                processed += len(records)
                for r in records:
                    pred_counts[r["category_norm"]] += 1
                    if r["category_norm"] != "unknown":
                        changed += 1
            except Exception as e:
                errors += len(batch)
                # mark failed batch in progress log for resume transparency
                fallback = [{"id": str(r["id"]), "category_norm": "unknown", "confidence": 0.0, "error": str(e)} for r in batch]
                append_progress(fallback)

            if processed and processed % (args.batch_size * 10) == 0:
                print(
                    f"Processed={processed}, changed={changed}, errors={errors}, top={pred_counts.most_common(8)}"
                )

        exported = export_items_for_vectors(conn, OUT_CSV)
        write_reports(conn)

        remaining = conn.execute("SELECT COUNT(*) FROM products WHERE category_norm='unknown'").fetchone()[0]
        print("Done")
        print(f"Processed: {processed}")
        print(f"Changed from unknown: {changed}")
        print(f"Errors: {errors}")
        print(f"Remaining unknown in DB: {remaining}")
        print(f"Exported rows for vectors: {exported}")
        print(f"Progress log: {PROGRESS_JSONL}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
