"""
Farfetch scraper — by brand with pagination.
Uses Playwright + stealth to bypass protection.
Saves to catalog.db with source='farfetch'.

Usage:
    python scripts/scrape_farfetch.py
    python scripts/scrape_farfetch.py --resume
"""
import sys
import os
import re
import time
import json
import random
import sqlite3
import argparse
from urllib.parse import urljoin
from playwright.sync_api import sync_playwright
from playwright_stealth import Stealth

DB_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "catalog.db")
PROGRESS_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "farfetch_progress.json")
BRANDS_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "farfetch_brands.json")

# Top brands to scrape (slug on farfetch)
# Will auto-discover more from the site
SEED_BRANDS = [
    {"name": "Rick Owens", "slug": "rick-owens"},
    {"name": "Balenciaga", "slug": "balenciaga"},
    {"name": "Gucci", "slug": "gucci"},
    {"name": "Prada", "slug": "prada"},
    {"name": "Moncler", "slug": "moncler"},
    {"name": "Stone Island", "slug": "stone-island"},
    {"name": "AMI Paris", "slug": "ami-alexandre-mattiussi"},
    {"name": "Acne Studios", "slug": "acne-studios"},
    {"name": "AMIRI", "slug": "amiri"},
    {"name": "Burberry", "slug": "burberry"},
    {"name": "Dolce & Gabbana", "slug": "dolce-gabbana"},
    {"name": "Dsquared2", "slug": "dsquared2"},
    {"name": "Jacquemus", "slug": "jacquemus"},
    {"name": "Polo Ralph Lauren", "slug": "polo-ralph-lauren"},
    {"name": "Tom Ford", "slug": "tom-ford"},
    {"name": "Maison Margiela", "slug": "maison-margiela"},
    {"name": "Alexander McQueen", "slug": "alexander-mcqueen"},
    {"name": "Versace", "slug": "versace"},
    {"name": "Off-White", "slug": "off-white"},
    {"name": "Palm Angels", "slug": "palm-angels"},
    {"name": "Givenchy", "slug": "givenchy"},
    {"name": "Valentino Garavani", "slug": "valentino-garavani"},
    {"name": "Saint Laurent", "slug": "saint-laurent"},
    {"name": "Bottega Veneta", "slug": "bottega-veneta"},
    {"name": "Thom Browne", "slug": "thom-browne"},
    {"name": "Jil Sander", "slug": "jil-sander"},
    {"name": "Loewe", "slug": "loewe"},
    {"name": "Brunello Cucinelli", "slug": "brunello-cucinelli"},
    {"name": "VETEMENTS", "slug": "vetements"},
    {"name": "Casablanca", "slug": "casablanca"},
    {"name": "Our Legacy", "slug": "our-legacy"},
    {"name": "Lemaire", "slug": "lemaire"},
    {"name": "Rhude", "slug": "rhude"},
    {"name": "Fear of God ESSENTIALS", "slug": "essentials"},
    {"name": "Represent", "slug": "represent"},
    {"name": "Chrome Hearts", "slug": "chrome-hearts"},
    {"name": "Carhartt WIP", "slug": "carhartt-wip"},
    {"name": "Visvim", "slug": "visvim"},
    {"name": "Dries Van Noten", "slug": "dries-van-noten"},
    {"name": "sacai", "slug": "sacai"},
    {"name": "Comme des Garçons", "slug": "comme-des-garcons"},
    {"name": "Comme des Garçons PLAY", "slug": "comme-des-garcons-play"},
    {"name": "Needles", "slug": "needles"},
    {"name": "Undercover", "slug": "undercover"},
    {"name": "ISSEY MIYAKE", "slug": "issey-miyake"},
    {"name": "Balmain", "slug": "balmain"},
    {"name": "Canada Goose", "slug": "canada-goose"},
    {"name": "Diesel", "slug": "diesel"},
    {"name": "BOSS", "slug": "boss-hugo-boss"},
    {"name": "Nike", "slug": "nike"},
    {"name": "New Balance", "slug": "new-balance"},
]

GENDERS = ["men", "women"]
BASE_URL = "https://www.farfetch.com/de/shopping"
DELAY_MIN = 3.0
DELAY_MAX = 6.0
BLOCK_SIGNALS = [
    "access denied",
    "forbidden",
    "captcha",
    "verify you are human",
    "attention required",
    "request blocked",
    "temporarily unavailable",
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


def parse_product_text(text):
    """Parse brand, name, price from product card text."""
    parts = [p.strip() for p in text.split("|") if p.strip()]
    # Filter out labels like "Neue Saison", "Exklusiv", etc.
    skip = {"Neue Saison", "Exklusiv", "Only on Farfetch", "Nachhaltigkeit", "New Season", "Exclusive"}

    clean = []
    for part in parts:
        if part in skip or "Discount" in part or "Verfügbar" in part or "Available" in part:
            continue
        clean.append(part)

    brand = clean[0] if len(clean) > 0 else ""
    name = clean[1] if len(clean) > 1 else ""
    price_str = clean[2] if len(clean) > 2 else ""

    # Parse price
    price = 0.0
    original_price = 0.0
    currency = "EUR"
    discounted = 0

    price_match = re.search(r"([\d.,]+)\s*[€$£]", price_str)
    if price_match:
        price_val = price_match.group(1).replace(".", "").replace(",", ".")
        try:
            price = float(price_val)
            original_price = price
        except ValueError:
            pass
    if "€" in price_str:
        currency = "EUR"
    elif "$" in price_str:
        currency = "USD"
    elif "£" in price_str:
        currency = "GBP"

    return brand, name, price, original_price, currency, discounted


def extract_item_id(url):
    """Extract item ID from URL like ...item-33117043.aspx"""
    match = re.search(r"item-(\d+)", url)
    return match.group(1) if match else ""


def is_blocked_page(status, title, body_text):
    if status in (403, 429):
        return True
    hay = f"{title}\n{body_text}".lower()
    return any(s in hay for s in BLOCK_SIGNALS)


def scrape_brand_page(page, url, settle_sec=2.5):
    """Extract products from a single listing page."""
    resp = page.goto(url, timeout=60000, wait_until="domcontentloaded")
    status = resp.status if resp else None
    page.wait_for_timeout(int(settle_sec * 1000))

    title = ""
    body_text = ""
    try:
        title = page.title()
    except Exception:
        pass
    try:
        body_text = page.locator("body").inner_text(timeout=4000)[:3000]
    except Exception:
        pass
    if is_blocked_page(status, title, body_text):
        return [], True, status, title

    # Wait for listing links
    try:
        page.wait_for_selector("a[href*='item-']", timeout=18000)
    except Exception:
        return [], False, status, title

    # Scroll to load lazy images
    for _ in range(6):
        page.mouse.wheel(0, random.randint(1000, 1600))
        page.wait_for_timeout(random.randint(250, 550))

    products = page.evaluate("""() => {
        const items = [];
        const links = document.querySelectorAll('a');
        for (const a of links) {
            const href = a.href || '';
            if (!href.includes('item-')) continue;
            const container = a.closest('li') || a.parentElement;
            if (!container) continue;
            const img = container.querySelector('img') || a.querySelector('img');
            items.push({
                url: href,
                image: img ? img.src : '',
                alt: img ? img.alt : '',
                text: container.innerText.substring(0, 400).replace(/\\n/g, ' | ')
            });
        }
        const seen = new Set();
        return items.filter(i => {
            if (seen.has(i.url)) return false;
            seen.add(i.url);
            return true;
        });
    }""")

    return products, False, status, title


def has_next_page(page):
    """Check if there's a next page link."""
    result = page.evaluate("""() => {
        const links = document.querySelectorAll('a[href*="page="]');
        for (const a of links) {
            const text = a.innerText.trim().toLowerCase();
            if (text === 'weiter' || text === 'next' || text === '>') {
                return a.href;
            }
        }
        return null;
    }""")
    return result


def main():
    default_ignore_https = os.getenv("PLAYWRIGHT_IGNORE_HTTPS_ERRORS", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    parser = argparse.ArgumentParser()
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--proxy-server",
        default=os.getenv("PLAYWRIGHT_PROXY_SERVER", ""),
        help="Playwright proxy server, for example: http://127.0.0.1:10809",
    )
    parser.add_argument(
        "--ignore-https-errors",
        action="store_true",
        default=default_ignore_https,
        help="Ignore TLS certificate errors in browser context",
    )
    parser.add_argument("--headless", action="store_true", help="Run Chromium in headless mode")
    parser.add_argument("--brands", default="", help="Comma-separated slugs. Example: balenciaga,gucci")
    parser.add_argument("--limit-brands", type=int, default=0)
    parser.add_argument("--start-from", default="", help="Start from brand slug")
    parser.add_argument("--max-pages", type=int, default=0, help="0 means no explicit max")
    parser.add_argument("--page-retries", type=int, default=3)
    args = parser.parse_args()

    conn = init_db()
    progress = load_progress() if args.resume else {"done_brands": []}
    done_set = set(progress["done_brands"])

    # Build brand list
    brands = []
    for gender in GENDERS:
        for b in SEED_BRANDS:
            key = f"{gender}_{b['slug']}"
            brands.append({"name": b["name"], "slug": b["slug"], "gender": gender, "key": key})

    remaining = [b for b in brands if b["key"] not in done_set]
    if args.brands.strip():
        allowed = {x.strip() for x in args.brands.split(",") if x.strip()}
        remaining = [b for b in remaining if b["slug"] in allowed]
    if args.start_from.strip():
        idx = next((i for i, x in enumerate(remaining) if x["slug"] == args.start_from), -1)
        if idx >= 0:
            remaining = remaining[idx:]
    if args.limit_brands and args.limit_brands > 0:
        remaining = remaining[: args.limit_brands]
    print(f"Total brand+gender combos: {len(brands)}", flush=True)
    print(f"Already done: {len(done_set)}", flush=True)
    print(f"Remaining: {len(remaining)}", flush=True)

    with sync_playwright() as p:
        launch_kwargs = {"headless": args.headless}
        if args.proxy_server:
            launch_kwargs["proxy"] = {"server": args.proxy_server}
            print(f"Proxy: {args.proxy_server}", flush=True)
        if args.ignore_https_errors:
            print("HTTPS errors: ignored", flush=True)

        browser = p.chromium.launch(**launch_kwargs)
        ctx = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            locale="en-US",
            ignore_https_errors=args.ignore_https_errors,
        )
        Stealth().apply_stealth_sync(ctx)
        pg = ctx.new_page()

        # Initial page to establish session
        pg.goto("https://www.farfetch.com/de/shopping/men/clothing-2/items.aspx", timeout=60000)
        time.sleep(10)
        print(f"Initial page: {pg.title()}", flush=True)

        total_saved = 0

        for brand_info in remaining:
            gender = brand_info["gender"]
            slug = brand_info["slug"]
            name = brand_info["name"]
            key = brand_info["key"]

            print(f"\n=== {name} ({gender}) ===", flush=True)

            page_num = 1
            brand_products = 0
            prev_ids = set()
            blocked_hits = 0

            while True:
                if args.max_pages and page_num > args.max_pages:
                    print("  Reached max-pages limit", flush=True)
                    break
                url = f"{BASE_URL}/{gender}/{slug}/items.aspx?page={page_num}"
                print(f"  Page {page_num}: {url}", flush=True)

                products = []
                blocked = False
                status = None
                title = ""
                error = ""

                for attempt in range(1, max(1, args.page_retries) + 1):
                    try:
                        products, blocked, status, title = scrape_brand_page(pg, url)
                    except Exception as e:
                        error = str(e)
                        print(f"  Attempt {attempt} error: {error}", flush=True)
                        if attempt < args.page_retries:
                            time.sleep(2.5 + attempt * 1.7 + random.uniform(0.4, 1.2))
                        continue

                    if blocked:
                        blocked_hits += 1
                        wait_sec = min(90, 8 + blocked_hits * 6 + random.uniform(1.0, 4.0))
                        print(f"  Blocked status={status} title={title[:60]!r}; wait {int(wait_sec)}s", flush=True)
                        time.sleep(wait_sec)
                        if attempt < args.page_retries:
                            try:
                                pg.close()
                            except Exception:
                                pass
                            pg = ctx.new_page()
                        continue
                    break

                if error and not products and not blocked:
                    break

                if not products:
                    print(f"  No products found", flush=True)
                    break

                # Detect duplicate page (same products as before)
                current_ids = set()
                for pr in products:
                    item_id = extract_item_id(pr["url"])
                    if item_id:
                        current_ids.add(item_id)

                if current_ids and current_ids == prev_ids:
                    print(f"  Duplicate page detected, stopping", flush=True)
                    break

                overlap = current_ids & prev_ids
                if prev_ids and len(overlap) > len(current_ids) * 0.5:
                    print(f"  >50% overlap with previous page, stopping", flush=True)
                    break

                prev_ids = current_ids

                # Save products
                saved = 0
                for pr in products:
                    item_id = extract_item_id(pr["url"])
                    if not item_id:
                        continue

                    product_id = f"farfetch_{item_id}"
                    brand_name, product_name, price, original_price, currency, discounted = parse_product_text(pr["text"])

                    # Use brand from URL if not parsed
                    if not brand_name:
                        brand_name = name

                    # Fix image URL — get higher res
                    image_url = pr["image"].replace("_480.jpg", "_1000.jpg") if pr["image"] else ""

                    try:
                        conn.execute(
                            """INSERT OR REPLACE INTO products
                            (id, style_color, name, subtitle, color, brand, product_type, gender,
                             price, original_price, currency, discounted, url, image_url, category, source)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (
                                product_id,
                                item_id,
                                product_name or pr.get("alt", ""),
                                "",
                                "",
                                brand_name,
                                "",
                                gender.upper(),
                                price,
                                original_price,
                                currency,
                                discounted,
                                pr["url"],
                                image_url,
                                f"farfetch_{slug}",
                                "farfetch",
                            ),
                        )
                        saved += 1
                    except Exception as e:
                        print(f"  DB error: {e}", flush=True)

                conn.commit()
                brand_products += saved
                total_saved += saved
                print(f"  Saved {saved} products (total brand: {brand_products})", flush=True)

                # Check next page
                next_url = has_next_page(pg)
                if not next_url:
                    print(f"  No more pages", flush=True)
                    break

                page_num += 1
                time.sleep(random.uniform(DELAY_MIN, DELAY_MAX))

            # Mark brand as done
            progress["done_brands"].append(key)
            save_progress(progress)
            print(f"  Brand done: {brand_products} products | Total: {total_saved}", flush=True)

            # Longer pause between brands
            time.sleep(random.uniform(4.0, 8.0))

        browser.close()

    print(f"\n=== DONE === Total saved: {total_saved}", flush=True)


if __name__ == "__main__":
    main()
