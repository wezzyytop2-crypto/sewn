"""
Build CLIP embeddings for all products in catalog.db.
Saves progress every CHECKPOINT_EVERY items — safe to interrupt and resume.

Usage:
    python scripts/build_embeddings.py
    python scripts/build_embeddings.py --batch-size 32
    python scripts/build_embeddings.py --reset  # start from scratch
"""

import argparse
import sqlite3
import sys
import io
import time
from pathlib import Path

import faiss
import numpy as np
import open_clip
import requests
import torch
from PIL import Image
from io import BytesIO

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

# Paths
DB_PATH = Path(__file__).parent.parent / "data" / "catalog.db"
EMBEDDINGS_DIR = Path(__file__).parent.parent / "data" / "embeddings"
INDEX_PATH = Path(__file__).parent.parent / "data" / "faiss.index"
PROGRESS_PATH = EMBEDDINGS_DIR / "progress.txt"
IDS_PATH = EMBEDDINGS_DIR / "product_ids.npy"

# Model
MODEL_NAME = "ViT-L-14"
PRETRAINED = "laion2b_s32b_b82k"
EMBED_DIM = 768  # ViT-L-14 output dimension

CHECKPOINT_EVERY = 100
REQUEST_TIMEOUT = 10


def load_model(device):
    print(f"Loading {MODEL_NAME} on {device}...")
    model, _, preprocess = open_clip.create_model_and_transforms(
        MODEL_NAME, pretrained=PRETRAINED, device=device
    )
    model.eval()
    print("Model loaded.")
    return model, preprocess


def download_image(url: str) -> Image.Image | None:
    """Download image from URL, return PIL Image or None on failure."""
    if not url:
        return None
    try:
        if not url.startswith("http"):
            url = "https://" + url
        resp = requests.get(url, timeout=REQUEST_TIMEOUT, headers={
            "User-Agent": "Mozilla/5.0",
        })
        resp.raise_for_status()
        return Image.open(BytesIO(resp.content)).convert("RGB")
    except Exception:
        return None


def get_all_products(conn):
    """Get all products with image URLs."""
    rows = conn.execute(
        "SELECT id, image_url, name, color, category, source FROM products WHERE image_url != '' AND image_url IS NOT NULL"
    ).fetchall()
    return rows


def get_progress():
    """Get set of already processed product IDs."""
    if PROGRESS_PATH.exists():
        with open(PROGRESS_PATH, "r") as f:
            return set(line.strip() for line in f if line.strip())
    return set()


def save_checkpoint(embeddings_list, ids_list, done_ids):
    """Save embeddings and progress to disk."""
    EMBEDDINGS_DIR.mkdir(parents=True, exist_ok=True)

    # Save progress file
    with open(PROGRESS_PATH, "w") as f:
        for pid in done_ids:
            f.write(f"{pid}\n")

    if not embeddings_list:
        return

    # Load existing embeddings if any
    emb_path = EMBEDDINGS_DIR / "embeddings.npy"
    ids_path = EMBEDDINGS_DIR / "product_ids.npy"

    if emb_path.exists() and ids_path.exists():
        existing_emb = np.load(str(emb_path))
        existing_ids = np.load(str(ids_path), allow_pickle=True)
        new_emb = np.array(embeddings_list, dtype=np.float32)
        new_ids = np.array(ids_list, dtype=object)
        all_emb = np.vstack([existing_emb, new_emb])
        all_ids = np.concatenate([existing_ids, new_ids])
    else:
        all_emb = np.array(embeddings_list, dtype=np.float32)
        all_ids = np.array(ids_list, dtype=object)

    np.save(str(emb_path), all_emb)
    np.save(str(ids_path), all_ids)

    return len(all_emb)


def build_faiss_index():
    """Build FAISS index from saved embeddings."""
    emb_path = EMBEDDINGS_DIR / "embeddings.npy"
    if not emb_path.exists():
        print("No embeddings found!")
        return

    embeddings = np.load(str(emb_path))
    print(f"Building FAISS index for {len(embeddings)} embeddings...")

    # Use Inner Product (cosine similarity since vectors are normalized)
    index = faiss.IndexFlatIP(embeddings.shape[1])
    index.add(embeddings)

    faiss.write_index(index, str(INDEX_PATH))
    print(f"FAISS index saved: {INDEX_PATH}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch-size", type=int, default=1)
    parser.add_argument("--reset", action="store_true", help="Start from scratch")
    args = parser.parse_args()

    device = "cuda" if torch.cuda.is_available() else "cpu"
    model, preprocess = load_model(device)

    conn = sqlite3.connect(str(DB_PATH))
    products = get_all_products(conn)
    total = len(products)
    print(f"Total products with images: {total}")

    # Resume support
    if args.reset:
        # Clean up
        for f in [PROGRESS_PATH, EMBEDDINGS_DIR / "embeddings.npy", EMBEDDINGS_DIR / "product_ids.npy"]:
            if f.exists():
                f.unlink()
        done_ids = set()
        print("Starting fresh.")
    else:
        done_ids = get_progress()
        if done_ids:
            print(f"Resuming — {len(done_ids)} already done, {total - len(done_ids)} remaining")

    # Filter out already done
    remaining = [(pid, url, name, color, cat, src) for pid, url, name, color, cat, src in products if pid not in done_ids]
    print(f"Processing {len(remaining)} products...")

    batch_embeddings = []
    batch_ids = []
    failed = 0
    start_time = time.time()

    for i, (pid, image_url, name, color, category, source) in enumerate(remaining):
        img = download_image(image_url)
        if img is None:
            failed += 1
            done_ids.add(pid)
            continue

        try:
            tensor = preprocess(img).unsqueeze(0).to(device)
            with torch.no_grad():
                features = model.encode_image(tensor)
                features = features / features.norm(dim=-1, keepdim=True)
            embedding = features.cpu().numpy().flatten().astype(np.float32)

            batch_embeddings.append(embedding)
            batch_ids.append(pid)
            done_ids.add(pid)
        except Exception as e:
            failed += 1
            done_ids.add(pid)
            continue

        # Checkpoint
        if len(batch_embeddings) >= CHECKPOINT_EVERY:
            total_saved = save_checkpoint(batch_embeddings, batch_ids, done_ids)
            elapsed = time.time() - start_time
            rate = (i + 1) / elapsed
            eta = (len(remaining) - i - 1) / rate if rate > 0 else 0
            print(f"  [{len(done_ids)}/{total}] saved {total_saved} embeddings | {rate:.1f} items/sec | ETA: {eta/60:.0f}min | failed: {failed}")
            batch_embeddings = []
            batch_ids = []

    # Final save
    if batch_embeddings:
        total_saved = save_checkpoint(batch_embeddings, batch_ids, done_ids)
        print(f"  Final checkpoint: {total_saved} embeddings")
    else:
        # Just update progress
        save_checkpoint([], [], done_ids)

    print(f"\nDone! Failed downloads: {failed}")

    # Build FAISS index
    build_faiss_index()

    conn.close()


if __name__ == "__main__":
    main()
