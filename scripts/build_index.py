"""Generate CLIP embeddings for all dataset images and build a FAISS index."""

import sys
from pathlib import Path

import faiss
import numpy as np
import open_clip
import pandas as pd
import torch
from PIL import Image

METADATA_PATH = Path("data/metadata.csv")
EMBEDDINGS_PATH = Path("data/embeddings.npy")
INDEX_PATH = Path("data/faiss.index")

MODEL_NAME = "ViT-B-32"
PRETRAINED = "laion2b_s34b_b79k"
BATCH_SIZE = 64


def load_model() -> tuple:
    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"Loading OpenCLIP model ({MODEL_NAME}) on {device}...")
    model, _, preprocess = open_clip.create_model_and_transforms(
        MODEL_NAME, pretrained=PRETRAINED, device=device
    )
    model.eval()
    return model, preprocess, device


def compute_embeddings(
    model, preprocess, device: str, image_paths: list[str]
) -> np.ndarray:
    all_embeddings: list[np.ndarray] = []
    total = len(image_paths)
    skipped = 0

    for start in range(0, total, BATCH_SIZE):
        batch_paths = image_paths[start : start + BATCH_SIZE]
        images = []
        valid_indices = []

        for i, p in enumerate(batch_paths):
            try:
                img = Image.open(p).convert("RGB")
                images.append(preprocess(img))
                valid_indices.append(start + i)
            except Exception as e:
                print(f"  Skipping {p}: {e}")
                skipped += 1

        if not images:
            # Fill with zeros for skipped images
            all_embeddings.append(
                np.zeros((len(batch_paths), 512), dtype=np.float32)
            )
            continue

        batch_tensor = torch.stack(images).to(device)
        with torch.no_grad():
            features = model.encode_image(batch_tensor)
            features = features / features.norm(dim=-1, keepdim=True)

        batch_emb = np.zeros((len(batch_paths), features.shape[1]), dtype=np.float32)
        for idx_in_valid, global_idx in enumerate(valid_indices):
            local_idx = global_idx - start
            batch_emb[local_idx] = features[idx_in_valid].cpu().numpy()

        all_embeddings.append(batch_emb)
        processed = min(start + BATCH_SIZE, total)
        print(f"  Processed {processed}/{total} images...")

    if skipped:
        print(f"  Skipped {skipped} unreadable images total.")

    return np.vstack(all_embeddings)


def build_faiss_index(embeddings: np.ndarray) -> faiss.Index:
    dim = embeddings.shape[1]
    index = faiss.IndexFlatIP(dim)  # inner product (cosine on normalized vectors)
    index.add(embeddings)
    return index


def main() -> None:
    if not METADATA_PATH.exists():
        print(f"Metadata not found at {METADATA_PATH}. Run prepare_dataset.py first.")
        sys.exit(1)

    df = pd.read_csv(METADATA_PATH)
    image_paths = df["image_path"].tolist()
    print(f"Found {len(image_paths)} images in metadata.")

    model, preprocess, device = load_model()

    print("Computing embeddings...")
    embeddings = compute_embeddings(model, preprocess, device, image_paths)

    EMBEDDINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    np.save(EMBEDDINGS_PATH, embeddings)
    print(f"Embeddings saved to {EMBEDDINGS_PATH} (shape: {embeddings.shape})")

    print("Building FAISS index...")
    index = build_faiss_index(embeddings)
    faiss.write_index(index, str(INDEX_PATH))
    print(f"FAISS index saved to {INDEX_PATH} ({index.ntotal} vectors)")


if __name__ == "__main__":
    main()
