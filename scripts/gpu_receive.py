#!/usr/bin/env python3
"""
Receives streamed images from stdin, generates ViT-L-14 embeddings.
Reads binary protocol from stream_images.py.

Usage: ssh vps "python3 stream_images.py" | python3 gpu_receive.py
"""
import struct
import sys
import time
from io import BytesIO
from pathlib import Path

import numpy as np
import torch
import open_clip
from PIL import Image

BATCH_SIZE = 512
OUTPUT_DIR = Path("/workspace/output")


def read_exact(f, n):
    data = b""
    while len(data) < n:
        chunk = f.read(n - len(data))
        if not chunk:
            return None
        data += chunk
    return data


def main():
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    # Load existing checkpoint
    all_ids = []
    all_embeddings = []
    if (OUTPUT_DIR / "checkpoint_ids.txt").exists():
        with open(OUTPUT_DIR / "checkpoint_ids.txt") as f:
            all_ids = [line.strip() for line in f if line.strip()]
        if (OUTPUT_DIR / "checkpoint_emb.npy").exists():
            all_embeddings = list(np.load(OUTPUT_DIR / "checkpoint_emb.npy"))
        print(f"Loaded checkpoint: {len(all_ids):,} existing embeddings")

    # Load model
    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"Loading ViT-L-14 on {device}...")
    model, _, preprocess = open_clip.create_model_and_transforms(
        "ViT-L-14", pretrained="laion2b_s32b_b82k", device=device
    )
    model.eval()
    print("Model ready. Waiting for images on stdin...")
    sys.stdout.flush()

    inp = sys.stdin.buffer
    batch_ids = []
    batch_tensors = []
    ok = 0
    fail = 0
    t0 = time.time()

    while True:
        # Read id length
        header = read_exact(inp, 4)
        if header is None:
            break
        id_len = struct.unpack("<I", header)[0]
        if id_len == 0:
            break  # End marker

        # Read id
        id_bytes = read_exact(inp, id_len)
        item_id = id_bytes.decode("utf-8")

        # Read image length
        img_len_bytes = read_exact(inp, 4)
        img_len = struct.unpack("<I", img_len_bytes)[0]

        # Read image
        img_bytes = read_exact(inp, img_len)

        try:
            img = Image.open(BytesIO(img_bytes)).convert("RGB")
            tensor = preprocess(img)
            batch_ids.append(item_id)
            batch_tensors.append(tensor)
        except Exception:
            fail += 1

        # Process batch
        if len(batch_tensors) >= BATCH_SIZE:
            _process_batch(model, device, batch_ids, batch_tensors, all_ids, all_embeddings)
            ok += len(batch_ids)
            batch_ids = []
            batch_tensors = []

            elapsed = time.time() - t0
            rate = ok / elapsed if elapsed > 0 else 0
            print(f"  ok={ok:,} fail={fail:,} | {rate:.1f}/sec | GPU={torch.cuda.memory_allocated()/1e9:.1f}GB", flush=True)

            # Checkpoint every 5K
            if ok % 5000 < BATCH_SIZE:
                _save_checkpoint(all_ids, all_embeddings)

    # Process remaining
    if batch_tensors:
        _process_batch(model, device, batch_ids, batch_tensors, all_ids, all_embeddings)
        ok += len(batch_ids)

    # Final save
    elapsed = time.time() - t0
    print(f"\nDone in {elapsed/60:.1f}min! ok={ok:,} fail={fail:,} rate={ok/elapsed:.1f}/sec")

    if all_embeddings:
        emb_array = np.stack(all_embeddings)
        np.save(OUTPUT_DIR / "embeddings.npy", emb_array)
        with open(OUTPUT_DIR / "ids.txt", "w") as f:
            for item_id in all_ids:
                f.write(f"{item_id}\n")
        print(f"Saved: {emb_array.shape} to {OUTPUT_DIR}/embeddings.npy")
    print("COMPLETED", flush=True)


def _process_batch(model, device, batch_ids, batch_tensors, all_ids, all_embeddings):
    batch_tensor = torch.stack(batch_tensors).to(device)
    with torch.no_grad(), torch.amp.autocast("cuda"):
        features = model.encode_image(batch_tensor)
        features = features / features.norm(dim=-1, keepdim=True)
    embs = features.cpu().numpy().astype(np.float32)
    for i, item_id in enumerate(batch_ids):
        all_ids.append(item_id)
        all_embeddings.append(embs[i])


def _save_checkpoint(ids, embeddings):
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with open(OUTPUT_DIR / "checkpoint_ids.txt", "w") as f:
        for item_id in ids:
            f.write(f"{item_id}\n")
    if embeddings:
        np.save(OUTPUT_DIR / "checkpoint_emb.npy", np.stack(embeddings))
    print(f"    [checkpoint: {len(ids):,}]", flush=True)


if __name__ == "__main__":
    main()
