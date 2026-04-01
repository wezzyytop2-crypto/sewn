"""Download all product images to disk with async aiohttp (1000+ concurrent)."""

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
CSV_PATH = ROOT / "data" / "vector_pipeline_items.csv"
IMAGES_DIR = ROOT / "data" / "images_cache"
REQUEST_TIMEOUT = 8
DEFAULT_CONCURRENCY = 1000
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; FashionSearch/1.0)"}


async def download_one(
    session: aiohttp.ClientSession,
    item_id: str,
    url: str,
    out_dir: Path,
    semaphore: asyncio.Semaphore,
) -> bool:
    out_path = out_dir / f"{item_id}.jpg"
    if out_path.exists() and out_path.stat().st_size > 100:
        return True
    async with semaphore:
        try:
            if not url.startswith("http"):
                url = "https://" + url
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)) as resp:
                if resp.status != 200:
                    return False
                data = await resp.read()
                if len(data) < 100:
                    return False
                out_path.write_bytes(data)
                return True
        except Exception:
            return False


async def main_async(concurrency: int, limit: int | None):
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)

    # Load CSV
    items = []
    with open(CSV_PATH, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            item_id = f"{row['product_id']}__{row.get('position', 0)}"
            items.append((item_id, row["image_url"]))
            if limit and len(items) >= limit:
                break

    # Filter cached
    existing = set(p.stem for p in IMAGES_DIR.glob("*.jpg"))
    todo = [(iid, url) for iid, url in items if iid not in existing]
    print(f"Total: {len(items):,} | Cached: {len(existing):,} | To download: {len(todo):,}")
    print(f"Concurrency: {concurrency}")

    if not todo:
        print("All cached!")
        return

    semaphore = asyncio.Semaphore(concurrency)
    connector = aiohttp.TCPConnector(
        limit=concurrency,
        limit_per_host=100,
        ttl_dns_cache=600,
        enable_cleanup_closed=True,
    )

    ok = 0
    fail = 0
    start = time.time()
    batch_size = 5000  # process in chunks to report progress

    async with aiohttp.ClientSession(connector=connector, headers=HEADERS) as session:
        for chunk_start in range(0, len(todo), batch_size):
            chunk = todo[chunk_start:chunk_start + batch_size]
            tasks = [
                download_one(session, iid, url, IMAGES_DIR, semaphore)
                for iid, url in chunk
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
                f"| {rate:.0f}/sec | ETA {eta/60:.0f}min",
                flush=True,
            )

    elapsed = time.time() - start
    print(f"\nDone in {elapsed/60:.1f} min! ok={ok:,} fail={fail:,}")
    print(f"Speed: {(ok+fail)/elapsed:.0f} images/sec")
    total_cached = sum(1 for _ in IMAGES_DIR.glob("*.jpg"))
    total_size = sum(f.stat().st_size for f in IMAGES_DIR.iterdir() if f.suffix == ".jpg")
    print(f"Disk: {total_cached:,} images, {total_size/1024/1024/1024:.1f} GB")


def main():
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY)
    p.add_argument("--limit", type=int, default=None)
    args = p.parse_args()
    asyncio.run(main_async(args.concurrency, args.limit))


if __name__ == "__main__":
    main()
