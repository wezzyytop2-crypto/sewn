#!/usr/bin/env python3
"""Resize and pack legal uncropped images for GPU segmentation."""
import json, os, sys, time, tarfile, io
from PIL import Image
from concurrent.futures import ThreadPoolExecutor

INPUT_LIST = "/home/fashion-search/data/to_crop_legal.json"
OUTPUT_TAR = "/tmp/crop_batch.tar.gz"
MAX_DIM = 800  # Resize largest side to 800px
WORKERS = 8

def resize_image(item):
    """Resize and return (arcname, jpeg_bytes)."""
    pid = item["pid"]
    path = item["path"]
    try:
        img = Image.open(path).convert("RGB")
        w, h = img.size
        if max(w, h) > MAX_DIM:
            ratio = MAX_DIM / max(w, h)
            img = img.resize((int(w * ratio), int(h * ratio)), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=85)
        return (f"{pid}.jpg", buf.getvalue())
    except Exception as e:
        return None

def main():
    with open(INPUT_LIST) as f:
        items = json.load(f)
    print(f"Total to pack: {len(items):,}")

    t0 = time.time()
    packed = 0
    total_bytes = 0

    with tarfile.open(OUTPUT_TAR, "w:gz") as tar:
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            for i, result in enumerate(pool.map(resize_image, items)):
                if result is None:
                    continue
                arcname, data = result
                info = tarfile.TarInfo(name=arcname)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
                packed += 1
                total_bytes += len(data)

                if (i + 1) % 10000 == 0:
                    el = time.time() - t0
                    rate = (i + 1) / el
                    eta = (len(items) - i - 1) / rate / 60
                    sz_gb = total_bytes / 1024**3
                    print(f"  [{i+1:,}/{len(items):,}] packed={packed:,} "
                          f"size={sz_gb:.1f}GB rate={rate:.0f}/s ETA={eta:.0f}min")

    el = time.time() - t0
    sz = os.path.getsize(OUTPUT_TAR) / 1024**3
    print(f"\nDone in {el/60:.1f}min")
    print(f"Packed: {packed:,} images")
    print(f"Archive: {OUTPUT_TAR} ({sz:.2f}GB)")

if __name__ == "__main__":
    main()
