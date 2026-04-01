#!/usr/bin/env python3
"""Migrate catalog data from SQLite to PostgreSQL.

Usage:
  DATABASE_URL=postgresql://user:pass@host:5432/fashion_search \
  /home/fashion-search/.venv/bin/python scripts/migrate_catalog_to_postgres.py \
    --sqlite /home/fashion-search/data/catalog.db --init-schema --truncate
"""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path
from typing import Iterable

from db_common import DEFAULT_SQLITE_PATH, is_postgres_url


PRODUCT_COLUMNS = [
    "id",
    "style_color",
    "name",
    "subtitle",
    "color",
    "brand",
    "product_type",
    "gender",
    "price",
    "original_price",
    "currency",
    "discounted",
    "url",
    "image_url",
    "category",
    "source",
    "created_at",
    "description",
    "category_norm",
    "vector_group",
    "dino_prompt",
    "norm_confidence",
]


def chunks(cursor: sqlite3.Cursor, size: int) -> Iterable[list[tuple]]:
    while True:
        rows = cursor.fetchmany(size)
        if not rows:
            break
        yield rows


def require_postgres(url: str):
    if not is_postgres_url(url):
        raise SystemExit("DATABASE_URL/--postgres-url must be a PostgreSQL URL.")


def create_schema(pg):
    pg.execute("""
        CREATE TABLE IF NOT EXISTS products (
            id TEXT PRIMARY KEY,
            style_color TEXT,
            name TEXT,
            subtitle TEXT,
            color TEXT,
            brand TEXT,
            product_type TEXT,
            gender TEXT,
            price DOUBLE PRECISION,
            original_price DOUBLE PRECISION,
            currency TEXT DEFAULT 'USD',
            discounted INTEGER DEFAULT 0,
            url TEXT,
            image_url TEXT,
            category TEXT,
            source TEXT DEFAULT 'nike',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            description TEXT DEFAULT '',
            category_norm TEXT,
            vector_group TEXT,
            dino_prompt TEXT,
            norm_confidence DOUBLE PRECISION
        )
    """)
    pg.execute("""
        CREATE TABLE IF NOT EXISTS product_images (
            id BIGSERIAL PRIMARY KEY,
            product_id TEXT NOT NULL REFERENCES products(id),
            image_url TEXT NOT NULL,
            position INTEGER DEFAULT 0
        )
    """)
    pg.execute("CREATE INDEX IF NOT EXISTS idx_product_images_pid ON product_images(product_id)")
    pg.commit()


def migrate_products(sqlite_con, pg_con, batch_size: int):
    total = sqlite_con.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    print(f"products total: {total}")

    cols = ", ".join(PRODUCT_COLUMNS)
    placeholders = ", ".join(["%s"] * len(PRODUCT_COLUMNS))
    update_cols = [c for c in PRODUCT_COLUMNS if c != "id"]
    updates = ", ".join([f"{c}=EXCLUDED.{c}" for c in update_cols])
    insert_sql = f"""
        INSERT INTO products ({cols})
        VALUES ({placeholders})
        ON CONFLICT (id) DO UPDATE SET {updates}
    """

    cur = sqlite_con.execute(f"SELECT {cols} FROM products ORDER BY id")
    processed = 0
    for batch in chunks(cur, batch_size):
        with pg_con.cursor() as pg_cur:
            pg_cur.executemany(insert_sql, batch)
        pg_con.commit()
        processed += len(batch)
        print(f"products migrated: {processed}/{total}", flush=True)


def migrate_images(sqlite_con, pg_con, batch_size: int):
    total = sqlite_con.execute("SELECT COUNT(*) FROM product_images").fetchone()[0]
    print(f"product_images total: {total}")
    insert_sql = """
        INSERT INTO product_images (product_id, image_url, position)
        VALUES (%s, %s, %s)
    """
    cur = sqlite_con.execute(
        "SELECT product_id, image_url, position FROM product_images ORDER BY id"
    )
    processed = 0
    for batch in chunks(cur, batch_size):
        with pg_con.cursor() as pg_cur:
            pg_cur.executemany(insert_sql, batch)
        pg_con.commit()
        processed += len(batch)
        print(f"product_images migrated: {processed}/{total}", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sqlite", default=DEFAULT_SQLITE_PATH, help="Path to SQLite catalog.db")
    parser.add_argument("--postgres-url", default="", help="Override PostgreSQL URL (else use DATABASE_URL)")
    parser.add_argument("--batch-size", type=int, default=1000)
    parser.add_argument("--init-schema", action="store_true", help="Create schema if missing")
    parser.add_argument("--truncate", action="store_true", help="Truncate target tables before insert")
    parser.add_argument("--skip-images", action="store_true")
    args = parser.parse_args()

    sqlite_path = Path(args.sqlite)
    if not sqlite_path.exists():
        raise SystemExit(f"SQLite DB not found: {sqlite_path}")

    pg_url = (args.postgres_url or "").strip()
    if not pg_url:
        import os
        pg_url = os.getenv("DATABASE_URL", "").strip()
    require_postgres(pg_url)

    try:
        import psycopg
    except ImportError as exc:
        raise SystemExit("psycopg is required. Install: pip install psycopg[binary]") from exc

    sqlite_con = sqlite3.connect(str(sqlite_path))
    pg_con = psycopg.connect(pg_url)

    try:
        if args.init_schema:
            print("creating schema...", flush=True)
            create_schema(pg_con)

        if args.truncate:
            print("truncating target tables...", flush=True)
            pg_con.execute("TRUNCATE TABLE product_images, products RESTART IDENTITY CASCADE")
            pg_con.commit()

        migrate_products(sqlite_con, pg_con, args.batch_size)
        if not args.skip_images:
            migrate_images(sqlite_con, pg_con, args.batch_size)

        pg_products = pg_con.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        pg_images = pg_con.execute("SELECT COUNT(*) FROM product_images").fetchone()[0]
        print(f"postgres counts: products={pg_products}, product_images={pg_images}", flush=True)
    finally:
        sqlite_con.close()
        pg_con.close()


if __name__ == "__main__":
    main()
