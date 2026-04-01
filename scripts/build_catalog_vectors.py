"""
Build CLIP embeddings for the full product catalog → upload to Qdrant.

Reads items_for_vectors.csv, downloads images, generates ViT-B-32 embeddings,
uploads to local Qdrant with full metadata payloads. Resumable via checkpointing.

Usage:
    python scripts/build_catalog_vectors.py                     # full run
    python scripts/build_catalog_vectors.py --batch-size 64     # GPU batch size
    python scripts/build_catalog_vectors.py --limit 1000        # small test
    python scripts/build_catalog_vectors.py --reset             # start fresh
    python scripts/build_catalog_vectors.py --workers 48        # more download threads
"""

import argparse
import io
import sqlite3
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from threading import Thread
from queue import Queue

import numpy as np
import open_clip
import pandas as pd
import requests
import torch
from PIL import Image
from qdrant_client import QdrantClient, models

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

# ── Paths ────────────────────────────────────────────────────────────────────
ROOT = Path(__file__).resolve().parent.parent
CSV_PATH = ROOT / "data" / "items_for_vectors.csv"
DB_PATH = ROOT / "data" / "catalog.db"
QDRANT_PATH = ROOT / "data" / "qdrant_db"
PROGRESS_PATH = ROOT / "data" / "vector_build" / "progress.txt"

# ── Model ────────────────────────────────────────────────────────────────────
MODEL_NAME = "ViT-B-32"
PRETRAINED = "laion2b_s34b_b79k"
EMBED_DIM = 512
COLLECTION_NAME = "fashion_items"

# ── Defaults ─────────────────────────────────────────────────────────────────
DEFAULT_BATCH_SIZE = 8
DEFAULT_WORKERS = 32
CHECKPOINT_EVERY = 200  # batches between progress saves
REQUEST_TIMEOUT = 10


def load_model(device):
    print(f"Loading {MODEL_NAME} ({PRETRAINED}) on {device}...")
    model, _, preprocess = open_clip.create_model_and_transforms(
        MODEL_NAME, pretrained=PRETRAINED, device=device
    )
    model.eval()
    print("Model ready.")
    return model, preprocess


def download_image(url: str) -> Image.Image | None:
    if not url or not isinstance(url, str):
        return None
    try:
        if not url.startswith("http"):
            url = "https://" + url
        resp = requests.get(
            url,
            timeout=REQUEST_TIMEOUT,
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


def get_progress() -> set[str]:
    if PROGRESS_PATH.exists():
        with open(PROGRESS_PATH, "r") as f:
            return set(line.strip() for line in f if line.strip())
    return set()


def save_progress(done_ids: set[str]):
    PROGRESS_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(PROGRESS_PATH, "w") as f:
        for pid in done_ids:
            f.write(f"{pid}\n")


def load_items(limit: int | None = None) -> pd.DataFrame:
    """Load items CSV and enrich with catalog.db data (color, price, url, gender)."""
    print(f"Reading {CSV_PATH}...")
    df = pd.read_csv(CSV_PATH)
    if limit:
        df = df.head(limit)
    print(f"  {len(df)} items loaded from CSV")

    # Enrich with catalog.db
    print(f"Enriching with catalog.db...")
    conn = sqlite3.connect(str(DB_PATH))
    products = pd.read_sql_query(
        "SELECT id, color, price, currency, url, gender FROM products", conn
    )
    conn.close()

    df = df.merge(
        products, left_on="product_id", right_on="id", how="left", suffixes=("", "_db")
    )
    if "id_db" in df.columns:
        df.drop(columns=["id_db"], inplace=True)

    for col in ["color", "price", "currency", "url", "gender"]:
        if col in df.columns:
            df[col] = df[col].fillna("")

    print(f"  Enriched: {len(df)} items with color/price/url/gender")
    return df


def init_qdrant(reset: bool = False) -> QdrantClient:
    """Initialize local Qdrant with collection."""
    print(f"Initializing Qdrant at {QDRANT_PATH}...")
    client = QdrantClient(path=str(QDRANT_PATH))

    if reset:
        try:
            client.delete_collection(COLLECTION_NAME)
            print("  Deleted existing collection.")
        except Exception:
            pass

    # Create collection if not exists
    collections = [c.name for c in client.get_collections().collections]
    if COLLECTION_NAME not in collections:
        client.create_collection(
            collection_name=COLLECTION_NAME,
            vectors_config=models.VectorParams(
                size=EMBED_DIM,
                distance=models.Distance.COSINE,
            ),
        )
        # Create payload indexes for fast filtering
        for field in ["vector_group", "category", "brand", "source", "gender"]:
            client.create_payload_index(
                collection_name=COLLECTION_NAME,
                field_name=field,
                field_schema=models.PayloadSchemaType.KEYWORD,
            )
        client.create_payload_index(
            collection_name=COLLECTION_NAME,
            field_name="price",
            field_schema=models.PayloadSchemaType.FLOAT,
        )
        print(f"  Created collection '{COLLECTION_NAME}' ({EMBED_DIM}-dim, cosine)")
    else:
        info = client.get_collection(COLLECTION_NAME)
        print(f"  Collection exists: {info.points_count} points")

    return client


def make_uuid(item_id: str) -> str:
    """Create deterministic UUID from item ID for idempotent upserts."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, item_id))


def clean_payload_value(val) -> str:
    """Clean NaN/None values for Qdrant payload."""
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return ""
    return str(val)


def main():
    parser = argparse.ArgumentParser(description="Build CLIP catalog vectors → Qdrant")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE,
                        help=f"CLIP encoding batch size (default {DEFAULT_BATCH_SIZE}, use 64 for GPU)")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS,
                        help=f"Image download threads (default {DEFAULT_WORKERS})")
    parser.add_argument("--limit", type=int, default=None,
                        help="Process only first N items (for testing)")
    parser.add_argument("--reset", action="store_true",
                        help="Start from scratch (delete collection + progress)")
    args = parser.parse_args()

    device = "cuda" if torch.cuda.is_available() else "cpu"
    model, preprocess = load_model(device)

    # Load items
    df = load_items(args.limit)
    total = len(df)

    # Init Qdrant
    client = init_qdrant(reset=args.reset)

    # Resume support
    if args.reset:
        if PROGRESS_PATH.exists():
            PROGRESS_PATH.unlink()
        done_ids = set()
        print("Starting fresh.")
    else:
        done_ids = get_progress()
        if done_ids:
            print(f"Resuming: {len(done_ids)} already done, {total - len(done_ids)} remaining")

    # Filter out done
    remaining_mask = ~df["id"].isin(done_ids)
    remaining = df[remaining_mask].reset_index(drop=True)
    print(f"Processing {len(remaining)} items (batch_size={args.batch_size}, workers={args.workers}, device={device})")

    batch_size = args.batch_size
    failed = 0
    processed = 0
    uploaded = 0
    start_time = time.time()
    last_checkpoint = 0

    num_batches = (len(remaining) + batch_size - 1) // batch_size

    # Prefetch queue: download next batch while GPU processes current one
    PREFETCH_DEPTH = 2  # prefetch up to 2 batches ahead
    prefetch_q: Queue = Queue(maxsize=PREFETCH_DEPTH)

    def prefetch_worker():
        """Download batches in background and put (batch_idx, batch_start, images) into queue."""
        for bi in range(num_batches):
            bs = bi * batch_size
            be = min(bs + batch_size, len(remaining))
            urls = remaining.iloc[bs:be]["image_url"].tolist()
            imgs = download_batch(urls, args.workers)
            prefetch_q.put((bi, bs, be, imgs))
        prefetch_q.put(None)  # sentinel

    prefetch_thread = Thread(target=prefetch_worker, daemon=True)
    prefetch_thread.start()

    while True:
        item = prefetch_q.get()
        if item is None:
            break
        batch_idx, batch_start, batch_end, images = item

        # Prepare valid images for CLIP
        valid_tensors = []
        valid_indices = []
        for i, img in enumerate(images):
            if img is not None:
                try:
                    tensor = preprocess(img)
                    valid_tensors.append(tensor)
                    valid_indices.append(i)
                except Exception:
                    failed += 1
            else:
                failed += 1

        if valid_tensors:
            # Stack and encode
            batch_tensor = torch.stack(valid_tensors).to(device)
            with torch.no_grad():
                features = model.encode_image(batch_tensor)
                features = features / features.norm(dim=-1, keepdim=True)
            embeddings = features.cpu().numpy().astype(np.float32)

            # Prepare Qdrant points
            points = []
            for j, local_idx in enumerate(valid_indices):
                global_idx = batch_start + local_idx
                row = remaining.iloc[global_idx]
                item_id = row["id"]

                # Parse price safely
                price_val = row.get("price", "")
                try:
                    price_float = float(price_val) if price_val and price_val != "" else 0.0
                except (ValueError, TypeError):
                    price_float = 0.0

                payload = {
                    "item_id": str(item_id),
                    "product_id": clean_payload_value(row.get("product_id")),
                    "image_url": clean_payload_value(row.get("image_url")),
                    "name": clean_payload_value(row.get("name")),
                    "brand": clean_payload_value(row.get("brand")),
                    "category": clean_payload_value(row.get("category")),
                    "vector_group": clean_payload_value(row.get("vector_group")),
                    "color": clean_payload_value(row.get("color")),
                    "price": price_float,
                    "currency": clean_payload_value(row.get("currency")),
                    "url": clean_payload_value(row.get("url")),
                    "source": clean_payload_value(row.get("source")),
                    "gender": clean_payload_value(row.get("gender")),
                }

                points.append(models.PointStruct(
                    id=make_uuid(item_id),
                    vector=embeddings[j].tolist(),
                    payload=payload,
                ))
                done_ids.add(item_id)

            # Upsert to Qdrant
            if points:
                client.upsert(collection_name=COLLECTION_NAME, points=points)
                uploaded += len(points)

        # Mark failed as done too
        for i, img in enumerate(images):
            if img is None:
                global_idx = batch_start + i
                item_id = remaining.iloc[global_idx]["id"]
                done_ids.add(item_id)

        processed += (batch_end - batch_start)
        batches_since_checkpoint = batch_idx - last_checkpoint

        # Checkpoint progress
        if batches_since_checkpoint >= CHECKPOINT_EVERY or batch_idx == num_batches - 1:
            save_progress(done_ids)

            elapsed = time.time() - start_time
            rate = processed / elapsed if elapsed > 0 else 0
            eta = (len(remaining) - processed) / rate if rate > 0 else 0
            print(
                f"  [{processed}/{len(remaining)}] "
                f"{uploaded} uploaded | "
                f"{rate:.1f} items/sec | "
                f"ETA: {eta / 60:.0f}min | "
                f"failed: {failed}"
            )
            last_checkpoint = batch_idx

    elapsed = time.time() - start_time
    info = client.get_collection(COLLECTION_NAME)
    print(f"\nDone in {elapsed / 60:.1f} minutes!")
    print(f"  Collection: {info.points_count} points")
    print(f"  Uploaded this run: {uploaded}")
    print(f"  Failed downloads: {failed}")

    client.close()


if __name__ == "__main__":
    main()
