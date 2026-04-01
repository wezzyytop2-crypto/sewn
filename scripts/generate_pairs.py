#!/usr/bin/env python3
"""
Generate training pairs for CLIP fine-tuning from categorized metadata + embeddings.

Steps:
1. Load embeddings + categorized CSV
2. Match embeddings to products by ID
3. Compute centroids per (sub_category, style) group
4. Assign style to products missing it (by nearest centroid)
5. Generate triplet pairs: anchor, positive (same style), negative (different style)
"""
import csv
import json
import random
import numpy as np
from pathlib import Path
from collections import defaultdict

random.seed(42)
np.random.seed(42)

# ── Paths ──
DATA_DIR = Path("/home/fashion-search/data")
EMBEDDINGS_FILE = DATA_DIR / "gpu_output" / "embeddings.npy"
IDS_FILE = DATA_DIR / "gpu_output" / "ids.txt"
CSV_FILE = DATA_DIR / "legal_items_clean_final.csv"
OUTPUT_PAIRS = DATA_DIR / "finetune_pairs.json"
OUTPUT_STATS = DATA_DIR / "finetune_stats.json"

# ── Config ──
MIN_GROUP_SIZE = 10       # minimum items per style group to form pairs
MAX_PAIRS_PER_GROUP = 200 # cap pairs per group to avoid imbalance
NEGATIVE_RATIO = 3        # negatives per positive pair


def load_embeddings():
    """Load embeddings and IDs."""
    print("Loading embeddings...")
    emb = np.load(EMBEDDINGS_FILE)
    with open(IDS_FILE) as f:
        ids = [line.strip() for line in f if line.strip()]
    print(f"  {emb.shape[0]:,} embeddings, dim={emb.shape[1]}")
    return emb, ids


def load_products():
    """Load categorized products into dict by product_id."""
    print("Loading products...")
    products = {}
    with open(CSV_FILE) as f:
        for row in csv.DictReader(f):
            pid = row.get("product_id", "").strip()
            if pid:
                products[pid] = row
    print(f"  {len(products):,} products")
    return products


def match_embeddings_to_products(emb, emb_ids, products):
    """Match embedding IDs to product IDs. Returns aligned arrays."""
    print("Matching embeddings to products...")

    # Embedding IDs are like 'acoldwall_14915948970309__0'
    # Product IDs might be different format - check overlap
    emb_id_set = set(emb_ids)
    prod_id_set = set(products.keys())

    # Try direct match first
    direct_match = emb_id_set & prod_id_set
    print(f"  Direct match: {len(direct_match):,}")

    if len(direct_match) < 1000:
        # Try matching by stripping suffix (__0, __1 etc)
        emb_base = {}
        for eid in emb_ids:
            base = eid.rsplit("__", 1)[0] if "__" in eid else eid
            emb_base[eid] = base

        base_match = 0
        for eid, base in emb_base.items():
            if base in prod_id_set:
                base_match += 1
        print(f"  Base match (strip __N): {base_match:,}")

        if base_match > len(direct_match):
            # Use base matching
            matched_indices = []
            matched_pids = []
            for i, eid in enumerate(emb_ids):
                base = emb_base[eid]
                if base in products:
                    matched_indices.append(i)
                    matched_pids.append(base)
            return emb[matched_indices], matched_pids

    # Direct matching
    matched_indices = []
    matched_pids = []
    for i, eid in enumerate(emb_ids):
        if eid in products:
            matched_indices.append(i)
            matched_pids.append(eid)

    print(f"  Matched: {len(matched_indices):,}")
    return emb[matched_indices], matched_pids


def compute_centroids(emb, pids, products):
    """Compute centroid embedding per (sub_category, style) group."""
    print("Computing centroids...")

    groups = defaultdict(list)  # (sub, style) -> [embedding_indices]

    for i, pid in enumerate(pids):
        p = products[pid]
        sub = p.get("sub_category", "").strip()
        style = p.get("style", "").strip()
        if sub and style:
            groups[(sub, style)].append(i)

    centroids = {}
    for (sub, style), indices in groups.items():
        if len(indices) >= MIN_GROUP_SIZE:
            centroid = emb[indices].mean(axis=0)
            centroid = centroid / np.linalg.norm(centroid)  # L2 normalize
            centroids[(sub, style)] = centroid

    print(f"  {len(centroids)} style groups with >= {MIN_GROUP_SIZE} items")
    return centroids, groups


def assign_missing_styles(emb, pids, products, centroids):
    """For products without style, assign by nearest centroid."""
    print("Assigning styles to products without one...")

    centroid_keys = list(centroids.keys())
    centroid_matrix = np.array([centroids[k] for k in centroid_keys])

    assigned = 0
    for i, pid in enumerate(pids):
        p = products[pid]
        sub = p.get("sub_category", "").strip()
        style = p.get("style", "").strip()

        if sub and not style:
            # Find centroids with same sub_category
            matching = [(j, k) for j, k in enumerate(centroid_keys) if k[0] == sub]
            if not matching:
                continue

            vec = emb[i]
            vec = vec / np.linalg.norm(vec)

            best_sim = -1
            best_style = ""
            for j, (s, st) in matching:
                sim = np.dot(vec, centroid_matrix[j])
                if sim > best_sim:
                    best_sim = sim
                    best_style = st

            if best_style and best_sim > 0.3:  # confidence threshold
                products[pid]["style"] = best_style
                assigned += 1

    print(f"  Assigned style to {assigned:,} products")
    return assigned


def generate_pairs(emb, pids, products):
    """Generate positive and negative pairs for triplet training."""
    print("Generating training pairs...")

    # Group by (sub_category, style)
    groups = defaultdict(list)
    for i, pid in enumerate(pids):
        p = products[pid]
        sub = p.get("sub_category", "").strip()
        style = p.get("style", "").strip()
        if sub and style:
            groups[(sub, style)].append(i)

    # Filter small groups
    valid_groups = {k: v for k, v in groups.items() if len(v) >= MIN_GROUP_SIZE}
    print(f"  Valid groups: {len(valid_groups)}")

    # Generate pairs
    pairs = []
    group_keys = list(valid_groups.keys())

    for key, indices in valid_groups.items():
        sub, style = key

        # Positive pairs: same group
        n_pos = min(MAX_PAIRS_PER_GROUP, len(indices) * 2)
        for _ in range(n_pos):
            if len(indices) < 2:
                break
            a, p = random.sample(indices, 2)
            anchor_pid = pids[a]
            pos_pid = pids[p]

            # Find negative: same sub_category but different style
            neg_keys = [k for k in group_keys if k[0] == sub and k[1] != style]
            if not neg_keys:
                # Fallback: different sub_category entirely
                neg_keys = [k for k in group_keys if k[0] != sub]
            if not neg_keys:
                continue

            for _ in range(NEGATIVE_RATIO):
                neg_key = random.choice(neg_keys)
                neg_idx = random.choice(valid_groups[neg_key])
                neg_pid = pids[neg_idx]

                pairs.append({
                    "anchor": anchor_pid,
                    "positive": pos_pid,
                    "negative": neg_pid,
                    "anchor_style": f"{sub}/{style}",
                    "negative_style": f"{neg_key[0]}/{neg_key[1]}",
                })

    random.shuffle(pairs)
    print(f"  Generated {len(pairs):,} triplets")
    return pairs, valid_groups


def main():
    emb, emb_ids = load_embeddings()
    products = load_products()
    emb_matched, pids = match_embeddings_to_products(emb, emb_ids, products)

    centroids, initial_groups = compute_centroids(emb_matched, pids, products)
    assigned = assign_missing_styles(emb_matched, pids, products, centroids)

    pairs, final_groups = generate_pairs(emb_matched, pids, products)

    # Save pairs
    print(f"\nSaving {len(pairs):,} pairs to {OUTPUT_PAIRS}...")
    with open(OUTPUT_PAIRS, "w") as f:
        json.dump(pairs, f)

    # Stats
    stats = {
        "total_embeddings": len(emb_ids),
        "matched_to_products": len(pids),
        "styles_assigned_by_centroid": assigned,
        "valid_style_groups": len(final_groups),
        "total_triplets": len(pairs),
        "top_groups": sorted(
            [(f"{k[0]}/{k[1]}", len(v)) for k, v in final_groups.items()],
            key=lambda x: -x[1]
        )[:30],
    }

    with open(OUTPUT_STATS, "w") as f:
        json.dump(stats, f, indent=2)

    print(f"\n{'='*50}")
    print(f"DONE")
    print(f"  Matched embeddings: {len(pids):,}")
    print(f"  Styles assigned by centroid: {assigned:,}")
    print(f"  Style groups: {len(final_groups)}")
    print(f"  Triplets generated: {len(pairs):,}")
    print(f"\n  Top 10 groups:")
    for name, count in stats["top_groups"][:10]:
        print(f"    {count:>6}  {name}")
    print(f"\n  Output: {OUTPUT_PAIRS}")
    print(f"{'='*50}")


if __name__ == "__main__":
    main()
