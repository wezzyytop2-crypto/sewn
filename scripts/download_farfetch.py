#!/usr/bin/env python3
"""Dedicated Farfetch image downloader. Runs independently, can work 24/7.
Farfetch CDN is slow (~1-2/sec) and needs special headers."""

import asyncio
import aiohttp
import time
import psycopg2
from pathlib import Path

IMAGES_DIR = Path("/home/fashion-search/data/images/farfetch")
DB_DSN = "dbname=fashion_search user=postgres"
CONCURRENCY = 10
TIMEOUT = 25
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Referer": "https://www.farfetch.com/",
}


def get_filename(pid: str) -> str:
    return pid.replace("/", "_").replace("\\", "_") + ".jpg"


async def download_one(session, url, dest, sem, stats):
    async with sem:
        try:
            async with session.get(url, headers=HEADERS,
                                   timeout=aiohttp.ClientTimeout(total=TIMEOUT),
                                   allow_redirects=True) as resp:
                if resp.status != 200:
                    stats["fail"] += 1
                    return
                data = await resp.read()
                if len(data) < 500:
                    stats["fail"] += 1
                    return
                dest.parent.mkdir(parents=True, exist_ok=True)
                with open(dest, "wb") as f:
                    f.write(data)
                stats["ok"] += 1
        except Exception:
            stats["fail"] += 1


async def main():
    conn = psycopg2.connect(DB_DSN)
    cur = conn.cursor()
    cur.execute("""
        SELECT id, image_url FROM products
        WHERE source = 'farfetch'
          AND image_url IS NOT NULL AND image_url != '' AND image_url NOT LIKE 'data:%%'
        ORDER BY id
    """)
    rows = cur.fetchall()
    cur.close()

    items = []
    already = 0
    for pid, url in rows:
        fname = get_filename(pid)
        dest = IMAGES_DIR / fname
        if dest.exists():
            already += 1
        else:
            items.append((pid, url, dest))

    print(f"Farfetch: {len(rows)} total | Already: {already} | To download: {len(items)}")
    if not items:
        print("Nothing to download!")
        conn.close()
        return

    sem = asyncio.Semaphore(CONCURRENCY)
    stats = {"ok": 0, "fail": 0}
    t0 = time.time()

    connector = aiohttp.TCPConnector(limit=CONCURRENCY, limit_per_host=CONCURRENCY, ttl_dns_cache=300)
    async with aiohttp.ClientSession(connector=connector) as session:
        batch_size = CONCURRENCY * 5
        for i in range(0, len(items), batch_size):
            batch = items[i:i + batch_size]
            tasks = [download_one(session, url, dest, sem, stats) for _, url, dest in batch]
            await asyncio.gather(*tasks)

            total = stats["ok"] + stats["fail"]
            elapsed = time.time() - t0
            speed = total / elapsed if elapsed > 0 else 0
            remaining = len(items) - total
            eta = remaining / speed / 60 if speed > 0 else 0
            print(f"  {total}/{len(items)} ok={stats['ok']} fail={stats['fail']} "
                  f"| {speed:.1f}/sec | ETA {eta:.0f}min", flush=True)

    elapsed = time.time() - t0
    print(f"\nDONE in {elapsed/60:.1f}min: ok={stats['ok']} fail={stats['fail']}")

    # Update DB
    print("Updating database...", flush=True)
    cur = conn.cursor()
    updated = 0
    for pid, url in rows:
        fname = get_filename(pid)
        dest = IMAGES_DIR / fname
        if dest.exists():
            rel = f"farfetch/{fname}"
            cur.execute("UPDATE products SET local_image_path = %s WHERE id = %s AND local_image_path IS NULL",
                        (rel, pid))
            updated += cur.rowcount
    conn.commit()
    cur.close()
    conn.close()
    print(f"Updated {updated} rows in DB", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
