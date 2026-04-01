"""
Scrape Uniqlo catalog via their public API.
Slow and polite — 3 sec delay between requests.

Usage:
    python scripts/scrape_uniqlo.py
"""

import requests
import json
import time
import sqlite3
import sys
import io
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json",
}

API_URL = "https://www.uniqlo.com/us/api/commerce/v5/en/products"
PAGE_SIZE = 48
DELAY = 3  # seconds between requests

# Search queries to cover full catalog
QUERIES = [
    "shirt", "t-shirt", "pants", "jeans", "jacket", "dress",
    "sweater", "hoodie", "shorts", "skirt", "coat", "blazer",
    "polo", "cardigan", "socks", "underwear", "bag", "hat",
    "scarf", "fleece", "parka", "vest", "leggings", "joggers",
    "chino", "sweatpants", "tank top", "blouse", "denim",
]


def init_db(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS products (
            id TEXT PRIMARY KEY,
            style_color TEXT,
            name TEXT,
            subtitle TEXT,
            color TEXT,
            brand TEXT DEFAULT 'Uniqlo',
            product_type TEXT,
            gender TEXT,
            price REAL,
            original_price REAL,
            currency TEXT DEFAULT 'USD',
            discounted INTEGER DEFAULT 0,
            url TEXT,
            image_url TEXT,
            category TEXT,
            source TEXT DEFAULT 'uniqlo'
        )
    """)
    conn.commit()
    return conn


def fetch_page(query, offset):
    """Fetch one page of Uniqlo products."""
    resp = requests.get(API_URL, params={
        "q": query,
        "limit": PAGE_SIZE,
        "offset": offset,
    }, headers=HEADERS, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    result = data.get("result", {})
    items = result.get("items", [])
    total = result.get("pagination", {}).get("total", 0)
    return items, total


def parse_and_save(conn, items, query):
    """Parse Uniqlo items and save to DB."""
    saved = 0
    for item in items:
        product_id = item.get("productId", "")
        if not product_id:
            continue

        pid = f"uniqlo_{product_id}"
        name = item.get("name", "")
        gender = item.get("genderName", "")
        colors = item.get("colors", [])
        color_name = colors[0].get("name", "") if colors else ""
        first_color_code = colors[0].get("displayCode", "") if colors else ""

        # Price
        prices = item.get("prices", {})
        base = prices.get("base", {})
        promo = prices.get("promo", {})
        original_price = base.get("value", 0) if base else 0
        current_price = promo.get("value", original_price) if promo else original_price
        discounted = 1 if promo and promo.get("value") else 0

        # Image — first color main image
        image_url = ""
        images = item.get("images", {}).get("main", {})
        if images:
            first_img = next(iter(images.values()), {})
            image_url = first_img.get("image", "")

        # URL
        url = f"https://www.uniqlo.com/us/en/products/{product_id}"

        try:
            conn.execute(
                """INSERT OR IGNORE INTO products
                   (id, style_color, name, subtitle, color, brand, product_type,
                    gender, price, original_price, currency, discounted, url,
                    image_url, category, source)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    pid, first_color_code, name, "", color_name, "Uniqlo",
                    query, gender, current_price, original_price, "USD",
                    discounted, url, image_url, f"{gender.lower()}_{query}",
                    "uniqlo",
                ),
            )
            saved += 1
        except Exception:
            pass

    conn.commit()
    return saved


def main():
    db_path = str(Path(__file__).parent.parent / "data" / "catalog.db")
    conn = init_db(db_path)

    total_new = 0
    seen_queries = set()

    for query in QUERIES:
        print(f"\n--- {query} ---")
        offset = 0

        # First page
        time.sleep(DELAY)
        try:
            items, total = fetch_page(query, 0)
        except Exception as e:
            print(f"  Error: {e}")
            continue

        print(f"  Total: {total}")
        if not items:
            continue

        saved = parse_and_save(conn, items, query)
        total_new += saved
        offset += PAGE_SIZE

        # Remaining pages
        while offset < total:
            time.sleep(DELAY)
            try:
                items, _ = fetch_page(query, offset)
                if not items:
                    break
                saved = parse_and_save(conn, items, query)
                total_new += saved
                offset += PAGE_SIZE
            except Exception as e:
                print(f"  Error at offset {offset}: {e}")
                time.sleep(10)
                break

        # Show running count
        cur = conn.execute("SELECT COUNT(*) FROM products WHERE source='uniqlo'").fetchone()[0]
        print(f"  Saved from '{query}': {cur} total Uniqlo products")

    # Print totals
    print("\n" + "=" * 50)
    print("DB TOTALS:")
    for row in conn.execute(
        "SELECT source, COUNT(*) FROM products GROUP BY source ORDER BY COUNT(*) DESC"
    ):
        print(f"  {row[0]}: {row[1]} products")
    total = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    print(f"  TOTAL: {total}")
    print(f"\nNew Uniqlo products: {total_new}")
    print(f"Database: {db_path}")
    conn.close()


if __name__ == "__main__":
    main()
