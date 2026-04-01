"""
Fix SSENSE image URLs for all categories + try to get more products via subcategories.

Usage:
    python scripts/ssense_fix_all.py
"""

import json
import sqlite3
import sys
import io
import time
import re
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

DB_PATH = str(Path(__file__).parent.parent / "data" / "catalog.db")

# All categories to scrape + fix images
CATEGORIES = [
    ("men_clothing", "MEN", "/en-us/men/clothing"),
    ("men_shoes", "MEN", "/en-us/men/shoes"),
    ("men_accessories", "MEN", "/en-us/men/accessories"),
    ("women_clothing", "WOMEN", "/en-us/women/clothing"),
    ("women_shoes", "WOMEN", "/en-us/women/shoes"),
    ("women_accessories", "WOMEN", "/en-us/women/accessories"),
    ("women_bags", "WOMEN", "/en-us/women/bags"),
]

# Subcategories for more coverage
SUBCATEGORIES = [
    ("men_jackets", "MEN", "/en-us/men/jackets-and-coats"),
    ("men_pants", "MEN", "/en-us/men/pants"),
    ("men_shorts", "MEN", "/en-us/men/shorts"),
    ("men_sweaters", "MEN", "/en-us/men/knitwear"),
    ("men_hoodies", "MEN", "/en-us/men/hoodies"),
    ("men_tshirts", "MEN", "/en-us/men/t-shirts"),
    ("men_shirts", "MEN", "/en-us/men/shirts"),
    ("men_jeans", "MEN", "/en-us/men/jeans"),
    ("men_suits", "MEN", "/en-us/men/suits"),
    ("men_swimwear", "MEN", "/en-us/men/swimwear"),
    ("men_sneakers", "MEN", "/en-us/men/sneakers"),
    ("men_boots", "MEN", "/en-us/men/boots"),
    ("men_bags", "MEN", "/en-us/men/bags"),
    ("women_jackets", "WOMEN", "/en-us/women/jackets-and-coats"),
    ("women_pants", "WOMEN", "/en-us/women/pants"),
    ("women_dresses", "WOMEN", "/en-us/women/dresses"),
    ("women_skirts", "WOMEN", "/en-us/women/skirts"),
    ("women_sweaters", "WOMEN", "/en-us/women/knitwear"),
    ("women_hoodies", "WOMEN", "/en-us/women/hoodies-and-sweatshirts"),
    ("women_tshirts", "WOMEN", "/en-us/women/t-shirts"),
    ("women_tops", "WOMEN", "/en-us/women/tops"),
    ("women_jeans", "WOMEN", "/en-us/women/jeans"),
    ("women_shorts", "WOMEN", "/en-us/women/shorts"),
    ("women_sneakers", "WOMEN", "/en-us/women/sneakers"),
    ("women_boots", "WOMEN", "/en-us/women/boots"),
    ("women_heels", "WOMEN", "/en-us/women/heels"),
    ("women_swimwear", "WOMEN", "/en-us/women/swimwear"),
]


def init_db():
    conn = sqlite3.connect(DB_PATH)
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


def extract_products_with_images(page, gender, category_name):
    """Extract products with real image URLs after scrolling."""
    # Slow scroll to trigger lazy loading
    height = page.evaluate("document.body.scrollHeight")
    step = 400
    for pos in range(0, height + step, step):
        page.evaluate(f"window.scrollTo(0, {pos})")
        time.sleep(0.3)

    # Scroll back up slowly to load remaining
    for pos in range(height, -1, -step):
        page.evaluate(f"window.scrollTo(0, {pos})")
        time.sleep(0.2)

    time.sleep(2)

    # Extract everything via JS
    raw = page.evaluate("""
        () => {
            const links = document.querySelectorAll('a[href*="/product/"]');
            const results = [];
            links.forEach(link => {
                const href = link.getAttribute('href') || '';

                // Get all text content parts
                const textParts = [];
                link.querySelectorAll('*').forEach(el => {
                    if (el.children.length === 0 && el.textContent.trim()) {
                        textParts.push(el.textContent.trim());
                    }
                });

                // Get image URL (prefer real src over data:)
                let imageUrl = '';
                // Check picture > source srcset first
                const sources = link.querySelectorAll('picture source');
                for (const src of sources) {
                    const srcset = src.getAttribute('srcset') || '';
                    if (srcset && !srcset.startsWith('data:')) {
                        imageUrl = srcset.split(',')[0].trim().split(' ')[0];
                        break;
                    }
                }
                // Then check img
                if (!imageUrl) {
                    const imgs = link.querySelectorAll('img');
                    for (const img of imgs) {
                        const url = img.currentSrc || img.src || '';
                        if (url && !url.startsWith('data:')) {
                            imageUrl = url;
                            break;
                        }
                    }
                }

                // Get price
                let priceText = '';
                link.querySelectorAll('*').forEach(el => {
                    if (el.textContent.includes('$') && el.children.length === 0) {
                        priceText += ' ' + el.textContent.trim();
                    }
                });

                results.push({href, textParts, imageUrl, priceText});
            });
            return results;
        }
    """)

    products = []
    seen_hrefs = set()

    for item in raw:
        href = item["href"]
        if not href or href in seen_hrefs:
            continue
        seen_hrefs.add(href)

        slug = href.rstrip("/").split("/")[-1]
        product_id = f"ssense_{slug}"
        url = f"https://www.ssense.com{href}"
        image_url = item["imageUrl"]

        # Parse text parts for brand, name, price
        text_parts = [t for t in item["textParts"] if t and len(t) > 1]
        # Remove duplicates while keeping order
        seen_text = set()
        unique_parts = []
        for t in text_parts:
            if t not in seen_text:
                seen_text.add(t)
                unique_parts.append(t)
        text_parts = unique_parts

        brand = ""
        name = ""
        price = 0.0
        original_price = 0.0

        # Filter out price strings
        non_price = [t for t in text_parts if "$" not in t]
        price_parts = [t for t in text_parts if "$" in t]

        if len(non_price) >= 2:
            brand = non_price[0]
            name = non_price[1]
        elif len(non_price) == 1:
            name = non_price[0]

        # Parse prices
        all_prices = []
        for pt in price_parts:
            amounts = re.findall(r'\$[\d,]+(?:\.\d+)?', pt)
            for a in amounts:
                all_prices.append(float(a.replace("$", "").replace(",", "")))

        if len(all_prices) >= 2:
            original_price = all_prices[0]
            price = all_prices[-1]
        elif len(all_prices) == 1:
            price = all_prices[0]
            original_price = price

        discounted = 1 if price and original_price and price < original_price else 0

        if name or brand:
            products.append({
                "id": product_id,
                "style_color": "",
                "name": name,
                "subtitle": "",
                "color": "",
                "brand": brand or "Unknown",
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

    return products


def save_products(conn, products):
    saved = 0
    updated_images = 0
    for p in products:
        try:
            # Try insert first
            cursor = conn.execute(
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
            if cursor.rowcount > 0:
                saved += 1
            else:
                # Already exists - update image if we have a real one
                if p["image_url"] and not p["image_url"].startswith("data:"):
                    conn.execute(
                        "UPDATE products SET image_url = ? WHERE id = ? AND (image_url LIKE 'data:%' OR image_url = '')",
                        (p["image_url"], p["id"])
                    )
                    updated_images += 1
        except Exception:
            pass
    conn.commit()
    return saved, updated_images


def main():
    from playwright.sync_api import sync_playwright
    from playwright_stealth import Stealth

    conn = init_db()
    total_new = 0
    total_img_fixed = 0

    all_categories = CATEGORIES + SUBCATEGORIES

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        stealth = Stealth()
        ctx = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        )
        stealth.apply_stealth_sync(ctx)
        page = ctx.new_page()

        for cat_name, gender, cat_path in all_categories:
            url = f"https://www.ssense.com{cat_path}"
            print(f"\n=== {cat_name} === {url}")

            try:
                page.goto(url, timeout=60000)
                time.sleep(8)

                title = page.title()
                if "moment" in title.lower() or "checking" in title.lower():
                    print("  Waiting for Cloudflare...")
                    time.sleep(15)
                    title = page.title()

                if "moment" in title.lower():
                    print("  Still blocked, skipping")
                    continue

                print(f"  Title: {title}")

                try:
                    page.wait_for_selector('a[href*="/product/"]', timeout=15000)
                except Exception:
                    print("  No products found")
                    time.sleep(5)
                    continue

                products = extract_products_with_images(page, gender, cat_name)
                print(f"  Extracted {len(products)} products")

                real_img = sum(1 for pp in products if pp["image_url"] and not pp["image_url"].startswith("data:"))
                print(f"  Real images: {real_img}/{len(products)}")

                if products:
                    p0 = products[0]
                    print(f"  Sample: {p0['brand']} - {p0['name']} | ${p0['price']}")

                saved, img_fixed = save_products(conn, products)
                total_new += saved
                total_img_fixed += img_fixed
                print(f"  New: {saved}, Images fixed: {img_fixed}")

                # Polite delay
                time.sleep(4)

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

    ssense_real = conn.execute(
        "SELECT COUNT(*) FROM products WHERE source='ssense' AND image_url NOT LIKE 'data:%' AND image_url != ''"
    ).fetchone()[0]
    ssense_total = conn.execute(
        "SELECT COUNT(*) FROM products WHERE source='ssense'"
    ).fetchone()[0]
    print(f"\n  SSENSE real images: {ssense_real}/{ssense_total}")
    print(f"\nNew products: {total_new}")
    print(f"Images fixed: {total_img_fixed}")
    print(f"Database: {DB_PATH}")
    conn.close()


if __name__ == "__main__":
    main()
