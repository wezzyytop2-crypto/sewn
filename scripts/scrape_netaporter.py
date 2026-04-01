"""
Net-a-Porter scraper — by designer with pagination.
Uses nodriver (undetected Chrome) to bypass Akamai protection.
Saves to catalog.db with source='netaporter'.

Net-a-Porter is women-only.

Usage:
    python scripts/scrape_netaporter.py
    python scripts/scrape_netaporter.py --resume
"""
import sys
import os
import re
import time
import json
import random
import sqlite3
import asyncio
import argparse

import nodriver as uc

DB_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "catalog.db")
PROGRESS_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "netaporter_progress.json")

BASE_URL = "https://www.net-a-porter.com/en-us/shop/designer"
DELAY_MIN = 3.0
DELAY_MAX = 6.0

DESIGNERS = [
    {"name": "Balenciaga", "slug": "balenciaga"},
    {"name": "Gucci", "slug": "gucci"},
    {"name": "Prada", "slug": "prada"},
    {"name": "Moncler", "slug": "moncler"},
    {"name": "Acne Studios", "slug": "acne-studios"},
    {"name": "Burberry", "slug": "burberry"},
    {"name": "Dolce & Gabbana", "slug": "dolce-and-gabbana"},
    {"name": "Jacquemus", "slug": "jacquemus"},
    {"name": "Tom Ford", "slug": "tom-ford"},
    {"name": "Maison Margiela", "slug": "maison-margiela"},
    {"name": "Alexander McQueen", "slug": "alexander-mcqueen"},
    {"name": "Versace", "slug": "versace"},
    {"name": "Off-White", "slug": "off-white"},
    {"name": "Givenchy", "slug": "givenchy"},
    {"name": "Valentino Garavani", "slug": "valentino-garavani"},
    {"name": "Saint Laurent", "slug": "saint-laurent"},
    {"name": "Bottega Veneta", "slug": "bottega-veneta"},
    {"name": "Jil Sander", "slug": "jil-sander"},
    {"name": "Loewe", "slug": "loewe"},
    {"name": "Brunello Cucinelli", "slug": "brunello-cucinelli"},
    {"name": "Dries Van Noten", "slug": "dries-van-noten"},
    {"name": "Sacai", "slug": "sacai"},
    {"name": "Lemaire", "slug": "lemaire"},
    {"name": "The Row", "slug": "the-row"},
    {"name": "Toteme", "slug": "toteme"},
    {"name": "Isabel Marant", "slug": "isabel-marant"},
    {"name": "Stella McCartney", "slug": "stella-mccartney"},
    {"name": "Zimmermann", "slug": "zimmermann"},
    {"name": "Chloe", "slug": "chloe"},
    {"name": "Alaia", "slug": "alaia"},
    {"name": "Max Mara", "slug": "max-mara"},
    {"name": "Loro Piana", "slug": "loro-piana"},
    {"name": "Rick Owens", "slug": "rick-owens"},
    {"name": "Balmain", "slug": "balmain"},
    {"name": "Fendi", "slug": "fendi"},
    {"name": "Miu Miu", "slug": "miu-miu"},
    {"name": "Carolina Herrera", "slug": "carolina-herrera"},
    {"name": "Oscar de la Renta", "slug": "oscar-de-la-renta"},
    {"name": "Khaite", "slug": "khaite"},
    {"name": "Ganni", "slug": "ganni"},
    {"name": "Ulla Johnson", "slug": "ulla-johnson"},
    {"name": "Staud", "slug": "staud"},
    {"name": "Nanushka", "slug": "nanushka"},
    {"name": "Reformation", "slug": "reformation"},
    {"name": "Nike", "slug": "nike"},
    {"name": "Adidas", "slug": "adidas-originals"},
    {"name": "New Balance", "slug": "new-balance"},
    {"name": "Veja", "slug": "veja"},
    {"name": "Golden Goose", "slug": "golden-goose"},
    {"name": "Amina Muaddi", "slug": "amina-muaddi"},
    {"name": "Christian Louboutin", "slug": "christian-louboutin"},
]


def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""CREATE TABLE IF NOT EXISTS products (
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
        currency TEXT,
        discounted INTEGER DEFAULT 0,
        url TEXT,
        image_url TEXT,
        category TEXT,
        source TEXT
    )""")
    conn.commit()
    return conn


def load_progress():
    if os.path.exists(PROGRESS_PATH):
        with open(PROGRESS_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {"done_brands": []}


def save_progress(progress):
    with open(PROGRESS_PATH, "w", encoding="utf-8") as f:
        json.dump(progress, f, ensure_ascii=False, indent=2)


def extract_product_id(url):
    match = re.search(r"/(\d{5,})(?:\?|$|#|/)", url)
    if match:
        return match.group(1)
    parts = url.rstrip("/").split("/")
    for part in reversed(parts):
        if part.isdigit() and len(part) >= 5:
            return part
    return ""


def parse_price(text):
    prices = re.findall(r"\$[\d,]+(?:\.\d{2})?", text)
    if not prices:
        return 0.0, 0.0, "USD", 0

    def to_float(s):
        return float(s.replace("$", "").replace(",", ""))

    if len(prices) >= 2:
        original_price = to_float(prices[0])
        price = to_float(prices[-1])
        return price, original_price, "USD", 1
    else:
        price = to_float(prices[0])
        return price, price, "USD", 0


def parse_product_text(text, fallback_brand=""):
    parts = [p.strip() for p in re.split(r"[\n|]+", text) if p.strip()]
    skip_lower = {
        "new", "new season", "exclusive", "sold out", "low stock",
        "back in stock", "sustainable", "only a few left", "just in",
        "editors' pick", "editor's pick",
    }

    clean = []
    for p in parts:
        if p.lower() in skip_lower:
            continue
        if re.match(r"^\d+%\s*off$", p, re.IGNORECASE):
            continue
        clean.append(p)

    brand = ""
    name = ""
    price_text = ""

    for i, part in enumerate(clean):
        if "$" in part or "\u20ac" in part or "\u00a3" in part:
            price_text = " ".join(clean[i:])
            brand = clean[0] if i > 0 else fallback_brand
            name = " ".join(clean[1:i]) if i > 1 else (clean[0] if i == 1 else "")
            break
    else:
        brand = clean[0] if clean else fallback_brand
        name = " ".join(clean[1:]) if len(clean) > 1 else ""

    if not brand:
        brand = fallback_brand

    price, original_price, currency, discounted = parse_price(price_text)
    return brand, name, price, original_price, currency, discounted


EXTRACT_JS = """
(function() {
    const results = [];
    const seen = new Set();
    const links = document.querySelectorAll('a[href*="/shop/product/"]');

    for (const a of links) {
        const href = a.href;
        if (seen.has(href)) continue;
        seen.add(href);

        let container = a.closest('[class*="ProductItem"]')
            || a.closest('[class*="productItem"]')
            || a.closest('[class*="product-card"]')
            || a.closest('[class*="ProductCard"]')
            || a.closest('[data-testid*="product"]')
            || a.closest('li')
            || a.parentElement;

        let image = '';
        const imgs = (container || a).querySelectorAll('img');
        for (const img of imgs) {
            const src = img.src || img.dataset.src || img.dataset.lazySrc || '';
            if (src && !src.startsWith('data:') && !src.endsWith('.svg') && src.length > 20) {
                image = src;
                break;
            }
        }
        if (!image) {
            const sources = (container || a).querySelectorAll('source');
            for (const s of sources) {
                const srcset = s.srcset || s.dataset.srcset || '';
                if (srcset) {
                    image = srcset.split(',')[0].trim().split(' ')[0];
                    break;
                }
            }
        }

        const imgEl = (container || a).querySelector('img');
        const alt = imgEl ? (imgEl.alt || '') : '';
        const text = container
            ? container.innerText.substring(0, 500)
            : a.innerText.substring(0, 500);

        results.push({ url: href, image, alt, text });
    }
    return JSON.stringify(results);
})();
"""


async def scrape_page(tab, url):
    await tab.get(url)
    await asyncio.sleep(2)

    # Quick check for product links (max 5s)
    found = False
    for _ in range(5):
        count = await tab.evaluate("document.querySelectorAll('a[href*=\"/shop/product/\"]').length")
        if count and count > 0:
            found = True
            break
        await asyncio.sleep(1)

    if not found:
        return []

    # Fast scroll to load lazy images
    for _ in range(5):
        await tab.scroll_down(1500)
        await asyncio.sleep(0.2)

    result = await tab.evaluate(EXTRACT_JS)
    try:
        return json.loads(result)
    except (json.JSONDecodeError, TypeError):
        return []


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()

    conn = init_db()
    progress = load_progress() if args.resume else {"done_brands": []}
    done_set = set(progress["done_brands"])

    remaining = [d for d in DESIGNERS if d["slug"] not in done_set]
    print(f"Total designers: {len(DESIGNERS)}", flush=True)
    print(f"Already done: {len(done_set)}", flush=True)
    print(f"Remaining: {len(remaining)}", flush=True)

    # Use Edge since Chrome is not installed
    edge_path = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    browser = await uc.start(
        headless=False,
        browser_executable_path=edge_path,
        browser_args=[
            "--window-size=1920,1080",
            "--lang=en-US",
        ],
    )

    tab = await browser.get("https://www.net-a-porter.com/en-us/shop/clothing")
    print("Waiting 15s for initial page load...", flush=True)
    await asyncio.sleep(15)

    title = await tab.evaluate("document.title")
    print(f"Initial page: {title}", flush=True)

    if "access denied" in title.lower() or "blocked" in title.lower():
        print("BLOCKED! Waiting 60s — solve CAPTCHA in browser...", flush=True)
        await asyncio.sleep(60)
        await tab.get("https://www.net-a-porter.com/en-us/shop/clothing")
        await asyncio.sleep(10)
        title = await tab.evaluate("document.title")
        print(f"After wait: {title}", flush=True)
        if "access denied" in title.lower():
            print("Still blocked. Try VPN or wait.", flush=True)
            browser.stop()
            return

    print(f"Session OK: {title}", flush=True)

    # Accept cookies
    try:
        cookie_btn = await tab.find("Accept", best_match=True, timeout=5)
        if cookie_btn:
            await cookie_btn.click()
            await asyncio.sleep(2)
    except Exception:
        pass

    total_saved = 0

    for designer in remaining:
        slug = designer["slug"]
        name = designer["name"]

        print(f"\n=== {name} ({slug}) ===", flush=True)

        page_num = 1
        designer_products = 0
        prev_ids = set()
        consecutive_empty = 0

        while page_num <= 50:
            url = f"{BASE_URL}/{slug}?pageNumber={page_num}"
            print(f"  Page {page_num}: {url}", flush=True)

            try:
                products = await scrape_page(tab, url)
            except Exception as e:
                print(f"  Error: {e}", flush=True)
                await asyncio.sleep(10)
                break

            if not products:
                print(f"  No products, stopping", flush=True)
                break

            consecutive_empty = 0
            print(f"  Found {len(products)} product links", flush=True)

            # Duplicate detection
            current_ids = set()
            for pr in products:
                pid = extract_product_id(pr["url"])
                if pid:
                    current_ids.add(pid)

            if current_ids and current_ids == prev_ids:
                print(f"  Duplicate page, stopping", flush=True)
                break

            if prev_ids and current_ids:
                overlap = current_ids & prev_ids
                if len(overlap) > len(current_ids) * 0.5:
                    print(f"  >50% overlap, stopping", flush=True)
                    break

            prev_ids = current_ids

            saved = 0
            for pr in products:
                item_id = extract_product_id(pr["url"])
                if not item_id:
                    continue

                product_id = f"nap_{item_id}"
                brand_name, product_name, price, original_price, currency, discounted = \
                    parse_product_text(pr["text"], fallback_brand=name)

                image_url = pr.get("image", "")
                if image_url and "w358" in image_url:
                    image_url = image_url.replace("w358_q60", "w920_q80")
                if not image_url and item_id:
                    image_url = f"https://www.net-a-porter.com/variants/images/{item_id}/in/w920_q80.jpg"

                if not product_name and pr.get("alt"):
                    product_name = pr["alt"]

                cat_match = re.search(
                    r"/shop/product/[^/]+/([^/]+)(?:/([^/]+))?", pr["url"]
                )
                category = ""
                product_type = ""
                if cat_match:
                    category = f"nap_{cat_match.group(1)}"
                    if cat_match.group(2):
                        product_type = cat_match.group(2).replace("-", " ").title()

                try:
                    conn.execute(
                        """INSERT OR REPLACE INTO products
                        (id, style_color, name, subtitle, color, brand, product_type,
                         gender, price, original_price, currency, discounted,
                         url, image_url, category, source)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            product_id, item_id, product_name, "", "",
                            brand_name, product_type, "WOMEN",
                            price, original_price, currency, discounted,
                            pr["url"], image_url, category, "netaporter",
                        ),
                    )
                    saved += 1
                except Exception as e:
                    print(f"  DB error: {e}", flush=True)

            conn.commit()
            designer_products += saved
            total_saved += saved
            print(f"  Saved {saved} (designer total: {designer_products})", flush=True)

            page_num += 1
            await asyncio.sleep(random.uniform(DELAY_MIN, DELAY_MAX))

        progress["done_brands"].append(slug)
        save_progress(progress)
        print(f"  Designer done: {designer_products} | Total: {total_saved}", flush=True)

        await asyncio.sleep(random.uniform(4.0, 8.0))

    browser.stop()
    print(f"\n=== DONE === Total saved: {total_saved}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
