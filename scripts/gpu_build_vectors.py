#!/usr/bin/env python3
"""
Build vectors on a rented GPU server.

Workflow:
  1. On VPS:  tar images + CSV → transfer to GPU server
  2. On GPU:  python gpu_build_vectors.py build --model vit-l-14
  3. On VPS:  rsync qdrant_db back, restart service

Models:
  --model vit-l-14   → 768 dims, good balance (recommended)
  --model vit-h-14   → 1024 dims, best quality, slower

Usage:
  # Install deps on GPU server:
  pip install open-clip-torch qdrant-client rembg pillow numpy torch torchvision

  # Build with segmentation + ViT-L-14:
  python gpu_build_vectors.py build --model vit-l-14

  # Build with ViT-H-14 (best quality):
  python gpu_build_vectors.py build --model vit-h-14

  # Skip segmentation (2x faster but worse quality):
  python gpu_build_vectors.py build --model vit-l-14 --no-segment

  # Limit for testing:
  python gpu_build_vectors.py build --model vit-l-14 --limit 1000
"""

import argparse
import csv
import io
import sys
import time
import uuid
from collections import Counter
from pathlib import Path
from queue import Queue
from threading import Thread

import numpy as np
import open_clip
import torch
from PIL import Image
from qdrant_client import QdrantClient, models

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

# ── Paths (adjust if needed) ─────────────────────────────────────────────
ROOT = Path(__file__).resolve().parent.parent
CSV_PATH = ROOT / "data" / "legal_items.csv"
QDRANT_PATH = ROOT / "data" / "qdrant_db"
IMAGES_CACHE = ROOT / "data" / "images_cache"
IMAGES_DIR = ROOT / "data" / "images"
PROGRESS_PATH = ROOT / "data" / "vector_build" / "gpu_progress.txt"

COLLECTION_NAME = "fashion_items"

# ── Model configs ─────────────────────────────────────────────────────────
MODELS = {
    "vit-b-32": {
        "name": "ViT-B-32",
        "pretrained": "laion2b_s34b_b79k",
        "dim": 512,
    },
    "vit-l-14": {
        "name": "ViT-L-14",
        "pretrained": "laion2b_s32b_b82k",
        "dim": 768,
    },
    "vit-l-14-openai": {
        "name": "ViT-L-14",
        "pretrained": "openai",
        "dim": 768,
    },
    "vit-h-14": {
        "name": "ViT-H-14",
        "pretrained": "laion2b_s32b_b79k",
        "dim": 1024,
    },
}

# ── Fine-tuned checkpoint path ─────────────────────────────────────────────
FINETUNED_CHECKPOINT = ROOT / "models" / "clip_finetuned" / "best_model.pt"

DEFAULT_BATCH_SIZE = 128  # GPU can handle bigger batches

# ── Category mapping ──────────────────────────────────────────────────────
VECTOR_GROUP_KEYWORDS = {
    "shoes": ["sneaker", "boot", "sandal", "loafer", "heel", "pump", "flat",
              "mule", "oxford", "slipper", "espadrille", "shoe", "trainer",
              "clog", "derby", "runner", "slide"],
    "bag": ["bag", "handbag", "tote", "clutch", "backpack", "crossbody",
            "wallet", "purse", "pouch", "satchel", "duffle", "weekender"],
    "outerwear": ["coat", "jacket", "blazer", "parka", "puffer", "trench",
                  "bomber", "vest", "cardigan", "cape", "poncho", "anorak",
                  "windbreaker", "gilet"],
    "top": ["shirt", "blouse", "t-shirt", "polo", "tank", "top", "tee",
            "pullover", "sweater", "hoodie", "sweatshirt", "jersey",
            "knit", "crop", "tunic", "henley", "crewneck", "fleece"],
    "bottom": ["pants", "trousers", "jeans", "shorts", "skirt", "legging",
               "chino", "bermuda", "cargo", "jogger", "sweatpants"],
    "dress": ["dress", "gown", "jumpsuit", "romper", "overall", "playsuit",
              "kaftan"],
    "accessory": ["hat", "scarf", "belt", "glove", "tie", "sunglasses",
                  "watch", "jewelry", "necklace", "bracelet", "ring",
                  "earring", "keychain", "beanie", "cap", "headband"],
    "underwear": ["underwear", "bra", "brief", "boxer", "lingerie", "sock",
                  "stocking", "thong"],
    "swimwear": ["swimsuit", "bikini", "swim", "trunk", "board short",
                 "rashguard"],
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


# ── Segmentation ──────────────────────────────────────────────────────────
# Supports two backends: rembg (fast, CPU ok) and dino_sam2 (better quality, GPU required)

_rembg_session = None
_dino_sam2_segmenter = None
_segment_backend = "rembg"  # or "dino_sam2"


def init_rembg():
    global _rembg_session
    if _rembg_session is None:
        from rembg import new_session
        _rembg_session = new_session("u2net")
        providers = str(_rembg_session.inner_session.get_providers())
        print(f"rembg loaded ({'GPU' if 'CUDA' in providers else 'CPU'})")
    return _rembg_session


def init_dino_sam2():
    global _dino_sam2_segmenter
    if _dino_sam2_segmenter is None:
        from dino_sam2_segment import DinoSAM2Segmenter
        _dino_sam2_segmenter = DinoSAM2Segmenter()
    return _dino_sam2_segmenter


def set_segment_backend(backend: str):
    """Set segmentation backend: 'rembg' or 'dino_sam2'"""
    global _segment_backend
    if backend not in ("rembg", "dino_sam2"):
        raise ValueError(f"Unknown backend: {backend}")
    _segment_backend = backend
    print(f"Segmentation backend: {backend}")


def segment_image(img: Image.Image, prompt: str = "fashion clothing item") -> Image.Image:
    """Remove background → crop to content → pad to square on white."""
    if _segment_backend == "dino_sam2":
        segmenter = init_dino_sam2()
        result, _ = segmenter.segment(img, prompt=prompt)
        return result

    # Default: rembg
    from rembg import remove
    session = init_rembg()
    rgba = remove(img.convert("RGB"), session=session)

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

    w, h = rgba.size
    size = max(w, h)
    bg = Image.new("RGB", (size, size), (255, 255, 255))
    bg.paste(rgba, ((size - w) // 2, (size - h) // 2), mask=rgba.split()[3])
    return bg


# ── Color extraction ──────────────────────────────────────────────────────
def extract_dominant_colors(img: Image.Image, n: int = 5) -> list[list[float]]:
    small = img.resize((64, 64), Image.LANCZOS).convert("RGB")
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


# ── Helpers ───────────────────────────────────────────────────────────────
def make_uuid(item_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, item_id))


def clean_val(val) -> str:
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return ""
    return str(val).strip()


def find_image(product_id: str, source: str) -> Path | None:
    """Find image in either cache directory."""
    p1 = IMAGES_CACHE / f"{product_id}__0.jpg"
    if p1.exists() and p1.stat().st_size > 100:
        return p1
    p2 = IMAGES_DIR / source / f"{product_id}.jpg"
    if p2.exists() and p2.stat().st_size > 100:
        return p2
    return None


def download_image_from_url(url: str, timeout: int = 10) -> Image.Image | None:
    """Download image from URL and return as PIL Image."""
    import requests
    try:
        resp = requests.get(url, timeout=timeout, headers={"User-Agent": "Mozilla/5.0"})
        if resp.status_code == 200 and len(resp.content) > 500:
            return Image.open(io.BytesIO(resp.content)).convert("RGB")
    except Exception:
        pass
    return None


# Session pool for connection reuse
import requests as _requests
_http_session = None

def _get_session():
    global _http_session
    if _http_session is None:
        _http_session = _requests.Session()
        adapter = _requests.adapters.HTTPAdapter(
            pool_connections=50, pool_maxsize=100,
            max_retries=_requests.adapters.Retry(total=1, backoff_factor=0.1)
        )
        _http_session.mount("https://", adapter)
        _http_session.mount("http://", adapter)
        _http_session.headers["User-Agent"] = "Mozilla/5.0"
    return _http_session


def download_image_fast(url: str, timeout: int = 8) -> Image.Image | None:
    """Download with connection pooling."""
    try:
        resp = _get_session().get(url, timeout=timeout)
        if resp.status_code == 200 and len(resp.content) > 500:
            return Image.open(io.BytesIO(resp.content)).convert("RGB")
    except Exception:
        pass
    return None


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


# ── Build ─────────────────────────────────────────────────────────────────
def cmd_build(args):
    # Handle --finetuned shortcut
    if args.finetuned:
        if not args.checkpoint:
            args.checkpoint = str(FINETUNED_CHECKPOINT)
        # Fine-tuned model uses openai pretrained, not laion
        if args.model.lower() == "vit-l-14":
            args.model = "vit-l-14-openai"
            print("Using vit-l-14-openai for fine-tuned model compatibility")

    model_key = args.model.lower()
    if model_key not in MODELS:
        print(f"Unknown model: {model_key}. Choose from: {list(MODELS.keys())}")
        return

    mcfg = MODELS[model_key]
    embed_dim = mcfg["dim"]

    device = "cuda" if torch.cuda.is_available() else "cpu"
    if device == "cpu":
        print("WARNING: No GPU detected! This will be very slow.")
        print("Consider renting a GPU: vast.ai, runpod.io, lambda.ai")

    # Load CLIP
    print(f"Loading {mcfg['name']} ({mcfg['pretrained']}) on {device}...")
    model, _, preprocess = open_clip.create_model_and_transforms(
        mcfg["name"], pretrained=mcfg["pretrained"], device=device
    )

    # Load fine-tuned checkpoint if specified
    if args.checkpoint:
        ckpt_path = Path(args.checkpoint)
        if not ckpt_path.exists():
            print(f"ERROR: Checkpoint not found: {ckpt_path}")
            return
        print(f"Loading fine-tuned checkpoint: {ckpt_path}")
        ckpt = torch.load(ckpt_path, map_location=device)

        # The checkpoint contains CLIPFineTuner state_dict with 'visual.*' keys
        state_dict = ckpt.get("model_state_dict", ckpt)

        # Load into model.visual (the visual encoder)
        # CLIPFineTuner saves visual.* directly, so we need to match keys
        model_state = model.state_dict()
        loaded_count = 0
        for key, value in state_dict.items():
            if key in model_state:
                model_state[key] = value
                loaded_count += 1
            elif key.startswith("visual.") and key in model_state:
                model_state[key] = value
                loaded_count += 1

        model.load_state_dict(model_state)
        ckpt_info = ckpt.get("config", {})
        print(f"  Loaded {loaded_count} tensors from checkpoint")
        print(f"  Training mode: {ckpt_info.get('mode', 'unknown')}")
        print(f"  Val accuracy: {ckpt.get('val_accuracy', 'N/A')}")

    model.eval()
    print(f"CLIP ready. Embedding dim: {embed_dim}")

    # Segmentation
    use_segment = not args.no_segment
    if use_segment:
        print("Loading rembg segmentation...")
        init_rembg()

    # Load items
    items = []
    with open(CSV_PATH, encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            row["item_id"] = f"{row['product_id']}__{row.get('position', 0)}"
            row["vector_group"] = get_vector_group(
                row.get("name", ""),
                row.get("category_norm", "") or row.get("category", ""))
            items.append(row)
            if args.limit and len(items) >= args.limit:
                break
    print(f"Total items: {len(items):,}")

    from_url = args.from_url
    if from_url:
        print("Mode: download images from URLs")
        have_images = [it for it in items if it.get("image_url")]
        print(f"Items with image URLs: {len(have_images):,}")
    else:
        # Filter to items with local images
        have_images = []
        for it in items:
            p = find_image(it["product_id"], it.get("source", ""))
            if p is not None:
                it["_image_path"] = str(p)
                have_images.append(it)
        print(f"Items with local images: {len(have_images):,}")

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
            vectors_config=models.VectorParams(
                size=embed_dim,
                distance=models.Distance.COSINE,
            ),
            hnsw_config=models.HnswConfigDiff(
                m=16, ef_construct=256, full_scan_threshold=10000,
            ),
            optimizers_config=models.OptimizersConfigDiff(
                indexing_threshold=20000,
            ),
        )
        print(f"  Created collection (dim={embed_dim})")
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
    print(f"Config: model={mcfg['name']} batch={args.batch_size} segment={use_segment} device={device}")

    if not remaining:
        print("Nothing to process!")
        _create_indexes(client)
        client.close()
        return

    batch_size = args.batch_size
    num_batches = (len(remaining) + batch_size - 1) // batch_size
    stats = {"uploaded": 0, "failed": 0, "segmented": 0, "processed": 0}
    start_time = time.time()

    # Upload thread (async writes to Qdrant while GPU works on next batch)
    upload_q: Queue = Queue(maxsize=5)

    def upload_worker():
        while True:
            item = upload_q.get()
            if item is None:
                break
            points = item
            if points:
                client.upsert(collection_name=COLLECTION_NAME, points=points)
            upload_q.task_done()

    upload_thread = Thread(target=upload_worker, daemon=True, name="upload")
    upload_thread.start()

    # Prefetch: download next batch while GPU processes current
    from concurrent.futures import ThreadPoolExecutor

    def _download_batch(items):
        if not from_url:
            imgs = []
            for it in items:
                try:
                    imgs.append(Image.open(it["_image_path"]).convert("RGB"))
                except Exception:
                    imgs.append(None)
            return imgs
        def _dl(it):
            return download_image_fast(it.get("image_url", ""))
        with ThreadPoolExecutor(max_workers=128) as pool:
            return list(pool.map(_dl, items))

    # Pre-download first batch
    first_bs = 0
    first_be = min(batch_size, len(remaining))
    prefetch_pool = ThreadPoolExecutor(max_workers=1)
    prefetch_future = prefetch_pool.submit(_download_batch, remaining[first_bs:first_be])

    for bi in range(num_batches):
        bs = bi * batch_size
        be = min(bs + batch_size, len(remaining))
        batch_items = remaining[bs:be]

        # Get pre-downloaded images
        images = prefetch_future.result()

        # Start prefetching next batch
        next_bs = (bi + 1) * batch_size
        next_be = min(next_bs + batch_size, len(remaining))
        if next_bs < len(remaining):
            prefetch_future = prefetch_pool.submit(_download_batch, remaining[next_bs:next_be])

        # Segment
        seg_images = []
        if use_segment:
            for i, img in enumerate(images):
                if img is None:
                    seg_images.append(None)
                    continue
                try:
                    # Use category as prompt for DINO+SAM2
                    cat = batch_items[i].get("category_norm") or batch_items[i].get("category", "")
                    prompt = cat.strip().lower() if cat else "fashion clothing item"
                    seg_images.append(segment_image(img, prompt=prompt))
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
            with torch.no_grad(), torch.cuda.amp.autocast(enabled=(device == "cuda")):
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
                    "category": clean_val(
                        it.get("category_norm") or it.get("category")),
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
        stats["uploaded"] += len(points)

        # Async upload
        upload_q.put(points)

        # Progress
        if bi % 5 == 0 or bi == num_batches - 1:
            save_progress(done_ids)
            elapsed = time.time() - start_time
            rate = stats["processed"] / elapsed if elapsed > 0 else 0
            eta = (len(remaining) - stats["processed"]) / rate if rate > 0 else 0

            gpu_mem = ""
            if device == "cuda":
                mem = torch.cuda.memory_allocated() / 1e9
                gpu_mem = f" | GPU={mem:.1f}GB"

            print(
                f"  [{stats['processed']:,}/{len(remaining):,}] "
                f"ok={stats['uploaded']:,} seg={stats['segmented']:,} "
                f"fail={stats['failed']:,} | "
                f"{rate:.1f}/sec{gpu_mem} | "
                f"ETA {eta/60:.0f}min",
                flush=True,
            )

    # Wait for uploads
    upload_q.put(None)
    upload_thread.join()

    save_progress(done_ids)
    elapsed = time.time() - start_time
    info = client.get_collection(COLLECTION_NAME)
    print(f"\nDone in {elapsed/60:.1f} minutes!")
    print(f"  Model: {mcfg['name']} ({embed_dim}d)")
    print(f"  Points: {info.points_count:,}")
    print(f"  Uploaded: {stats['uploaded']:,}")
    print(f"  Segmented: {stats['segmented']:,}")
    print(f"  Failed: {stats['failed']:,}")
    print(f"  Speed: {stats['processed']/elapsed:.1f} items/sec")

    _create_indexes(client)

    # Save model config for search engine
    cfg_path = QDRANT_PATH / "model_config.txt"
    with open(cfg_path, "w") as f:
        f.write(f"model={mcfg['name']}\n")
        f.write(f"pretrained={mcfg['pretrained']}\n")
        f.write(f"dim={embed_dim}\n")
        if args.checkpoint:
            f.write(f"checkpoint={args.checkpoint}\n")
    print(f"  Model config saved to {cfg_path}")

    client.close()


def _create_indexes(client):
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
    p = argparse.ArgumentParser(description="GPU Vector Build Pipeline")
    sub = p.add_subparsers(dest="cmd")

    b = sub.add_parser("build")
    b.add_argument("--model", type=str, default="vit-l-14",
                    choices=list(MODELS.keys()),
                    help="CLIP model to use")
    b.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    b.add_argument("--limit", type=int, default=None)
    b.add_argument("--reset", action="store_true")
    b.add_argument("--no-segment", action="store_true")
    b.add_argument("--dino-sam2", action="store_true",
                    help="Use DINO+SAM2 segmentation (better quality, requires GPU)")
    b.add_argument("--from-url", action="store_true",
                    help="Download images from URLs instead of reading from disk")
    b.add_argument("--checkpoint", type=str, default=None,
                    help="Path to fine-tuned checkpoint (.pt file)")
    b.add_argument("--finetuned", action="store_true",
                    help="Use default fine-tuned checkpoint (models/clip_finetuned/best_model.pt)")

    args = p.parse_args()
    if args.cmd == "build":
        if getattr(args, "dino_sam2", False):
            set_segment_backend("dino_sam2")
        cmd_build(args)
    else:
        p.print_help()


if __name__ == "__main__":
    main()
