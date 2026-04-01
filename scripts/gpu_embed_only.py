#!/usr/bin/env python3
"""
GPU-only embedding generator. Downloads images from URLs, generates ViT-L-14 embeddings,
saves as numpy arrays. No Qdrant — that's done on VPS after rsync.

Usage:
  python3 gpu_embed_only.py [--batch-size 512] [--workers 128] [--limit N]
"""

import csv
import io
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import requests
import torch
import open_clip
from PIL import Image

BATCH_SIZE = 512
WORKERS = 128
CSV_PATH = Path("/workspace/data/legal_items.csv")
OUTPUT_DIR = Path("/workspace/output")

# Connection-pooled session
_session = None
def get_session():
    global _session
    if _session is None:
        _session = requests.Session()
        adapter = requests.adapters.HTTPAdapter(
            pool_connections=50, pool_maxsize=150,
            max_retries=requests.adapters.Retry(total=1, backoff_factor=0.1)
        )
        _session.mount("https://", adapter)
        _session.mount("http://", adapter)
        _session.headers["User-Agent"] = "Mozilla/5.0"
    return _session


def download_image(url):
    try:
        resp = get_session().get(url, timeout=8)
        if resp.status_code == 200 and len(resp.content) > 500:
            return Image.open(io.BytesIO(resp.content)).convert("RGB")
    except Exception:
        pass
    return None


def main():
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--batch-size", type=int, default=BATCH_SIZE)
    p.add_argument("--workers", type=int, default=WORKERS)
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--resume", action="store_true", help="Resume from last checkpoint")
    args = p.parse_args()

    # Load CSV
    print("Loading CSV...")
    items = []
    with open(CSV_PATH) as f:
        for row in csv.DictReader(f):
            row["item_id"] = f"{row['product_id']}__{row.get('position', 0)}"
            items.append(row)
            if args.limit and len(items) >= args.limit:
                break
    print(f"Total items: {len(items):,}")

    # Check resume
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    done_ids = set()
    all_ids = []
    all_embeddings = []

    if args.resume and (OUTPUT_DIR / "checkpoint_ids.txt").exists():
        with open(OUTPUT_DIR / "checkpoint_ids.txt") as f:
            done_ids = set(line.strip() for line in f if line.strip())
        # Load existing embeddings
        if (OUTPUT_DIR / "checkpoint_emb.npy").exists():
            all_embeddings = list(np.load(OUTPUT_DIR / "checkpoint_emb.npy"))
            all_ids = list(done_ids)
        print(f"Resuming from checkpoint: {len(done_ids):,} done")

    remaining = [it for it in items if it["item_id"] not in done_ids]
    print(f"Remaining: {len(remaining):,}")

    if not remaining:
        print("Nothing to do!")
        return

    # Load model
    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"Loading ViT-L-14 on {device}...")
    model, _, preprocess = open_clip.create_model_and_transforms(
        "ViT-L-14", pretrained="laion2b_s32b_b82k", device=device
    )
    model.eval()
    print("Model ready. Dim=768")

    # Process
    batch_size = args.batch_size
    total = len(remaining)
    ok = 0
    fail = 0
    t0 = time.time()

    # Prefetch first batch
    pool = ThreadPoolExecutor(max_workers=args.workers)

    def download_batch(batch):
        def _dl(it):
            return download_image(it.get("image_url", ""))
        futures = [pool.submit(_dl, it) for it in batch]
        return [f.result() for f in futures]

    bi = 0
    # Start first prefetch
    first_end = min(batch_size, total)
    prefetch = pool.submit(download_batch, remaining[0:first_end])

    while bi * batch_size < total:
        bs = bi * batch_size
        be = min(bs + batch_size, total)
        batch_items = remaining[bs:be]

        # Get prefetched images
        images = prefetch.result()

        # Start next prefetch
        next_bs = (bi + 1) * batch_size
        next_be = min(next_bs + batch_size, total)
        if next_bs < total:
            prefetch = pool.submit(download_batch, remaining[next_bs:next_be])

        # Filter valid
        valid_tensors = []
        valid_indices = []
        for i, img in enumerate(images):
            if img is not None:
                try:
                    valid_tensors.append(preprocess(img))
                    valid_indices.append(i)
                except Exception:
                    fail += 1
            else:
                fail += 1

        if valid_tensors:
            batch_tensor = torch.stack(valid_tensors).to(device)
            with torch.no_grad(), torch.amp.autocast("cuda"):
                features = model.encode_image(batch_tensor)
                features = features / features.norm(dim=-1, keepdim=True)
            embs = features.cpu().numpy().astype(np.float32)

            for j, idx in enumerate(valid_indices):
                it = batch_items[idx]
                all_ids.append(it["item_id"])
                all_embeddings.append(embs[j])
                ok += 1

        bi += 1
        elapsed = time.time() - t0
        rate = ok / elapsed if elapsed > 0 else 0
        eta = (total - be) / rate / 60 if rate > 0 else 0

        gpu_mem = ""
        if device == "cuda":
            gpu_mem = f" | GPU={torch.cuda.memory_allocated()/1e9:.1f}GB"

        print(f"  [{be:,}/{total:,}] ok={ok:,} fail={fail:,} | {rate:.1f}/sec{gpu_mem} | ETA {eta:.0f}min", flush=True)

        # Checkpoint every 50 batches
        if bi % 50 == 0:
            _save_checkpoint(all_ids, all_embeddings)

    pool.shutdown(wait=False)

    # Final save
    print(f"\nSaving {len(all_embeddings):,} embeddings...")
    emb_array = np.stack(all_embeddings)
    np.save(OUTPUT_DIR / "embeddings.npy", emb_array)
    with open(OUTPUT_DIR / "ids.txt", "w") as f:
        for item_id in all_ids:
            f.write(f"{item_id}\n")

    # Save metadata for each item (for Qdrant payload)
    item_map = {it["item_id"]: it for it in items}
    with open(OUTPUT_DIR / "metadata.csv", "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["item_id", "product_id", "name", "brand", "category", "category_norm",
                         "color", "gender", "price", "currency", "url", "image_url", "source"])
        for item_id in all_ids:
            it = item_map.get(item_id, {})
            writer.writerow([
                item_id, it.get("product_id", ""), it.get("name", ""),
                it.get("brand", ""), it.get("category", ""),
                it.get("category_norm", ""), it.get("color", ""),
                it.get("gender", ""), it.get("price", ""),
                it.get("currency", ""), it.get("url", ""),
                it.get("image_url", ""), it.get("source", ""),
            ])

    elapsed = time.time() - t0
    print(f"Done in {elapsed/60:.1f}min!")
    print(f"  Embeddings: {emb_array.shape}")
    print(f"  ok={ok:,} fail={fail:,} rate={ok/elapsed:.1f}/sec")
    print(f"  Files: {OUTPUT_DIR}/embeddings.npy, ids.txt, metadata.csv")
    print(f"\nNext: rsync output/ back to VPS, then run load_to_qdrant.py")


def _save_checkpoint(ids, embeddings):
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with open(OUTPUT_DIR / "checkpoint_ids.txt", "w") as f:
        for item_id in ids:
            f.write(f"{item_id}\n")
    if embeddings:
        np.save(OUTPUT_DIR / "checkpoint_emb.npy", np.stack(embeddings))
    print(f"    [checkpoint: {len(ids):,} saved]", flush=True)


if __name__ == "__main__":
    main()
