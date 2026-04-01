#!/usr/bin/env python3
"""Download all product images to local storage. Multi-source parallel."""

import asyncio
import aiohttp
import time
import psycopg2
from pathlib import Path

IMAGES_DIR = Path("/home/fashion-search/data/images")
DB_DSN = "dbname=fashion_search user=postgres"

# Per-source config: concurrency and headers
SOURCE_CONFIG = {
    "farfetch": {
        "concurrency": 10,
        "headers": {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Referer": "https://www.farfetch.com/",
        },
    },
    "stockx": {
        "concurrency": 20,
        "headers": {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        },
    },
    "grailed": {
        "concurrency": 20,
        "headers": {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        },
    },
    "ssense": {
        "concurrency": 15,
        "headers": {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        },
    },
    "nike": {
        "concurrency": 15,
        "headers": {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        },
    },
    "adidas": {"concurrency": 30, "headers": {"User-Agent": "Mozilla/5.0"}},
    "uniqlo": {"concurrency": 15, "headers": {"User-Agent": "Mozilla/5.0"}},
    "hm": {"concurrency": 20, "headers": {"User-Agent": "Mozilla/5.0"}},
    "kith": {"concurrency": 15, "headers": {"User-Agent": "Mozilla/5.0"}},
    "rickowens": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "fearofgod": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "stussy": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "palace": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "ami": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "acoldwall": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "clubmonaco": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "everlane": {"concurrency": 15, "headers": {"User-Agent": "Mozilla/5.0"}},
    "goodhood": {"concurrency": 15, "headers": {"User-Agent": "Mozilla/5.0"}},
    "bodega": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    # Emerging brands (Shopify CDN — fast)
    "colebuxton": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "represent": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "dailypaper": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "ald": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "storymfg": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "fillingpieces": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "nahmias": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "corteiz": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "pangaia": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "misbhv": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "gcds": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "nanushka": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "sunnei": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "coperni": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "rains": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "bode": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "heliotemil": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "frankieshop": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "aninebing": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "sportyrich": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    # sewn.network indie
    "arete": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "twofold": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "vybes": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "dirkdoe": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "heartz": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "hidemytears": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "miqo": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "jodezi": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    # Avant-garde / Archive multi-brand
    "antonioli": {"concurrency": 15, "headers": {"User-Agent": "Mozilla/5.0"}},
    "hlorenzo": {"concurrency": 15, "headers": {"User-Agent": "Mozilla/5.0"}},
    "machinea": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "doshaburi": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "browns": {"concurrency": 15, "headers": {"User-Agent": "Mozilla/5.0"}},
    # Niche designers
    "yohji": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "simonerocha": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "ziggychen": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "isaacsellam": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "taichimurakami": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "ymc": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "shopcompany": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    # Luxury designers
    "thombrowne": {"concurrency": 15, "headers": {"User-Agent": "Mozilla/5.0"}},
    "sacai": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "isabelmarant": {"concurrency": 15, "headers": {"User-Agent": "Mozilla/5.0"}},
    "msgm": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "moschino": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "lemaire": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "jwanderson": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "amiri": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "hyeinseo": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "dsm": {"concurrency": 15, "headers": {"User-Agent": "Mozilla/5.0"}},
    "apc": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "toteme": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "agolde": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "rouje": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "tedbaker": {"concurrency": 15, "headers": {"User-Agent": "Mozilla/5.0"}},
    "johnelliott": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "mooseknuckles": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    # Streetwear
    "bape": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "bbc": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "thehundreds": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "undefeated": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "huf": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "obey": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "braindead": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "onlineceramics": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "noah": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "aries": {"concurrency": 15, "headers": {"User-Agent": "Mozilla/5.0"}},
    # Big multi-brand boutiques
    "slamjam": {"concurrency": 15, "headers": {"User-Agent": "Mozilla/5.0"}},
    "cultizm": {"concurrency": 15, "headers": {"User-Agent": "Mozilla/5.0"}},
    "gravitypope": {"concurrency": 15, "headers": {"User-Agent": "Mozilla/5.0"}},
    "feature": {"concurrency": 20, "headers": {"User-Agent": "Mozilla/5.0"}},
    "haven": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "notre": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "concepts": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "packer": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "amamaniere": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "union": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
    "nomad": {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}},
}

SKIP_SOURCES = {"zara", "netaporter", "mrporter", "farfetch"}  # farfetch has its own script
TIMEOUT = 20


def get_filename(product_id: str) -> str:
    return product_id.replace("/", "_").replace("\\", "_") + ".jpg"


async def download_one(session, url, dest, headers, sem, stats):
    async with sem:
        try:
            async with session.get(url, headers=headers,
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


async def download_source(source, items):
    """Download all images for one source."""
    cfg = SOURCE_CONFIG.get(source, {"concurrency": 10, "headers": {"User-Agent": "Mozilla/5.0"}})
    conc = cfg["concurrency"]
    headers = cfg["headers"]
    sem = asyncio.Semaphore(conc)

    stats = {"ok": 0, "fail": 0}
    t0 = time.time()

    connector = aiohttp.TCPConnector(limit=conc, limit_per_host=conc, ttl_dns_cache=300)
    async with aiohttp.ClientSession(connector=connector) as session:
        batch_size = conc * 10
        for i in range(0, len(items), batch_size):
            batch = items[i:i + batch_size]
            tasks = [download_one(session, url, dest, headers, sem, stats)
                     for _, url, dest in batch]
            await asyncio.gather(*tasks)

            total = stats["ok"] + stats["fail"]
            elapsed = time.time() - t0
            speed = total / elapsed if elapsed > 0 else 0
            remaining = len(items) - total
            eta = remaining / speed / 60 if speed > 0 else 0
            print(f"  [{source}] {total}/{len(items)} ok={stats['ok']} fail={stats['fail']} "
                  f"| {speed:.0f}/sec | ETA {eta:.0f}min", flush=True)

    elapsed = time.time() - t0
    print(f"  [{source}] DONE in {elapsed/60:.1f}min: ok={stats['ok']} fail={stats['fail']}", flush=True)
    return stats


async def main():
    conn = psycopg2.connect(DB_DSN)
    cur = conn.cursor()

    cur.execute("""
        SELECT id, image_url, source FROM products
        WHERE image_url IS NOT NULL AND image_url != '' AND image_url NOT LIKE 'data:%%'
          AND source NOT IN ('zara', 'netaporter', 'mrporter', 'farfetch')
        ORDER BY source, id
    """)
    rows = cur.fetchall()
    cur.close()

    # Group by source, filter already downloaded
    by_source = {}
    already = 0
    for pid, url, source in rows:
        fname = get_filename(pid)
        dest = IMAGES_DIR / source / fname
        if dest.exists():
            already += 1
        else:
            by_source.setdefault(source, []).append((pid, url, dest))

    print(f"Total: {len(rows)} | Already: {already} | To download: {sum(len(v) for v in by_source.values())}")
    for src, items in sorted(by_source.items(), key=lambda x: -len(x[1])):
        print(f"  {src}: {len(items)}")

    if not by_source:
        print("Nothing to download!")
        conn.close()
        return

    # Run ALL sources in parallel
    print(f"\nStarting parallel download ({len(by_source)} sources)...\n", flush=True)
    tasks = [download_source(src, items) for src, items in by_source.items()]
    results = await asyncio.gather(*tasks)

    # Update local_image_path in DB
    print("\nUpdating database...", flush=True)
    cur = conn.cursor()
    updated = 0
    for pid, url, source in rows:
        fname = get_filename(pid)
        dest = IMAGES_DIR / source / fname
        if dest.exists():
            rel_path = f"{source}/{fname}"
            cur.execute("UPDATE products SET local_image_path = %s WHERE id = %s AND local_image_path IS NULL",
                        (rel_path, pid))
            updated += cur.rowcount
    conn.commit()
    cur.close()
    conn.close()
    print(f"Updated {updated} rows in DB", flush=True)
    print("All done!", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
