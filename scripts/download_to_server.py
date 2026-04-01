"""Download all product images to local server storage."""

import asyncio
import csv
import io
import os
import sys
import time
from pathlib import Path

import aiohttp

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
CSV_PATH = ROOT / "data" / "all_images.csv"
IMAGES_DIR = ROOT / "data" / "images"
REQUEST_TIMEOUT = 12
CONCURRENCY = 40  # moderate to avoid CDN blocks
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "image/webp,image/apng,image/*,*/*;q=0.8",
}

# Sources known to be dead
DEAD_SOURCES = {"mrporter"}


async def download_one(
    session: aiohttp.ClientSession,
    item_id: str,
    url: str,
    out_dir: Path,
    semaphore: asyncio.Semaphore,
) -> bool:
    out_path = out_dir / f"{item_id}.jpg"
    if out_path.exists() and out_path.stat().st_size > 500:
        return True
    async with semaphore:
        try:
            if not url.startswith("http"):
                url = "https://" + url
            async with session.get(
                url, timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)
            ) as resp:
                if resp.status != 200:
                    return False
                data = await resp.read()
                if len(data) < 500:
                    return False
                out_path.write_bytes(data)
                return True
        except Exception:
            return False


async def main_async():
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)

    # Load CSV, skip dead sources
    items = []
    with open(CSV_PATH, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            source = row.get("source", "")
            if source in DEAD_SOURCES:
                continue
            pid = row["product_id"]
            pos = row.get("position", 0)
            item_id = f"{pid}__{pos}"
            items.append((item_id, row["image_url"], source))

    # Filter already downloaded
    existing = set()
    for p in IMAGES_DIR.iterdir():
        if p.suffix == ".jpg" and p.stat().st_size > 500:
            existing.add(p.stem)

    todo = [(iid, url, src) for iid, url, src in items if iid not in existing]
    cached = len(items) - len(todo)
    print(f"Total: {len(items):,} | Cached: {cached:,} | To download: {len(todo):,}")

    if not todo:
        print("All cached!")
        return

    # Group by source for per-host concurrency limits
    connector = aiohttp.TCPConnector(
        limit=CONCURRENCY,
        limit_per_host=20,
        ttl_dns_cache=600,
        enable_cleanup_closed=True,
        force_close=True,
    )
    semaphore = asyncio.Semaphore(CONCURRENCY)

    ok = 0
    fail = 0
    start = time.time()
    batch_size = 2000

    async with aiohttp.ClientSession(connector=connector, headers=HEADERS) as session:
        for chunk_start in range(0, len(todo), batch_size):
            chunk = todo[chunk_start : chunk_start + batch_size]
            tasks = [
                download_one(session, iid, url, IMAGES_DIR, semaphore)
                for iid, url, _ in chunk
            ]
            results = await asyncio.gather(*tasks)
            batch_ok = sum(1 for r in results if r)
            batch_fail = sum(1 for r in results if not r)
            ok += batch_ok
            fail += batch_fail

            total_done = chunk_start + len(chunk)
            elapsed = time.time() - start
            rate = total_done / elapsed if elapsed > 0 else 0
            eta = (len(todo) - total_done) / rate if rate > 0 else 0
            print(
                f"  [{total_done:,}/{len(todo):,}] ok={ok:,} fail={fail:,} "
                f"| {rate:.0f}/sec | ETA {eta / 60:.0f}min",
                flush=True,
            )

    elapsed = time.time() - start
    print(f"\nDone in {elapsed / 60:.1f} min! ok={ok:,} fail={fail:,}")
    print(f"Speed: {(ok + fail) / elapsed:.0f} images/sec")
    total_cached = sum(1 for p in IMAGES_DIR.iterdir() if p.suffix == ".jpg")
    total_size = sum(
        f.stat().st_size for f in IMAGES_DIR.iterdir() if f.suffix == ".jpg"
    )
    print(f"Disk: {total_cached:,} images, {total_size / 1024 / 1024 / 1024:.1f} GB")


if __name__ == "__main__":
    asyncio.run(main_async())
