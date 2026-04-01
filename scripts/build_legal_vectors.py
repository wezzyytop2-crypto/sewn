#!/usr/bin/env python3
"""
Build vectors for legal_products only.

1. Exports legal_products from PostgreSQL → CSV
2. Downloads missing images
3. Builds CLIP vectors + segmentation → Qdrant

Usage:
  python build_legal_vectors.py export       # step 1: export CSV
  python build_legal_vectors.py download     # step 2: download missing images
  python build_legal_vectors.py build        # step 3: build vectors (stops running server first)
  python build_legal_vectors.py build --reset  # rebuild from scratch
  python build_legal_vectors.py all          # run all steps
"""

import argparse
import csv
import io
import os
import sys
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from queue import Queue
from threading import Thread

import numpy as np
import psycopg2
import requests

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
CSV_PATH = ROOT / "data" / "legal_items.csv"
QDRANT_PATH = ROOT / "data" / "qdrant_db"
IMAGES_DIR = ROOT / "data" / "images_cache"
IMAGES_DIR2 = ROOT / "data" / "images"  # download_all_images.py saves here
PROGRESS_PATH = ROOT / "data" / "vector_build" / "legal_progress.txt"

DB_DSN = "dbname=fashion_search user=postgres"

MODEL_NAME = "ViT-B-32"
PRETRAINED = "laion2b_s34b_b79k"
EMBED_DIM = 512
COLLECTION_NAME = "fashion_items"

DEFAULT_BATCH_SIZE = 64
DOWNLOAD_WORKERS = 100
REQUEST_TIMEOUT = 15

VECTOR_GROUP_KEYWORDS = {
    "shoes": ["sneaker", "boot", "sandal", "loafer", "heel", "pump", "flat",
              "mule", "oxford", "slipper", "espadrille", "shoe", "trainer", "clog", "derby", "runner"],
    "bag": ["bag", "handbag", "tote", "clutch", "backpack", "crossbody",
            "wallet", "purse", "pouch", "satchel", "duffle", "weekender"],
    "outerwear": ["coat", "jacket", "blazer", "parka", "puffer", "trench",
                  "bomber", "vest", "cardigan", "cape", "poncho", "anorak", "windbreaker", "gilet"],
    "top": ["shirt", "blouse", "t-shirt", "polo", "tank", "top", "tee",
            "pullover", "sweater", "hoodie", "sweatshirt", "jersey",
            "knit", "crop", "tunic", "henley", "crewneck", "fleece"],
    "bottom": ["pants", "trousers", "jeans", "shorts", "skirt", "legging",
               "chino", "bermuda", "cargo", "jogger", "sweatpants"],
    "dress": ["dress", "gown", "jumpsuit", "romper", "overall", "playsuit", "kaftan"],
    "accessory": ["hat", "scarf", "belt", "glove", "tie", "sunglasses", "watch",
                  "jewelry", "necklace", "bracelet", "ring", "earring", "keychain",
                  "charm", "pin", "brooch", "beanie", "cap", "headband"],
    "underwear": ["underwear", "bra", "brief", "boxer", "lingerie", "sock", "stocking", "thong"],
    "swimwear": ["swimsuit", "bikini", "swim", "trunk", "board short", "rashguard"],
    "activewear": ["activewear", "sportswear", "athletic", "yoga", "running",
                   "gym", "sport", "leotard", "track"],
}


def get_vector_group(name: str, category: str) -> str:
    text = f"{name} {category}".lower()
    for group, keywords in VECTOR_GROUP_KEYWORDS.items():
        for kw in keywords:
            if kw in text:
                return group
    return ""


# ── Export ────────────────────────────────────────────────────────────────

def cmd_export(args):
    """Export legal_products to CSV for vector pipeline."""
    conn = psycopg2.connect(DB_DSN)
    cur = conn.cursor()

    cur.execute("""
        SELECT id, name, brand, category, category_norm, color, gender,
               price, currency, url, image_url, source, local_image_path
        FROM legal_products
        WHERE image_url IS NOT NULL AND image_url <> ''
          AND url IS NOT NULL AND url <> ''
        ORDER BY source, id
    """)

    CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with open(CSV_PATH, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow([
            "product_id", "position", "name", "brand", "category",
            "category_norm", "color", "gender", "price", "currency",
            "url", "image_url", "source", "local_image_path"
        ])
        for row in cur:
            pid, name, brand, cat, cat_norm, color, gender, price, currency, url, img_url, source, local_path = row
            writer.writerow([
                pid, 0, name or "", brand or "", cat or "",
                cat_norm or "", color or "", gender or "",
                price or 0, currency or "USD",
                url, img_url, source or "", local_path or ""
            ])
            count += 1

    cur.close()
    conn.close()
    print(f"Exported {count:,} legal products to {CSV_PATH}")


# ── Download ──────────────────────────────────────────────────────────────

def download_one(item_id: str, url: str) -> bool:
    """Download a single image to cache."""
    path = IMAGES_DIR / f"{item_id}.jpg"
    if path.exists() and path.stat().st_size > 100:
        return True
    try:
        if not url.startswith("http"):
            url = "https://" + url
        resp = requests.get(
            url, timeout=REQUEST_TIMEOUT,
            headers={"User-Agent": "Mozilla/5.0 (compatible; FashionSearch/1.0)"},
        )
        resp.raise_for_status()
        from PIL import Image as PILImage
        img = PILImage.open(io.BytesIO(resp.content)).convert("RGB")
        img.save(path, "JPEG", quality=90)
        return True
    except Exception:
        return False


def find_image_path(product_id: str, source: str) -> Path | None:
    """Find image in either cache directory."""
    p1 = IMAGES_DIR / f"{product_id}__0.jpg"
    if p1.exists() and p1.stat().st_size > 100:
        return p1
    p2 = IMAGES_DIR2 / source / f"{product_id}.jpg"
    if p2.exists() and p2.stat().st_size > 100:
        return p2
    return None


def cmd_download(args):
    """Download missing images for legal products."""
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)

    # Load CSV
    items = []
    with open(CSV_PATH, encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            pid = row['product_id']
            source = row.get('source', '')
            if find_image_path(pid, source) is None:
                item_id = f"{pid}__0"
                items.append((item_id, row["image_url"]))

    print(f"Need to download: {len(items):,} images")
    if not items:
        print("All images already cached!")
        return

    downloaded = 0
    failed = 0
    start = time.time()

    with ThreadPoolExecutor(max_workers=DOWNLOAD_WORKERS) as pool:
        futures = {pool.submit(download_one, iid, url): iid for iid, url in items}
        for fut in as_completed(futures):
            try:
                if fut.result():
                    downloaded += 1
                else:
                    failed += 1
            except Exception:
                failed += 1

            total = downloaded + failed
            if total % 1000 == 0:
                elapsed = time.time() - start
                rate = total / elapsed if elapsed > 0 else 0
                eta = (len(items) - total) / rate / 60 if rate > 0 else 0
                print(
                    f"  [{total:,}/{len(items):,}] "
                    f"ok={downloaded:,} fail={failed:,} | "
                    f"{rate:.0f}/sec | ETA {eta:.0f}min",
                    flush=True,
                )

    elapsed = time.time() - start
    print(f"\nDownload done in {elapsed/60:.1f}min: {downloaded:,} ok, {failed:,} failed")


# ── Build vectors ────────────────────────────────────────────────────────

def load_progress() -> set[str]:
    if PROGRESS_PATH.exists():
        with open(PROGRESS_PATH) as f:
            return set(line.strip() for line in f if line.strip())
    return set()


def save_progress(done_ids: set[str]):
    PROGRESS_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(PROGRESS_PATH, "w") as f:
        for pid in sorted(done_ids):
            f.write(f"{pid}\n")


def make_uuid(item_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, item_id))


def clean_val(val) -> str:
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return ""
    return str(val).strip()


def extract_dominant_colors(img, n: int = 5) -> list[list[float]]:
    small = img.resize((64, 64)).convert("RGB")
    pixels = list(small.getdata())
    if not pixels:
        return []
    quantized = [(r // 8 * 8, g // 8 * 8, b // 8 * 8) for r, g, b in pixels]
    counter = Counter(quantized)
    filtered = {
        c: cnt for c, cnt in counter.items()
        if not (c[0] > 240 and c[1] > 240 and c[2] > 240)
        and not (c[0] < 15 and c[1] < 15 and c[2] < 15)
    }
    if not filtered:
        filtered = dict(counter)
    top = sorted(filtered.items(), key=lambda x: -x[1])[:n]
    return [[r / 255.0, g / 255.0, b / 255.0] for (r, g, b), _ in top]


def colors_to_hex(colors: list[list[float]]) -> list[str]:
    return [f"#{int(c[0]*255):02x}{int(c[1]*255):02x}{int(c[2]*255):02x}" for c in colors]


def segment_image(img):
    """Remove background → crop → pad to square."""
    from rembg import remove
    global _rembg_session
    if _rembg_session is None:
        from rembg import new_session
        _rembg_session = new_session("u2net")
    rgba = remove(img.convert("RGB"), session=_rembg_session)
    alpha = np.array(rgba.split()[-1])
    rows = np.any(alpha > 10, axis=1)
    cols = np.any(alpha > 10, axis=0)
    if rows.any() and cols.any():
        rmin, rmax = np.where(rows)[0][[0, -1]]
        cmin, cmax = np.where(cols)[0][[0, -1]]
        pad = 10
        h, w = alpha.shape
        rgba = rgba.crop((max(0, cmin-pad), max(0, rmin-pad), min(w, cmax+pad), min(h, rmax+pad)))
    w, h = rgba.size
    size = max(w, h)
    from PIL import Image as PILImage
    bg = PILImage.new("RGB", (size, size), (255, 255, 255))
    bg.paste(rgba, ((size-w)//2, (size-h)//2), mask=rgba.split()[3])
    return bg


_rembg_session = None


def cmd_build(args):
    import torch
    import open_clip
    from qdrant_client import QdrantClient, models
    from PIL import Image as PILImage

    # Kill running server to release Qdrant lock
    print("Stopping running fashion-search processes...")
    os.system("pkill -f 'uvicorn app.main' 2>/dev/null || true")
    os.system("pkill -f 'python3 run.py' 2>/dev/null || true")
    time.sleep(2)

    device = "cuda" if torch.cuda.is_available() else "cpu"

    print(f"Loading CLIP {MODEL_NAME} on {device}...")
    model, _, preprocess = open_clip.create_model_and_transforms(
        MODEL_NAME, pretrained=PRETRAINED, device=device
    )
    model.eval()
    print("CLIP ready.")

    use_segment = not args.no_segment
    if use_segment:
        print("Loading rembg segmentation...")
        global _rembg_session
        from rembg import new_session
        _rembg_session = new_session("u2net")
        print("rembg ready.")

    # Load items from CSV
    items = []
    with open(CSV_PATH, encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            row["item_id"] = f"{row['product_id']}__{row.get('position', 0)}"
            row["vector_group"] = get_vector_group(
                row.get("name", ""), row.get("category_norm", "") or row.get("category", ""))
            items.append(row)
            if args.limit and len(items) >= args.limit:
                break
    print(f"Total items: {len(items):,}")

    # Filter to items with cached images (check both dirs)
    have_images = []
    for it in items:
        p = find_image_path(it["product_id"], it.get("source", ""))
        if p is not None:
            it["_image_path"] = p
            have_images.append(it)
    print(f"Items with cached images: {len(have_images):,}")

    # Init Qdrant
    print(f"Initializing Qdrant at {QDRANT_PATH}...")
    client = QdrantClient(path=str(QDRANT_PATH))

    if args.reset:
        try:
            client.delete_collection(COLLECTION_NAME)
            print("  Deleted old collection.")
        except Exception:
            pass

    collections = [c.name for c in client.get_collections().collections]
    if COLLECTION_NAME not in collections:
        client.create_collection(
            collection_name=COLLECTION_NAME,
            vectors_config=models.VectorParams(size=EMBED_DIM, distance=models.Distance.COSINE),
            hnsw_config=models.HnswConfigDiff(m=16, ef_construct=256, full_scan_threshold=10000),
            optimizers_config=models.OptimizersConfigDiff(indexing_threshold=20000),
        )
        print(f"  Created collection (dim={EMBED_DIM})")
    else:
        info = client.get_collection(COLLECTION_NAME)
        print(f"  Existing: {info.points_count:,} points")

    # Progress
    if args.reset:
        if PROGRESS_PATH.exists():
            PROGRESS_PATH.unlink()
        done_ids = set()
    else:
        done_ids = load_progress()

    remaining = [it for it in have_images if it["item_id"] not in done_ids]
    print(f"Done: {len(done_ids):,} | Remaining: {len(remaining):,}")

    if not remaining:
        print("Nothing to process!")
        # Create indexes and return
        _create_indexes(client)
        client.close()
        return

    batch_size = args.batch_size
    num_batches = (len(remaining) + batch_size - 1) // batch_size
    stats = {"uploaded": 0, "failed": 0, "segmented": 0, "processed": 0}
    start_time = time.time()

    for bi in range(num_batches):
        bs = bi * batch_size
        be = min(bs + batch_size, len(remaining))
        batch_items = remaining[bs:be]

        # Load from disk (both cache dirs)
        images = []
        for it in batch_items:
            path = it.get("_image_path")
            if path and path.exists():
                try:
                    images.append(PILImage.open(path).convert("RGB"))
                except Exception:
                    images.append(None)
            else:
                images.append(None)

        # Segment
        seg_images = []
        if use_segment:
            for img in images:
                if img is None:
                    seg_images.append(None)
                    continue
                try:
                    seg_images.append(segment_image(img))
                    stats["segmented"] += 1
                except Exception:
                    seg_images.append(img)
        else:
            seg_images = images

        # CLIP encode
        valid_tensors = []
        valid_indices = []
        for i, img in enumerate(seg_images):
            if img is not None:
                try:
                    valid_tensors.append(preprocess(img))
                    valid_indices.append(i)
                except Exception:
                    stats["failed"] += 1
            else:
                stats["failed"] += 1

        points = []
        if valid_tensors:
            batch_tensor = torch.stack(valid_tensors).to(device)
            with torch.no_grad():
                features = model.encode_image(batch_tensor)
                features = features / features.norm(dim=-1, keepdim=True)
            embeddings = features.cpu().numpy().astype(np.float32)

            for j, local_idx in enumerate(valid_indices):
                it = batch_items[local_idx]
                seg_img = seg_images[local_idx]
                colors = extract_dominant_colors(seg_img, n=5)
                hex_colors = colors_to_hex(colors)

                try:
                    price = float(it.get("price", 0) or 0)
                except (ValueError, TypeError):
                    price = 0.0

                payload = {
                    "item_id": it["item_id"],
                    "product_id": clean_val(it.get("product_id")),
                    "image_url": clean_val(it.get("image_url")),
                    "name": clean_val(it.get("name")),
                    "brand": clean_val(it.get("brand")),
                    "category": clean_val(it.get("category_norm") or it.get("category")),
                    "vector_group": clean_val(it.get("vector_group")),
                    "color": clean_val(it.get("color")),
                    "price": price,
                    "currency": clean_val(it.get("currency")),
                    "url": clean_val(it.get("url")),
                    "source": clean_val(it.get("source")),
                    "gender": clean_val(it.get("gender")),
                    "dominant_colors": colors,
                    "dominant_colors_hex": hex_colors,
                }

                points.append(models.PointStruct(
                    id=make_uuid(it["item_id"]),
                    vector=embeddings[j].tolist(),
                    payload=payload,
                ))
                done_ids.add(it["item_id"])

        for it in batch_items:
            done_ids.add(it["item_id"])
        stats["processed"] += len(batch_items)

        if points:
            client.upsert(collection_name=COLLECTION_NAME, points=points)
        stats["uploaded"] += len(points)

        if bi % 10 == 0 or bi == num_batches - 1:
            save_progress(done_ids)
            elapsed = time.time() - start_time
            rate = stats["processed"] / elapsed if elapsed > 0 else 0
            eta = (len(remaining) - stats["processed"]) / rate if rate > 0 else 0
            print(
                f"  [{stats['processed']:,}/{len(remaining):,}] "
                f"ok={stats['uploaded']:,} seg={stats['segmented']:,} fail={stats['failed']:,} | "
                f"{rate:.1f}/sec | ETA {eta/60:.0f}min",
                flush=True,
            )

    save_progress(done_ids)
    elapsed = time.time() - start_time
    info = client.get_collection(COLLECTION_NAME)
    print(f"\nDone in {elapsed/60:.1f} minutes!")
    print(f"  Points: {info.points_count:,}")
    print(f"  Uploaded: {stats['uploaded']:,}")
    print(f"  Segmented: {stats['segmented']:,}")
    print(f"  Failed: {stats['failed']:,}")

    _create_indexes(client)
    client.close()


def _create_indexes(client):
    from qdrant_client import models
    print("Creating payload indexes...")
    for field in ["vector_group", "category", "brand", "source", "gender", "color"]:
        try:
            client.create_payload_index(
                collection_name=COLLECTION_NAME,
                field_name=field,
                field_schema=models.PayloadSchemaType.KEYWORD,
            )
        except Exception:
            pass
    try:
        client.create_payload_index(
            collection_name=COLLECTION_NAME,
            field_name="price",
            field_schema=models.PayloadSchemaType.FLOAT,
        )
    except Exception:
        pass
    print("Indexes done.")


def main():
    p = argparse.ArgumentParser(description="Legal Products Vector Pipeline")
    sub = p.add_subparsers(dest="cmd")

    sub.add_parser("export")
    sub.add_parser("download")

    b = sub.add_parser("build")
    b.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    b.add_argument("--limit", type=int, default=None)
    b.add_argument("--reset", action="store_true")
    b.add_argument("--no-segment", action="store_true")

    a = sub.add_parser("all")
    a.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    a.add_argument("--no-segment", action="store_true")

    args = p.parse_args()
    if args.cmd == "export":
        cmd_export(args)
    elif args.cmd == "download":
        cmd_download(args)
    elif args.cmd == "build":
        cmd_build(args)
    elif args.cmd == "all":
        cmd_export(args)
        cmd_download(args)
        args.reset = True
        args.limit = None
        cmd_build(args)
    else:
        p.print_help()


if __name__ == "__main__":
    main()
