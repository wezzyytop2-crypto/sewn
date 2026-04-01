#!/usr/bin/env python3
"""Load fine-tuned CLIP embeddings + MLP labels + CSV metadata into Qdrant."""
import csv
import json
import uuid
import time
from pathlib import Path

import numpy as np
from qdrant_client import QdrantClient, models

ROOT = Path(__file__).resolve().parent.parent
QDRANT_PATH = ROOT / "data" / "qdrant_db"
COLLECTION_NAME = "fashion_items"
EMBED_DIM = 768
BATCH_SIZE = 1000

# Data sources
EMBEDDINGS_FILE = ROOT / "data" / "clip_embeddings_finetuned.npz"
CSV_FILE = ROOT / "data" / "legal_items_clean_final.csv"
MLP_LABELS_FILE = ROOT / "data" / "all_labels_v6.json"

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
}


def get_vector_group(name, category):
    text = f"{name} {category}".lower()
    for group, keywords in VECTOR_GROUP_KEYWORDS.items():
        for kw in keywords:
            if kw in text:
                return group
    return ""


def make_uuid(item_id):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, item_id))


def main():
    # Load embeddings
    print("Loading fine-tuned embeddings...")
    data = np.load(EMBEDDINGS_FILE, allow_pickle=True)
    pids = data["pids"]
    embs = data["embs"]
    pid_to_idx = {str(pid): i for i, pid in enumerate(pids)}
    print(f"  {len(pids):,} embeddings ({embs.shape[1]}-dim)")

    # Load CSV metadata
    print("Loading CSV metadata...")
    csv_meta = {}
    with open(CSV_FILE) as f:
        for row in csv.DictReader(f):
            pid = row.get("product_id", "").strip()
            if pid:
                csv_meta[pid] = row
    print(f"  {len(csv_meta):,} products from CSV")

    # Load MLP labels
    print("Loading MLP v6 labels...")
    with open(MLP_LABELS_FILE) as f:
        mlp_labels = json.load(f)
    print(f"  {len(mlp_labels):,} MLP predictions")

    # Init Qdrant
    print(f"Initializing Qdrant at {QDRANT_PATH}...")
    client = QdrantClient(path=str(QDRANT_PATH))

    try:
        client.delete_collection(COLLECTION_NAME)
        print("  Deleted old collection.")
    except Exception:
        pass

    client.create_collection(
        collection_name=COLLECTION_NAME,
        vectors_config=models.VectorParams(
            size=EMBED_DIM,
            distance=models.Distance.COSINE,
        ),
        hnsw_config=models.HnswConfigDiff(m=16, ef_construct=256, full_scan_threshold=10000),
        optimizers_config=models.OptimizersConfigDiff(indexing_threshold=20000),
    )
    print(f"  Created collection (dim={EMBED_DIM})")

    # Upload in batches
    t0 = time.time()
    total = len(pids)
    uploaded = 0
    skipped = 0

    for bi in range(0, total, BATCH_SIZE):
        be = min(bi + BATCH_SIZE, total)
        points = []

        for i in range(bi, be):
            pid = str(pids[i])
            m = csv_meta.get(pid, {})
            ml = mlp_labels.get(pid, {})

            if not m:
                skipped += 1
                continue

            try:
                price = float(m.get("price", 0) or 0)
            except (ValueError, TypeError):
                price = 0.0

            cat_norm = m.get("category_norm", "") or m.get("category", "")
            name = m.get("name", "")
            vg = get_vector_group(name, cat_norm)

            payload = {
                "item_id": pid,
                "product_id": m.get("product_id", ""),
                "image_url": m.get("image_url", ""),
                "name": name,
                "brand": m.get("brand", ""),
                "category": m.get("sub_category", "") or cat_norm,
                "vector_group": vg,
                "color": m.get("color_norm", "") or m.get("color", ""),
                "price": price,
                "currency": m.get("currency", ""),
                "url": m.get("url", ""),
                "source": m.get("source", ""),
                "gender": m.get("gender", ""),
                # MLP predictions
                "cut": ml.get("cut", ""),
                "style": ml.get("style", ""),
                "length": ml.get("length", ""),
                "pattern": ml.get("pattern", ""),
                "material_look": ml.get("material_look", ""),
                "cut_conf": ml.get("cut_conf", 0),
                "style_conf": ml.get("style_conf", 0),
            }

            points.append(models.PointStruct(
                id=make_uuid(pid),
                vector=embs[i].tolist(),
                payload=payload,
            ))

        if points:
            client.upsert(collection_name=COLLECTION_NAME, points=points)
        uploaded += len(points)

        if (bi // BATCH_SIZE) % 20 == 0:
            elapsed = time.time() - t0
            rate = uploaded / elapsed if elapsed > 0 else 0
            print(f"  [{uploaded:,}/{total:,}] {rate:.0f}/sec", flush=True)

    # Create indexes
    print("Creating payload indexes...")
    for field in ["vector_group", "category", "brand", "source", "gender", "color",
                  "cut", "style", "length", "pattern", "material_look"]:
        try:
            client.create_payload_index(
                collection_name=COLLECTION_NAME,
                field_name=field,
                field_schema=models.PayloadSchemaType.KEYWORD,
            )
        except Exception:
            pass

    for field in ["price", "cut_conf", "style_conf"]:
        try:
            client.create_payload_index(
                collection_name=COLLECTION_NAME,
                field_name=field,
                field_schema=models.PayloadSchemaType.FLOAT,
            )
        except Exception:
            pass

    # Save model config pointing to fine-tuned checkpoint
    cfg_path = QDRANT_PATH / "model_config.txt"
    with open(cfg_path, "w") as f:
        f.write("model=ViT-L-14\n")
        f.write("pretrained=openai\n")
        f.write(f"dim={EMBED_DIM}\n")
        f.write(f"checkpoint={ROOT / 'data' / 'best_model_finetuned.pt'}\n")

    elapsed = time.time() - t0
    info = client.get_collection(COLLECTION_NAME)
    print(f"\nDone in {elapsed/60:.1f}min!")
    print(f"  Points: {info.points_count:,}")
    print(f"  Skipped (no CSV meta): {skipped:,}")
    print(f"  Model config: {cfg_path}")
    client.close()


if __name__ == "__main__":
    main()
