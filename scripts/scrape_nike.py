"""
Скрипт для сбора ПОЛНОГО каталога Nike через внутренний API.
Бесплатно, без ключей, ~7500 товаров.

Использование:
    python scripts/scrape_nike.py
    python scripts/scrape_nike.py --max-pages 10    # только 10 страниц (~480 товаров)
    python scripts/scrape_nike.py --max-pages 0     # ВСЕ страницы (~7500 товаров)
"""

import requests
import json
import time
import argparse
import sqlite3
from pathlib import Path

API_URL = "https://api.nike.com/product_feed/rollup_threads/v2"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json",
    "nike-api-caller-id": "com.nike:commerce.nikedotcom.web",
}

# No category filter needed — we fetch everything and classify by productType + gender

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
            currency TEXT DEFAULT 'USD',
            discounted INTEGER DEFAULT 0,
            url TEXT,
            image_url TEXT,
            category TEXT,
            source TEXT DEFAULT 'nike',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()
    return conn


def fetch_page(anchor: int = 0) -> dict:
    params = [
        ("filter", "marketplace(US)"),
        ("filter", "language(en)"),
        ("anchor", anchor),
        ("count", ITEMS_PER_PAGE),
        ("consumerChannelId", "d9a5bc42-4b9c-4976-858a-f159cf99c647"),
    ]
    resp = requests.get(API_URL, params=params, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    return resp.json()


def parse_products(data: dict) -> list[dict]:
    products = []
    for obj in data.get("objects", []):
        for pi in obj.get("productInfo", []):
            content = pi.get("productContent", {})
            merch = pi.get("merchProduct", {})
            price_info = pi.get("merchPrice", {})
            images = pi.get("imageUrls", {})

            style_color = merch.get("styleColor", "")
            product_id = merch.get("id", style_color)

            name = content.get("title", "")
            subtitle = content.get("subtitle", "")
            color = content.get("colorDescription", "")
            brand = merch.get("brand", "Nike")
            product_type = merch.get("productType", "")
            genders = merch.get("genders", [])
            gender = genders[0] if genders else ""

            price = price_info.get("currentPrice", 0)
            original_price = price_info.get("fullPrice", price)
            currency = price_info.get("currency", "USD")
            discounted = 1 if price_info.get("discounted", False) else 0

            # Get image from publishedContent (static.nike.com CDN - publicly accessible)
            image_url = ""
            pub_nodes = obj.get("publishedContent", {}).get("nodes", [])
            for node in pub_nodes:
                for subnode in node.get("nodes", []):
                    sq = subnode.get("properties", {}).get("squarish", {}).get("url", "")
                    if sq:
                        image_url = sq
                        break
                if image_url:
                    break
            # Fallback to secure-images URL
            if not image_url:
                image_url = images.get("productImageUrl", "")

            # Build product URL
            url = f"https://www.nike.com/t/{style_color}" if style_color else ""

            # Auto-categorize: gender_producttype (e.g. mens_footwear, womens_apparel)
            category = f"{gender.lower()}_{product_type.lower()}" if gender and product_type else product_type.lower()

            if name:
                products.append({
                    "id": product_id,
                    "style_color": style_color,
                    "name": name,
                    "subtitle": subtitle,
                    "color": color,
                    "brand": brand,
                    "product_type": product_type,
                    "gender": gender,
                    "price": price,
                    "original_price": original_price,
                    "currency": currency,
                    "discounted": discounted,
                    "url": url,
                    "image_url": image_url,
                    "category": category,
                })

    return products


def save_products(conn: sqlite3.Connection, products: list[dict]) -> int:
    saved = 0
    for p in products:
        try:
            conn.execute(
                """INSERT OR IGNORE INTO products
                (id, style_color, name, subtitle, color, brand, product_type, gender,
                 price, original_price, currency, discounted, url, image_url, category)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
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
    parser = argparse.ArgumentParser(description="Scrape Nike catalog via internal API")
    parser.add_argument("--db", default="data/catalog.db", help="SQLite DB path")
    parser.add_argument("--max-pages", type=int, default=0, help="Max pages per category (0 = all)")
    parser.add_argument("--delay", type=float, default=1.0, help="Delay between requests")
    args = parser.parse_args()

    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    conn = init_db(args.db)

    total_saved = 0
    anchor = 0
    page = 0

    print("Fetching ALL Nike products...")

    while True:
        page += 1
        if args.max_pages > 0 and page > args.max_pages:
            print(f"Reached max pages ({args.max_pages})")
            break

        try:
            data = fetch_page(anchor)
            pages_info = data.get("pages", {})
            total_pages = pages_info.get("totalPages", 0)
            total_items = pages_info.get("totalResources", 0)

            if page == 1:
                print(f"Total: {total_items} items, {total_pages} pages")

            products = parse_products(data)

            if not products:
                print(f"Page {page}: no more products")
                break

            saved = save_products(conn, products)
            total_saved += saved
            print(f"Page {page}/{total_pages}: {saved} saved ({total_saved} total)")

            anchor += ITEMS_PER_PAGE
            if anchor >= total_items:
                break

            time.sleep(args.delay)

        except requests.exceptions.HTTPError as e:
            print(f"Page {page}: HTTP error — {e}")
            if "429" in str(e):
                print("Rate limited. Waiting 30s...")
                time.sleep(30)
                continue
            break
        except Exception as e:
            print(f"Page {page}: error — {e}")
            break

    # Stats
    cursor = conn.execute("SELECT COUNT(*) FROM products")
    total_in_db = cursor.fetchone()[0]

    cursor = conn.execute("SELECT category, COUNT(*) FROM products GROUP BY category")
    print(f"\n{'='*50}")
    print("RESULTS:")
    for row in cursor:
        print(f"  {row[0]}: {row[1]} products")

    conn.close()
    print(f"\nTotal products in DB: {total_in_db}")
    print(f"Database: {args.db}")


if __name__ == "__main__":
    main()
