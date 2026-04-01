"""
Scrape Adidas catalog via their public API.
Saves to the same catalog.db as Nike.

Usage:
    python scripts/scrape_adidas.py
    python scripts/scrape_adidas.py --max-pages 5
"""

import requests
import json
import time
import argparse
import sqlite3
import sys
import io
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

API_URL = "https://www.adidas.co.uk/api/plp/content-engine/search"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X)",
    "Accept": "application/json",
}

# Search queries to cover all categories
QUERIES = {
    "shoes": "shoes",
    "clothing": "clothing",
    "accessories": "accessories",
}

ITEMS_PER_PAGE = 48


def init_db(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS products (
            id TEXT PRIMARY KEY,
            style_color TEXT,
            name TEXT,
            subtitle TEXT,
            color TEXT,
            brand TEXT,
            product_type TEXT,
            gender TEXT,
            price REAL,
            original_price REAL,
            currency TEXT DEFAULT 'GBP',
            discounted INTEGER DEFAULT 0,
            url TEXT,
            image_url TEXT,
            category TEXT,
            source TEXT DEFAULT 'adidas',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()
    return conn


def fetch_page(query: str, start: int = 0) -> dict:
    params = {
        "sitePath": "gb",
        "query": query,
        "start": start,
        "count": ITEMS_PER_PAGE,
    }
    resp = requests.get(API_URL, params=params, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    return resp.json()


def parse_products(data: dict, query_category: str) -> list[dict]:
    products = []
    item_list = data.get("raw", {}).get("itemList", {})
    items = item_list.get("items", [])

    for item in items:
        product_id = item.get("productId", "")
        if not product_id:
            product_id = item.get("modelId", "")

        name = item.get("displayName", "")
        subtitle = item.get("subTitle", "")
        division = item.get("division", "")
        category = item.get("category", query_category)
        sport = item.get("sport", "")

        # Price
        price = item.get("salePrice", item.get("price", 0))
        original_price = item.get("price", price)
        if isinstance(price, str):
            price = float(price.replace(",", ".").replace("£", "").strip() or 0)
        if isinstance(original_price, str):
            original_price = float(original_price.replace(",", ".").replace("£", "").strip() or 0)

        sale_pct = item.get("salePercentage", "0%")
        discounted = 1 if sale_pct != "0%" and price < original_price else 0

        # Image - get higher resolution
        image_url = ""
        img = item.get("image", {})
        if img:
            src = img.get("src", "")
            # Upgrade resolution from w_280 to w_600
            image_url = src.replace("w_280,h_280", "w_600,h_600")

        # URL
        link = item.get("link", "")
        url = f"https://www.adidas.com{link}" if link else ""

        # Alt text often has color info
        alt = item.get("altText", "")
        color = ""
        if alt and name:
            # "Originals Brown Handball Spezial Shoes" -> extract color
            color_part = alt.replace(subtitle, "").replace(name, "").strip()
            color = color_part.strip()

        # Gender from age groups or generic
        gender = ""
        age_groups = item.get("ageGroups", [])
        if age_groups:
            gender = age_groups[0]
        unisex = item.get("unisex", False)
        if unisex:
            gender = "UNISEX"

        # Build category
        cat = f"{gender.lower()}_{category}" if gender else category

        if name:
            products.append({
                "id": f"adidas_{product_id}",
                "style_color": product_id,
                "name": name,
                "subtitle": subtitle,
                "color": color,
                "brand": "Adidas",
                "product_type": category.upper() if category else "",
                "gender": gender,
                "price": price,
                "original_price": original_price,
                "currency": "GBP",
                "discounted": discounted,
                "url": url,
                "image_url": image_url,
                "category": cat,
            })

    return products


def save_products(conn: sqlite3.Connection, products: list[dict]) -> int:
    saved = 0
    for p in products:
        try:
            conn.execute(
                """INSERT OR IGNORE INTO products
                (id, style_color, name, subtitle, color, brand, product_type, gender,
                 price, original_price, currency, discounted, url, image_url, category, source)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'adidas')""",
                (p["id"], p["style_color"], p["name"], p["subtitle"], p["color"],
                 p["brand"], p["product_type"], p["gender"], p["price"],
                 p["original_price"], p["currency"], p["discounted"],
                 p["url"], p["image_url"], p["category"]),
            )
            saved += 1
        except sqlite3.IntegrityError:
            pass
    conn.commit()
    return saved


def main():
    parser = argparse.ArgumentParser(description="Scrape Adidas catalog")
    parser.add_argument("--db", default="data/catalog.db", help="SQLite DB path")
    parser.add_argument("--max-pages", type=int, default=0, help="Max pages per query (0 = all)")
    parser.add_argument("--delay", type=float, default=1.5, help="Delay between requests")
    args = parser.parse_args()

    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    conn = init_db(args.db)

    grand_total = 0

    for query_name, query in QUERIES.items():
        print(f"\n{'='*50}")
        print(f"Query: {query_name} ({query})")

        start = 0
        page = 0
        cat_saved = 0

        while True:
            page += 1
            if args.max_pages > 0 and page > args.max_pages:
                print(f"  Reached max pages ({args.max_pages})")
                break

            try:
                data = fetch_page(query, start)
                item_list = data.get("raw", {}).get("itemList", {})
                total_items = item_list.get("count", 0)

                if page == 1:
                    print(f"  Total: {total_items} items")

                products = parse_products(data, query_name)

                if not products:
                    print(f"  Page {page}: no more products")
                    break

                saved = save_products(conn, products)
                cat_saved += saved

                total_pages = (total_items + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE
                print(f"  Page {page}/{total_pages}: {saved} saved ({cat_saved} total)")

                start += ITEMS_PER_PAGE
                if start >= total_items:
                    break

                time.sleep(args.delay)

            except requests.exceptions.HTTPError as e:
                print(f"  Page {page}: HTTP error - {e}")
                if "429" in str(e):
                    print("  Rate limited. Waiting 30s...")
                    time.sleep(30)
                    continue
                break
            except Exception as e:
                print(f"  Page {page}: error - {e}")
                break

        grand_total += cat_saved

    # Stats
    cursor = conn.execute("SELECT source, COUNT(*) FROM products GROUP BY source")
    print(f"\n{'='*50}")
    print("DB TOTALS:")
    for row in cursor:
        print(f"  {row[0]}: {row[1]} products")

    total = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    print(f"  TOTAL: {total}")

    # Verify images
    adidas_imgs = conn.execute("SELECT COUNT(*) FROM products WHERE source='adidas' AND image_url LIKE '%assets.adidas.com%'").fetchone()[0]
    adidas_total = conn.execute("SELECT COUNT(*) FROM products WHERE source='adidas'").fetchone()[0]
    print(f"\n  Adidas photos OK: {adidas_imgs}/{adidas_total}")

    conn.close()
    print(f"\nNew Adidas products: {grand_total}")
    print(f"Database: {args.db}")


if __name__ == "__main__":
    main()
