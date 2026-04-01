#!/usr/bin/env python3
"""Generate text-image pairs for CLIP fine-tuning from 30k Haiku labels."""
import json
import random
from pathlib import Path
from collections import defaultdict

random.seed(42)

DATA_DIR = Path("/home/fashion-search/data")
LABELS_FILE = DATA_DIR / "haiku_labels_all.json"
CROPS_DIR = DATA_DIR / "images_cropped"
OUTPUT_PAIRS = DATA_DIR / "finetune_pairs_v2.json"
OUTPUT_STATS = DATA_DIR / "finetune_stats_v2.json"


def make_text(label):
    """Build natural text description from label fields."""
    parts = []
    cut = label.get("cut", "")
    style = label.get("style", "")
    material = label.get("material_look", "")
    cat = label.get("category", label.get("sub_category", ""))
    pattern = label.get("pattern", "")
    length = label.get("length", "")

    # "oversized casual cotton hoodie"
    if cut: parts.append(cut.replace("_", " "))
    if style: parts.append(style.replace("_", " "))
    if material: parts.append(material.replace("_", " "))
    if cat: parts.append(cat.replace("_", " "))

    text = " ".join(parts)

    # "with striped pattern"
    if pattern and pattern != "solid":
        text += f", {pattern.replace('_', ' ')} pattern"

    # "ankle length"
    if length and length not in ("regular", "n/a"):
        text += f", {length.replace('_', ' ')} length"

    return text


def make_attribute_key(label):
    """Key for grouping similar items."""
    cat = label.get("category", label.get("sub_category", ""))
    cut = label.get("cut", "")
    return f"{cat}_{cut}"


def main():
    with open(LABELS_FILE) as f:
        labels = json.load(f)

    # Filter to items with crop files and useful labels
    valid = {}
    for pid, label in labels.items():
        crop = CROPS_DIR / f"{pid}.webp"
        if not crop.exists():
            continue
        cat = label.get("category", label.get("sub_category", ""))
        cut = label.get("cut", "")
        if not cat or not cut:
            continue
        valid[pid] = label

    print(f"Valid labeled items with crops: {len(valid):,}")

    # Generate text-image pairs (every labeled item = 1 pair)
    pairs = []
    for pid, label in valid.items():
        text = make_text(label)
        pairs.append({
            "pid": pid,
            "text": text,
        })

    print(f"Text-image pairs: {len(pairs):,}")

    # Generate hard negatives: items with same category but different cut
    # Group by category
    by_cat = defaultdict(list)
    for pid, label in valid.items():
        cat = label.get("category", label.get("sub_category", ""))
        by_cat[cat].append(pid)

    # For triplet loss: anchor, positive (same cat+cut), negative (same cat, different cut)
    by_key = defaultdict(list)
    for pid, label in valid.items():
        key = make_attribute_key(label)
        by_key[key].append(pid)

    triplets = []
    for key, pids in by_key.items():
        if len(pids) < 2:
            continue
        cat = key.split("_")[0]
        # Find negative keys: same category, different cut
        neg_keys = [k for k in by_key if k.startswith(cat + "_") and k != key and len(by_key[k]) >= 2]
        if not neg_keys:
            continue

        n_triplets = min(len(pids) * 3, 500)
        for _ in range(n_triplets):
            a, p = random.sample(pids, 2)
            neg_key = random.choice(neg_keys)
            n = random.choice(by_key[neg_key])
            triplets.append({
                "anchor": a,
                "positive": p,
                "negative": n,
                "anchor_text": make_text(valid[a]),
                "positive_text": make_text(valid[p]),
                "negative_text": make_text(valid[n]),
            })

    random.shuffle(triplets)
    print(f"Image-image triplets: {len(triplets):,}")

    # Save
    output = {
        "text_image_pairs": pairs,
        "triplets": triplets,
    }
    with open(OUTPUT_PAIRS, "w") as f:
        json.dump(output, f)

    stats = {
        "valid_items": len(valid),
        "text_image_pairs": len(pairs),
        "triplets": len(triplets),
        "categories": len(by_cat),
        "attribute_groups": len(by_key),
        "sample_texts": [make_text(valid[pid]) for pid in list(valid.keys())[:20]],
    }
    with open(OUTPUT_STATS, "w") as f:
        json.dump(stats, f, indent=2)

    print(f"\nSaved to {OUTPUT_PAIRS} ({OUTPUT_PAIRS.stat().st_size/1e6:.1f} MB)")
    print(f"\nSample texts:")
    for t in stats["sample_texts"][:10]:
        print(f"  {t}")


if __name__ == "__main__":
    main()
