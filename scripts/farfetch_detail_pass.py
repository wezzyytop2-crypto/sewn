"""
Farfetch detail pass — visit each product page to collect:
- All image URLs (multiple angles)
- Color
- Description / composition
Resumable. Supports --forward (start→end) and --reverse (end→start) for 2x speed.

Usage:
    python scripts/farfetch_detail_pass.py --forward --resume
    python scripts/farfetch_detail_pass.py --reverse --resume

Run both simultaneously for 2x speed (SQLite WAL mode enabled).
"""
import argparse
import json
import os
import re
import sys
import io
import time
import random
from typing import Optional
from pathlib import Path
from urllib.parse import quote, urlparse
from db_common import connect_catalog_db

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

PROGRESS_FILE = Path(__file__).parent.parent / "data" / "farfetch_detail_progress.json"
CURSOR_FILE = Path(__file__).parent.parent / "data" / "farfetch_detail_cursor.json"
BRIGHTDATA_ENV_FILE = Path(__file__).parent.parent / "data" / ".brightdata_env"
BRIGHTDATA_DISABLE_FLAG_FILE = Path(__file__).parent.parent / "data" / ".brightdata_disabled"

try:
    import fcntl  # Linux only; helps when 2 workers share progress files.
except Exception:
    fcntl = None

DEFAULT_SESSION_RESET_EVERY = 40

DEFER_BLOCK_BASE_SEC = 35 * 60
DEFER_EMPTY_BASE_SEC = 15 * 60
DEFER_ERROR_BASE_SEC = 10 * 60
DEFER_MAX_SEC = 10 * 60 * 60

SAVE_DONE_EVERY = 5

SPEED_PROFILES = {
    "fast": {
        "delay_min": 0.7,
        "delay_max": 1.8,
        "post_nav_min": 1.0,
        "post_nav_max": 2.1,
        "scroll_rounds": 2,
        "scroll_wait_min": 0.05,
        "scroll_wait_max": 0.14,
        "warmup_min": 2.0,
        "warmup_max": 4.0,
        "session_reset_every": 70,
        "global_block_threshold": 8,
        "global_cooldown_sec": 120,
        "max_attempts_per_product": 2,
        "base_block_backoff_sec": 8,
        "warmup_max_tries": 3,
        "warmup_retry_base_sec": 8,
        "detail_poll_max_sec": 2.4,
        "detail_poll_step_sec": 0.35,
        "detail_min_images": 2,
        "success_speedup_cap": 0.6,
    },
    "balanced": {
        "delay_min": 1.5,
        "delay_max": 3.0,
        "post_nav_min": 1.8,
        "post_nav_max": 3.4,
        "scroll_rounds": 3,
        "scroll_wait_min": 0.08,
        "scroll_wait_max": 0.20,
        "warmup_min": 3.0,
        "warmup_max": 6.0,
        "session_reset_every": DEFAULT_SESSION_RESET_EVERY,
        "global_block_threshold": 8,
        "global_cooldown_sec": 300,
        "max_attempts_per_product": 3,
        "base_block_backoff_sec": 14,
        "warmup_max_tries": 4,
        "warmup_retry_base_sec": 18,
        "detail_poll_max_sec": 3.2,
        "detail_poll_step_sec": 0.45,
        "detail_min_images": 2,
        "success_speedup_cap": 0.35,
    },
    "safe": {
        "delay_min": 4.0,
        "delay_max": 8.0,
        "post_nav_min": 2.5,
        "post_nav_max": 5.5,
        "scroll_rounds": 4,
        "scroll_wait_min": 0.12,
        "scroll_wait_max": 0.33,
        "warmup_min": 7.0,
        "warmup_max": 12.0,
        "session_reset_every": 20,
        "global_block_threshold": 8,
        "global_cooldown_sec": 45 * 60,
        "max_attempts_per_product": 4,
        "base_block_backoff_sec": 22,
        "warmup_max_tries": 6,
        "warmup_retry_base_sec": 35,
        "detail_poll_max_sec": 4.2,
        "detail_poll_step_sec": 0.6,
        "detail_min_images": 2,
        "success_speedup_cap": 0.2,
    },
}

WARMUP_URLS = [
    "https://www.farfetch.com/de/shopping/men/items.aspx",
    "https://www.farfetch.com/de/shopping/women/items.aspx",
    "https://www.farfetch.com/de/shopping/men/clothing-2/items.aspx",
]

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 13_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
]


def init_db():
    conn = connect_catalog_db()

    if conn.is_sqlite:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
        try:
            conn.execute("ALTER TABLE products ADD COLUMN description TEXT DEFAULT ''")
            conn.commit()
        except Exception:
            pass
        conn.execute("""
            CREATE TABLE IF NOT EXISTS product_images (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_id TEXT NOT NULL,
                image_url TEXT NOT NULL,
                position INTEGER DEFAULT 0,
                FOREIGN KEY (product_id) REFERENCES products(id)
            )
        """)
    else:
        conn.execute("ALTER TABLE IF EXISTS products ADD COLUMN IF NOT EXISTS description TEXT DEFAULT ''")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS product_images (
                id BIGSERIAL PRIMARY KEY,
                product_id TEXT NOT NULL REFERENCES products(id),
                image_url TEXT NOT NULL,
                position INTEGER DEFAULT 0
            )
        """)

    conn.execute("CREATE INDEX IF NOT EXISTS idx_product_images_pid ON product_images(product_id)")
    conn.commit()
    return conn


def get_farfetch_products(conn):
    rows = conn.execute(
        "SELECT id, url FROM products WHERE source='farfetch' AND url != '' ORDER BY id"
    ).fetchall()
    return rows


def default_progress():
    return {"done_ids": [], "deferred": {}, "fail_counts": {}}


def normalize_progress(progress):
    base = default_progress()
    if not isinstance(progress, dict):
        return base

    done_ids = progress.get("done_ids", [])
    if isinstance(done_ids, list):
        base["done_ids"] = [x for x in done_ids if isinstance(x, str) and x]

    deferred = progress.get("deferred", {})
    if isinstance(deferred, dict):
        for pid, retry_at in deferred.items():
            if not isinstance(pid, str) or not pid:
                continue
            try:
                ts = int(retry_at)
            except Exception:
                continue
            if ts > 0:
                base["deferred"][pid] = ts

    fail_counts = progress.get("fail_counts", {})
    if isinstance(fail_counts, dict):
        for pid, val in fail_counts.items():
            if not isinstance(pid, str) or not pid:
                continue
            try:
                n = int(val)
            except Exception:
                continue
            if n > 0:
                base["fail_counts"][pid] = n

    return base


def merge_progress(base, incoming):
    now = int(time.time())
    b = normalize_progress(base)
    i = normalize_progress(incoming)

    done = set(b["done_ids"])
    done.update(i["done_ids"])

    deferred = {}
    for src in (b["deferred"], i["deferred"]):
        for pid, retry_at in src.items():
            if pid in done or retry_at <= now:
                continue
            prev = deferred.get(pid, 0)
            deferred[pid] = retry_at if retry_at > prev else prev

    fail_counts = {}
    for src in (b["fail_counts"], i["fail_counts"]):
        for pid, val in src.items():
            if pid in done:
                continue
            prev = fail_counts.get(pid, 0)
            fail_counts[pid] = val if val > prev else prev

    # Keep fail counter only for IDs still in deferred queue.
    for pid in list(fail_counts):
        if pid not in deferred:
            del fail_counts[pid]

    return {
        "done_ids": sorted(done),
        "deferred": deferred,
        "fail_counts": fail_counts,
    }


def _read_json_file(path, fallback):
    if not path.exists():
        return fallback
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data
    except Exception:
        return fallback


def load_progress():
    raw = _read_json_file(PROGRESS_FILE, default_progress())
    return normalize_progress(raw)


def save_progress(progress):
    incoming = normalize_progress(progress)
    PROGRESS_FILE.parent.mkdir(parents=True, exist_ok=True)

    if fcntl is not None:
        with open(PROGRESS_FILE, "a+", encoding="utf-8") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                f.seek(0)
                raw = f.read().strip()
                on_disk = normalize_progress(json.loads(raw) if raw else default_progress())
                merged = merge_progress(on_disk, incoming)
                f.seek(0)
                f.truncate()
                json.dump(merged, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)
    else:
        on_disk = load_progress()
        merged = merge_progress(on_disk, incoming)
        with open(PROGRESS_FILE, "w", encoding="utf-8") as f:
            json.dump(merged, f, ensure_ascii=False)

    progress.clear()
    progress.update(merged)


def default_cursor():
    return {"forward": "", "reverse": ""}


def normalize_cursor(cursor):
    out = default_cursor()
    if not isinstance(cursor, dict):
        return out
    for key in ("forward", "reverse"):
        val = cursor.get(key, "")
        if isinstance(val, str):
            out[key] = val
    return out


def load_cursor():
    raw = _read_json_file(CURSOR_FILE, default_cursor())
    return normalize_cursor(raw)


def save_cursor(cursor):
    incoming = normalize_cursor(cursor)
    CURSOR_FILE.parent.mkdir(parents=True, exist_ok=True)

    if fcntl is not None:
        with open(CURSOR_FILE, "a+", encoding="utf-8") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                f.seek(0)
                raw = f.read().strip()
                on_disk = normalize_cursor(json.loads(raw) if raw else default_cursor())
                for key in ("forward", "reverse"):
                    if incoming[key]:
                        on_disk[key] = incoming[key]
                f.seek(0)
                f.truncate()
                json.dump(on_disk, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
                merged = on_disk
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)
    else:
        on_disk = load_cursor()
        for key in ("forward", "reverse"):
            if incoming[key]:
                on_disk[key] = incoming[key]
        with open(CURSOR_FILE, "w", encoding="utf-8") as f:
            json.dump(on_disk, f, ensure_ascii=False)
        merged = on_disk

    cursor.clear()
    cursor.update(merged)


EXTRACT_JS = """
() => {
    const result = {images: [], color: '', description: '', composition: ''};
    const seen = new Set();

    const addImage = (u) => {
        if (!u || typeof u !== 'string') return;
        let clean = u.trim();
        if (!clean) return;
        if (clean.startsWith('//')) clean = 'https:' + clean;
        if (!clean.toLowerCase().includes('farfetch-contents.com')) return;
        if (!/\\.(jpg|jpeg|png|webp)(\\?|$)/i.test(clean)) return;

        const normalized = clean
            .replace(/_100\\./g, '_1000.')
            .replace(/_250\\./g, '_1000.')
            .replace(/_300\\./g, '_1000.')
            .replace(/_480\\./g, '_1000.')
            .replace(/_500\\./g, '_1000.')
            .replace(/_600\\./g, '_1000.')
            .replace(/_80\\./g, '_1000.');

        const key = normalized
            .split('?')[0]
            .replace(/_\\d{2,4}(?=\\.(jpg|jpeg|png|webp)$)/i, '');
        if (!seen.has(key)) {
            seen.add(key);
            result.images.push(normalized);
        }
    };

    const isImageLike = (s) => {
        if (!s || typeof s !== 'string') return false;
        const x = s.toLowerCase();
        return (
            x.includes('cdn-images.farfetch-contents.com')
            || x.includes('farfetch-contents.com')
        );
    };

    // Try __NEXT_DATA__ first (legacy/partial data).
    const nextEl = document.querySelector('#__NEXT_DATA__');
    if (nextEl) {
        try {
            const data = JSON.parse(nextEl.textContent);
            const props = data?.props?.pageProps;
            const product = props?.product || props?.initialData?.product || {};

            // Images from product data.
            if (product.images) {
                product.images.forEach(img => {
                    if (!img) return;
                    if (typeof img === 'string') addImage(img);
                    if (typeof img === 'object') addImage(img.url || img.src || img.contentUrl || '');
                });
            }

            // Color
            if (product.color) {
                result.color = typeof product.color === 'string' ? product.color : (product.color.description || '');
            }

            // Description
            if (product.description) {
                result.description = typeof product.description === 'string'
                    ? product.description
                    : (product.description.value || '');
            }

            if (product.composition) {
                result.composition = typeof product.composition === 'string'
                    ? product.composition
                    : (product.composition.value || '');
            }

            if (result.images.length > 0 && result.description) return result;
        } catch(e) {}
    }

    // Main source on Farfetch pages: hydration/apollo JSON blob.
    try {
        const rawHydration = (window.__HYDRATION_STATE__ || '').toString();
        if (rawHydration) {
            const hydration = JSON.parse(rawHydration);
            const walk = (node, depth = 0) => {
                if (depth > 8 || node == null) return;
                if (Array.isArray(node)) {
                    for (const item of node) walk(item, depth + 1);
                    return;
                }
                if (typeof node === 'object') {
                    for (const [k, v] of Object.entries(node)) {
                        const key = (k || '').toLowerCase();
                        if (typeof v === 'string' && isImageLike(v)) {
                            if (
                                key.includes('image')
                                || key.includes('media')
                                || key.includes('gallery')
                                || key.includes('url')
                            ) {
                                addImage(v);
                            }
                        }
                        if (v && typeof v === 'object') {
                            walk(v, depth + 1);
                        }
                    }
                }
            };
            walk(hydration, 0);
        }
    } catch (e) {}

    // JSON-LD often includes full gallery for Product/ProductGroup.
    const ldScripts = document.querySelectorAll('script[type="application/ld+json"]');
    for (const s of ldScripts) {
        try {
            const parsed = JSON.parse(s.textContent || '{}');
            const nodes = Array.isArray(parsed) ? parsed : [parsed];
            for (const node of nodes) {
                if (!node || typeof node !== 'object') continue;
                const t = (node['@type'] || '').toLowerCase();
                if (t !== 'product' && t !== 'productgroup') continue;

                const imgs = Array.isArray(node.image) ? node.image : (node.image ? [node.image] : []);
                for (const img of imgs) {
                    if (typeof img === 'string') addImage(img);
                    else if (img && typeof img === 'object') addImage(img.contentUrl || img.url || img.src || '');
                }

                if (!result.description && typeof node.description === 'string') {
                    result.description = node.description.slice(0, 1000);
                }
                if (!result.color && typeof node.color === 'string') {
                    result.color = node.color;
                }
            }
        } catch (e) {}
    }

    // DOM fallback for already rendered media.
    const mediaNodes = document.querySelectorAll(
        'img[src], img[srcset], img[data-src], img[data-srcset], source[srcset]'
    );
    mediaNodes.forEach((el) => {
        const src = el.getAttribute('src') || '';
        const srcset = el.getAttribute('srcset') || '';
        const dataSrc = el.getAttribute('data-src') || '';
        const dataSrcset = el.getAttribute('data-srcset') || '';

        [src, dataSrc].forEach((u) => {
            if (isImageLike(u)) addImage(u);
        });

        [srcset, dataSrcset].forEach((setVal) => {
            if (!setVal) return;
            const parts = setVal.split(',');
            for (const part of parts) {
                const u = (part || '').trim().split(' ')[0];
                if (isImageLike(u)) addImage(u);
            }
        });
    });

    // Try to get color from page.
    const colorEl = document.querySelector('[data-testid="product-colour"], [class*="Colour"], [class*="color"]');
    if (colorEl) result.color = colorEl.textContent.trim();

    // Description.
    const descEl = document.querySelector('[data-testid="product-description"], [class*="Description"]');
    if (descEl) result.description = descEl.textContent.trim().substring(0, 1000);

    return result;
}
"""


def extract_details(page):
    """Extract images, color, description from Farfetch product page."""
    try:
        data = page.evaluate(EXTRACT_JS)
    except Exception:
        return {"images": [], "color": "", "description": "", "composition": ""}
    return data if isinstance(data, dict) else {"images": [], "color": "", "description": ""}


def get_page_state(page, response_status: Optional[int]):
    """Detect temporary block pages and permanent missing pages."""
    try:
        title = (page.title() or "").strip().lower()
    except Exception:
        title = ""
    try:
        body = page.evaluate("() => (document.body && document.body.innerText ? document.body.innerText : '').slice(0, 3000)")
    except Exception:
        body = ""
    text = (body or "").lower()

    blocked_signals = [
        "429 too many requests",
        "you have sent too many requests",
        "too many requests",
        "access denied",
        "forbidden",
        "verify you are human",
        "captcha",
        "temporarily unavailable",
        "request blocked",
    ]
    missing_signals = [
        "404",
        "page not found",
        "this item is sold out",
        "this item is no longer available",
        "item is no longer available",
    ]

    blocked = False
    if response_status in (403, 429):
        blocked = True
    elif any(s in title or s in text for s in blocked_signals):
        blocked = True

    missing = False
    if response_status == 404:
        missing = True
    elif any(s in title or s in text for s in missing_signals):
        missing = True

    return {"blocked": blocked, "missing": missing, "title": title}


def normalize_image_url_py(url: str) -> str:
    if not isinstance(url, str):
        return ""
    out = url.strip()
    if not out:
        return ""
    if out.startswith("//"):
        out = "https:" + out
    out = out.replace("\\/", "/")
    if "farfetch-contents.com" not in out:
        return ""
    if not re.search(r"\.(jpg|jpeg|png|webp)(\?|$)", out, flags=re.IGNORECASE):
        return ""
    out = re.sub(r"_(\d{2,4})(?=\.(jpg|jpeg|png|webp)(\?|$))", "_1000", out, flags=re.IGNORECASE)
    return out


def dedupe_image_urls(urls: list[str]) -> list[str]:
    uniq: list[str] = []
    seen = set()
    for raw in urls:
        norm = normalize_image_url_py(raw)
        if not norm:
            continue
        key = re.sub(
            r"_\d{2,4}(?=\.(jpg|jpeg|png|webp)$)",
            "",
            norm.split("?")[0],
            flags=re.IGNORECASE,
        )
        if key in seen:
            continue
        seen.add(key)
        uniq.append(norm)
    return uniq


def persist_product_details(conn, pid: str, images: list[str], color: str, desc: str) -> tuple[int, int, int]:
    uniq_images = dedupe_image_urls(images)
    conn.execute("DELETE FROM product_images WHERE product_id = ?", (pid,))
    for pos, img_url in enumerate(uniq_images):
        conn.execute(
            "INSERT INTO product_images (product_id, image_url, position) VALUES (?, ?, ?)",
            (pid, img_url, pos),
        )
    color_updates = 0
    desc_updates = 0
    if color:
        conn.execute("UPDATE products SET color = ? WHERE id = ?", (color.strip(), pid))
        color_updates = 1
    if desc:
        conn.execute("UPDATE products SET description = ? WHERE id = ?", (desc.strip()[:2000], pid))
        desc_updates = 1
    conn.commit()
    return len(uniq_images), color_updates, desc_updates


def make_context_page(browser, stealth, ignore_https_errors=False, proxy_server: str = ""):
    ua = random.choice(USER_AGENTS)
    context_kwargs = {
        "viewport": {"width": 1920, "height": 1080},
        "user_agent": ua,
        "locale": "en-US",
        "timezone_id": "Europe/Berlin",
        "ignore_https_errors": ignore_https_errors,
    }
    if proxy_server:
        context_kwargs["proxy"] = {"server": proxy_server}
    ctx = browser.new_context(**context_kwargs)

    def route_handler(route):
        req = route.request
        resource_type = req.resource_type
        url = req.url.lower()

        # Only load documents and scripts — we need HTML + JS for __NEXT_DATA__/hydration.
        # Block images, CSS, fonts, media, analytics to speed up and reduce fingerprint.
        if resource_type in {"image", "media", "font", "stylesheet"}:
            route.abort()
            return

        if (
            "google-analytics" in url
            or "googletagmanager" in url
            or "doubleclick" in url
            or "bing.com/bat.js" in url
            or "facebook.net" in url
            or "tiktok.com" in url
            or "criteo" in url
            or "hotjar" in url
            or "newrelic" in url
            or "sentry" in url
            or "datadome" in url
        ):
            route.abort()
            return
        route.continue_()

    ctx.route("**/*", route_handler)
    stealth.apply_stealth_sync(ctx)
    page = ctx.new_page()
    return ctx, page


def is_slow_proxy(proxy: str) -> bool:
    """Residential/remote proxies are slower — need longer timeouts."""
    return "brd.superproxy.io" in proxy or "brightdata" in proxy


def warm_up_session(page, speed_cfg):
    for attempt in range(1, speed_cfg["warmup_max_tries"] + 1):
        target = random.choice(WARMUP_URLS)
        try:
            resp = page.goto(target, timeout=120000, wait_until="domcontentloaded")
            status = resp.status if resp else None
            time.sleep(random.uniform(speed_cfg["warmup_min"], speed_cfg["warmup_max"]))
            state = get_page_state(page, status)
            if not state["blocked"]:
                try:
                    page.evaluate("window.scrollBy(0, 700)")
                except Exception:
                    pass
                time.sleep(random.uniform(0.6, 1.8))
                print(f"warmup ok status={status} title={state['title'][:80]}", flush=True)
                return True
        except Exception as e:
            print(f"warmup error attempt={attempt}: {e}", flush=True)

        wait_sec = speed_cfg["warmup_retry_base_sec"] * attempt + random.uniform(3.0, 9.0)
        print(
            f"warmup blocked retry={attempt}/{speed_cfg['warmup_max_tries']} wait={int(wait_sec)}s",
            flush=True,
        )
        time.sleep(wait_sec)

    print("warmup failed after retries", flush=True)
    return False


def rotate_by_cursor(remaining, cursor_pid):
    if not cursor_pid:
        return remaining
    idx = -1
    for i, (pid, _) in enumerate(remaining):
        if pid == cursor_pid:
            idx = i
            break
    if idx < 0:
        return remaining
    if idx + 1 >= len(remaining):
        return remaining
    return remaining[idx + 1:] + remaining[: idx + 1]


def calc_defer_seconds(base_seconds, fail_count):
    # Exponential backoff per product with upper cap.
    delay = int(base_seconds * (2 ** max(0, fail_count - 1)))
    if delay > DEFER_MAX_SEC:
        delay = DEFER_MAX_SEC
    delay += int(random.uniform(20, 160))
    return delay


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


def build_brightdata_ws_endpoint(endpoint_env: str) -> str:
    full = os.getenv(endpoint_env, "").strip() or os.getenv("BRIGHTDATA_WS_ENDPOINT", "").strip()
    if full:
        return full

    customer = os.getenv("BRIGHTDATA_CUSTOMER_ID", "").strip()
    zone = os.getenv("BRIGHTDATA_ZONE", "").strip()
    password = os.getenv("BRIGHTDATA_PASSWORD", "").strip()
    host = os.getenv("BRIGHTDATA_BROWSER_HOST", "brd.superproxy.io").strip()
    port = os.getenv("BRIGHTDATA_BROWSER_PORT", "9222").strip()
    if not customer or not zone or not password:
        raise SystemExit(
            f"Missing Bright Data endpoint. Set {endpoint_env} or BRIGHTDATA_WS_ENDPOINT "
            "or split BRIGHTDATA_CUSTOMER_ID/BRIGHTDATA_ZONE/BRIGHTDATA_PASSWORD."
        )

    user = f"brd-customer-{customer}-zone-{zone}"
    return f"wss://{quote(user, safe='-._~')}:{quote(password, safe='-._~')}@{host}:{port}"


def mask_ws_endpoint(ws: str) -> str:
    if "@" not in ws or "://" not in ws:
        return ws
    left, right = ws.split("@", 1)
    scheme, creds = left.split("://", 1)
    if ":" in creds:
        user, _ = creds.split(":", 1)
        return f"{scheme}://{user}:***@{right}"
    return f"{scheme}://***@{right}"


def is_brightdata_balance_error(msg: str) -> bool:
    x = (msg or "").lower()
    needles = [
        "insufficient balance",
        "not enough balance",
        "payment required",
        "402",
        "no active subscription",
        "billing",
        "balance",
    ]
    return any(n in x for n in needles)


def write_disable_flag(path: Path, reason: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "ts": int(time.time()),
            "reason": reason[:500],
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def normalize_proxy_entry(entry: str) -> str:
    raw = (entry or "").strip()
    if not raw:
        return ""

    # host:port:user:pass
    if "://" not in raw and "@" not in raw:
        parts = raw.split(":")
        if len(parts) == 4 and parts[1].isdigit():
            host, port, user, pwd = parts
            return f"http://{user}:{pwd}@{host}:{port}"

    if "://" not in raw:
        raw = "http://" + raw

    parsed = urlparse(raw)
    if not parsed.hostname or not parsed.port:
        raise ValueError(f"invalid proxy entry: {entry}")

    if parsed.username and parsed.password:
        return f"{parsed.scheme}://{parsed.username}:{parsed.password}@{parsed.hostname}:{parsed.port}"
    return f"{parsed.scheme}://{parsed.hostname}:{parsed.port}"


def load_proxy_pool(proxy_single: str, proxy_file: str, proxy_shuffle: bool) -> list[str]:
    pool: list[str] = []

    if proxy_single.strip():
        pool.append(normalize_proxy_entry(proxy_single))

    if proxy_file.strip():
        p = Path(proxy_file)
        if not p.exists():
            raise SystemExit(f"proxy pool file not found: {proxy_file}")
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            pool.append(normalize_proxy_entry(line))

    uniq: list[str] = []
    seen = set()
    for item in pool:
        if item and item not in seen:
            seen.add(item)
            uniq.append(item)

    if proxy_shuffle and len(uniq) > 1:
        random.shuffle(uniq)
    return uniq


def mask_proxy(proxy_url: str) -> str:
    if not proxy_url:
        return "<none>"
    p = urlparse(proxy_url)
    host = p.hostname or ""
    port = p.port or ""
    scheme = p.scheme or "http"
    if p.username:
        return f"{scheme}://{p.username}:***@{host}:{port}"
    return f"{scheme}://{host}:{port}"


def resolve_speed_config(args):
    cfg = dict(SPEED_PROFILES.get(args.speed, SPEED_PROFILES["balanced"]))

    if args.delay_min is not None:
        cfg["delay_min"] = float(args.delay_min)
    if args.delay_max is not None:
        cfg["delay_max"] = float(args.delay_max)
    if args.post_nav_min is not None:
        cfg["post_nav_min"] = float(args.post_nav_min)
    if args.post_nav_max is not None:
        cfg["post_nav_max"] = float(args.post_nav_max)
    if args.scroll_rounds is not None:
        cfg["scroll_rounds"] = int(args.scroll_rounds)
    if args.session_reset_every is not None:
        cfg["session_reset_every"] = int(args.session_reset_every)

    if cfg["delay_min"] <= 0 or cfg["delay_max"] <= 0 or cfg["delay_min"] > cfg["delay_max"]:
        raise SystemExit("invalid delay range")
    if cfg["post_nav_min"] <= 0 or cfg["post_nav_max"] <= 0 or cfg["post_nav_min"] > cfg["post_nav_max"]:
        raise SystemExit("invalid post-nav delay range")
    if cfg["scroll_rounds"] < 0:
        raise SystemExit("invalid scroll rounds")
    if cfg["session_reset_every"] <= 0:
        raise SystemExit("invalid session_reset_every")
    if cfg["max_attempts_per_product"] <= 0:
        raise SystemExit("invalid max_attempts_per_product")
    if cfg["base_block_backoff_sec"] <= 0:
        raise SystemExit("invalid base_block_backoff_sec")
    if cfg["warmup_max_tries"] <= 0:
        raise SystemExit("invalid warmup_max_tries")
    if cfg["warmup_retry_base_sec"] <= 0:
        raise SystemExit("invalid warmup_retry_base_sec")
    if cfg["detail_poll_max_sec"] <= 0:
        raise SystemExit("invalid detail_poll_max_sec")
    if cfg["detail_poll_step_sec"] <= 0:
        raise SystemExit("invalid detail_poll_step_sec")
    if cfg["detail_min_images"] <= 0:
        raise SystemExit("invalid detail_min_images")
    if cfg["success_speedup_cap"] < 0:
        raise SystemExit("invalid success_speedup_cap")

    if args.mode == "throughput":
        cfg["max_attempts_per_product"] = 2
        cfg["base_block_backoff_sec"] = 8
        cfg["warmup_max_tries"] = 2
        cfg["warmup_retry_base_sec"] = 10
        cfg["global_block_threshold"] = 6
        cfg["global_cooldown_sec"] = 90

    return cfg


def main():
    default_ignore_https = os.getenv("PLAYWRIGHT_IGNORE_HTTPS_ERRORS", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    parser = argparse.ArgumentParser()
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--forward", action="store_true", help="Process from start to end")
    parser.add_argument("--reverse", action="store_true", help="Process from end to start")
    parser.add_argument("--limit", type=int, default=0, help="Optional: limit number of products for this run")
    parser.add_argument("--mode", choices=["balanced", "throughput"], default="balanced")
    parser.add_argument("--speed", choices=["fast", "balanced", "safe"], default="balanced")
    parser.add_argument("--delay-min", type=float, default=None, help="Override pre-product delay min seconds")
    parser.add_argument("--delay-max", type=float, default=None, help="Override pre-product delay max seconds")
    parser.add_argument("--post-nav-min", type=float, default=None, help="Override post-navigation wait min seconds")
    parser.add_argument("--post-nav-max", type=float, default=None, help="Override post-navigation wait max seconds")
    parser.add_argument("--scroll-rounds", type=int, default=None, help="Override scroll rounds per product page")
    parser.add_argument("--session-reset-every", type=int, default=None, help="Rotate browser context every N products")
    parser.add_argument(
        "--proxy-server",
        default=os.getenv("PLAYWRIGHT_PROXY_SERVER", ""),
        help="Playwright proxy server, for example: http://127.0.0.1:10809",
    )
    parser.add_argument("--use-brightdata-browser", action="store_true", help="Use Bright Data Browser API via websocket endpoint")
    parser.add_argument("--brightdata-env-file", default=str(BRIGHTDATA_ENV_FILE))
    parser.add_argument("--brightdata-endpoint-env", default="BRIGHTDATA_UNLOCKER_WS_ENDPOINT")
    parser.add_argument("--auto-fallback-to-local", action="store_true", help="If Bright Data fails (e.g. balance), fallback to local browser")
    parser.add_argument("--brightdata-disable-flag-file", default=str(BRIGHTDATA_DISABLE_FLAG_FILE))
    parser.add_argument("--proxy-pool-file", default="", help="File with proxies (one per line)")
    parser.add_argument("--proxy-shuffle", action="store_true", help="Shuffle proxy pool at startup")
    parser.add_argument("--proxy-rotate-every", type=int, default=0, help="Rotate proxy every N products (0 disables)")
    parser.add_argument(
        "--ignore-https-errors",
        action="store_true",
        default=default_ignore_https,
        help="Ignore TLS certificate errors in browser context",
    )
    args = parser.parse_args()

    if not args.forward and not args.reverse:
        args.forward = True
    if args.use_brightdata_browser:
        load_env_file(Path(args.brightdata_env_file))

    direction = "reverse" if args.reverse else "forward"
    print(f"Direction: {direction}", flush=True)
    speed_cfg = resolve_speed_config(args)
    print(
        "Speed profile: "
        f"{args.speed} | delay={speed_cfg['delay_min']:.2f}-{speed_cfg['delay_max']:.2f}s "
        f"post_nav={speed_cfg['post_nav_min']:.2f}-{speed_cfg['post_nav_max']:.2f}s "
        f"scroll_rounds={speed_cfg['scroll_rounds']} "
        f"reset_every={speed_cfg['session_reset_every']} "
        f"attempts={speed_cfg['max_attempts_per_product']} "
        f"mode={args.mode}",
        flush=True,
    )
    proxy_pool = load_proxy_pool(args.proxy_server, args.proxy_pool_file, args.proxy_shuffle)
    if proxy_pool:
        print(
            f"Proxy pool loaded: {len(proxy_pool)} | active={mask_proxy(proxy_pool[0])}",
            flush=True,
        )

    from playwright.sync_api import sync_playwright
    from playwright_stealth import Stealth

    conn = init_db()
    products = get_farfetch_products(conn)
    total = len(products)
    print(f"Total Farfetch products: {total}")

    progress = load_progress() if args.resume else default_progress()
    done_set = set(progress.get("done_ids", []))
    print(f"Already done (shared): {len(done_set)}")

    # Existing image coverage in DB
    existing = set()
    rows = conn.execute(
        "SELECT DISTINCT product_id FROM product_images WHERE product_id LIKE 'farfetch_%'"
    ).fetchall()
    for r in rows:
        existing.add(r[0])

    # Keep in done_ids only products that really have images.
    # This recovers from earlier runs that marked IDs done after errors/429.
    stale_done = done_set - existing
    if stale_done:
        done_set = done_set & existing
        progress["done_ids"] = sorted(done_set)
        save_progress(progress)
        print(f"Removed stale done_ids without images: {len(stale_done)}", flush=True)

    # Drop expired deferred entries.
    now = int(time.time())
    deferred = progress.get("deferred", {})
    active_deferred = {}
    for pid, retry_at in deferred.items():
        if retry_at > now and pid not in done_set:
            active_deferred[pid] = retry_at
    if len(active_deferred) != len(deferred):
        progress["deferred"] = active_deferred
        # Keep counters only for active deferred IDs.
        progress["fail_counts"] = {
            pid: progress.get("fail_counts", {}).get(pid, 1)
            for pid in active_deferred
        }
        save_progress(progress)
        deferred = progress["deferred"]

    deferred_waiting = 0
    remaining = []
    for pid, url in products:
        if pid in done_set or pid in existing:
            continue
        retry_at = deferred.get(pid, 0)
        if retry_at > now:
            deferred_waiting += 1
            continue
        remaining.append((pid, url))

    if args.reverse:
        remaining = list(reversed(remaining))

    cursor_state = load_cursor() if args.resume else default_cursor()
    cursor_pid = cursor_state.get(direction, "")
    if cursor_pid:
        before = len(remaining)
        remaining = rotate_by_cursor(remaining, cursor_pid)
        if len(remaining) == before:
            print(f"Cursor({direction}) resume after: {cursor_pid}", flush=True)

    if args.limit and args.limit > 0:
        remaining = remaining[: args.limit]

    print(f"Remaining (after filtering existing): {len(remaining)}")
    if deferred_waiting:
        print(f"Deferred (cooldown): {deferred_waiting}", flush=True)

    if not remaining:
        print("Nothing to do!")
        conn.close()
        return

    updated_color = 0
    updated_desc = 0
    total_images = 0
    blocked_deferred = 0
    empty_deferred = 0
    error_deferred = 0
    missing_done = 0
    done_since_save = 0
    started_ts = time.time()
    attempted_products = 0
    succeeded_products = 0

    with sync_playwright() as p:
        disable_flag_path = Path(args.brightdata_disable_flag_file)
        use_remote_browser = bool(args.use_brightdata_browser)
        if use_remote_browser and args.auto_fallback_to_local and disable_flag_path.exists():
            print(f"Bright Data disabled by flag: {disable_flag_path} -> local browser mode", flush=True)
            use_remote_browser = False
        if use_remote_browser:
            ws_endpoint = build_brightdata_ws_endpoint(args.brightdata_endpoint_env)
            print(
                f"Browser provider: brightdata ({args.brightdata_endpoint_env}) {mask_ws_endpoint(ws_endpoint)}",
                flush=True,
            )
        elif args.proxy_server and not args.proxy_pool_file:
            print(f"Proxy: {mask_proxy(args.proxy_server)}", flush=True)
        if args.ignore_https_errors:
            print("HTTPS errors: ignored", flush=True)

        if use_remote_browser:
            connect_errors: list[str] = []
            browser = None
            for mode in ("cdp", "ws"):
                try:
                    if mode == "cdp":
                        browser = p.chromium.connect_over_cdp(ws_endpoint, timeout=90000)
                    else:
                        browser = p.chromium.connect(ws_endpoint, timeout=90000)
                    print(f"Connected via mode={mode}", flush=True)
                    break
                except Exception as exc:
                    connect_errors.append(f"{mode}: {exc}")
            if browser is None:
                err_text = " | ".join(connect_errors)
                if args.auto_fallback_to_local and is_brightdata_balance_error(err_text):
                    print("Bright Data balance/connect issue detected; switching to local browser mode", flush=True)
                    write_disable_flag(disable_flag_path, err_text)
                    use_remote_browser = False
                    launch_kwargs = {
                        "headless": True,
                        "args": ["--disable-blink-features=AutomationControlled"],
                    }
                    browser = p.chromium.launch(**launch_kwargs)
                else:
                    raise SystemExit("Failed to connect to Bright Data endpoint: " + err_text)
        else:
            launch_kwargs = {
                "headless": True,
                "args": ["--disable-blink-features=AutomationControlled"],
            }
            browser = p.chromium.launch(**launch_kwargs)
        stealth = Stealth()
        proxy_idx = 0
        active_proxy = proxy_pool[0] if proxy_pool else ""
        consecutive_browser_crashes = 0

        def rotate_proxy(reason: str) -> str:
            nonlocal proxy_idx, active_proxy
            if not proxy_pool:
                return active_proxy
            proxy_idx = (proxy_idx + 1) % len(proxy_pool)
            active_proxy = proxy_pool[proxy_idx]
            print(f"proxy rotate ({reason}): {mask_proxy(active_proxy)}", flush=True)
            return active_proxy

        def relaunch_browser(reason: str):
            """Kill and relaunch the entire browser process."""
            nonlocal browser, ctx, page, products_since_reset, use_remote_browser
            print(f"BROWSER RELAUNCH ({reason})", flush=True)
            try:
                ctx.close()
            except Exception:
                pass
            try:
                browser.close()
            except Exception:
                pass
            time.sleep(random.uniform(2.0, 5.0))
            if use_remote_browser:
                try:
                    ws_endpoint = build_brightdata_ws_endpoint(args.brightdata_endpoint_env)
                    browser = p.chromium.connect_over_cdp(ws_endpoint, timeout=90000)
                    print(f"RELAUNCH: reconnected to BrightData via cdp", flush=True)
                except Exception as exc:
                    print(f"RELAUNCH: BrightData reconnect failed: {exc}, fallback to local", flush=True)
                    use_remote_browser = False
                    browser = p.chromium.launch(
                        headless=True,
                        args=["--disable-blink-features=AutomationControlled"],
                    )
            else:
                browser = p.chromium.launch(
                    headless=True,
                    args=["--disable-blink-features=AutomationControlled"],
                )
            ctx, page = make_context_page(browser, stealth, args.ignore_https_errors, "" if use_remote_browser else active_proxy)
            warm_up_session(page, speed_cfg)
            products_since_reset = 0

        # Don't pass local proxy to remote browser contexts — it would try
        # to reach 127.0.0.1 on the *remote* BrightData server.
        ctx_proxy = "" if use_remote_browser else active_proxy
        ctx, page = make_context_page(browser, stealth, args.ignore_https_errors, ctx_proxy)
        consecutive_block_products = 0
        products_since_reset = 0
        success_streak = 0

        warm_up_session(page, speed_cfg)

        for i, (pid, url) in enumerate(remaining, start=1):
            # Re-check if another worker already did this
            if i % 50 == 0:
                live_progress = load_progress()
                done_set.update(live_progress.get("done_ids", []))
                live_deferred = live_progress.get("deferred", {})
                if pid in live_deferred and int(live_deferred[pid]) > int(time.time()):
                    continue

            if pid in done_set:
                continue
            attempted_products += 1

            cursor_state[direction] = pid
            save_cursor(cursor_state)

            if products_since_reset >= speed_cfg["session_reset_every"]:
                try:
                    ctx.close()
                except Exception:
                    pass
                try:
                    ctx, page = make_context_page(browser, stealth, args.ignore_https_errors, "" if use_remote_browser else active_proxy)
                    warm_up_session(page, speed_cfg)
                except Exception:
                    relaunch_browser("session_reset_fail")
                products_since_reset = 0
                print("session reset", flush=True)

            if args.proxy_rotate_every and args.proxy_rotate_every > 0 and products_since_reset > 0:
                if (products_since_reset % args.proxy_rotate_every) == 0:
                    rotate_proxy("interval")
                    try:
                        ctx.close()
                    except Exception:
                        pass
                    try:
                        ctx, page = make_context_page(browser, stealth, args.ignore_https_errors, "" if use_remote_browser else active_proxy)
                        warm_up_session(page, speed_cfg)
                    except Exception:
                        relaunch_browser("proxy_rotate_fail")

            slowdown = min(18.0, float(consecutive_block_products * 3.0))
            success_speedup = min(
                speed_cfg["success_speedup_cap"],
                0.06 * float(success_streak),
            )
            time.sleep(
                random.uniform(
                    max(0.08, speed_cfg["delay_min"] * (1.0 - success_speedup) + slowdown),
                    max(0.12, speed_cfg["delay_max"] * (1.0 - success_speedup) + slowdown),
                )
            )
            print(f"  [{direction[0]}:{i}/{len(remaining)}] {pid} ...", end=" ", flush=True)

            processed_ok = False
            mark_done = False
            outcome = "none"
            blocked_attempts = 0
            last_status = None

            max_attempts = speed_cfg["max_attempts_per_product"]
            for attempt in range(1, max_attempts + 1):
                try:
                    goto_timeout = 120000 if is_slow_proxy(active_proxy) else 60000
                    response = page.goto(url, timeout=goto_timeout, wait_until="domcontentloaded")
                    status = response.status if response else None
                    last_status = status
                    post_nav_penalty = min(3.0, consecutive_block_products * 0.4)
                    post_nav_speedup = min(success_speedup, 0.5)
                    time.sleep(
                        random.uniform(
                            max(0.2, speed_cfg["post_nav_min"] * (1.0 - post_nav_speedup) + post_nav_penalty),
                            max(0.35, speed_cfg["post_nav_max"] * (1.0 - post_nav_speedup) + post_nav_penalty),
                        )
                    )

                    state = get_page_state(page, status)
                    if state["blocked"]:
                        blocked_attempts += 1
                        success_streak = 0
                        if args.mode == "throughput":
                            # Short cooldown instead of immediate break on 429
                            cooldown = speed_cfg["base_block_backoff_sec"] + random.uniform(3.0, 8.0)
                            print(f"BLOCK({status}) throughput-retry wait={int(cooldown)}s", flush=True)
                            time.sleep(cooldown)
                            if proxy_pool:
                                rotate_proxy("block")
                            try:
                                ctx.close()
                            except Exception:
                                pass
                            ctx, page = make_context_page(browser, stealth, args.ignore_https_errors, "" if use_remote_browser else active_proxy)
                            warm_up_session(page, speed_cfg)
                            if attempt >= max_attempts:
                                break
                            continue

                        wait_sec = speed_cfg["base_block_backoff_sec"] * (attempt + consecutive_block_products * 0.5)
                        wait_sec += random.uniform(2.0, 7.0)
                        print(f"BLOCK({status}) retry={attempt}/{max_attempts} wait={int(wait_sec)}s", flush=True)
                        time.sleep(wait_sec)
                        if attempt >= 2:
                            if proxy_pool:
                                rotate_proxy("block")
                            try:
                                ctx.close()
                            except Exception:
                                pass
                            ctx, page = make_context_page(browser, stealth, args.ignore_https_errors, "" if use_remote_browser else active_proxy)
                            warm_up_session(page, speed_cfg)
                        continue

                    if state["missing"]:
                        consecutive_block_products = 0
                        success_streak = max(0, success_streak - 1)
                        print("missing(404/sold-out) -> done", flush=True)
                        processed_ok = True
                        mark_done = True
                        outcome = "missing"
                        products_since_reset += 1
                        missing_done += 1
                        break

                    details = {"images": [], "color": "", "description": "", "composition": ""}
                    poll_deadline = time.time() + speed_cfg["detail_poll_max_sec"]
                    while time.time() < poll_deadline:
                        details = extract_details(page)
                        quick_images = details.get("images", []) if isinstance(details, dict) else []
                        if len(quick_images) >= speed_cfg["detail_min_images"]:
                            break
                        if details.get("description") or details.get("color"):
                            break
                        time.sleep(speed_cfg["detail_poll_step_sec"])

                    quick_images = details.get("images", []) if isinstance(details, dict) else []
                    if len(quick_images) < speed_cfg["detail_min_images"] and not details.get("description"):
                        for _ in range(speed_cfg["scroll_rounds"]):
                            page.evaluate("window.scrollBy(0, 1000)")
                            time.sleep(random.uniform(speed_cfg["scroll_wait_min"], speed_cfg["scroll_wait_max"]))
                        details = extract_details(page)

                    images = details.get("images", [])
                    color = details.get("color", "")
                    desc = details.get("description", "")
                    comp = details.get("composition", "")

                    if comp and desc:
                        desc = desc + " | " + comp
                    elif comp:
                        desc = comp

                    unique_images = dedupe_image_urls(images)

                    # Require at least one image to mark product done.
                    # Metadata-only extraction (color/desc without images) is deferred.
                    if not unique_images:
                        if attempt < max_attempts:
                            time.sleep(1.2 + attempt * 1.7)
                            continue
                        outcome = "empty"
                        print("imgs=0 (no images) -> deferred", flush=True)
                        break

                    saved_count, color_inc, desc_inc = persist_product_details(conn, pid, unique_images, color, desc)
                    total_images += saved_count
                    updated_color += color_inc
                    updated_desc += desc_inc
                    print(f"imgs={saved_count} color={str(color)[:15]}", flush=True)
                    consecutive_block_products = 0
                    consecutive_browser_crashes = 0
                    success_streak = min(30, success_streak + 1)
                    processed_ok = True
                    mark_done = True
                    outcome = "ok"
                    products_since_reset += 1
                    break

                except Exception as e:
                    success_streak = max(0, success_streak - 1)
                    err_msg = str(e)
                    if use_remote_browser and args.auto_fallback_to_local and is_brightdata_balance_error(err_msg):
                        print("Bright Data runtime balance issue; switching to local browser mode", flush=True)
                        write_disable_flag(disable_flag_path, err_msg)
                        use_remote_browser = False
                        try:
                            ctx.close()
                        except Exception:
                            pass
                        try:
                            browser.close()
                        except Exception:
                            pass
                        launch_kwargs = {
                            "headless": True,
                            "args": ["--disable-blink-features=AutomationControlled"],
                        }
                        browser = p.chromium.launch(**launch_kwargs)
                        active_proxy = proxy_pool[0] if proxy_pool else ""
                        ctx, page = make_context_page(browser, stealth, args.ignore_https_errors, "" if use_remote_browser else active_proxy)
                        warm_up_session(page, speed_cfg)
                        continue
                    browser_dead = (
                        "target page, context or browser has been closed" in err_msg.lower()
                        or "browser has been closed" in err_msg.lower()
                        or "connection closed" in err_msg.lower()
                        or "websocket error" in err_msg.lower()
                        or "cdp session closed" in err_msg.lower()
                        or "browser.newcontext" in err_msg.lower()
                    )
                    context_dead = (
                        "execution context was destroyed" in err_msg.lower()
                        or "frame was detached" in err_msg.lower()
                    )
                    if browser_dead:
                        consecutive_browser_crashes += 1
                        if consecutive_browser_crashes >= 3:
                            cooldown = min(300, 30 * consecutive_browser_crashes)
                            print(f"browser crash x{consecutive_browser_crashes}, cooldown {cooldown}s", flush=True)
                            time.sleep(cooldown)
                        relaunch_browser(f"crash attempt={attempt}")
                    elif context_dead or (proxy_pool and attempt >= 1):
                        if proxy_pool:
                            rotate_proxy("error")
                        try:
                            ctx.close()
                        except Exception:
                            pass
                        try:
                            ctx, page = make_context_page(browser, stealth, args.ignore_https_errors, "" if use_remote_browser else active_proxy)
                            if args.mode != "throughput":
                                warm_up_session(page, speed_cfg)
                        except Exception as ctx_err:
                            print(f"context create failed ({ctx_err}), relaunching browser", flush=True)
                            relaunch_browser(f"ctx_fail attempt={attempt}")
                    if attempt < max_attempts:
                        time.sleep(2.4 * attempt + random.uniform(0.2, 1.2))
                        continue
                    outcome = "error"
                    print(f"ERROR: {e}", flush=True)

            if blocked_attempts >= max_attempts and not mark_done:
                outcome = "blocked"

            if mark_done and pid not in done_set:
                progress["done_ids"].append(pid)
                done_set.add(pid)
                done_since_save += 1
                progress.get("deferred", {}).pop(pid, None)
                progress.get("fail_counts", {}).pop(pid, None)
                succeeded_products += 1

            if not mark_done:
                success_streak = 0
                if outcome == "blocked":
                    fail = int(progress.get("fail_counts", {}).get(pid, 0)) + 1
                    delay = calc_defer_seconds(DEFER_BLOCK_BASE_SEC, fail)
                    retry_at = int(time.time()) + delay
                    progress.setdefault("deferred", {})[pid] = retry_at
                    progress.setdefault("fail_counts", {})[pid] = fail
                    blocked_deferred += 1
                    consecutive_block_products += 1
                    print(
                        f"deferred(block) fail={fail} retry_in={int(delay/60)}m status={last_status}",
                        flush=True,
                    )
                elif outcome == "empty":
                    fail = int(progress.get("fail_counts", {}).get(pid, 0)) + 1
                    delay = calc_defer_seconds(DEFER_EMPTY_BASE_SEC, fail)
                    retry_at = int(time.time()) + delay
                    progress.setdefault("deferred", {})[pid] = retry_at
                    progress.setdefault("fail_counts", {})[pid] = fail
                    empty_deferred += 1
                    consecutive_block_products = max(0, consecutive_block_products - 1)
                    print(f"deferred(empty) fail={fail} retry_in={int(delay/60)}m", flush=True)
                elif outcome == "error":
                    fail = int(progress.get("fail_counts", {}).get(pid, 0)) + 1
                    delay = calc_defer_seconds(DEFER_ERROR_BASE_SEC, fail)
                    retry_at = int(time.time()) + delay
                    progress.setdefault("deferred", {})[pid] = retry_at
                    progress.setdefault("fail_counts", {})[pid] = fail
                    error_deferred += 1
                    print(f"deferred(error) fail={fail} retry_in={int(delay/60)}m", flush=True)
                else:
                    # Unknown fail state: short defer to avoid tight loops.
                    fail = int(progress.get("fail_counts", {}).get(pid, 0)) + 1
                    delay = calc_defer_seconds(DEFER_ERROR_BASE_SEC, fail)
                    progress.setdefault("deferred", {})[pid] = int(time.time()) + delay
                    progress.setdefault("fail_counts", {})[pid] = fail
                    print(f"deferred(unknown) retry_in={int(delay/60)}m", flush=True)

            save_now = False
            if done_since_save >= SAVE_DONE_EVERY:
                save_now = True
            if outcome in {"blocked", "empty", "error"}:
                save_now = True
            if i % 20 == 0:
                save_now = True

            if save_now:
                save_progress(progress)
                done_since_save = 0

            if processed_ok and i % 10 == 0:
                print(
                    f"  [{i}/{len(remaining)}] images: {total_images} | colors: {updated_color} | desc: {updated_desc}",
                    flush=True,
                )

            if consecutive_block_products >= speed_cfg["global_block_threshold"]:
                cooldown = speed_cfg["global_cooldown_sec"] + random.uniform(10.0, 45.0)
                print(
                    f"global cooldown after blocked products streak={consecutive_block_products}: {int(cooldown)}s",
                    flush=True,
                )
                save_progress(progress)
                done_since_save = 0
                try:
                    ctx.close()
                except Exception:
                    pass
                time.sleep(cooldown)
                if proxy_pool:
                    rotate_proxy("global_cooldown")
                ctx, page = make_context_page(browser, stealth, args.ignore_https_errors, "" if use_remote_browser else active_proxy)
                warm_up_session(page, speed_cfg)
                products_since_reset = 0
                consecutive_block_products = 0

        browser.close()

    save_progress(progress)

    print(f"\n{'='*50}")
    elapsed = max(1.0, time.time() - started_ts)
    print(f"Done! Direction: {direction}")
    print(f"Products attempted: {attempted_products}")
    print(f"Products succeeded: {succeeded_products}")
    print(f"Avg seconds per attempt: {elapsed / max(1, attempted_products):.2f}")
    print(f"Attempts per hour: {3600.0 * attempted_products / elapsed:.1f}")
    print(f"Total images saved: {total_images}")
    print(f"Colors updated: {updated_color}")
    print(f"Descriptions updated: {updated_desc}")
    print(f"Missing marked done: {missing_done}")
    print(f"Deferred blocked: {blocked_deferred}")
    print(f"Deferred empty: {empty_deferred}")
    print(f"Deferred errors: {error_deferred}")

    conn.close()


if __name__ == "__main__":
    main()
