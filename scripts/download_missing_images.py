#!/usr/bin/env python3
"""Download missing product images from URLs in CSV."""
import csv, os, sys, time, urllib.request, ssl
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

CSV_PATH = "/home/fashion-search/data/legal_items_clean_final.csv"
IMAGES_DIR = "/home/fashion-search/data/images"
WORKERS = 20
TIMEOUT = 15

ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE

def build_existing_index(images_dir):
    existing = set()
    for entry in os.scandir(images_dir):
        if entry.is_dir():
            for f in os.scandir(entry.path):
                stem = os.path.splitext(f.name)[0]
                parts = stem.rsplit('__', 1)
                existing.add(parts[0])
        elif entry.is_file():
            stem = os.path.splitext(entry.name)[0]
            parts = stem.rsplit('__', 1)
            existing.add(parts[0])
    return existing

def download_one(pid, source, url, images_dir):
    src_dir = os.path.join(images_dir, source)
    os.makedirs(src_dir, exist_ok=True)
    ext = ".jpg"
    for e in ('.jpg', '.jpeg', '.png', '.webp'):
        if e in url.lower():
            ext = e
            break
    out_path = os.path.join(src_dir, f"{pid}__0{ext}")
    if os.path.exists(out_path):
        return "skip"
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        })
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=ctx) as resp:
            data = resp.read()
        if len(data) < 500:
            return "tiny"
        with open(out_path, "wb") as f:
            f.write(data)
        return "ok"
    except Exception as e:
        return f"err:{e}"

def main():
    print("Building existing image index...")
    existing = build_existing_index(IMAGES_DIR)
    print(f"Existing: {len(existing):,} products")

    missing = []
    with open(CSV_PATH) as f:
        for row in csv.DictReader(f):
            pid = row.get("product_id", "").strip()
            src = row.get("source", "").strip()
            url = row.get("image_url", "").strip()
            if pid and url and pid not in existing:
                missing.append((pid, src, url))

    print(f"Missing: {len(missing):,} products to download")
    if not missing:
        print("Nothing to download!")
        return

    ok = fail = skip = tiny = 0
    start = time.time()

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {
            pool.submit(download_one, pid, src, url, IMAGES_DIR): pid
            for pid, src, url in missing
        }
        for i, future in enumerate(as_completed(futures), 1):
            result = future.result()
            if result == "ok":
                ok += 1
            elif result == "skip":
                skip += 1
            elif result == "tiny":
                tiny += 1
            else:
                fail += 1

            if i % 1000 == 0:
                elapsed = time.time() - start
                rate = i / elapsed
                eta = (len(missing) - i) / rate / 60 if rate > 0 else 0
                print(f"  [{i:,}/{len(missing):,}] ok={ok} fail={fail} skip={skip} tiny={tiny} "
                      f"rate={rate:.0f}/s ETA={eta:.0f}min")

    elapsed = time.time() - start
    print(f"\nDone in {elapsed/60:.1f} min")
    print(f"  OK: {ok:,}  Failed: {fail:,}  Skipped: {skip:,}  Tiny: {tiny:,}")

if __name__ == "__main__":
    main()
