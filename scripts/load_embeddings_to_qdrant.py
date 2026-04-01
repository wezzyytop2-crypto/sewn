#!/usr/bin/env python3
"""Load GPU-generated embeddings into Qdrant."""
import csv
import uuid
import sys
import time
from pathlib import Path
from collections import Counter

import numpy as np
from qdrant_client import QdrantClient, models

ROOT = Path(__file__).resolve().parent.parent
QDRANT_PATH = ROOT / "data" / "qdrant_db"
OUTPUT_DIR = ROOT / "data" / "gpu_output"
COLLECTION_NAME = "fashion_items"
EMBED_DIM = 768
BATCH_SIZE = 1000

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
    print("Loading embeddings...")
    embeddings = np.load(OUTPUT_DIR / "embeddings.npy")
    ids = open(OUTPUT_DIR / "ids.txt").read().strip().split("\n")
    print(f"Embeddings: {embeddings.shape}, IDs: {len(ids):,}")

    # Load metadata
    print("Loading metadata...")
    meta = {}
    with open(OUTPUT_DIR / "metadata.csv") as f:
        for row in csv.DictReader(f):
            meta[row["item_id"]] = row
    print(f"Metadata: {len(meta):,} entries")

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
    total = len(ids)
    uploaded = 0

    for bi in range(0, total, BATCH_SIZE):
        be = min(bi + BATCH_SIZE, total)
        points = []

        for i in range(bi, be):
            item_id = ids[i]
            m = meta.get(item_id, {})

            try:
                price = float(m.get("price", 0) or 0)
            except (ValueError, TypeError):
                price = 0.0

            vg = get_vector_group(m.get("name", ""), m.get("category_norm", "") or m.get("category", ""))

            payload = {
                "item_id": item_id,
                "product_id": m.get("product_id", ""),
                "image_url": m.get("image_url", ""),
                "name": m.get("name", ""),
                "brand": m.get("brand", ""),
                "category": m.get("category_norm", "") or m.get("category", ""),
                "vector_group": vg,
                "color": m.get("color", ""),
                "price": price,
                "currency": m.get("currency", ""),
                "url": m.get("url", ""),
                "source": m.get("source", ""),
                "gender": m.get("gender", ""),
            }

            points.append(models.PointStruct(
                id=make_uuid(item_id),
                vector=embeddings[i].tolist(),
                payload=payload,
            ))

        client.upsert(collection_name=COLLECTION_NAME, points=points)
        uploaded += len(points)

        if (bi // BATCH_SIZE) % 10 == 0:
            elapsed = time.time() - t0
            rate = uploaded / elapsed if elapsed > 0 else 0
            print(f"  [{uploaded:,}/{total:,}] {rate:.0f}/sec", flush=True)

    # Create indexes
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

    # Save model config
    cfg_path = QDRANT_PATH / "model_config.txt"
    with open(cfg_path, "w") as f:
        f.write("model=ViT-L-14\n")
        f.write("pretrained=openai\n")
        f.write(f"dim={EMBED_DIM}\n")

    elapsed = time.time() - t0
    info = client.get_collection(COLLECTION_NAME)
    print(f"\nDone in {elapsed/60:.1f}min!")
    print(f"  Points: {info.points_count:,}")
    print(f"  Model config: {cfg_path}")
    client.close()

if __name__ == "__main__":
    main()
