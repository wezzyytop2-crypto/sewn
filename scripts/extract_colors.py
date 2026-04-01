#!/usr/bin/env python3
"""Extract dominant colors from cropped clothing images via K-means on pixels."""
import json, os, sys, time
import numpy as np
from PIL import Image
from concurrent.futures import ProcessPoolExecutor, as_completed
from collections import Counter

CROPS_DIR = "/home/fashion-search/data/images_cropped"
OUTPUT = "/home/fashion-search/data/crop_colors.json"
CHECKPOINT = "/home/fashion-search/data/crop_colors_checkpoint.json"
WORKERS = 8
K = 3  # number of dominant colors to extract
CHECKPOINT_EVERY = 5000

# Named color mapping: RGB → name
# Each entry: (name, R, G, B)
NAMED_COLORS = [
    ("black",      10,  10,  10),
    ("white",     245, 245, 245),
    ("grey",      128, 128, 128),
    ("light_grey",200, 200, 200),
    ("dark_grey",  64,  64,  64),
    ("red",       200,  30,  30),
    ("dark_red",  120,  10,  10),
    ("pink",      230, 130, 150),
    ("hot_pink",  255,  20, 147),
    ("orange",    230, 110,  30),
    ("yellow",    230, 200,  30),
    ("beige",     220, 200, 170),
    ("cream",     240, 230, 200),
    ("brown",     120,  70,  30),
    ("tan",       180, 140,  90),
    ("olive",      90, 100,  40),
    ("green",      40, 140,  50),
    ("dark_green", 20,  80,  20),
    ("mint",      140, 220, 180),
    ("teal",       30, 130, 130),
    ("cyan",       30, 200, 220),
    ("light_blue",130, 180, 230),
    ("blue",       40,  80, 180),
    ("dark_blue",  20,  30, 100),
    ("navy",       15,  20,  70),
    ("purple",    120,  50, 160),
    ("lavender",  180, 150, 220),
    ("burgundy",  100,  15,  30),
    ("gold",      210, 170,  30),
    ("silver",    180, 180, 195),
    ("camel",     190, 150,  90),
    ("khaki",     180, 170, 110),
]

NAMED_RGB = np.array([[r, g, b] for _, r, g, b in NAMED_COLORS], dtype=np.float32)
NAMED_NAMES = [n for n, _, _, _ in NAMED_COLORS]


def rgb_to_name(rgb):
    """Map an RGB tuple to the closest named color."""
    diffs = np.linalg.norm(NAMED_RGB - np.array(rgb, dtype=np.float32), axis=1)
    return NAMED_NAMES[int(np.argmin(diffs))]


def extract_colors_from_image(path):
    """Extract K dominant colors from a crop (respecting transparency)."""
    try:
        img = Image.open(path)
        # Use alpha channel to mask background if available
        if img.mode == "RGBA":
            arr = np.array(img)
            alpha = arr[:, :, 3]
            rgb = arr[:, :, :3]
            pixels = rgb[alpha > 128].reshape(-1, 3)
        else:
            arr = np.array(img.convert("RGB"))
            pixels = arr.reshape(-1, 3)

        if len(pixels) < K * 10:
            return None

        pixels = pixels.astype(np.float32)

        # Simple K-means
        # Init centroids by random sampling
        idx = np.random.choice(len(pixels), K, replace=False)
        centroids = pixels[idx].copy()

        for _ in range(20):  # max 20 iterations
            diffs = np.linalg.norm(pixels[:, None, :] - centroids[None, :, :], axis=2)
            labels = np.argmin(diffs, axis=1)
            new_centroids = np.array([
                pixels[labels == k].mean(axis=0) if (labels == k).any() else centroids[k]
                for k in range(K)
            ])
            if np.allclose(centroids, new_centroids, atol=1.0):
                break
            centroids = new_centroids

        # Count pixels per cluster
        counts = np.bincount(labels, minlength=K)
        total = len(pixels)

        # Sort by size descending
        order = np.argsort(-counts)
        colors = []
        for k in order:
            if counts[k] / total < 0.05:  # skip clusters < 5% of pixels
                continue
            name = rgb_to_name(centroids[k].tolist())
            pct = round(float(counts[k]) / total, 3)
            colors.append({"name": name, "pct": pct, "rgb": [int(x) for x in centroids[k].tolist()]})

        if not colors:
            return None

        return {
            "primary_color": colors[0]["name"],
            "secondary_color": colors[1]["name"] if len(colors) > 1 else None,
            "colors": colors,
        }
    except Exception as e:
        return None


def process_file(args):
    pid, path = args
    result = extract_colors_from_image(path)
    return pid, result


def main():
    # Load checkpoint
    done = {}
    if os.path.exists(CHECKPOINT):
        with open(CHECKPOINT) as f:
            done = json.load(f)
    print(f"Checkpoint: {len(done):,} already done")

    # Collect all crops
    all_files = []
    for fname in sorted(os.listdir(CROPS_DIR)):
        if not fname.endswith(".webp"):
            continue
        pid = fname[:-5]
        if pid not in done:
            all_files.append((pid, os.path.join(CROPS_DIR, fname)))

    print(f"To process: {len(all_files):,} crops ({len(done):,} existing)")

    if not all_files:
        print("All done!")
        with open(OUTPUT, "w") as f:
            json.dump(done, f)
        return

    t0 = time.time()
    errors = 0

    with ProcessPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(process_file, item): item[0] for item in all_files}
        completed = 0
        for future in as_completed(futures):
            pid, result = future.result()
            if result:
                done[pid] = result
            else:
                errors += 1
            completed += 1

            if completed % CHECKPOINT_EVERY == 0:
                with open(CHECKPOINT, "w") as f:
                    json.dump(done, f)
                el = time.time() - t0
                rate = completed / el
                eta = (len(all_files) - completed) / rate / 60
                print(f"  [{completed:,}/{len(all_files):,}] done={len(done):,} err={errors} "
                      f"rate={rate:.0f}/s ETA={eta:.0f}min")

    # Final save
    with open(CHECKPOINT, "w") as f:
        json.dump(done, f)
    with open(OUTPUT, "w") as f:
        json.dump(done, f)

    el = time.time() - t0
    print(f"\nDone in {el/60:.1f}min")
    print(f"Colors extracted: {len(done):,}, errors: {errors}")
    print(f"Output: {OUTPUT}")

    # Stats
    primary = Counter(v["primary_color"] for v in done.values() if v)
    print("\nTop primary colors:")
    for name, cnt in primary.most_common(15):
        print(f"  {name}: {cnt:,}")


if __name__ == "__main__":
    main()
