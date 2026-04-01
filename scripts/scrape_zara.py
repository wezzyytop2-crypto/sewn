"""
Scrape Zara catalog via their public API.
Usage:
    python scripts/scrape_zara.py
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

BASE_URL = "https://www.zara.com/us/en"
IMAGE_BASE = "https://static.zara.net/assets/public"

# Key categories to scrape
CATEGORIES = {
    # Women
    "women_dresses": 2420896,
    "women_tops": 2419940,
    "women_jackets": 2417772,
    "women_outerwear": 2419032,
    "women_knitwear": 2420843,
    "women_shirts": 2420853,
    "women_pants": 2420876,
    "women_jeans": 2420877,
    "women_skirts": 2420883,
    "women_shoes": 2420874,
    "women_blazers": 2420942,
    "women_suits": 2630707,
    "women_swimwear": 2418954,
    "women_best_sellers": 2491343,
    # Men
    "men_knitwear": 2578029,
    "men_pants": 2551442,
    "men_jeans": 2458835,
    "men_shirts": 2579028,
    "men_hoodies": 2579029,
    "men_tshirts": 2578528,
    "men_polos": 2578030,
    "men_suits": 2431955,
    "men_shoes": 2436946,
    "men_jackets": 2578529,
    "men_best_sellers": 2431948,
    "men_shorts": 2436950,
    "men_swimwear": 2436945,
}


def init_db(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS products (
            id TEXT PRIMARY KEY,
            style_color TEXT,
            name TEXT,
            subtitle TEXT,
            color TEXT,
            brand TEXT DEFAULT 'Zara',
            product_type TEXT,
            gender TEXT,
            price REAL,
            original_price REAL,
            currency TEXT DEFAULT 'USD',
            discounted INTEGER DEFAULT 0,
            url TEXT,
            image_url TEXT,
            category TEXT,
            source TEXT DEFAULT 'zara'
        )
    """)
    conn.commit()
    return conn


def get_image_url(xmedia_list):
    """Extract best image URL from xmedia array."""
    for xm in xmedia_list:
        if xm.get("type") == "image":
            path = xm.get("path", "")
            name = xm.get("name", "")
            if path and name:
                return f"https://static.zara.net/assets/public{path}/{name}.jpg?ts=1&w=750"
    return ""


def fetch_category(cat_id):
    """Fetch all products from a Zara category."""
    resp = requests.get(
        f"{BASE_URL}/category/{cat_id}/products",
        headers=HEADERS,
        timeout=20,
    )
    resp.raise_for_status()
    return resp.json()


def parse_products(data, category_name):
    """Parse products from Zara API response."""
    products = []
    seen_ids = set()

    for pg in data.get("productGroups", []):
        for el in pg.get("elements", []):
            for cc in el.get("commercialComponents", []):
                if cc.get("type") != "Product":
                    continue

                product_id = str(cc.get("id", ""))
                if product_id in seen_ids:
                    continue
                seen_ids.add(product_id)

                name = cc.get("name", "")
                section = cc.get("sectionName", "")
                price_raw = cc.get("price", 0)
                price = price_raw / 100.0 if price_raw else 0
                reference = cc.get("reference", "")
                display_ref = ""
                family = cc.get("familyName", "")

                # Get color and image from detail
                detail = cc.get("detail", {})
                display_ref = detail.get("displayReference", "")
                colors = detail.get("colors", [])

                color_name = ""
                image_url = ""
                if colors:
                    color_name = colors[0].get("name", "")
                    xmedia = colors[0].get("xmedia", [])
                    image_url = get_image_url(xmedia)

                # If no image from detail, try top-level xmedia
                if not image_url:
                    xmedia = cc.get("xmedia", [])
                    image_url = get_image_url(xmedia)

                # Build URL — use seo field if available, otherwise minimal format
                seo = cc.get("seo", {})
                seo_keyword = seo.get("keyword", "") or seo.get("seoProductId", "")
                if seo_keyword:
                    url = f"https://www.zara.com/us/en/{seo_keyword}-p{product_id}.html"
                else:
                    url = f"https://www.zara.com/us/en/-p{product_id}.html"

                # Determine gender
                gender = "WOMEN" if "WOMAN" in section.upper() else "MEN"

                products.append({
                    "id": product_id,
                    "style_color": display_ref or reference,
                    "name": name,
                    "subtitle": section,
                    "color": color_name,
                    "brand": "Zara",
                    "product_type": family or category_name.split("_", 1)[-1].upper(),
                    "gender": gender,
                    "price": price,
                    "original_price": price,
                    "currency": "USD",
                    "discounted": 0,
                    "url": url,
                    "image_url": image_url,
                    "category": category_name,
                    "source": "zara",
                })

    return products


def save_products(conn, products):
    """Save products to DB, skip duplicates."""
    saved = 0
    for p in products:
        try:
            conn.execute(
                """INSERT OR IGNORE INTO products
                   (id, style_color, name, subtitle, color, brand, product_type,
                    gender, price, original_price, currency, discounted, url,
                    image_url, category, source)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    p["id"], p["style_color"], p["name"], p["subtitle"],
                    p["color"], p["brand"], p["product_type"], p["gender"],
                    p["price"], p["original_price"], p["currency"],
                    p["discounted"], p["url"], p["image_url"],
                    p["category"], p["source"],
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
    for cat_name, cat_id in CATEGORIES.items():
        time.sleep(1.5)
        try:
            data = fetch_category(cat_id)
            products = parse_products(data, cat_name)
            saved = save_products(conn, products)
            total_new += saved
            print(f"  {cat_name} ({cat_id}): {len(products)} found, {saved} saved")
        except Exception as e:
            print(f"  {cat_name} ({cat_id}): Error — {e}")

    # Print totals
    print("\n" + "=" * 50)
    print("DB TOTALS:")
    for row in conn.execute(
        "SELECT source, COUNT(*) FROM products GROUP BY source ORDER BY COUNT(*) DESC"
    ):
        print(f"  {row[0]}: {row[1]} products")
    total = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    print(f"  TOTAL: {total}")

    zara_photos = conn.execute(
        "SELECT COUNT(*) FROM products WHERE source='zara' AND image_url != ''"
    ).fetchone()[0]
    zara_total = conn.execute(
        "SELECT COUNT(*) FROM products WHERE source='zara'"
    ).fetchone()[0]
    print(f"\n  Zara photos OK: {zara_photos}/{zara_total}")
    print(f"\nNew Zara products: {total_new}")
    print(f"Database: {db_path}")
    conn.close()


if __name__ == "__main__":
    main()
