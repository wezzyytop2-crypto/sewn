#!/usr/bin/env python3
"""
CLI labeling tool with image viewer.
Opens images in default viewer, labels via keyboard.
"""

import sqlite3
import pandas as pd
import json
import subprocess
import random
from pathlib import Path
from datetime import datetime
import sys

DATA_DIR = Path("/home/fashion-search/data")
DB_PATH = DATA_DIR / "catalog.db"
IMAGES_CACHE = DATA_DIR / "images_cache"
LABELS_CSV = DATA_DIR / "clip_labels.csv"
LABELS_JSON = DATA_DIR / "clip_labels.json"

CANDIDATES_PER_QUERY = 10


def load_products_with_images():
    conn = sqlite3.connect(str(DB_PATH))
    df = pd.read_sql_query("""
        SELECT id, name, brand, color, category
        FROM products WHERE id IS NOT NULL
    """, conn)

    cached_ids = {f.stem.replace("__0", "") for f in IMAGES_CACHE.glob("*__0.jpg")}
    return df[df['id'].isin(cached_ids)]


def get_image_path(pid):
    return IMAGES_CACHE / f"{pid}__0.jpg"


def load_labels():
    if LABELS_CSV.exists():
        return pd.read_csv(LABELS_CSV)
    return pd.DataFrame(columns=['query_product_id', 'matched_product_id', 'label', 'timestamp'])


def save_label(query_id, matched_id, label):
    df = load_labels()
    new_row = pd.DataFrame([{
        'query_product_id': query_id,
        'matched_product_id': matched_id,
        'label': label,
        'timestamp': datetime.now().isoformat()
    }])
    df = pd.concat([df, new_row], ignore_index=True)
    df.to_csv(LABELS_CSV, index=False)


def open_image(path):
    """Open image with system viewer."""
    try:
        if sys.platform == 'darwin':
            subprocess.run(['open', str(path)], check=True)
        elif sys.platform == 'linux':
            subprocess.run(['xdg-open', str(path)], check=True, stderr=subprocess.DEVNULL)
        else:
            subprocess.run(['start', str(path)], shell=True)
    except:
        print(f"  Image: {path}")


def create_comparison_image(query_path, candidate_paths, output_path):
    """Create side-by-side comparison image."""
    try:
        from PIL import Image

        images = []
        # Query image (larger)
        if query_path.exists():
            img = Image.open(query_path)
            img.thumbnail((300, 300))
            images.append(('QUERY', img))

        # Candidate images
        for i, cp in enumerate(candidate_paths):
            if cp.exists():
                img = Image.open(cp)
                img.thumbnail((150, 150))
                images.append((str(i+1), img))

        if not images:
            return False

        # Create combined image
        total_width = sum(img.width for _, img in images) + len(images) * 10
        max_height = max(img.height for _, img in images) + 30

        combined = Image.new('RGB', (total_width, max_height), 'white')

        x = 0
        for label, img in images:
            combined.paste(img, (x, 25))
            x += img.width + 10

        combined.save(output_path)
        return True
    except ImportError:
        return False


def main():
    print("CLIP Training Data Labeling (CLI)")
    print("=" * 40)

    products = load_products_with_images()
    print(f"Loaded {len(products)} products with images")

    labels = load_labels()
    labeled_pairs = set(zip(labels['query_product_id'], labels['matched_product_id']))
    print(f"Already labeled: {len(labels)} pairs\n")

    query_idx = 0
    products_list = products.sample(frac=1).reset_index(drop=True)  # Shuffle

    while query_idx < len(products_list):
        query = products_list.iloc[query_idx]
        query_id = query['id']
        query_img = get_image_path(query_id)

        print(f"\n{'='*50}")
        print(f"QUERY #{query_idx + 1}: {query['brand']} - {query['name']}")
        print(f"Category: {query['category']}, Color: {query['color']}")

        # Get random candidates
        candidates = products[products['id'] != query_id].sample(CANDIDATES_PER_QUERY)

        print("\nCANDIDATES:")
        for i, (_, c) in enumerate(candidates.iterrows()):
            status = "[DONE]" if (query_id, c['id']) in labeled_pairs else ""
            print(f"  {i+1}. {c['brand']} - {c['name'][:40]} {status}")

        # Create comparison image
        tmp_img = Path("/tmp/clip_compare.jpg")
        cand_paths = [get_image_path(c['id']) for _, c in candidates.iterrows()]

        if create_comparison_image(query_img, cand_paths, tmp_img):
            open_image(tmp_img)
        else:
            print("\n(Install PIL for combined image view)")
            open_image(query_img)

        print("\nCommands:")
        print("  g<num>  - Mark as GOOD (e.g., 'g1' for candidate 1)")
        print("  b<num>  - Mark as BAD")
        print("  gall    - Mark ALL as GOOD")
        print("  ball    - Mark ALL as BAD")
        print("  s       - Skip this query")
        print("  q       - Quit")

        while True:
            cmd = input("\n> ").strip().lower()

            if cmd == 'q':
                print(f"\nSaved {len(load_labels())} labels to {LABELS_CSV}")
                return

            if cmd == 's':
                query_idx += 1
                break

            if cmd == 'gall':
                for _, c in candidates.iterrows():
                    if (query_id, c['id']) not in labeled_pairs:
                        save_label(query_id, c['id'], 'good')
                        labeled_pairs.add((query_id, c['id']))
                print("Marked all as GOOD")
                query_idx += 1
                break

            if cmd == 'ball':
                for _, c in candidates.iterrows():
                    if (query_id, c['id']) not in labeled_pairs:
                        save_label(query_id, c['id'], 'bad')
                        labeled_pairs.add((query_id, c['id']))
                print("Marked all as BAD")
                query_idx += 1
                break

            if cmd.startswith('g') or cmd.startswith('b'):
                try:
                    idx = int(cmd[1:]) - 1
                    if 0 <= idx < len(candidates):
                        cand = candidates.iloc[idx]
                        label = 'good' if cmd[0] == 'g' else 'bad'
                        save_label(query_id, cand['id'], label)
                        labeled_pairs.add((query_id, cand['id']))
                        print(f"  Marked #{idx+1} as {label.upper()}")
                    else:
                        print("Invalid candidate number")
                except ValueError:
                    print("Invalid command")


if __name__ == "__main__":
    main()
