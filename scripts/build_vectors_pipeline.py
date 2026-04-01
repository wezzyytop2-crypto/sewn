"""
Fashion Search Vector Pipeline — parallel stages with segmentation & re-ranking.

Architecture: 3-stage pipeline running concurrently
  Download thread → [queue] → Segment+Encode GPU → [queue] → Upload to Qdrant

  While GPU processes batch N:
    - Download thread fetches batch N+2
    - Upload thread writes batch N-1 to Qdrant

Usage:
  python build_vectors_pipeline.py build                  # full pipeline
  python build_vectors_pipeline.py build --limit 100      # test run
  python build_vectors_pipeline.py build --batch-size 64  # GPU batch size
  python build_vectors_pipeline.py build --no-segment     # skip rembg
  python build_vectors_pipeline.py build --reset          # start fresh
  python build_vectors_pipeline.py index                  # create indexes
  python build_vectors_pipeline.py stats                  # show progress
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
import open_clip
import requests
import torch
from PIL import Image
from qdrant_client import QdrantClient, models

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

# ── Paths ────────────────────────────────────────────────────────────────
ROOT = Path(__file__).resolve().parent.parent
CSV_PATH = ROOT / "data" / "vector_pipeline_items.csv"
QDRANT_PATH = ROOT / "data" / "qdrant_db"
PROGRESS_PATH = ROOT / "data" / "vector_build" / "progress_v2.txt"

# ── Model ────────────────────────────────────────────────────────────────
MODEL_NAME = "ViT-B-32"
PRETRAINED = "laion2b_s34b_b79k"
EMBED_DIM = 512
COLLECTION_NAME = "fashion_items"

# ── Defaults ─────────────────────────────────────────────────────────────
DEFAULT_BATCH_SIZE = 64
DEFAULT_WORKERS = 48
CHECKPOINT_EVERY = 10
REQUEST_TIMEOUT = 10

# ── Category mapping ────────────────────────────────────────────────────
VECTOR_GROUP_KEYWORDS = {
    "shoes": ["sneaker", "boot", "sandal", "loafer", "heel", "pump", "flat",
              "mule", "oxford", "slipper", "espadrille", "shoe", "schuh",
              "stiefel", "derby", "trainer", "clog"],
    "bag": ["bag", "handbag", "tote", "clutch", "backpack", "crossbody",
            "wallet", "purse", "tasche", "rucksack", "pouch", "satchel"],
    "outerwear": ["coat", "jacket", "blazer", "parka", "puffer", "trench",
                  "mantel", "jacke", "sakko", "bomber", "vest", "weste",
                  "cardigan", "cape", "poncho", "anorak", "windbreaker"],
    "top": ["shirt", "blouse", "t-shirt", "polo", "tank", "top", "tee",
            "hemd", "pullover", "sweater", "hoodie", "sweatshirt", "jersey",
            "knit", "crop", "tunic", "henley"],
    "bottom": ["pants", "trousers", "jeans", "shorts", "skirt", "legging",
               "chino", "hose", "rock", "bermuda", "cargo", "jogger"],
    "dress": ["dress", "gown", "jumpsuit", "romper", "kleid", "overall",
              "playsuit", "kaftan", "maxi", "midi"],
    "accessory": ["hat", "scarf", "belt", "glove", "tie", "sunglasses",
                  "glasses", "watch", "jewelry", "necklace", "bracelet",
                  "ring", "earring", "keychain", "hut", "schal", "gurtel",
                  "brille", "kette", "armband", "charm", "pin", "brooch"],
    "underwear": ["underwear", "bra", "brief", "boxer", "lingerie", "sock",
                  "socken", "stocking", "slip", "thong", "panty"],
    "swimwear": ["swimsuit", "bikini", "swim", "trunk", "badeanzug",
                 "board short", "rashguard"],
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


# ── Segmentation (rembg on GPU) ─────────────────────────────────────────

_rembg_session = None


def init_rembg():
    global _rembg_session
    if _rembg_session is None:
        from rembg import new_session
        _rembg_session = new_session("u2net")
        print("rembg u2net loaded (GPU)" if "CUDA" in str(
            _rembg_session.inner_session.get_providers()) else "rembg u2net loaded (CPU)")
    return _rembg_session


def segment_image(img: Image.Image) -> Image.Image:
    """Remove background → crop to content → pad to square on white."""
    from rembg import remove
    session = init_rembg()
    rgba = remove(img.convert("RGB"), session=session)

    # Crop to content
    alpha = np.array(rgba.split()[-1])
    rows = np.any(alpha > 10, axis=1)
    cols = np.any(alpha > 10, axis=0)
    if rows.any() and cols.any():
        rmin, rmax = np.where(rows)[0][[0, -1]]
        cmin, cmax = np.where(cols)[0][[0, -1]]
        pad = 10
        h, w = alpha.shape
        rgba = rgba.crop((
            max(0, cmin - pad), max(0, rmin - pad),
            min(w, cmax + pad), min(h, rmax + pad)
        ))

    # Pad to square with white
    w, h = rgba.size
    size = max(w, h)
    bg = Image.new("RGB", (size, size), (255, 255, 255))
    bg.paste(rgba, ((size - w) // 2, (size - h) // 2), mask=rgba.split()[3])
    return bg


# ── Color extraction ─────────────────────────────────────────────────────

def extract_dominant_colors(img: Image.Image, n: int = 5) -> list[list[float]]:
    small = img.resize((64, 64), Image.LANCZOS).convert("RGB")
    pixels = list(small.getdata())
    if not pixels:
        return []

    quantized = [(r // 8 * 8, g // 8 * 8, b // 8 * 8) for r, g, b in pixels]
    counter = Counter(quantized)

    # Filter near-white and near-black
    filtered = {
        c: n for c, n in counter.items()
        if not (c[0] > 240 and c[1] > 240 and c[2] > 240)
        and not (c[0] < 15 and c[1] < 15 and c[2] < 15)
    }
    if not filtered:
        filtered = dict(counter)

    top = sorted(filtered.items(), key=lambda x: -x[1])[:n]
    return [[r / 255.0, g / 255.0, b / 255.0] for (r, g, b), _ in top]


def colors_to_hex(colors: list[list[float]]) -> list[str]:
    return [f"#{int(c[0]*255):02x}{int(c[1]*255):02x}{int(c[2]*255):02x}" for c in colors]


# ── Download ─────────────────────────────────────────────────────────────

def download_image(url: str) -> Image.Image | None:
    if not url or not isinstance(url, str):
        return None
    try:
        if not url.startswith("http"):
            url = "https://" + url
        resp = requests.get(
            url, timeout=REQUEST_TIMEOUT,
            headers={"User-Agent": "Mozilla/5.0 (compatible; FashionSearch/1.0)"},
        )
        resp.raise_for_status()
        return Image.open(io.BytesIO(resp.content)).convert("RGB")
    except Exception:
        return None


def download_batch(urls: list[str], workers: int) -> list[Image.Image | None]:
    results = [None] * len(urls)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(download_image, url): i for i, url in enumerate(urls)}
        for fut in as_completed(futures):
            idx = futures[fut]
            try:
                results[idx] = fut.result()
            except Exception:
                results[idx] = None
    return results


# ── Progress ─────────────────────────────────────────────────────────────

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


# ── Qdrant ───────────────────────────────────────────────────────────────

def make_uuid(item_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, item_id))


def clean_val(val) -> str:
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return ""
    return str(val).strip()


def init_qdrant(reset: bool = False) -> QdrantClient:
    print(f"Initializing Qdrant at {QDRANT_PATH}...")
    client = QdrantClient(path=str(QDRANT_PATH))

    if reset:
        try:
            client.delete_collection(COLLECTION_NAME)
            print("  Deleted existing collection.")
        except Exception:
            pass

    collections = [c.name for c in client.get_collections().collections]
    if COLLECTION_NAME not in collections:
        client.create_collection(
            collection_name=COLLECTION_NAME,
            vectors_config=models.VectorParams(
                size=EMBED_DIM,
                distance=models.Distance.COSINE,
            ),
            hnsw_config=models.HnswConfigDiff(
                m=16,
                ef_construct=256,
                full_scan_threshold=10000,
            ),
            optimizers_config=models.OptimizersConfigDiff(
                indexing_threshold=20000,
            ),
        )
        print(f"  Created collection (dim={EMBED_DIM}, cosine, HNSW m=16 ef=256)")
    else:
        info = client.get_collection(COLLECTION_NAME)
        print(f"  Existing: {info.points_count} points")

    return client


def create_indexes(client: QdrantClient):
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
        print(f"  {field}: keyword")
    try:
        client.create_payload_index(
            collection_name=COLLECTION_NAME,
            field_name="price",
            field_schema=models.PayloadSchemaType.FLOAT,
        )
    except Exception:
        pass
    print("  price: float")
    print("Indexes done.")


# ── CSV loader ───────────────────────────────────────────────────────────

def load_items(path: Path, limit: int | None = None) -> list[dict]:
    items = []
    with open(path, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            row["item_id"] = f"{row['product_id']}__{row.get('position', 0)}"
            row["vector_group"] = get_vector_group(
                row.get("name", ""), row.get("category", ""))
            items.append(row)
            if limit and len(items) >= limit:
                break
    return items


# ── PIPELINE ─────────────────────────────────────────────────────────────
#
#  2-pass architecture:
#    Pass 1: download_images.py — downloads all images to disk (200 threads)
#    Pass 2: build (this) — reads from disk → segment → encode → upload
#
#  GPU pipeline:
#    Loader thread (disk I/O) → [queue] → Segment+CLIP GPU → Upload thread
#

IMAGES_DIR = ROOT / "data" / "images_cache"


def load_image_from_disk(item_id: str) -> Image.Image | None:
    """Load pre-downloaded image from disk cache."""
    path = IMAGES_DIR / f"{item_id}.jpg"
    if not path.exists():
        return None
    try:
        return Image.open(path).convert("RGB")
    except Exception:
        return None


def load_batch_from_disk(batch_items: list[dict]) -> list[Image.Image | None]:
    """Load batch of images from disk (fast, no network)."""
    return [load_image_from_disk(it["item_id"]) for it in batch_items]


def cmd_build(args):
    device = "cuda" if torch.cuda.is_available() else "cpu"

    # Load CLIP
    print(f"Loading CLIP {MODEL_NAME} on {device}...")
    model, _, preprocess = open_clip.create_model_and_transforms(
        MODEL_NAME, pretrained=PRETRAINED, device=device
    )
    model.eval()
    print("CLIP ready.")

    # Load segmentation
    use_segment = not args.no_segment
    if use_segment:
        print("Loading rembg segmentation...")
        init_rembg()

    # Load items
    items = load_items(CSV_PATH, args.limit)
    print(f"CSV items: {len(items)}")

    # Check images cache
    cached_count = sum(1 for _ in IMAGES_DIR.glob("*.jpg")) if IMAGES_DIR.exists() else 0
    print(f"Images cached on disk: {cached_count}")
    if cached_count < len(items) * 0.1:
        print("WARNING: Few images cached. Run download_images.py first!")

    # Init Qdrant
    client = init_qdrant(reset=args.reset)

    # Progress
    if args.reset:
        if PROGRESS_PATH.exists():
            PROGRESS_PATH.unlink()
        done_ids = set()
    else:
        done_ids = load_progress()

    remaining = [it for it in items if it["item_id"] not in done_ids]
    print(f"Done: {len(done_ids)} | Remaining: {len(remaining)}")
    print(f"Config: batch={args.batch_size} segment={use_segment} device={device}")

    if not remaining:
        print("Nothing to do!")
        return

    batch_size = args.batch_size
    num_batches = (len(remaining) + batch_size - 1) // batch_size
    stats = {"uploaded": 0, "failed": 0, "segmented": 0, "processed": 0}
    start_time = time.time()

    # ── Loader thread: disk → queue ──────────────────────────────────
    load_q: Queue = Queue(maxsize=5)

    def loader_worker():
        for bi in range(num_batches):
            bs = bi * batch_size
            be = min(bs + batch_size, len(remaining))
            batch_items = remaining[bs:be]
            imgs = load_batch_from_disk(batch_items)
            load_q.put((bi, batch_items, imgs))
        load_q.put(None)

    # ── Upload thread: points → Qdrant ───────────────────────────────
    upload_q: Queue = Queue(maxsize=5)

    def upload_worker():
        while True:
            item = upload_q.get()
            if item is None:
                break
            points, _ = item
            if points:
                client.upsert(collection_name=COLLECTION_NAME, points=points)
            upload_q.task_done()

    loader_thread = Thread(target=loader_worker, daemon=True, name="loader")
    upload_thread = Thread(target=upload_worker, daemon=True, name="upload")
    loader_thread.start()
    upload_thread.start()

    last_checkpoint_batch = -CHECKPOINT_EVERY

    while True:
        fetched = load_q.get()
        if fetched is None:
            break
        batch_idx, batch_items, images = fetched

        t_gpu_start = time.time()

        # ── Segment on GPU ───────────────────────────────────────────
        seg_images = []
        if use_segment:
            for img in images:
                if img is None:
                    seg_images.append(None)
                    continue
                try:
                    seg = segment_image(img)
                    seg_images.append(seg)
                    stats["segmented"] += 1
                except Exception:
                    seg_images.append(img)
        else:
            seg_images = images

        # ── CLIP encode ──────────────────────────────────────────────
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

            # ── Colors + Qdrant points ───────────────────────────────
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
                    "category": clean_val(it.get("category")),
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

        # Mark all as done (including failed downloads)
        for it in batch_items:
            done_ids.add(it["item_id"])
        stats["processed"] += len(batch_items)

        gpu_ms = (time.time() - t_gpu_start) * 1000
        stats["uploaded"] += len(points)

        # Send to upload thread (non-blocking pipeline)
        upload_q.put((points, [it["item_id"] for it in batch_items]))

        # Checkpoint & progress
        if batch_idx - last_checkpoint_batch >= CHECKPOINT_EVERY or batch_idx == num_batches - 1:
            save_progress(done_ids)
            elapsed = time.time() - start_time
            rate = stats["processed"] / elapsed if elapsed > 0 else 0
            eta = (len(remaining) - stats["processed"]) / rate if rate > 0 else 0
            ok = stats["uploaded"]
            fail = stats["failed"]
            seg = stats["segmented"]
            print(
                f"  [{stats['processed']:,}/{len(remaining):,}] "
                f"ok={ok:,} seg={seg:,} fail={fail:,} | "
                f"{rate:.1f}/sec | "
                f"gpu={gpu_ms:.0f}ms | "
                f"ETA {eta/60:.0f}min",
                flush=True,
            )
            last_checkpoint_batch = batch_idx

    # Wait for uploads to finish
    upload_q.put(None)
    upload_thread.join()

    save_progress(done_ids)
    elapsed = time.time() - start_time
    info = client.get_collection(COLLECTION_NAME)
    print(f"\nDone in {elapsed/60:.1f} minutes!")
    print(f"  Points: {info.points_count:,}")
    print(f"  Uploaded: {stats['uploaded']:,}")
    print(f"  Segmented: {stats['segmented']:,}")
    print(f"  Failed: {stats['failed']:,}")
    print(f"  Speed: {stats['processed']/elapsed:.1f} items/sec")

    create_indexes(client)
    client.close()


def cmd_index(args):
    client = QdrantClient(path=str(QDRANT_PATH))
    info = client.get_collection(COLLECTION_NAME)
    print(f"Collection: {info.points_count:,} points")
    create_indexes(client)
    client.close()


def cmd_stats(args):
    done = load_progress()
    print(f"Progress: {len(done):,} items done")
    if CSV_PATH.exists():
        with open(CSV_PATH) as f:
            total = sum(1 for _ in f) - 1
        print(f"CSV total: {total:,}")
        print(f"Remaining: {total - len(done):,}")
    if QDRANT_PATH.exists():
        try:
            client = QdrantClient(path=str(QDRANT_PATH))
            info = client.get_collection(COLLECTION_NAME)
            print(f"Qdrant: {info.points_count:,} points | status={info.status}")
            client.close()
        except Exception as e:
            print(f"Qdrant: {e}")


def main():
    p = argparse.ArgumentParser(description="Fashion Vector Pipeline")
    sub = p.add_subparsers(dest="cmd")

    b = sub.add_parser("build")
    b.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    b.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    b.add_argument("--limit", type=int, default=None)
    b.add_argument("--reset", action="store_true")
    b.add_argument("--no-segment", action="store_true")

    sub.add_parser("index")
    sub.add_parser("stats")

    args = p.parse_args()
    if args.cmd == "build":
        cmd_build(args)
    elif args.cmd == "index":
        cmd_index(args)
    elif args.cmd == "stats":
        cmd_stats(args)
    else:
        p.print_help()


if __name__ == "__main__":
    main()
