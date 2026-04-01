"""
Scrape SSENSE by brand with pagination.
Uses Playwright + stealth to bypass Cloudflare.
Scrapes all brands from both men and women sections.

Usage:
    python scripts/scrape_ssense_v2.py
    python scripts/scrape_ssense_v2.py --resume  # skip already scraped brands
"""

import argparse
import json
import re
import sqlite3
import sys
import io
import time
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

DB_PATH = str(Path(__file__).parent.parent / "data" / "catalog.db")
BRANDS_CACHE = Path(__file__).parent.parent / "data" / "ssense_brands_all.json"
PROGRESS_FILE = Path(__file__).parent.parent / "data" / "ssense_scrape_progress.json"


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


def get_brands(page, gender_path):
    """Get all brands from a listing page filter menu."""
    url = f"https://www.ssense.com/en-us/{gender_path}"
    page.goto(url, timeout=60000)
    time.sleep(10)

    brands = page.evaluate("""
        () => {
            const state = window.INITIAL_STATE || {};
            const nav = state.navigation || {};
            const fmd = nav.filterMenuData || {};
            return fmd.brands || [];
        }
    """)
    return brands


def extract_products_from_page(page, gender, brand_name):
    """Extract products with real images from current page."""
    # Slow scroll to trigger lazy loading of images
    height = page.evaluate("document.body.scrollHeight")
    for pos in range(0, height + 400, 400):
        page.evaluate(f"window.scrollTo(0, {pos})")
        time.sleep(0.25)
    time.sleep(1)
    # Scroll back up
    for pos in range(height, -1, -600):
        page.evaluate(f"window.scrollTo(0, {pos})")
        time.sleep(0.15)
    time.sleep(1)

    raw = page.evaluate("""
        () => {
            const links = document.querySelectorAll('a[href*="/product/"]');
            const results = [];
            links.forEach(link => {
                const href = link.getAttribute('href') || '';

                // Text parts
                const textParts = [];
                link.querySelectorAll('*').forEach(el => {
                    if (el.children.length === 0 && el.textContent.trim()) {
                        textParts.push(el.textContent.trim());
                    }
                });

                // Image URL
                let imageUrl = '';
                const sources = link.querySelectorAll('picture source');
                for (const src of sources) {
                    const srcset = src.getAttribute('srcset') || '';
                    if (srcset && !srcset.startsWith('data:')) {
                        imageUrl = srcset.split(',')[0].trim().split(' ')[0];
                        break;
                    }
                }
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

                // Price text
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

        text_parts = list(dict.fromkeys(t.strip() for t in item["textParts"] if t.strip() and len(t.strip()) > 1))

        non_price = [t for t in text_parts if "$" not in t]
        price_parts = [t for t in text_parts if "$" in t]

        name = ""
        brand = brand_name  # Use the brand name we already know

        if len(non_price) >= 2:
            # First is usually brand, second is product name
            name = non_price[1]
        elif len(non_price) == 1:
            name = non_price[0]

        price = 0.0
        original_price = 0.0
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

        # Determine product type from URL
        product_type = ""
        path_parts = href.split("/")
        for pp in path_parts:
            if pp in ("men", "women"):
                gender = "MEN" if pp == "men" else "WOMEN"

        if name or brand:
            products.append({
                "id": product_id,
                "style_color": "",
                "name": name,
                "subtitle": "",
                "color": "",
                "brand": brand,
                "product_type": "",
                "gender": gender,
                "price": price,
                "original_price": original_price if original_price else price,
                "currency": "USD",
                "discounted": discounted,
                "url": url,
                "image_url": image_url,
                "category": f"ssense_{brand_name.lower().replace(' ', '_')}",
                "source": "ssense",
            })

    return products


def save_products(conn, products):
    saved = 0
    updated = 0
    for p in products:
        try:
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
                # Update image if placeholder
                if p["image_url"] and not p["image_url"].startswith("data:"):
                    conn.execute(
                        "UPDATE products SET image_url = ? WHERE id = ? AND (image_url LIKE 'data:%' OR image_url = '')",
                        (p["image_url"], p["id"])
                    )
                    updated += 1
        except Exception:
            pass
    conn.commit()
    return saved, updated


def load_progress():
    if PROGRESS_FILE.exists():
        with open(PROGRESS_FILE) as f:
            return json.load(f)
    return {"done_brands": []}


def save_progress(progress):
    with open(PROGRESS_FILE, "w") as f:
        json.dump(progress, f)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()

    from playwright.sync_api import sync_playwright
    from playwright_stealth import Stealth

    conn = init_db()

    # First delete old ssense data to start fresh (unless resuming)
    if not args.resume:
        conn.execute("DELETE FROM products WHERE source = 'ssense'")
        conn.commit()
        print("Cleared old SSENSE data")
        progress = {"done_brands": []}
        save_progress(progress)
    else:
        progress = load_progress()
        print(f"Resuming — {len(progress['done_brands'])} brands already done")

    total_new = 0
    total_updated = 0

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        stealth = Stealth()
        ctx = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        )
        stealth.apply_stealth_sync(ctx)
        page = ctx.new_page()

        # Get brands from both men and women sections
        all_brands = {}

        for section in ["men/clothing", "women/clothing"]:
            print(f"\nGetting brands for {section}...")
            brands = get_brands(page, section)
            gender = "MEN" if "men" in section else "WOMEN"
            for b in brands:
                slug = b["seoKeyword"]
                key = f"{gender}_{slug}"
                if key not in all_brands:
                    all_brands[key] = {
                        "name": b["name"],
                        "slug": slug,
                        "gender": gender,
                        "gender_path": "men" if gender == "MEN" else "women",
                        "doc_count": b.get("docCount", 0),
                    }
            print(f"  Found {len(brands)} brands")

        # Sort by doc_count descending (scrape popular brands first)
        brand_list = sorted(all_brands.values(), key=lambda x: -x["doc_count"])
        total_expected = sum(b["doc_count"] for b in brand_list)
        print(f"\nTotal brands to scrape: {len(brand_list)}")
        print(f"Total expected products: {total_expected}")

        # Save brands list
        with open(str(BRANDS_CACHE), "w", encoding="utf-8") as f:
            json.dump(brand_list, f, indent=2, ensure_ascii=False)

        for i, brand in enumerate(brand_list):
            brand_key = f"{brand['gender']}_{brand['slug']}"
            if brand_key in progress["done_brands"]:
                continue

            name = brand["name"]
            slug = brand["slug"]
            gender = brand["gender"]
            gender_path = brand["gender_path"]
            expected = brand["doc_count"]

            print(f"\n[{i+1}/{len(brand_list)}] {name} ({gender}) — ~{expected} products")

            brand_products = []
            seen_ids = set()
            page_num = 1
            max_pages = max(1, (expected // 120) + 2)  # Estimate max pages from docCount

            while page_num <= max_pages:
                url = f"https://www.ssense.com/en-us/{gender_path}/designers/{slug}"
                if page_num > 1:
                    url += f"?page={page_num}"

                try:
                    page.goto(url, timeout=60000)
                    time.sleep(6)

                    title = page.title()
                    if "moment" in title.lower() or "checking" in title.lower():
                        print("  Cloudflare challenge, waiting...")
                        time.sleep(20)
                        title = page.title()
                        if "moment" in title.lower():
                            print("  Still blocked, retrying in 30s...")
                            time.sleep(30)
                            page.goto(url, timeout=60000)
                            time.sleep(15)

                    if "not found" in title.lower() or "404" in title:
                        if page_num == 1:
                            print(f"  Page not found")
                        break

                    # Check for products
                    try:
                        page.wait_for_selector('a[href*="/product/"]', timeout=10000)
                    except Exception:
                        if page_num == 1:
                            print(f"  No products found")
                        break

                    products = extract_products_from_page(page, gender, name)

                    if not products:
                        break

                    # Detect duplicate page (SSENSE shows page 1 for invalid page numbers)
                    new_ids = {p["id"] for p in products}
                    overlap = new_ids & seen_ids
                    if overlap and len(overlap) > len(new_ids) * 0.5:
                        print(f"  Page {page_num}: duplicate content, stopping")
                        break

                    seen_ids.update(new_ids)
                    brand_products.extend(products)
                    print(f"  Page {page_num}: {len(products)} products (total: {len(brand_products)})")

                    # If fewer than ~100 products, probably last page
                    if len(products) < 100:
                        break

                    page_num += 1
                    time.sleep(3)

                except Exception as e:
                    print(f"  Error on page {page_num}: {e}")
                    time.sleep(10)
                    break

            if brand_products:
                saved, updated = save_products(conn, brand_products)
                total_new += saved
                total_updated += updated
                real_img = sum(1 for pp in brand_products if pp["image_url"] and not pp["image_url"].startswith("data:"))
                print(f"  Total: {len(brand_products)} | New: {saved} | Updated: {updated} | Real images: {real_img}")

            # Mark brand as done
            progress["done_brands"].append(brand_key)
            save_progress(progress)

            # Polite delay between brands
            time.sleep(3)

        browser.close()

    # Print final totals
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
    print(f"\n  SSENSE: {ssense_total} total, {ssense_real} with real images")
    print(f"\nNew: {total_new} | Updated: {total_updated}")
    conn.close()


if __name__ == "__main__":
    main()
