"""
Scrape SSENSE catalog using Playwright + stealth to bypass Cloudflare.
Extracts product data from DOM elements.

Usage:
    python scripts/scrape_ssense.py
"""

import json
import sqlite3
import sys
import io
import time
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")


def init_db(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS products (
            id TEXT PRIMARY KEY,
            style_color TEXT,
            name TEXT,
            subtitle TEXT,
            color TEXT,
            brand TEXT DEFAULT 'SSENSE',
            product_type TEXT,
            gender TEXT,
            price REAL,
            original_price REAL,
            currency TEXT DEFAULT 'USD',
            discounted INTEGER DEFAULT 0,
            url TEXT,
            image_url TEXT,
            category TEXT,
            source TEXT DEFAULT 'ssense'
        )
    """)
    conn.commit()
    return conn


# Categories to scrape: (name, gender, url_path)
CATEGORIES = [
    ("men_clothing", "MEN", "/en-us/men/clothing"),
    ("men_shoes", "MEN", "/en-us/men/shoes"),
    ("men_accessories", "MEN", "/en-us/men/accessories"),
    ("women_clothing", "WOMEN", "/en-us/women/clothing"),
    ("women_shoes", "WOMEN", "/en-us/women/shoes"),
    ("women_accessories", "WOMEN", "/en-us/women/accessories"),
    ("women_bags", "WOMEN", "/en-us/women/bags"),
]


def extract_products(page, gender, category_name):
    """Extract product data from current page DOM."""
    products = []

    # Try to get products from the browsing product grid
    items = page.query_selector_all('a[href*="/product/"]')
    print(f"  Found {len(items)} product links")

    seen_hrefs = set()
    for item in items:
        try:
            href = item.get_attribute("href") or ""
            if not href or href in seen_hrefs:
                continue
            seen_hrefs.add(href)

            # Full URL
            url = f"https://www.ssense.com{href}" if href.startswith("/") else href

            # Extract product ID from URL (last segment)
            parts = href.rstrip("/").split("/")
            slug = parts[-1] if parts else ""
            product_id = f"ssense_{slug}"

            # Try to get brand and name from the product card
            brand = ""
            name = ""
            price = 0.0
            original_price = 0.0
            image_url = ""

            # Brand is usually in a specific element
            brand_el = item.query_selector('[data-test="productTileBrand"], .product-tile__brand, .browsing-product-item__designer, s-text')
            if brand_el:
                brand = brand_el.inner_text().strip()

            # Name
            name_el = item.query_selector('[data-test="productTileName"], .product-tile__name, .browsing-product-item__title')
            if name_el:
                name = name_el.inner_text().strip()

            # If brand/name not found via specific selectors, try getting all text
            if not brand or not name:
                all_text = item.inner_text().strip().split("\n")
                all_text = [t.strip() for t in all_text if t.strip()]
                if len(all_text) >= 2 and not brand:
                    brand = all_text[0]
                    name = all_text[1] if not name else name
                elif len(all_text) == 1 and not name:
                    name = all_text[0]

            # Price - look for price text
            price_els = item.query_selector_all('[class*="price"], [data-test*="price"]')
            for pe in price_els:
                txt = pe.inner_text().strip()
                if "$" in txt:
                    import re
                    amounts = re.findall(r'\$[\d,]+(?:\.\d+)?', txt)
                    if len(amounts) >= 2:
                        # Sale price + original
                        original_price = float(amounts[0].replace("$", "").replace(",", ""))
                        price = float(amounts[1].replace("$", "").replace(",", ""))
                    elif len(amounts) == 1:
                        price = float(amounts[0].replace("$", "").replace(",", ""))
                        original_price = price
                    break

            if not price:
                # Try from all text
                import re
                full_text = item.inner_text()
                amounts = re.findall(r'\$[\d,]+(?:\.\d+)?', full_text)
                if amounts:
                    price = float(amounts[-1].replace("$", "").replace(",", ""))
                    original_price = float(amounts[0].replace("$", "").replace(",", "")) if len(amounts) > 1 else price

            # Image
            img = item.query_selector("img")
            if img:
                image_url = img.get_attribute("src") or img.get_attribute("data-src") or img.get_attribute("srcset") or ""
                # Clean srcset
                if " " in image_url and "," in image_url:
                    image_url = image_url.split(",")[0].strip().split(" ")[0]
                elif " " in image_url:
                    image_url = image_url.split(" ")[0]

            if name or brand:
                discounted = 1 if price and original_price and price < original_price else 0
                products.append({
                    "id": product_id,
                    "style_color": "",
                    "name": name,
                    "subtitle": "",
                    "color": "",
                    "brand": brand or "SSENSE",
                    "product_type": category_name.split("_", 1)[-1],
                    "gender": gender,
                    "price": price,
                    "original_price": original_price if original_price else price,
                    "currency": "USD",
                    "discounted": discounted,
                    "url": url,
                    "image_url": image_url,
                    "category": category_name,
                    "source": "ssense",
                })
        except Exception as e:
            continue

    return products


def scroll_and_load(page, max_scrolls=15):
    """Scroll down to load more products (infinite scroll)."""
    prev_count = 0
    for i in range(max_scrolls):
        count = len(page.query_selector_all('a[href*="/product/"]'))
        if count == prev_count and i > 2:
            break
        prev_count = count
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        time.sleep(2)
        # Also try clicking "load more" button if exists
        try:
            load_more = page.query_selector('button:has-text("Load More"), button:has-text("Show More"), [data-test="loadMore"]')
            if load_more:
                load_more.click()
                time.sleep(2)
        except Exception:
            pass
    final = len(page.query_selector_all('a[href*="/product/"]'))
    print(f"  After scrolling: {final} product links")


def save_products(conn, products):
    """Save products to DB."""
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
    from playwright.sync_api import sync_playwright
    from playwright_stealth import Stealth

    db_path = str(Path(__file__).parent.parent / "data" / "catalog.db")
    conn = init_db(db_path)
    total_new = 0

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        stealth = Stealth()
        ctx = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        )
        stealth.apply_stealth_sync(ctx)
        page = ctx.new_page()

        for cat_name, gender, cat_path in CATEGORIES:
            url = f"https://www.ssense.com{cat_path}"
            print(f"\n=== {cat_name} === {url}")

            try:
                page.goto(url, timeout=60000)
                # Wait for Cloudflare challenge to pass
                time.sleep(8)

                # Check if we're past Cloudflare
                title = page.title()
                if "moment" in title.lower() or "checking" in title.lower():
                    print("  Waiting for Cloudflare...")
                    time.sleep(15)
                    title = page.title()

                if "moment" in title.lower():
                    print("  Still blocked by Cloudflare, skipping")
                    continue

                print(f"  Page title: {title}")

                # Wait for products to appear
                try:
                    page.wait_for_selector('a[href*="/product/"]', timeout=15000)
                except Exception:
                    print("  No product links found, trying to wait more...")
                    time.sleep(10)

                # Scroll to load more products
                scroll_and_load(page, max_scrolls=20)

                # Extract products
                products = extract_products(page, gender, cat_name)
                print(f"  Extracted {len(products)} products")

                # Debug: print first product
                if products:
                    p0 = products[0]
                    print(f"  Sample: {p0['brand']} - {p0['name']} | ${p0['price']} | img: {p0['image_url'][:80]}...")

                # Save
                saved = save_products(conn, products)
                total_new += saved
                print(f"  Saved {saved} new products")

                # Polite delay between categories
                time.sleep(5)

            except Exception as e:
                print(f"  Error: {e}")
                time.sleep(10)

        browser.close()

    # Print totals
    print("\n" + "=" * 50)
    print("DB TOTALS:")
    for row in conn.execute(
        "SELECT source, COUNT(*) FROM products GROUP BY source ORDER BY COUNT(*) DESC"
    ):
        print(f"  {row[0]}: {row[1]} products")
    total = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    print(f"  TOTAL: {total}")

    ssense_photos = conn.execute(
        "SELECT COUNT(*) FROM products WHERE source='ssense' AND image_url != ''"
    ).fetchone()[0]
    ssense_total = conn.execute(
        "SELECT COUNT(*) FROM products WHERE source='ssense'"
    ).fetchone()[0]
    print(f"\n  SSENSE photos OK: {ssense_photos}/{ssense_total}")
    print(f"\nNew SSENSE products: {total_new}")
    print(f"Database: {db_path}")
    conn.close()


if __name__ == "__main__":
    main()
