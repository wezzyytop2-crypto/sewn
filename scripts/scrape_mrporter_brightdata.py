#!/usr/bin/env python3
"""
MR PORTER scraper via Bright Data Browser API + Playwright.

Goals:
- stable extraction on anti-bot protected pages
- reasonable speed with adaptive throttling
- safe resume/progress bookkeeping

Usage:
  python scripts/scrape_mrporter_brightdata.py --resume
  python scripts/scrape_mrporter_brightdata.py --designers balenciaga,acne-studios --max-pages 3
  python scripts/scrape_mrporter_brightdata.py --limit-designers 2 --headed
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import random
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urljoin, urlparse

from playwright.sync_api import Browser, BrowserContext, Error, Page, TimeoutError, sync_playwright

from db_common import connect_catalog_db

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DEFAULT_ENV_FILE = DATA_DIR / ".brightdata_env"
PROGRESS_FILE = DATA_DIR / "mrporter_brightdata_progress.json"
REPORT_FILE = DATA_DIR / "reports" / "mrporter_brightdata_report.json"

SITE_ROOT = "https://www.mrporter.com"
WARMUP_URL = "https://www.mrporter.com/en-us/mens/"
DEFAULT_BASE_URL = "https://www.mrporter.com/en-us/mens/designer/{slug}?pageNumber={page}"

BLOCK_SIGNALS = [
    "access denied",
    "forbidden",
    "captcha",
    "challenge",
    "verify you are human",
    "temporarily unavailable",
    "too many requests",
    "request blocked",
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

DESIGNERS = [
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

EXTRACT_JS = r"""
() => {
  const out = [];
  const seen = new Set();
  const links = document.querySelectorAll('a[href*="/shop/product/"], a[href*="/product/"]');

  for (const a of links) {
    const href = a.href || '';
    if (!href || seen.has(href)) continue;
    seen.add(href);

    let root = a.closest('[class*="ProductItem"]')
      || a.closest('[class*="productItem"]')
      || a.closest('[class*="ProductCard"]')
      || a.closest('[data-testid*="product"]')
      || a.closest('li')
      || a.parentElement
      || a;

    let image = '';
    const img = root.querySelector('img');
    if (img) {
      image = img.currentSrc || img.src || img.dataset.src || '';
    }

    const alt = img ? (img.alt || '') : '';
    const text = (root.innerText || a.innerText || '').slice(0, 900);
    out.push({ href, image, alt, text });
  }

  return out;
}
"""


@dataclass
class AdaptiveThrottle:
    delay_min: float
    delay_max: float
    block_score: float = 0.0

    def sleep(self, *, multiplier: float = 1.0) -> None:
        lo = max(0.2, self.delay_min + self.block_score * 0.4)
        hi = max(lo, self.delay_max + self.block_score * 0.8)
        pause = random.uniform(lo, hi) * multiplier
        time.sleep(pause)

    def on_success(self) -> None:
        self.block_score = max(0.0, self.block_score - 0.7)

    def on_block(self) -> None:
        self.block_score = min(8.0, self.block_score + 1.5)

    def on_error(self) -> None:
        self.block_score = min(8.0, self.block_score + 0.6)


@dataclass
class SessionState:
    context: BrowserContext
    page: Page
    session_id: str


def load_env_file(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def mask_ws_endpoint(ws: str) -> str:
    if "@" not in ws or "://" not in ws:
        return ws
    left, right = ws.split("@", 1)
    scheme, creds = left.split("://", 1)
    if ":" in creds:
        user, _ = creds.split(":", 1)
        return f"{scheme}://{user}:***@{right}"
    return f"{scheme}://***@{right}"


def redact_secrets(text: str) -> str:
    if not text:
        return ""
    return re.sub(r"(wss?://[^:@\\s]+:)[^@\\s]+@", r"\\1***@", text)


def build_ws_endpoint() -> str:
    full = os.getenv("BRIGHTDATA_WS_ENDPOINT", "").strip()
    if full:
        return full

    customer = os.getenv("BRIGHTDATA_CUSTOMER_ID", "").strip()
    zone = os.getenv("BRIGHTDATA_ZONE", "").strip()
    password = os.getenv("BRIGHTDATA_PASSWORD", "").strip()
    host = os.getenv("BRIGHTDATA_BROWSER_HOST", "brd.superproxy.io").strip()
    port = os.getenv("BRIGHTDATA_BROWSER_PORT", "9222").strip()

    if not customer or not zone or not password:
        raise SystemExit(
            "Missing Bright Data credentials. Set BRIGHTDATA_WS_ENDPOINT or BRIGHTDATA_CUSTOMER_ID/ZONE/PASSWORD"
        )

    user = f"brd-customer-{customer}-zone-{zone}"
    return f"wss://{quote(user, safe='-._~')}:{quote(password, safe='-._~')}@{host}:{port}"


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


def load_progress(path: Path) -> dict:
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("done_brands"), list):
                return raw
        except Exception:
            pass
    return {"done_brands": []}


def save_progress(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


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
    clean = []

    for part in parts:
        low = part.lower()
        if low in SKIP_PARTS:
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


def is_blocked(status: int | None, title: str, body_text: str) -> bool:
    if status in (403, 429):
        return True
    hay = f"{title}\n{body_text}".lower()
    return any(sig in hay for sig in BLOCK_SIGNALS)


def extract_product_id(url: str) -> str:
    path_parts = [p for p in urlparse(url).path.split("/") if p]
    if not path_parts:
        return ""

    for part in reversed(path_parts):
        clean = part.strip().lower()
        if clean.isdigit() and len(clean) >= 5:
            return clean

    for part in reversed(path_parts):
        clean = part.strip().lower()
        if re.match(r"^[a-z0-9]{10,}$", clean):
            return clean

    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
    return f"h{digest}"


def infer_product_type(url: str) -> str:
    path = urlparse(url).path
    m = re.search(r"/shop/product/[^/]+/([^/]+)/", path)
    if not m:
        m = re.search(r"/product/[^/]+/([^/]+)/", path)
    if not m:
        return ""
    return m.group(1).replace("-", " ").title()


def normalize_url(url: str) -> str:
    if not url:
        return ""
    if url.startswith("//"):
        return "https:" + url
    return urljoin(SITE_ROOT, url)


def jitter_viewport() -> dict:
    widths = [1366, 1440, 1536, 1600, 1680, 1728]
    heights = [768, 810, 864, 900, 960, 1050]
    return {"width": random.choice(widths), "height": random.choice(heights)}


def connect_browser(play, ws_endpoint: str, timeout_ms: int) -> Browser:
    errors = []
    for mode in ("cdp", "ws"):
        try:
            if mode == "cdp":
                browser = play.chromium.connect_over_cdp(ws_endpoint, timeout=timeout_ms)
            else:
                browser = play.chromium.connect(ws_endpoint, timeout=timeout_ms)
            print(f"Connected via mode={mode}", flush=True)
            return browser
        except Exception as exc:
            errors.append(f"{mode}: {redact_secrets(str(exc))}")
    raise SystemExit("Failed to connect to Bright Data endpoint: " + " | ".join(errors))


def close_session(session: SessionState | None) -> None:
    if not session:
        return
    try:
        session.page.close()
    except Exception:
        pass
    try:
        session.context.close()
    except Exception:
        pass


def maybe_accept_cookie(page: Page) -> None:
    labels = ["Accept", "Accept all", "Allow all"]
    for label in labels:
        try:
            btn = page.get_by_role("button", name=label)
            if btn and btn.first.is_visible(timeout=1200):
                btn.first.click(timeout=2000)
                time.sleep(random.uniform(0.8, 1.6))
                return
        except Exception:
            continue


def new_session(browser: Browser, *, timeout_ms: int, headed: bool) -> SessionState:
    sid = f"s{int(time.time())}_{random.randint(1000, 9999)}"
    context = browser.new_context(
        locale="en-US",
        timezone_id="America/New_York",
        viewport=jitter_viewport(),
        java_script_enabled=True,
        ignore_https_errors=False,
    )
    page = context.new_page()
    page.set_default_navigation_timeout(timeout_ms)
    page.set_default_timeout(timeout_ms)

    if headed:
        page.on("console", lambda msg: None)

    page.goto(WARMUP_URL, wait_until="domcontentloaded")
    time.sleep(random.uniform(1.6, 3.4))
    maybe_accept_cookie(page)
    return SessionState(context=context, page=page, session_id=sid)


def open_session_with_retries(
    browser: Browser,
    *,
    timeout_ms: int,
    headed: bool,
    attempts: int = 4,
) -> SessionState:
    last_err = ""
    for i in range(1, attempts + 1):
        try:
            return new_session(browser, timeout_ms=timeout_ms, headed=headed)
        except Exception as exc:
            last_err = redact_secrets(str(exc))
            wait = min(45.0, 2.5 * i + random.uniform(1.0, 4.0))
            print(f"    session open failed (attempt {i}/{attempts}): {last_err} | wait {wait:.1f}s", flush=True)
            time.sleep(wait)
    raise RuntimeError(f"failed to open browser session: {last_err}")


def harvest_listing(page: Page, url: str, scroll_rounds: int, settle_ms: int) -> tuple[int | None, str, str, list[dict]]:
    resp = page.goto(url, wait_until="domcontentloaded")
    status = resp.status if resp else None

    page.wait_for_timeout(settle_ms)
    for _ in range(scroll_rounds):
        page.mouse.wheel(0, random.randint(900, 1600))
        page.wait_for_timeout(random.randint(200, 550))

    title = ""
    body = ""
    try:
        title = page.title()
    except Exception:
        pass
    try:
        body = page.locator("body").inner_text(timeout=4000)[:5000]
    except Exception:
        pass

    items = []
    try:
        raw_items = page.evaluate(EXTRACT_JS)
        if isinstance(raw_items, list):
            items = raw_items
    except Exception:
        items = []

    return status, title, body, items


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--env-file", default=str(DEFAULT_ENV_FILE))
    p.add_argument("--report-file", default=str(REPORT_FILE))
    p.add_argument("--progress-file", default=str(PROGRESS_FILE))
    p.add_argument("--base-url", default=DEFAULT_BASE_URL)
    p.add_argument("--designers", default="")
    p.add_argument("--limit-designers", type=int, default=0)
    p.add_argument("--start-from", default="")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--max-pages", type=int, default=24)
    p.add_argument("--page-retries", type=int, default=3)
    p.add_argument("--designer-retries", type=int, default=2)
    p.add_argument("--delay-min", type=float, default=1.2)
    p.add_argument("--delay-max", type=float, default=2.8)
    p.add_argument("--nav-timeout-ms", type=int, default=90000)
    p.add_argument("--settle-ms", type=int, default=2500)
    p.add_argument("--scroll-rounds", type=int, default=4)
    p.add_argument("--headed", action="store_true")
    return p.parse_args()


def pick_designers(args: argparse.Namespace, done_set: set[str]) -> list[dict[str, str]]:
    items = DESIGNERS[:]

    if args.designers.strip():
        allowed = {x.strip() for x in args.designers.split(",") if x.strip()}
        items = [d for d in items if d["slug"] in allowed]

    if args.start_from.strip():
        idx = next((i for i, d in enumerate(items) if d["slug"] == args.start_from), -1)
        if idx >= 0:
            items = items[idx:]

    if done_set:
        items = [d for d in items if d["slug"] not in done_set]

    if args.limit_designers and args.limit_designers > 0:
        items = items[: args.limit_designers]

    return items


def main() -> int:
    args = parse_args()
    if args.delay_min <= 0 or args.delay_max <= 0 or args.delay_min > args.delay_max:
        raise SystemExit("Invalid --delay range")

    load_env_file(Path(args.env_file))
    ws_endpoint = build_ws_endpoint()

    conn = init_db()
    progress = load_progress(Path(args.progress_file)) if args.resume else {"done_brands": []}
    done_set = set(progress.get("done_brands", []))
    designers = pick_designers(args, done_set)

    print(f"Bright Data endpoint: {mask_ws_endpoint(ws_endpoint)}", flush=True)
    print(f"Designers in queue: {len(designers)}", flush=True)

    if not designers:
        print("Nothing to scrape", flush=True)
        conn.close()
        return 0

    throttle = AdaptiveThrottle(delay_min=args.delay_min, delay_max=args.delay_max)
    started_at = int(time.time())
    report_rows = []
    total_saved = 0

    with sync_playwright() as p:
        browser = connect_browser(p, ws_endpoint, args.nav_timeout_ms)
        session: SessionState | None = None

        try:
            for designer in designers:
                slug = designer["slug"]
                name = designer["name"]
                print(f"\n=== {name} ({slug}) ===", flush=True)

                designer_saved = 0
                designer_blocked = 0
                designer_errors = 0
                stop_designer = False
                seen_ids: set[str] = set()
                prev_page_ids: set[str] = set()

                for page_num in range(1, args.max_pages + 1):
                    url = args.base_url.format(slug=slug, page=page_num)
                    print(f"  page={page_num} url={url}", flush=True)

                    page_success = False
                    last_err = ""

                    for attempt in range(1, args.page_retries + 1):
                        if session is None:
                            try:
                                session = open_session_with_retries(
                                    browser,
                                    timeout_ms=args.nav_timeout_ms,
                                    headed=args.headed,
                                )
                                print(f"  session={session.session_id} opened", flush=True)
                            except Exception as exc:
                                last_err = redact_secrets(str(exc))
                                designer_errors += 1
                                throttle.on_error()
                                print(f"    cannot open session: {last_err}", flush=True)
                                break

                        try:
                            status, title, body, items = harvest_listing(
                                session.page,
                                url,
                                scroll_rounds=args.scroll_rounds,
                                settle_ms=args.settle_ms,
                            )
                        except TimeoutError as exc:
                            last_err = f"timeout: {exc}"
                            designer_errors += 1
                            throttle.on_error()
                            close_session(session)
                            session = None
                            wait = min(25.0, 3.0 * attempt + random.uniform(1.2, 3.5))
                            print(f"    timeout -> rotate session, wait {wait:.1f}s", flush=True)
                            time.sleep(wait)
                            continue
                        except Error as exc:
                            last_err = f"playwright: {exc}"
                            designer_errors += 1
                            throttle.on_error()
                            close_session(session)
                            session = None
                            wait = min(20.0, 2.0 * attempt + random.uniform(0.8, 2.5))
                            print(f"    playwright error -> rotate session, wait {wait:.1f}s", flush=True)
                            time.sleep(wait)
                            continue
                        except Exception as exc:
                            last_err = str(exc)
                            designer_errors += 1
                            throttle.on_error()
                            close_session(session)
                            session = None
                            wait = min(20.0, 2.0 * attempt + random.uniform(1.0, 2.2))
                            print(f"    error -> rotate session, wait {wait:.1f}s", flush=True)
                            time.sleep(wait)
                            continue

                        blocked = is_blocked(status, title, body)
                        if blocked:
                            designer_blocked += 1
                            throttle.on_block()
                            close_session(session)
                            session = None
                            wait = min(55.0, 8.0 + 6.0 * designer_blocked + random.uniform(2.0, 6.0))
                            print(
                                f"    blocked status={status} title={title[:48]!r} -> new session in {wait:.1f}s",
                                flush=True,
                            )
                            time.sleep(wait)
                            continue

                        uniq_items = []
                        local_seen = set()
                        for item in items:
                            raw_url = normalize_url(str(item.get("href", "") or ""))
                            if not raw_url or raw_url in local_seen:
                                continue
                            local_seen.add(raw_url)
                            uniq_items.append(item)

                        if not uniq_items:
                            print("    no products found", flush=True)
                            page_success = True
                            break

                        inserted = 0
                        current_ids = set()
                        for item in uniq_items:
                            raw_url = normalize_url(str(item.get("href", "") or ""))
                            item_id = extract_product_id(raw_url)
                            if not item_id:
                                continue
                            current_ids.add(item_id)
                            if item_id in seen_ids:
                                continue

                            text_blob = str(item.get("text", "") or "")
                            brand, product_name, price, original_price, currency, discounted = parse_product_text(
                                text_blob,
                                fallback_brand=name,
                            )
                            if not product_name:
                                product_name = str(item.get("alt", "") or "").strip()

                            record = {
                                "id": f"mrporter_{item_id}",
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
                                "image_url": normalize_url(str(item.get("image", "") or "")),
                                "category": f"mrporter_{slug}",
                                "source": "mrporter",
                            }
                            upsert_product(conn, record)
                            seen_ids.add(item_id)
                            inserted += 1

                        conn.commit()
                        designer_saved += inserted
                        total_saved += inserted
                        overlap = len(current_ids & prev_page_ids) if current_ids else 0

                        print(
                            f"    status={status} items={len(uniq_items)} inserted={inserted} total={designer_saved}",
                            flush=True,
                        )

                        throttle.on_success()
                        page_success = True

                        if inserted == 0 and page_num > 1:
                            print("    no new items on this page, stop designer", flush=True)
                            stop_designer = True
                        if overlap > 0 and current_ids and (overlap / len(current_ids)) > 0.92:
                            print("    high overlap with previous pages, stop designer", flush=True)
                            stop_designer = True
                        prev_page_ids = current_ids
                        break

                    if not page_success:
                        print(f"    page failed after retries: {last_err}", flush=True)
                        if designer_errors >= args.designer_retries:
                            stop_designer = True

                    if stop_designer:
                        break

                    throttle.sleep()

                report_rows.append(
                    {
                        "designer": slug,
                        "saved": designer_saved,
                        "blocked_hits": designer_blocked,
                        "errors": designer_errors,
                    }
                )

                if designer_saved > 0:
                    progress.setdefault("done_brands", []).append(slug)
                    progress["done_brands"] = sorted(set(progress["done_brands"]))
                    save_progress(Path(args.progress_file), progress)

                print(
                    f"Designer done: {slug} saved={designer_saved} blocked={designer_blocked} errors={designer_errors}",
                    flush=True,
                )

                throttle.sleep(multiplier=1.4)

        finally:
            close_session(session)
            try:
                browser.close()
            except Exception:
                pass
            conn.close()

    report_payload = {
        "started_at": started_at,
        "finished_at": int(time.time()),
        "endpoint_masked": mask_ws_endpoint(ws_endpoint),
        "total_saved": total_saved,
        "rows": report_rows,
    }
    report_path = Path(args.report_file)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Report: {report_path}", flush=True)
    print(f"DONE total_saved={total_saved}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
