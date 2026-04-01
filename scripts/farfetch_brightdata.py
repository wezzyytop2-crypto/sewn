"""
Farfetch detail parser using BrightData residential proxies.

Simple, fast, reliable. No Playwright — uses httpx with rotating residential IPs.
Falls back to Playwright only if HTTP doesn't return data.

Usage:
    python scripts/farfetch_brightdata.py --limit 100
    python scripts/farfetch_brightdata.py --workers 5
    python scripts/farfetch_brightdata.py --resume
"""

import argparse
import asyncio
import fcntl
import json
import os
import re
import sys
import time
import random
from pathlib import Path

import httpx

# Force PostgreSQL — must be set before importing db_common
os.environ.setdefault("DATABASE_URL", "postgresql://fashion_user:Aeu53WRTsFyKpSdPerNXEeGM@127.0.0.1:5432/fashion_search")
os.environ["DB_AUTO_FALLBACK_SQLITE"] = "0"

from db_common import connect_catalog_db

# ── Config ──────────────────────────────────────────────────────────
PROGRESS_FILE = Path("/home/fashion-search/data/farfetch_detail_progress.json")

PROXY_USER = "brd-customer-hl_1e451c97-zone-residential_proxy1"
PROXY_PASS = "p0tn8bwqyk5w"
PROXY_HOST = "brd.superproxy.io"
PROXY_PORT = 33335

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:123.0) Gecko/20100101 Firefox/123.0",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
]

HEADERS_BASE = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.7",
    "Accept-Encoding": "gzip, deflate, br",
    "Sec-Ch-Ua": '"Chromium";v="122", "Not(A:Brand";v="24"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": '"Windows"',
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
    "Cache-Control": "max-age=0",
}


def get_proxy_url(session_id: str = "") -> str:
    """Build proxy URL. session_id keeps same IP for a session."""
    user = PROXY_USER
    if session_id:
        user += f"-session-{session_id}"
    return f"http://{user}:{PROXY_PASS}@{PROXY_HOST}:{PROXY_PORT}"


def build_product_url(product_id: str) -> str:
    """Build Farfetch product URL from product_id like 'farfetch_12345'."""
    num = product_id.replace("farfetch_", "")
    return f"https://www.farfetch.com/de/shopping/men/item-{num}.aspx"


def extract_from_html(html: str) -> dict | None:
    """Extract images, color, description from HTML without browser."""
    result = {"images": [], "color": "", "description": ""}

    # 1. JSON-LD (most reliable) — try extraction FIRST, only declare blocked if nothing found
    ld_matches = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.DOTALL)
    for ld in ld_matches:
        try:
            data = json.loads(ld)
            if data.get("@type") in ("Product", "ProductGroup"):
                imgs = data.get("image", [])
                if isinstance(imgs, str):
                    imgs = [imgs]
                elif isinstance(imgs, list):
                    imgs = [i if isinstance(i, str) else (i.get("contentUrl") or i.get("url") or "") for i in imgs]
                result["images"] = [u for u in imgs if "farfetch-contents.com" in u]
                result["color"] = data.get("color", "")
                result["description"] = (data.get("description") or "")[:500]
        except (json.JSONDecodeError, AttributeError):
            pass

    # 2. __NEXT_DATA__
    if not result["images"]:
        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.DOTALL)
        if m:
            try:
                data = json.loads(m.group(1))
                props = data.get("props", {}).get("pageProps", {})
                product = props.get("product") or props.get("initialData", {}).get("product", {})
                if product:
                    for img in product.get("images", []):
                        url = img if isinstance(img, str) else (img.get("url") or img.get("src") or "")
                        if "farfetch-contents.com" in url:
                            result["images"].append(url)
                    if product.get("color"):
                        c = product["color"]
                        result["color"] = c if isinstance(c, str) else (c.get("description") or "")
                    if product.get("description"):
                        d = product["description"]
                        result["description"] = (d if isinstance(d, str) else (d.get("value") or ""))[:500]
            except (json.JSONDecodeError, AttributeError):
                pass

    # 3. Image URLs from HTML (regex fallback)
    if not result["images"]:
        img_urls = re.findall(r'https?://cdn-images\.farfetch-contents\.com/[^\s"\'<>]+\.(?:jpg|jpeg|png|webp)', html)
        seen = set()
        for u in img_urls:
            clean = re.sub(r'_\d{2,4}(?=\.(jpg|jpeg|png|webp))', '_1000', u)
            if clean not in seen:
                seen.add(clean)
                result["images"].append(clean)

    if result["images"]:
        return result

    # Only declare blocked if extraction found nothing AND blocking signals present
    lower = html.lower()
    if any(s in lower for s in ["429 too many", "too many requests", "access denied", "verify you are human"]):
        return None
    # Check for real captcha page (tiny HTML with just a challenge, not a full product page)
    if "captcha" in lower and len(html) < 50000:
        return None

    return None


def normalize_image_url(url: str) -> str:
    """Normalize image URL to 1000px version."""
    if not url:
        return ""
    url = url.strip()
    if url.startswith("//"):
        url = "https:" + url
    url = url.replace("\\/", "/")
    if "farfetch-contents.com" not in url:
        return ""
    url = re.sub(r'_(\d{2,4})(?=\.(jpg|jpeg|png|webp)(\?|$))', '_1000', url, flags=re.IGNORECASE)
    return url.split("?")[0]


def persist_product(conn, product_id: str, images: list[str], color: str, description: str) -> tuple[int, int, int]:
    """Save product details to database. Returns (saved_images, color_updated, desc_updated)."""
    saved = 0
    for img_url in images:
        norm = normalize_image_url(img_url)
        if not norm:
            continue
        try:
            conn.execute(
                "INSERT INTO product_images (product_id, image_url) VALUES (?, ?) ON CONFLICT DO NOTHING",
                (product_id, norm),
            )
            saved += 1
        except Exception:
            pass

    color_inc = 0
    desc_inc = 0
    if color:
        try:
            conn.execute("UPDATE products SET color = ? WHERE id = ? AND (color IS NULL OR color = '')", (color[:100], product_id))
            color_inc = 1
        except Exception:
            pass
    if description:
        try:
            conn.execute("UPDATE products SET description = ? WHERE id = ? AND (description IS NULL OR description = '')", (description[:1000], product_id))
            desc_inc = 1
        except Exception:
            pass

    conn.commit()
    return saved, color_inc, desc_inc


def default_progress() -> dict:
    return {"done_ids": [], "deferred": {}, "fail_counts": {}}


def normalize_progress(progress: dict) -> dict:
    base = default_progress()
    done_ids = progress.get("done_ids", [])
    if isinstance(done_ids, list):
        base["done_ids"] = [x for x in done_ids if isinstance(x, str) and x]
    deferred = progress.get("deferred", {})
    if isinstance(deferred, dict):
        for pid, ts in deferred.items():
            if isinstance(pid, str) and pid:
                try:
                    base["deferred"][pid] = int(ts)
                except Exception:
                    pass
    fail_counts = progress.get("fail_counts", {})
    if isinstance(fail_counts, dict):
        for pid, val in fail_counts.items():
            if isinstance(pid, str) and pid:
                try:
                    n = int(val)
                    if n > 0:
                        base["fail_counts"][pid] = n
                except Exception:
                    pass
    return base


def merge_progress(base: dict, incoming: dict) -> dict:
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
    for pid in list(fail_counts):
        if pid not in deferred:
            del fail_counts[pid]

    return {"done_ids": sorted(done), "deferred": deferred, "fail_counts": fail_counts}


def load_progress() -> dict:
    if PROGRESS_FILE.exists():
        try:
            with open(PROGRESS_FILE, encoding="utf-8") as f:
                return normalize_progress(json.load(f))
        except Exception:
            pass
    return default_progress()


def save_progress(progress: dict):
    """Save progress with file locking — merges with on-disk state from other parsers."""
    incoming = normalize_progress(progress)
    PROGRESS_FILE.parent.mkdir(parents=True, exist_ok=True)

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

    progress.clear()
    progress.update(merged)


async def fetch_product(client: httpx.AsyncClient, product_id: str, session_id: str) -> dict | None:
    """Fetch product page with streaming — stop downloading once JSON-LD found."""
    url = build_product_url(product_id)
    headers = dict(HEADERS_BASE)
    headers["User-Agent"] = random.choice(USER_AGENTS)

    proxy_url = get_proxy_url(session_id)

    try:
        async with client.stream("GET", url, headers=headers, follow_redirects=True, timeout=30) as resp:
            if resp.status_code == 404:
                return {"status": "missing"}
            if resp.status_code in (403, 429):
                return {"status": "blocked", "code": resp.status_code}

            if resp.status_code == 200:
                # Stream chunks — stop once we have JSON-LD data
                chunks = []
                total_bytes = 0
                data = None
                async for chunk in resp.aiter_text(chunk_size=16384):
                    chunks.append(chunk)
                    total_bytes += len(chunk.encode("utf-8", errors="replace"))
                    # JSON-LD is typically at ~100-115KB in Farfetch pages
                    # Try extraction on every chunk after 100KB
                    if total_bytes >= 100000 and data is None:
                        partial = "".join(chunks)
                        data = extract_from_html(partial)
                        if data is not None:
                            break
                        # Safety limit: don't download more than 300KB
                        if total_bytes > 300000:
                            break

                if data is None:
                    html = "".join(chunks)
                    data = extract_from_html(html)

                if data is not None:
                    return {"status": "ok", "data": data}

                html = "".join(chunks)
                lower = html.lower()
                if any(s in lower for s in ["429 too many", "too many requests", "access denied", "verify you are human"]):
                    return {"status": "blocked", "code": resp.status_code}
                if len(html) < 50000 and "captcha" in lower:
                    return {"status": "blocked", "code": resp.status_code}
                return {"status": "no_data", "code": resp.status_code}

            return {"status": "blocked", "code": resp.status_code}

    except httpx.TimeoutException:
        return {"status": "timeout"}
    except Exception as e:
        return {"status": "error", "error": str(e)[:100]}


async def process_batch(products: list[str], workers: int, conn, progress: dict, stats: dict):
    """Process a batch of products concurrently."""
    semaphore = asyncio.Semaphore(workers)
    done_set = set(progress.get("done_ids", []))

    async def process_one(product_id: str):
        async with semaphore:
            session_id = f"s{random.randint(10000, 99999)}"
            proxy_url = get_proxy_url(session_id)

            async with httpx.AsyncClient(proxy=proxy_url, verify=False) as client:
                await asyncio.sleep(random.uniform(0.5, 2.0))
                result = await fetch_product(client, product_id, session_id)

            if result["status"] == "ok":
                data = result["data"]
                saved, c_inc, d_inc = persist_product(
                    conn, product_id,
                    data["images"], data["color"], data["description"]
                )
                stats["images"] += saved
                stats["colors"] += c_inc
                stats["descs"] += d_inc
                stats["ok"] += 1

                progress["done_ids"].append(product_id)
                done_set.add(product_id)
                progress.get("deferred", {}).pop(product_id, None)
                progress.get("fail_counts", {}).pop(product_id, None)

                print(f"  {product_id} imgs={saved} color={data['color'][:15]}", flush=True)

            elif result["status"] == "blocked":
                stats["blocked"] += 1
                fail = progress.get("fail_counts", {}).get(product_id, 0) + 1
                progress.setdefault("fail_counts", {})[product_id] = fail
                retry_at = int(time.time()) + min(3600, 60 * fail * 2)
                progress.setdefault("deferred", {})[product_id] = retry_at
                print(f"  {product_id} BLOCKED({result.get('code', '?')})", flush=True)

            elif result["status"] == "no_data":
                stats["missing"] += 1
                progress["done_ids"].append(product_id)
                done_set.add(product_id)
                print(f"  {product_id} NO_DATA (page ok, no images)", flush=True)

            elif result["status"] == "missing":
                stats["missing"] += 1
                progress["done_ids"].append(product_id)
                done_set.add(product_id)
                print(f"  {product_id} 404", flush=True)

            elif result["status"] == "timeout":
                stats["timeout"] += 1
                print(f"  {product_id} TIMEOUT", flush=True)

            else:
                stats["errors"] += 1
                print(f"  {product_id} ERROR: {result.get('error', '?')}", flush=True)

    tasks = [process_one(pid) for pid in products]
    await asyncio.gather(*tasks, return_exceptions=True)


def main():
    parser = argparse.ArgumentParser(description="Farfetch parser via BrightData residential proxy")
    parser.add_argument("--workers", type=int, default=3, help="Concurrent requests (default: 3)")
    parser.add_argument("--limit", type=int, default=0, help="Max products to process (0=all)")
    parser.add_argument("--batch-size", type=int, default=10, help="Products per batch before saving progress")
    parser.add_argument("--resume", action="store_true", help="Resume from progress file")
    parser.add_argument("--delay", type=float, default=3.0, help="Delay between batches in seconds")
    parser.add_argument("--shard", type=str, default="all",
                        help="Which shard: 'all', 'even', 'odd', or '0/3','1/3','2/3' etc.")
    args = parser.parse_args()

    conn = connect_catalog_db()

    # Get all farfetch products
    rows = conn.execute("SELECT id FROM products WHERE source = 'farfetch' ORDER BY id").fetchall()
    all_ids = [r[0] for r in rows]
    print(f"Total Farfetch products: {len(all_ids)}", flush=True)

    # Always load progress to see done_ids from both parsers
    progress = load_progress()
    done_set = set(progress.get("done_ids", []))

    # Filter already done and products that already have images
    have_images = set()
    img_rows = conn.execute(
        "SELECT DISTINCT product_id FROM product_images WHERE product_id LIKE 'farfetch_%'"
    ).fetchall()
    have_images = {r[0] for r in img_rows}

    remaining = [pid for pid in all_ids if pid not in done_set and pid not in have_images]

    # Sharding — split work across parallel instances
    if args.shard != "all":
        if "/" in args.shard:
            shard_idx, shard_total = map(int, args.shard.split("/"))
            remaining = [p for i, p in enumerate(remaining) if i % shard_total == shard_idx]
            print(f"Shard {shard_idx}/{shard_total}: {len(remaining)} products", flush=True)
        elif args.shard == "even":
            remaining = [p for i, p in enumerate(remaining) if i % 2 == 0]
            print(f"Shard even: {len(remaining)} products", flush=True)
        elif args.shard == "odd":
            remaining = [p for i, p in enumerate(remaining) if i % 2 == 1]
            print(f"Shard odd: {len(remaining)} products", flush=True)

    # Filter deferred (cooldown)
    now = int(time.time())
    deferred = progress.get("deferred", {})
    ready = [pid for pid in remaining if pid not in deferred or deferred[pid] <= now]
    cooling = len(remaining) - len(ready)

    if args.limit > 0:
        ready = ready[:args.limit]

    print(f"Already done: {len(done_set)}", flush=True)
    print(f"Have images: {len(have_images)}", flush=True)
    print(f"Remaining: {len(remaining)} (cooling down: {cooling})", flush=True)
    print(f"Processing: {len(ready)} (workers={args.workers}, batch={args.batch_size})", flush=True)
    print(f"Proxy: BrightData residential ({PROXY_HOST}:{PROXY_PORT})", flush=True)

    if not ready:
        print("Nothing to do!", flush=True)
        return

    stats = {"ok": 0, "blocked": 0, "missing": 0, "timeout": 0, "errors": 0, "images": 0, "colors": 0, "descs": 0}
    start_time = time.time()

    batch_size = args.batch_size
    for batch_start in range(0, len(ready), batch_size):
        batch = ready[batch_start:batch_start + batch_size]
        batch_num = batch_start // batch_size + 1
        total_batches = (len(ready) + batch_size - 1) // batch_size

        # Skip items done by other parser since we built the ready list
        batch = [pid for pid in batch if pid not in done_set]
        if not batch:
            continue

        print(f"\n[Batch {batch_num}/{total_batches}] {len(batch)} products", flush=True)

        asyncio.run(process_batch(batch, args.workers, conn, progress, stats))

        # Save progress (merges with on-disk state from Playwright parser)
        save_progress(progress)
        # Update done_set from merged result
        done_set = set(progress.get("done_ids", []))

        elapsed = time.time() - start_time
        processed = batch_start + len(batch)
        rate = processed / elapsed if elapsed > 0 else 0
        print(
            f"  Progress: {processed}/{len(ready)} | "
            f"ok={stats['ok']} blocked={stats['blocked']} imgs={stats['images']} | "
            f"{rate:.1f} products/sec",
            flush=True,
        )

        # Adaptive delay based on block rate
        if stats["blocked"] > 0 and stats["ok"] > 0:
            block_rate = stats["blocked"] / (stats["ok"] + stats["blocked"])
            delay = args.delay * (1 + block_rate * 5)  # up to 6x delay if 50% blocked
        else:
            delay = args.delay

        if batch_start + batch_size < len(ready):
            time.sleep(delay)

    elapsed = time.time() - start_time
    print(f"\nDone in {elapsed / 60:.1f} minutes!", flush=True)
    print(f"  OK: {stats['ok']} | Blocked: {stats['blocked']} | Missing: {stats['missing']}", flush=True)
    print(f"  Images: {stats['images']} | Colors: {stats['colors']} | Descriptions: {stats['descs']}", flush=True)
    print(f"  Timeouts: {stats['timeout']} | Errors: {stats['errors']}", flush=True)

    conn.close()


if __name__ == "__main__":
    main()
