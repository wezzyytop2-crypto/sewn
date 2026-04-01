#!/usr/bin/env python3
"""
Train MLP style classifiers on Haiku labels using CLIP embeddings,
then predict labels for all 332k crops.

Steps:
1. Extract CLIP ViT-L-14 embeddings for all labeled crops (3k)
2. Train MLPs: cut, style, pattern, material_look, length
3. Extract embeddings for all 332k crops (batched)
4. Predict labels for all crops
5. Save full label dataset
"""
import json, os, time, sys
import numpy as np
import torch
import open_clip
from PIL import Image
from torch.utils.data import DataLoader, Dataset
from sklearn.preprocessing import LabelEncoder
from sklearn.neural_network import MLPClassifier
from sklearn.metrics import classification_report
import pickle

LABELS_PATH  = "/home/fashion-search/data/haiku_labels_all.json"
CROPS_DIR    = "/home/fashion-search/data/images_cropped"
EMB_CACHE    = "/home/fashion-search/data/clip_embeddings_labeled.npz"
ALL_EMB_DIR  = "/home/fashion-search/data/clip_embeddings_all"
MLP_DIR      = "/home/fashion-search/data/mlp_models"
OUTPUT       = "/home/fashion-search/data/all_labels_v6.json"
CHECKPOINT   = "/home/fashion-search/data/all_labels_v6_checkpoint.json"

BATCH_SIZE   = 256
DEVICE       = "cuda" if torch.cuda.is_available() else "cpu"
MODEL_NAME   = "ViT-L-14"
PRETRAINED   = "openai"

TARGETS = ["cut", "style", "length"]           # available in all 3k
TARGETS_NEW = ["pattern", "material_look"]     # only in 900 new labels

os.makedirs(MLP_DIR, exist_ok=True)
os.makedirs(ALL_EMB_DIR, exist_ok=True)


# ── CLIP setup ────────────────────────────────────────────────────────────────

def load_clip():
    print(f"Loading CLIP {MODEL_NAME} on {DEVICE}...")
    model, _, preprocess = open_clip.create_model_and_transforms(MODEL_NAME, pretrained=PRETRAINED)
    model = model.eval().to(DEVICE)
    return model, preprocess


class CropDataset(Dataset):
    def __init__(self, pids, preprocess):
        self.pids = pids
        self.preprocess = preprocess

    def __len__(self):
        return len(self.pids)

    def __getitem__(self, i):
        pid = self.pids[i]
        path = os.path.join(CROPS_DIR, pid + ".webp")
        try:
            img = Image.open(path).convert("RGB")
            return self.preprocess(img), pid
        except:
            return torch.zeros(3, 224, 224), pid


@torch.no_grad()
def extract_embeddings(model, preprocess, pids, desc=""):
    ds = CropDataset(pids, preprocess)
    loader = DataLoader(ds, batch_size=BATCH_SIZE, num_workers=4, pin_memory=True)
    embeddings = {}
    t0 = time.time()
    done = 0
    for imgs, batch_pids in loader:
        imgs = imgs.to(DEVICE)
        feats = model.encode_image(imgs)
        feats = feats / feats.norm(dim=-1, keepdim=True)  # L2 normalize
        feats = feats.cpu().float().numpy()
        for pid, emb in zip(batch_pids, feats):
            embeddings[pid] = emb
        done += len(batch_pids)
        if done % 5000 == 0:
            el = time.time() - t0
            rate = done / el
            print(f"  {desc} [{done:,}] {rate:.0f}/s")
    return embeddings


# ── MLP training ──────────────────────────────────────────────────────────────

def train_mlp(X, y_raw, field_name, min_samples=20):
    le = LabelEncoder()
    y = le.fit_transform(y_raw)

    # Filter classes with too few samples
    counts = np.bincount(y)
    valid = np.where(counts >= min_samples)[0]
    if len(valid) < 2:
        print(f"  {field_name}: not enough classes, skip")
        return None, None

    mask = np.isin(y, valid)
    X_f, y_f = X[mask], y[mask]

    # Remap labels to 0..N
    le2 = LabelEncoder()
    y_f = le2.fit_transform(le.inverse_transform(y_f))

    clf = MLPClassifier(
        hidden_layer_sizes=(512, 256),
        activation="relu",
        max_iter=200,
        random_state=42,
        early_stopping=True,
        validation_fraction=0.1,
        verbose=False,
    )
    clf.fit(X_f, y_f)

    # Quick eval
    preds = clf.predict(X_f)
    acc = (preds == y_f).mean()
    print(f"  {field_name}: acc={acc:.3f}, classes={le2.classes_.tolist()}")

    return clf, le2


# ── Predict all crops ─────────────────────────────────────────────────────────

def predict_batch(models, pids, embeddings):
    results = {}
    for pid in pids:
        if pid not in embeddings:
            continue
        emb = embeddings[pid].reshape(1, -1)
        row = {}
        for field, (clf, le) in models.items():
            if clf is None:
                continue
            pred_idx = clf.predict(emb)[0]
            proba = clf.predict_proba(emb)[0]
            row[field] = le.classes_[pred_idx]
            row[f"{field}_conf"] = round(float(proba.max()), 3)
        results[pid] = row
    return results


def main():
    # ── 1. Load labels ────────────────────────────────────────────────────────
    print("Loading labels...")
    with open(LABELS_PATH) as f:
        labels = json.load(f)
    print(f"  {len(labels):,} labeled crops")

    # ── 2. Load embeddings from pre-computed file ─────────────────────────────
    ALL_EMB_FILE = "/home/fashion-search/data/clip_embeddings_finetuned.npz"
    print(f"Loading pre-computed embeddings from {ALL_EMB_FILE}...")
    data = np.load(ALL_EMB_FILE, allow_pickle=True)
    all_emb_dict = {str(pid): emb for pid, emb in zip(data["pids"], data["embs"])}
    print(f"  Loaded {len(all_emb_dict):,} embeddings")

    labeled_pids = [p for p in labels if p in all_emb_dict]
    labeled_embs = {p: all_emb_dict[p] for p in labeled_pids}
    print(f"  {len(labeled_pids):,} labeled crops have embeddings")

    # ── 3. Train MLPs ─────────────────────────────────────────────────────────
    print("\nTraining MLPs...")
    pids_arr = np.array([p for p in labeled_pids if p in labeled_embs])
    X = np.array([labeled_embs[p] for p in pids_arr])

    models = {}
    for field in TARGETS:
        y_raw = [labels[p].get(field, "") for p in pids_arr]
        valid = [(i, v) for i, v in enumerate(y_raw) if v]
        if not valid:
            continue
        idx, vals = zip(*valid)
        clf, le = train_mlp(X[list(idx)], list(vals), field)
        models[field] = (clf, le)
        if clf:
            with open(os.path.join(MLP_DIR, f"mlp_{field}.pkl"), "wb") as f:
                pickle.dump((clf, le), f)

    # pattern/material only from 900 new labels
    for field in TARGETS_NEW:
        y_raw = [labels[p].get(field, "") for p in pids_arr]
        valid = [(i, v) for i, v in enumerate(y_raw) if v]
        if len(valid) < 100:
            print(f"  {field}: only {len(valid)} samples, skip")
            continue
        idx, vals = zip(*valid)
        clf, le = train_mlp(X[list(idx)], list(vals), field)
        models[field] = (clf, le)
        if clf:
            with open(os.path.join(MLP_DIR, f"mlp_{field}.pkl"), "wb") as f:
                pickle.dump((clf, le), f)

    print(f"\nTrained {len(models)} MLPs: {list(models.keys())}")

    # ── 4. Predict for ALL crops using pre-computed embeddings ────────────────
    print(f"\nPredicting for all {len(all_emb_dict):,} crops...")

    # Load checkpoint
    done_labels = {}
    if os.path.exists(CHECKPOINT):
        with open(CHECKPOINT) as f:
            done_labels = json.load(f)
        print(f"Checkpoint: {len(done_labels):,} already predicted")

    remaining = [p for p in all_emb_dict if p not in done_labels]
    print(f"To predict: {len(remaining):,}")

    if not remaining:
        print("All done!")
        with open(OUTPUT, "w") as f:
            json.dump(done_labels, f)
        return

    t0 = time.time()
    CHUNK = 50000
    for chunk_start in range(0, len(remaining), CHUNK):
        chunk = remaining[chunk_start:chunk_start + CHUNK]
        preds = predict_batch(models, chunk, all_emb_dict)
        done_labels.update(preds)

        with open(CHECKPOINT, "w") as f:
            json.dump(done_labels, f)

        el = time.time() - t0
        total = len(all_emb_dict)
        rate = len(done_labels) / el if el > 0 else 0
        eta = (total - len(done_labels)) / rate / 60 if rate > 0 else 0
        print(f"  [{len(done_labels):,}/{total:,}] {rate:.0f}/s eta={eta:.0f}min")

    # Final save
    with open(OUTPUT, "w") as f:
        json.dump(done_labels, f)
    print(f"\nDone! {len(done_labels):,} crops labeled → {OUTPUT}")

    # Stats
    from collections import Counter
    cut_dist = Counter(v.get("cut","?") for v in done_labels.values())
    style_dist = Counter(v.get("style","?") for v in done_labels.values())
    print("\nTop cuts:", cut_dist.most_common(8))
    print("Top styles:", style_dist.most_common(8))


if __name__ == "__main__":
    main()
