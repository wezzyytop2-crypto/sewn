#!/usr/bin/env python3
"""
Streams images from VPS to stdout as binary protocol.
Format per image: [4B id_len][id_bytes][4B img_len][jpeg_bytes]
End marker: [4B zero]

Usage: python3 stream_images.py | ssh gpu "python3 gpu_receive.py"
"""
import csv
import struct
import sys
from pathlib import Path
from PIL import Image
from io import BytesIO

CSV_PATH = Path("data/legal_items.csv")
IMAGES_CACHE = Path("data/images_cache")
IMAGES_DIR = Path("data/images")

def find_image(product_id, source):
    p1 = IMAGES_CACHE / f"{product_id}__0.jpg"
    if p1.exists() and p1.stat().st_size > 100:
        return p1
    p2 = IMAGES_DIR / source / f"{product_id}.jpg"
    if p2.exists() and p2.stat().st_size > 100:
        return p2
    return None

def main():
    skip_ids = set()
    skip_file = sys.argv[1] if len(sys.argv) > 1 else None
    if skip_file:
        with open(skip_file) as f:
            skip_ids = set(line.strip() for line in f if line.strip())
        sys.stderr.write(f"Skipping {len(skip_ids):,} already-done items\n")

    items = []
    with open(CSV_PATH) as f:
        for row in csv.DictReader(f):
            item_id = f"{row['product_id']}__{row.get('position', 0)}"
            if item_id in skip_ids:
                continue
            source = row.get("source", "")
            img_path = find_image(row["product_id"], source)
            if img_path:
                items.append((item_id, img_path))

    sys.stderr.write(f"Streaming {len(items):,} images...\n")
    out = sys.stdout.buffer
    sent = 0

    for item_id, img_path in items:
        try:
            img = Image.open(img_path).convert("RGB")
            # Proportional resize: keep aspect ratio, cap shortest side at 512px.
            # open_clip preprocess on GPU will do Resize(224)+CenterCrop(224) correctly.
            # DO NOT squash to 224x224 — it destroys aspect ratio and ruins embeddings.
            w, h = img.size
            short = min(w, h)
            if short > 512:
                scale = 512 / short
                img = img.resize((int(w * scale), int(h * scale)), Image.LANCZOS)
            buf = BytesIO()
            img.save(buf, format="JPEG", quality=85)
            jpeg_bytes = buf.getvalue()

            id_bytes = item_id.encode("utf-8")
            out.write(struct.pack("<I", len(id_bytes)))
            out.write(id_bytes)
            out.write(struct.pack("<I", len(jpeg_bytes)))
            out.write(jpeg_bytes)
            sent += 1

            if sent % 5000 == 0:
                sys.stderr.write(f"  sent {sent:,}/{len(items):,}\n")
                sys.stderr.flush()
        except Exception as e:
            sys.stderr.write(f"  skip {item_id}: {e}\n")

    # End marker
    out.write(struct.pack("<I", 0))
    out.flush()
    sys.stderr.write(f"Done: sent {sent:,} images\n")

if __name__ == "__main__":
    main()
