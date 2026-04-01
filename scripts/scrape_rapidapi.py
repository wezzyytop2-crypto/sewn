"""
Скрипт для сбора каталога одежды через RapidAPI (ASOS API).

Использование:
1. Зарегистрируйся на rapidapi.com
2. Подпишись на ASOS v2 API (бесплатный план — 500 req/мес)
3. Скопируй свой API ключ
4. Запусти: python scripts/scrape_rapidapi.py --api-key YOUR_KEY
"""

import requests
import json
import time
import argparse
import sqlite3
from pathlib import Path

RAPIDAPI_HOST = "asos2.p.rapidapi.com"

# Категории ASOS для обхода
CATEGORIES = {
    "women_dresses": 8799,
    "women_tops": 4169,
    "women_jackets": 2641,
    "women_jeans": 3630,
    "women_shoes": 4172,
    "women_bags": 8730,
    "men_jackets": 3606,
    "men_tshirts": 7616,
    "men_jeans": 4208,
    "men_shoes": 4209,
    "men_hoodies": 5668,
}


def init_db(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY,
            name TEXT,
            brand TEXT,
            price REAL,
            currency TEXT,
            url TEXT,
            image_url TEXT,
            category TEXT,
            source TEXT DEFAULT 'asos',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()
    return conn


def fetch_category(api_key: str, category_id: int, offset: int = 0, limit: int = 48):
    url = "https://asos2.p.rapidapi.com/products/v2/list"
    params = {
        "store": "US",
        "offset": str(offset),
        "categoryId": str(category_id),
        "limit": str(limit),
        "country": "US",
        "sort": "freshness",
        "currency": "USD",
        "sizeSchema": "US",
        "lang": "en-US",
    }
    headers = {
        "x-rapidapi-key": api_key,
        "x-rapidapi-host": RAPIDAPI_HOST,
    }
    resp = requests.get(url, headers=headers, params=params)
    resp.raise_for_status()
    return resp.json()


def save_products(conn: sqlite3.Connection, products: list, category: str):
    saved = 0
    for p in products:
        product_id = p.get("id")
        name = p.get("name", "")
        brand = p.get("brandName", "")
        price_info = p.get("price", {}).get("current", {})
        price = price_info.get("value", 0)
        currency = price_info.get("text", "USD").replace("$", "USD").strip()
        url = f"https://www.asos.com/product/{product_id}"
        image_url = f"https://{p['imageUrl']}" if p.get("imageUrl") else ""

        try:
            conn.execute(
                "INSERT OR IGNORE INTO products (id, name, brand, price, currency, url, image_url, category) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (product_id, name, brand, price, currency, url, image_url, category),
            )
            saved += 1
        except sqlite3.IntegrityError:
            pass

    conn.commit()
    return saved


def main():
    parser = argparse.ArgumentParser(description="Scrape ASOS catalog via RapidAPI")
    parser.add_argument("--api-key", required=True, help="RapidAPI key")
    parser.add_argument("--db", default="data/catalog.db", help="SQLite DB path")
    parser.add_argument("--pages-per-category", type=int, default=5, help="Pages per category")
    parser.add_argument("--delay", type=float, default=1.5, help="Delay between requests (seconds)")
    args = parser.parse_args()

    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    conn = init_db(args.db)

    total_saved = 0

    for cat_name, cat_id in CATEGORIES.items():
        print(f"\n--- {cat_name} (id: {cat_id}) ---")

        for page in range(args.pages_per_category):
            offset = page * 48
            try:
                data = fetch_category(args.api_key, cat_id, offset=offset)
                products = data.get("products", [])

                if not products:
                    print(f"  Page {page + 1}: no more products")
                    break

                saved = save_products(conn, products, cat_name)
                total_saved += saved
                print(f"  Page {page + 1}: {saved} products saved")

                time.sleep(args.delay)

            except requests.exceptions.HTTPError as e:
                print(f"  Page {page + 1}: API error — {e}")
                if "429" in str(e):
                    print("  Rate limited. Stopping.")
                    conn.close()
                    return
                break
            except Exception as e:
                print(f"  Page {page + 1}: error — {e}")
                break

    conn.close()
    print(f"\nDone! Total products saved: {total_saved}")
    print(f"Database: {args.db}")


if __name__ == "__main__":
    main()
