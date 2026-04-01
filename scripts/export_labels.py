#!/usr/bin/env python3
"""
Export labels to formats suitable for CLIP fine-tuning.
"""

import pandas as pd
import json
from pathlib import Path

DATA_DIR = Path("/home/fashion-search/data")
LABELS_CSV = DATA_DIR / "clip_labels.csv"
IMAGES_CACHE = DATA_DIR / "images_cache"


def export_contrastive_pairs():
    """
    Export for contrastive learning (positive/negative pairs).
    Format: anchor_image, positive_image, negative_image
    """
    df = pd.read_csv(LABELS_CSV)

    good = df[df['label'] == 'good']
    bad = df[df['label'] == 'bad']

    triplets = []
    for _, g in good.iterrows():
        query_id = g['query_product_id']
        pos_id = g['matched_product_id']

        # Find a negative for same query
        negatives = bad[bad['query_product_id'] == query_id]
        if len(negatives) > 0:
            neg = negatives.sample(1).iloc[0]
            triplets.append({
                'anchor': str(IMAGES_CACHE / f"{query_id}__0.jpg"),
                'positive': str(IMAGES_CACHE / f"{pos_id}__0.jpg"),
                'negative': str(IMAGES_CACHE / f"{neg['matched_product_id']}__0.jpg")
            })

    output = DATA_DIR / "clip_triplets.json"
    with open(output, 'w') as f:
        json.dump(triplets, f, indent=2)

    print(f"Exported {len(triplets)} triplets to {output}")
    return triplets


def export_binary_pairs():
    """
    Export as binary pairs with labels.
    Format: image1, image2, label (0/1)
    """
    df = pd.read_csv(LABELS_CSV)

    pairs = []
    for _, row in df.iterrows():
        pairs.append({
            'image1': str(IMAGES_CACHE / f"{row['query_product_id']}__0.jpg"),
            'image2': str(IMAGES_CACHE / f"{row['matched_product_id']}__0.jpg"),
            'label': 1 if row['label'] == 'good' else 0
        })

    output = DATA_DIR / "clip_pairs.json"
    with open(output, 'w') as f:
        json.dump(pairs, f, indent=2)

    print(f"Exported {len(pairs)} pairs to {output}")
    return pairs


def stats():
    """Show labeling statistics."""
    if not LABELS_CSV.exists():
        print("No labels found yet")
        return

    df = pd.read_csv(LABELS_CSV)
    print(f"Total labels: {len(df)}")
    print(f"Good matches: {len(df[df['label'] == 'good'])}")
    print(f"Bad matches: {len(df[df['label'] == 'bad'])}")
    print(f"Unique queries: {df['query_product_id'].nunique()}")


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == 'stats':
        stats()
    else:
        stats()
        print()
        export_binary_pairs()
        export_contrastive_pairs()
