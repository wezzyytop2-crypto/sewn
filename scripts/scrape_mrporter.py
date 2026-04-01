"""
MR PORTER scraper — by designer with pagination.
Uses nodriver (undetected Chromium) to get closer to the working Net-a-Porter setup.
Saves to catalog database with source='mrporter'.

Usage:
    python scripts/scrape_mrporter.py
    python scripts/scrape_mrporter.py --resume
    python scripts/scrape_mrporter.py --resume --headed
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
import random
import re
import sys
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import nodriver as uc

from db_common import connect_catalog_db

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

PROGRESS_FILE = Path(__file__).parent.parent / "data" / "mrporter_progress.json"
PROFILE_DIR = Path(__file__).parent.parent / "data" / "mrporter_browser_profile"
SITE_ROOT = "https://www.mrporter.com"
WARMUP_URL = "https://www.mrporter.com/en-us/mens/"
DEFAULT_BASE_URL = "https://www.mrporter.com/en-us/mens/designer"
PLAYWRIGHT_CHROME = Path("/root/.cache/ms-playwright/chromium-1208/chrome-linux64/chrome")

DELAY_MIN_DEFAULT = 3.0
DELAY_MAX_DEFAULT = 6.0
MAX_PAGES_DEFAULT = 50

DESIGNERS: list[dict[str, str]] = [
    {"name": "Acne Studios", "slug": "acne-studios"},
    {"name": "Ami Paris", "slug": "ami-paris"},
    {"name": "Balenciaga", "slug": "balenciaga"},
    {"name": "Bottega Veneta", "slug": "bottega-veneta"},
    {"name": "Brunello Cucinelli", "slug": "brunello-cucinelli"},
    {"name": "Burberry", "slug": "burberry"},
    {"name": "Dries Van Noten", "slug": "dries-van-noten"},
    {"name": "Givenchy", "slug": "givenchy"},
    {"name": "Gucci", "slug": "gucci"},
    {"name": "Isabel Marant", "slug": "isabel-marant"},
    {"name": "Jil Sander", "slug": "jil-sander"},
    {"name": "Loewe", "slug": "loewe"},
    {"name": "Loro Piana", "slug": "loro-piana"},
    {"name": "Maison Margiela", "slug": "maison-margiela"},
    {"name": "Moncler", "slug": "moncler"},
    {"name": "Nike", "slug": "nike"},
    {"name": "Off-White", "slug": "off-white"},
    {"name": "Prada", "slug": "prada"},
    {"name": "Rick Owens", "slug": "rick-owens"},
    {"name": "Saint Laurent", "slug": "saint-laurent"},
    {"name": "Stone Island", "slug": "stone-island"},
    {"name": "The Row", "slug": "the-row"},
    {"name": "Thom Browne", "slug": "thom-browne"},
    {"name": "Tom Ford", "slug": "tom-ford"},
    {"name": "Valentino Garavani", "slug": "valentino-garavani"},
    {"name": "Versace", "slug": "versace"},
]

SKIP_PARTS = {
    "new",
    "new season",
    "exclusive",
    "just in",
    "sold out",
    "low stock",
    "only a few left",
    "editor's pick",
    "editors' pick",
}

BLOCK_SIGNALS = [
    "access denied",
    "forbidden",
    "captcha",
    "verify you are human",
    "too many requests",
    "temporarily unavailable",
    "request blocked",
    "service unavailable",
    "you don't have permission",
]

EXTRACT_JS = r"""
(function() {
    const results = [];
    const seen = new Set();
    const links = document.querySelectorAll('a[href*="/shop/product/"], a[href*="/product/"]');

    for (const a of links) {
        const href = a.href || '';
        if (!href || seen.has(href)) continue;
        seen.add(href);

        let container = a.closest('[class*="ProductItem"]')
            || a.closest('[class*="productItem"]')
            || a.closest('[class*="product-card"]')
            || a.closest('[class*="ProductCard"]')
            || a.closest('[data-testid*="product"]')
            || a.closest('li')
            || a.parentElement;

        const root = container || a;
        let image = '';

        const sources = root.querySelectorAll('source');
        for (const s of sources) {
            const srcset = s.srcset || s.dataset.srcset || '';
            if (srcset) {
                image = srcset.split(',')[0].trim().split(' ')[0];
                if (image && !image.startsWith('data:')) break;
            }
        }

        if (!image) {
            const imgs = root.querySelectorAll('img');
            for (const img of imgs) {
                const src = img.currentSrc || img.src || img.dataset.src || img.dataset.lazySrc || '';
                if (src && !src.startsWith('data:') && !src.endsWith('.svg')) {
                    image = src;
                    break;
                }
            }
        }

        const imgEl = root.querySelector('img');
        const alt = imgEl ? (imgEl.alt || '') : '';
        const text = root && root.innerText ? root.innerText.substring(0, 700) : a.innerText.substring(0, 700);

        results.push({ href, image, alt, text });
    }

    return JSON.stringify(results);
})();
"""


def init_db():
    conn = connect_catalog_db()

    if conn.is_sqlite:
        conn.execute(
            """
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
                currency TEXT,
                discounted INTEGER DEFAULT 0,
                url TEXT,
                image_url TEXT,
                category TEXT,
                source TEXT
            )
            """
        )
    else:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS products (
                id TEXT PRIMARY KEY,
                style_color TEXT,
                name TEXT,
                subtitle TEXT,
                color TEXT,
                brand TEXT,
                product_type TEXT,
                gender TEXT,
                price DOUBLE PRECISION,
                original_price DOUBLE PRECISION,
                currency TEXT,
                discounted INTEGER DEFAULT 0,
                url TEXT,
                image_url TEXT,
                category TEXT,
                source TEXT
            )
            """
        )

    conn.commit()
    return conn


def load_progress() -> dict:
    if PROGRESS_FILE.exists():
        try:
            with open(PROGRESS_FILE, encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict) and isinstance(raw.get("done_brands"), list):
                return raw
        except Exception:
            pass
    return {"done_brands": []}


def save_progress(progress: dict) -> None:
    PROGRESS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(PROGRESS_FILE, "w", encoding="utf-8") as f:
        json.dump(progress, f, ensure_ascii=False, indent=2)


def resolve_browser_path(cli_path: str) -> str:
    if cli_path:
        return cli_path
    env_path = os.getenv("MRPORTER_BROWSER_PATH", "").strip()
    if env_path:
        return env_path
    if PLAYWRIGHT_CHROME.exists():
        return str(PLAYWRIGHT_CHROME)
    raise SystemExit("Browser executable not found. Set --browser-path or MRPORTER_BROWSER_PATH.")


def normalize_proxy_entry(entry: str, fallback_user: str = "", fallback_pass: str = "") -> str:
    raw = (entry or "").strip()
    if not raw:
        return ""

    # Webshare common format: host:port:username:password
    if "://" not in raw and "@" not in raw:
        parts = raw.split(":")
        if len(parts) == 4 and parts[1].isdigit():
            host, port, username, password = parts
            return f"http://{username}:{password}@{host}:{port}"

    if "://" not in raw:
        raw = "http://" + raw

    parsed = urlparse(raw)
    host = parsed.hostname
    port = parsed.port
    if not host or not port:
        raise ValueError(f"invalid proxy entry: {entry}")

    scheme = parsed.scheme or "http"
    username = parsed.username or fallback_user
    password = parsed.password or fallback_pass

    if username and password:
        return f"{scheme}://{username}:{password}@{host}:{port}"
    return f"{scheme}://{host}:{port}"


def load_proxy_pool(
    proxy_single: str,
    proxy_file: str,
    proxy_user: str,
    proxy_pass: str,
    proxy_shuffle: bool,
) -> list[str]:
    pool: list[str] = []

    if proxy_single.strip():
        pool.append(normalize_proxy_entry(proxy_single, proxy_user, proxy_pass))

    if proxy_file.strip():
        p = Path(proxy_file)
        if not p.exists():
            raise SystemExit(f"proxy file not found: {proxy_file}")
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            pool.append(normalize_proxy_entry(line, proxy_user, proxy_pass))

    uniq: list[str] = []
    seen = set()
    for item in pool:
        if item not in seen:
            seen.add(item)
            uniq.append(item)

    if proxy_shuffle and len(uniq) > 1:
        random.shuffle(uniq)

    return uniq


def mask_proxy(proxy_url: str) -> str:
    if not proxy_url:
        return "<none>"
    parsed = urlparse(proxy_url)
    host = parsed.hostname or ""
    port = parsed.port or ""
    scheme = parsed.scheme or "http"
    if parsed.username:
        return f"{scheme}://{parsed.username}:***@{host}:{port}"
    return f"{scheme}://{host}:{port}"


def extract_product_id(url: str) -> str:
    match = re.search(r"/(\d{5,})(?:\?|$|#|/)", url)
    if match:
        return match.group(1)
    parts = urlparse(url).path.rstrip("/").split("/")
    for part in reversed(parts):
        if part.isdigit() and len(part) >= 5:
            return part
    return ""


def parse_price(text: str) -> tuple[float, float, str, int]:
    prices = re.findall(r"[$€£]\s*[\d,]+(?:\.\d{2})?", text)
    if not prices:
        return 0.0, 0.0, "USD", 0

    def to_float(val: str) -> float:
        return float(re.sub(r"[^\d.]", "", val).replace(",", ""))

    currency = "USD"
    if "€" in prices[0]:
        currency = "EUR"
    elif "£" in prices[0]:
        currency = "GBP"

    values = [to_float(v) for v in prices]
    if len(values) >= 2:
        original_price = values[0]
        price = values[-1]
        discounted = 1 if price < original_price else 0
    else:
        price = values[0]
        original_price = price
        discounted = 0

    return price, original_price, currency, discounted


def parse_product_text(text: str, fallback_brand: str = "") -> tuple[str, str, float, float, str, int]:
    parts = [p.strip() for p in re.split(r"[\n|]+", text or "") if p.strip()]
    clean: list[str] = []

    for part in parts:
        if part.lower() in SKIP_PARTS:
            continue
        if re.match(r"^\d+%\s*off$", part, re.IGNORECASE):
            continue
        clean.append(part)

    brand = fallback_brand
    name = ""
    price_text = ""

    for i, part in enumerate(clean):
        if "$" in part or "€" in part or "£" in part:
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
    return brand, name.strip(), price, original_price, currency, discounted


def normalize_product_url(url: str) -> str:
    if not url:
        return ""
    if url.startswith("//"):
        return "https:" + url
    return urljoin(SITE_ROOT, url)


def normalize_image_url(url: str) -> str:
    if not url:
        return ""
    out = url.strip()
    if out.startswith("//"):
        out = "https:" + out
    out = urljoin(SITE_ROOT, out)
    out = out.replace("w358_q60", "w920_q80")
    out = out.replace("w100_q80", "w920_q80")
    return out


def infer_product_type(url: str) -> str:
    path = urlparse(url).path
    match = re.search(r"/shop/product/[^/]+/([^/]+)/", path)
    if not match:
        match = re.search(r"/product/[^/]+/([^/]+)/", path)
    if not match:
        return ""
    return match.group(1).replace("-", " ").strip().title()


def is_blocked(title: str, text: str) -> bool:
    hay = f"{title}\n{text}".lower()
    return any(signal in hay for signal in BLOCK_SIGNALS)


def build_page_url_candidates(base_url: str, slug: str, page_num: int) -> list[str]:
    base = base_url.rstrip("/")
    candidates: list[str] = []

    if "{slug}" in base:
        if "{page}" in base:
            candidates.append(base.format(slug=slug, page=page_num))
        else:
            candidates.append(base.format(slug=slug) + f"?pageNumber={page_num}")
    else:
        candidates.append(f"{base}/{slug}?pageNumber={page_num}")
        candidates.append(f"{base}/{slug}?page={page_num}")
        candidates.append(f"{base}/{slug}?pn={page_num}")

    if "/designer" in base:
        alt = base.replace("/designer", "/shop/designer")
        candidates.append(f"{alt}/{slug}?pageNumber={page_num}")

    out: list[str] = []
    seen = set()
    for item in candidates:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def upsert_product(conn, product: dict) -> None:
    values = (
        product["id"],
        product["style_color"],
        product["name"],
        product["subtitle"],
        product["color"],
        product["brand"],
        product["product_type"],
        product["gender"],
        product["price"],
        product["original_price"],
        product["currency"],
        product["discounted"],
        product["url"],
        product["image_url"],
        product["category"],
        product["source"],
    )

    if conn.is_sqlite:
        conn.execute(
            """
            INSERT OR REPLACE INTO products
            (id, style_color, name, subtitle, color, brand, product_type,
             gender, price, original_price, currency, discounted,
             url, image_url, category, source)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            values,
        )
    else:
        conn.execute(
            """
            INSERT INTO products
            (id, style_color, name, subtitle, color, brand, product_type,
             gender, price, original_price, currency, discounted,
             url, image_url, category, source)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (id) DO UPDATE SET
                style_color = EXCLUDED.style_color,
                name = EXCLUDED.name,
                subtitle = EXCLUDED.subtitle,
                color = EXCLUDED.color,
                brand = EXCLUDED.brand,
                product_type = EXCLUDED.product_type,
                gender = EXCLUDED.gender,
                price = EXCLUDED.price,
                original_price = EXCLUDED.original_price,
                currency = EXCLUDED.currency,
                discounted = EXCLUDED.discounted,
                url = EXCLUDED.url,
                image_url = EXCLUDED.image_url,
                category = EXCLUDED.category,
                source = EXCLUDED.source
            """,
            values,
        )


async def get_page_signals(tab) -> tuple[str, str]:
    title = await tab.evaluate("document.title")
    text = await tab.evaluate("(document.body && document.body.innerText || '').slice(0, 2500)")
    return str(title or ""), str(text or "")


async def maybe_accept_cookies(tab) -> None:
    try:
        btn = await tab.find("Accept", best_match=True, timeout=5)
        if btn:
            await btn.click()
            await asyncio.sleep(2)
    except Exception:
        pass


async def scrape_listing_page(tab, urls: list[str]) -> tuple[list[dict], str | None, bool]:
    last_url = None

    for url in urls:
        last_url = url
        await tab.get(url)
        await asyncio.sleep(3)

        title, text = await get_page_signals(tab)
        if is_blocked(title, text):
            return [], url, True

        found = False
        for _ in range(6):
            count = await tab.evaluate("document.querySelectorAll('a[href*=\"/shop/product/\"], a[href*=\"/product/\"]').length")
            if count and int(count) > 0:
                found = True
                break
            await asyncio.sleep(1)

        if not found:
            continue

        for _ in range(5):
            await tab.scroll_down(1500)
            await asyncio.sleep(0.25)

        result = await tab.evaluate(EXTRACT_JS)
        try:
            items = json.loads(result) if result else []
        except Exception:
            items = []

        if items:
            return items, url, False

    return [], last_url, False


async def main_async() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--headed", action="store_true", help="Run with visible browser window")
    parser.add_argument("--browser-path", default="", help="Path to Chromium/Chrome executable")
    parser.add_argument("--profile-dir", default=str(PROFILE_DIR), help="Persistent browser profile dir")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--max-pages", type=int, default=MAX_PAGES_DEFAULT)
    parser.add_argument("--limit-designers", type=int, default=0)
    parser.add_argument("--start-from", default="")
    parser.add_argument("--delay-min", type=float, default=DELAY_MIN_DEFAULT)
    parser.add_argument("--delay-max", type=float, default=DELAY_MAX_DEFAULT)
    parser.add_argument("--proxy", default="", help="Single proxy. Example: http://user:pass@host:port")
    parser.add_argument("--proxy-file", default="", help="File with proxies (one per line)")
    parser.add_argument("--proxy-user", default="", help="Fallback proxy username for host:port entries")
    parser.add_argument("--proxy-pass", default="", help="Fallback proxy password for host:port entries")
    parser.add_argument("--proxy-index", type=int, default=0, help="Start index in proxy pool")
    parser.add_argument("--proxy-shuffle", action="store_true", help="Shuffle proxy pool at startup")
    parser.add_argument("--proxy-per-designer", action="store_true", help="Rotate proxy per designer")
    args = parser.parse_args()

    if args.delay_min <= 0 or args.delay_max <= 0 or args.delay_min > args.delay_max:
        raise SystemExit("Invalid delay range")

    browser_path = resolve_browser_path(args.browser_path)
    profile_dir = Path(args.profile_dir)
    profile_dir.mkdir(parents=True, exist_ok=True)
    proxy_pool = load_proxy_pool(
        proxy_single=args.proxy,
        proxy_file=args.proxy_file,
        proxy_user=args.proxy_user,
        proxy_pass=args.proxy_pass,
        proxy_shuffle=args.proxy_shuffle,
    )
    proxy_idx = args.proxy_index if args.proxy_index >= 0 else 0
    active_proxy = ""
    if proxy_pool:
        active_proxy = proxy_pool[proxy_idx % len(proxy_pool)]

    conn = init_db()
    progress = load_progress() if args.resume else {"done_brands": []}
    done_set = set(progress.get("done_brands", []))

    designers = DESIGNERS[:]
    if args.start_from:
        idx = next((i for i, d in enumerate(designers) if d["slug"] == args.start_from), -1)
        if idx >= 0:
            designers = designers[idx:]
        else:
            print(f"start slug not found: {args.start_from}", flush=True)

    remaining = [d for d in designers if d["slug"] not in done_set]
    if args.limit_designers and args.limit_designers > 0:
        remaining = remaining[: args.limit_designers]

    print(f"Total designers: {len(designers)}", flush=True)
    print(f"Already done: {len(done_set)}", flush=True)
    print(f"Remaining: {len(remaining)}", flush=True)
    if proxy_pool:
        print(
            f"Proxy pool loaded: {len(proxy_pool)} | active={mask_proxy(active_proxy)}",
            flush=True,
        )

    if not remaining:
        print("Nothing to scrape", flush=True)
        conn.close()
        return

    browser = await uc.start(
        headless=not args.headed,
        browser_executable_path=browser_path,
        user_data_dir=str(profile_dir),
        sandbox=False,
        lang="en-US",
        browser_args=[
            "--window-size=1920,1080",
            "--disable-dev-shm-usage",
        ],
    )

    total_saved = 0

    try:
        if active_proxy:
            tab = await browser.create_context(url=WARMUP_URL, proxy_server=active_proxy)
        else:
            tab = await browser.get(WARMUP_URL)
        await asyncio.sleep(10 if args.headed else 6)

        title, text = await get_page_signals(tab)
        print(f"Warmup title: {title}", flush=True)

        if is_blocked(title, text):
            print("Warmup blocked, waiting 60s before retry", flush=True)
            await asyncio.sleep(60)
            await tab.get(WARMUP_URL)
            await asyncio.sleep(8)
            title, text = await get_page_signals(tab)
            print(f"Warmup retry title: {title}", flush=True)

        await maybe_accept_cookies(tab)

        for designer in remaining:
            if proxy_pool and args.proxy_per_designer:
                proxy_idx = (proxy_idx + 1) % len(proxy_pool)
                active_proxy = proxy_pool[proxy_idx]
                print(f"Switch proxy(designer): {mask_proxy(active_proxy)}", flush=True)
                tab = await browser.create_context(url=WARMUP_URL, proxy_server=active_proxy)
                await asyncio.sleep(4)
                t2, tx2 = await get_page_signals(tab)
                print(f"Proxy warmup title: {t2}", flush=True)
                if is_blocked(t2, tx2):
                    print("Proxy warmup blocked", flush=True)

            slug = designer["slug"]
            name = designer["name"]

            print(f"\n=== {name} ({slug}) ===", flush=True)

            page_num = 1
            designer_saved = 0
            prev_ids: set[str] = set()
            blocked_hits = 0
            saw_products = False
            designer_failed = False

            while page_num <= args.max_pages:
                urls = build_page_url_candidates(args.base_url, slug, page_num)
                print(f"  Page {page_num}: {urls[0]}", flush=True)

                try:
                    items, final_url, blocked = await scrape_listing_page(tab, urls)
                except Exception as exc:
                    print(f"  Error: {exc}", flush=True)
                    designer_failed = True
                    break

                if blocked:
                    blocked_hits += 1
                    wait_sec = 45 + blocked_hits * 20 + random.uniform(3.0, 12.0)
                    print(f"  BLOCKED on {final_url} -> wait {int(wait_sec)}s", flush=True)
                    await asyncio.sleep(wait_sec)
                    if proxy_pool and len(proxy_pool) > 1 and blocked_hits >= 2:
                        proxy_idx = (proxy_idx + 1) % len(proxy_pool)
                        active_proxy = proxy_pool[proxy_idx]
                        print(f"  rotate proxy(block): {mask_proxy(active_proxy)}", flush=True)
                        try:
                            tab = await browser.create_context(url=WARMUP_URL, proxy_server=active_proxy)
                            await asyncio.sleep(4)
                            t3, tx3 = await get_page_signals(tab)
                            print(f"  proxy warmup title: {t3}", flush=True)
                            if is_blocked(t3, tx3):
                                print("  proxy also blocked on warmup", flush=True)
                        except Exception as proxy_exc:
                            print(f"  proxy switch error: {proxy_exc}", flush=True)
                    if blocked_hits >= 3:
                        print("  repeated blocks, stop this designer", flush=True)
                        designer_failed = True
                        break
                    continue

                blocked_hits = 0

                if not items:
                    if page_num == 1 and not saw_products:
                        designer_failed = True
                        print("  no products on first page, will retry later", flush=True)
                    else:
                        print("  no products, stop", flush=True)
                    break

                saw_products = True
                print(f"  Found {len(items)} product links", flush=True)

                current_ids: set[str] = set()
                saved_this_page = 0

                for item in items:
                    raw_url = normalize_product_url(str(item.get("href", "") or ""))
                    item_id = extract_product_id(raw_url)
                    if not item_id:
                        continue

                    current_ids.add(item_id)
                    product_id = f"mrporter_{item_id}"

                    brand, product_name, price, original_price, currency, discounted = parse_product_text(
                        str(item.get("text", "") or ""),
                        fallback_brand=name,
                    )

                    if not product_name and item.get("alt"):
                        product_name = str(item["alt"]).strip()

                    record = {
                        "id": product_id,
                        "style_color": item_id,
                        "name": product_name,
                        "subtitle": "",
                        "color": "",
                        "brand": brand,
                        "product_type": infer_product_type(raw_url),
                        "gender": "MEN",
                        "price": price,
                        "original_price": original_price if original_price else price,
                        "currency": currency,
                        "discounted": discounted,
                        "url": raw_url,
                        "image_url": normalize_image_url(str(item.get("image", "") or "")),
                        "category": f"mrporter_{slug}",
                        "source": "mrporter",
                    }

                    try:
                        upsert_product(conn, record)
                        saved_this_page += 1
                    except Exception as exc:
                        print(f"    DB error ({product_id}): {exc}", flush=True)

                conn.commit()
                designer_saved += saved_this_page
                total_saved += saved_this_page

                if current_ids and current_ids == prev_ids:
                    print("  Duplicate page, stopping", flush=True)
                    break

                if prev_ids and current_ids:
                    overlap = current_ids & prev_ids
                    if len(overlap) > len(current_ids) * 0.5:
                        print("  >50% overlap with previous page, stopping", flush=True)
                        break

                prev_ids = current_ids
                page_num += 1

                print(f"  Saved {saved_this_page} (designer total: {designer_saved})", flush=True)
                await asyncio.sleep(random.uniform(args.delay_min, args.delay_max))

            if not designer_failed:
                progress.setdefault("done_brands", []).append(slug)
                done_set.add(slug)
                save_progress(progress)
            else:
                print("Designer not marked done due errors/blocks", flush=True)

            print(f"Designer done: {slug} | saved={designer_saved} | total={total_saved}", flush=True)
            await asyncio.sleep(random.uniform(4.0, 8.0))

    finally:
        browser.stop()
        conn.close()

    print(f"\nDONE. Total saved: {total_saved}", flush=True)


if __name__ == "__main__":
    asyncio.run(main_async())
