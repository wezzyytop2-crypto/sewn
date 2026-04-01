"""
Retry missed NAP designers with longer waits.
"""
import os
import re
import json
import random
import sqlite3
import asyncio

import nodriver as uc

DB_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "catalog.db")
BASE_URL = "https://www.net-a-porter.com/en-us/shop/designer"

MISSED = [
    {"name": "Prada", "slug": "prada"},
    {"name": "Dolce & Gabbana", "slug": "dolce-and-gabbana"},
    {"name": "Off-White", "slug": "off-white"},
    {"name": "Jil Sander", "slug": "jil-sander"},
    {"name": "Loewe", "slug": "loewe"},
    {"name": "Brunello Cucinelli", "slug": "brunello-cucinelli"},
    {"name": "Dries Van Noten", "slug": "dries-van-noten"},
    {"name": "Sacai", "slug": "sacai"},
    {"name": "Lemaire", "slug": "lemaire"},
    {"name": "Stella McCartney", "slug": "stella-mccartney"},
    {"name": "Zimmermann", "slug": "zimmermann"},
    {"name": "Chloe", "slug": "chloe"},
    {"name": "Alaia", "slug": "alaia"},
    {"name": "Max Mara", "slug": "max-mara"},
    {"name": "Loro Piana", "slug": "loro-piana"},
    {"name": "Fendi", "slug": "fendi"},
    {"name": "Miu Miu", "slug": "miu-miu"},
    {"name": "Nanushka", "slug": "nanushka"},
    {"name": "Reformation", "slug": "reformation"},
    {"name": "Veja", "slug": "veja"},
    {"name": "The Row", "slug": "the-row"},
    {"name": "Toteme", "slug": "toteme"},
    {"name": "Isabel Marant", "slug": "isabel-marant"},
]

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
        return to_float(prices[-1]), to_float(prices[0]), "USD", 1
    p = to_float(prices[0])
    return p, p, "USD", 0


def parse_product_text(text, fallback_brand=""):
    parts = [p.strip() for p in re.split(r"[\n|]+", text) if p.strip()]
    skip = {"new", "new season", "exclusive", "sold out", "low stock",
            "back in stock", "sustainable", "only a few left", "just in"}
    clean = [p for p in parts if p.lower() not in skip and not re.match(r"^\d+%\s*off$", p, re.I)]
    brand, name, price_text = "", "", ""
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


async def scrape_page(tab, url):
    """Scrape with generous wait — these are the stubborn pages."""
    await tab.get(url)
    await asyncio.sleep(6)

    # Scroll a bit first to trigger rendering
    for _ in range(3):
        await tab.scroll_down(300)
        await asyncio.sleep(0.5)

    # Wait for products (up to 12s)
    found = False
    for _ in range(12):
        count = await tab.evaluate("document.querySelectorAll('a[href*=\"/shop/product/\"]').length")
        if count and count > 0:
            found = True
            break
        await asyncio.sleep(1)

    if not found:
        return []

    # Scroll to load lazy content
    for _ in range(6):
        await tab.scroll_down(800)
        await asyncio.sleep(0.3)

    await tab.evaluate("""
        document.querySelectorAll('img[data-src], img[loading="lazy"]').forEach(function(img) {
            if (img.dataset.src && !img.src) img.src = img.dataset.src;
        });
    """)
    await asyncio.sleep(1)

    result = await tab.evaluate(EXTRACT_JS)
    try:
        return json.loads(result)
    except (json.JSONDecodeError, TypeError):
        return []


async def main():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""CREATE TABLE IF NOT EXISTS products (
        id TEXT PRIMARY KEY, style_color TEXT, name TEXT, subtitle TEXT,
        color TEXT, brand TEXT, product_type TEXT, gender TEXT,
        price REAL, original_price REAL, currency TEXT,
        discounted INTEGER DEFAULT 0, url TEXT, image_url TEXT,
        category TEXT, source TEXT)""")
    conn.commit()

    edge_path = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    browser = await uc.start(
        headless=False,
        browser_executable_path=edge_path,
        browser_args=["--window-size=1920,1080", "--lang=en-US"],
    )

    tab = await browser.get("https://www.net-a-porter.com/en-us/shop/clothing")
    print("Waiting 15s for session...", flush=True)
    await asyncio.sleep(15)
    title = await tab.evaluate("document.title")
    print(f"Session: {title}", flush=True)

    if "access denied" in title.lower():
        print("BLOCKED. Waiting 60s — solve CAPTCHA manually...", flush=True)
        await asyncio.sleep(60)
        await tab.get("https://www.net-a-porter.com/en-us/shop/clothing")
        await asyncio.sleep(10)

    total_saved = 0

    for designer in MISSED:
        slug = designer["slug"]
        name = designer["name"]
        print(f"\n=== {name} ({slug}) ===", flush=True)

        page_num = 1
        designer_total = 0
        prev_ids = set()

        while page_num <= 50:
            url = f"{BASE_URL}/{slug}?pageNumber={page_num}"
            print(f"  Page {page_num}...", flush=True)

            try:
                products = await scrape_page(tab, url)
            except Exception as e:
                print(f"  Error: {e}", flush=True)
                break

            if not products:
                print(f"  Empty", flush=True)
                break

            current_ids = {extract_product_id(p["url"]) for p in products if extract_product_id(p["url"])}
            if current_ids and current_ids == prev_ids:
                print(f"  Duplicate page", flush=True)
                break
            if prev_ids and current_ids and len(current_ids & prev_ids) > len(current_ids) * 0.5:
                print(f"  >50% overlap", flush=True)
                break
            prev_ids = current_ids

            saved = 0
            for pr in products:
                item_id = extract_product_id(pr["url"])
                if not item_id:
                    continue
                product_id = f"nap_{item_id}"
                brand_name, product_name, price, orig, currency, disc = parse_product_text(pr["text"], name)
                image_url = pr.get("image", "")
                if image_url and "w358" in image_url:
                    image_url = image_url.replace("w358_q60", "w920_q80")
                if not image_url and item_id:
                    image_url = f"https://www.net-a-porter.com/variants/images/{item_id}/in/w920_q80.jpg"
                if not product_name and pr.get("alt"):
                    product_name = pr["alt"]
                cat_match = re.search(r"/shop/product/[^/]+/([^/]+)(?:/([^/]+))?", pr["url"])
                category = f"nap_{cat_match.group(1)}" if cat_match else ""
                product_type = cat_match.group(2).replace("-", " ").title() if cat_match and cat_match.group(2) else ""

                try:
                    conn.execute(
                        """INSERT OR REPLACE INTO products
                        (id, style_color, name, subtitle, color, brand, product_type,
                         gender, price, original_price, currency, discounted,
                         url, image_url, category, source)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (product_id, item_id, product_name, "", "", brand_name, product_type,
                         "WOMEN", price, orig, currency, disc, pr["url"], image_url, category, "netaporter"))
                    saved += 1
                except Exception as e:
                    print(f"  DB: {e}", flush=True)

            conn.commit()
            designer_total += saved
            total_saved += saved
            print(f"  Saved {saved} (total: {designer_total})", flush=True)

            page_num += 1
            await asyncio.sleep(random.uniform(4.0, 7.0))

        print(f"  Done: {designer_total}", flush=True)
        await asyncio.sleep(random.uniform(5.0, 10.0))

    browser.stop()
    conn.close()
    print(f"\n=== DONE === Total: {total_saved}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
