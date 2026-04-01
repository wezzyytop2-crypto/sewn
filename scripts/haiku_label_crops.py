#!/usr/bin/env python3
"""
Label cropped clothing images with cut/silhouette style using Haiku vision.
Sends ~5k stratified samples to Claude Haiku, gets style labels back.
"""
import anthropic
import base64
import csv
import json
import os
import sys
import time
import random
import requests
from pathlib import Path
from collections import defaultdict, Counter

# Config
CSV_PATH = "/home/fashion-search/data/legal_items_clean_final.csv"
CROPS_DIR = "/home/fashion-search/data/images_cropped"
OUTPUT_PATH = "/home/fashion-search/data/haiku_labels.json"
CHECKPOINT_PATH = "/home/fashion-search/data/haiku_labels_checkpoint.json"
TELEGRAM_TOKEN = "8287536055:AAH_uvcfgIWtqxwK_CZS7FAHQMtS84wHUjk"
TELEGRAM_CHAT = "673646514"

TARGET_TOTAL = 5000
MAX_PER_CATEGORY = 150
MIN_PER_CATEGORY = 20
MODEL = "claude-haiku-4-5-20251001"

# Only label clothing/footwear categories where cut/silhouette matters
CLOTHING_CATEGORIES = {
    # Tops
    "tshirt", "shirt", "hoodie", "longsleeve", "jersey", "blouse", "polo",
    "crewneck", "sweater", "cardigan", "tank", "pullover", "turtleneck",
    "crop_top", "henley", "zip_up", "fleece", "bodysuit", "sweatshirt",
    # Bottoms
    "pants", "jeans", "shorts", "trousers", "cargo", "sweatpants", "joggers",
    "skirt", "leggings", "chinos", "culottes",
    # Outerwear
    "jacket", "coat", "bomber", "blazer", "vest", "puffer", "parka",
    "windbreaker", "trench", "anorak", "gilet",
    # Dresses/full body
    "dress", "jumpsuit", "overalls", "romper",
    # Footwear
    "sneakers", "boots", "loafers", "sandals", "heels", "mules", "flats",
    "slippers", "clogs", "derby", "slides",
}

# Cut options per category type
CUT_GUIDE = {
    "tops": "oversized, boxy, fitted, slim, regular, cropped, relaxed, longline, muscle_fit",
    "bottoms": "skinny, slim, straight, wide_leg, baggy, tapered, relaxed, bootcut, flared",
    "outerwear": "oversized, fitted, tailored, cropped, longline, boxy, relaxed",
    "dresses": "bodycon, fitted, a_line, oversized, shift, wrap, flared",
    "footwear": "chunky, platform, sleek, minimal, bulky, streamlined",
}

# Length options
LENGTH_GUIDE = {
    "tops": "cropped, regular, longline, tunic_length",
    "bottoms": "short, knee, ankle, full_length",
    "outerwear": "cropped, hip_length, mid_thigh, knee_length, long",
    "dresses": "mini, midi, maxi, knee_length",
    "footwear": "low_top, mid_top, high_top, ankle, knee_high",
}

# Rise/waist options (bottoms/dresses only)
RISE_GUIDE = "high_rise, mid_rise, low_rise"

# Style options
STYLE_GUIDE = "streetwear, minimalist, formal, sporty, vintage, workwear, avant_garde, casual, preppy, bohemian, techwear, grunge"

def get_category_type(sub_cat):
    tops = {"tshirt","shirt","hoodie","longsleeve","jersey","blouse","polo",
            "crewneck","sweater","cardigan","tank","pullover","turtleneck",
            "crop_top","henley","zip_up","fleece","bodysuit","sweatshirt"}
    bottoms = {"pants","jeans","shorts","trousers","cargo","sweatpants","joggers",
               "skirt","leggings","chinos","culottes"}
    outerwear = {"jacket","coat","bomber","blazer","vest","puffer","parka",
                 "windbreaker","trench","anorak","gilet"}
    dresses = {"dress","jumpsuit","overalls","romper"}
    footwear = {"sneakers","boots","loafers","sandals","heels","mules","flats",
                "slippers","clogs","derby","slides"}
    if sub_cat in tops: return "tops"
    if sub_cat in bottoms: return "bottoms"
    if sub_cat in outerwear: return "outerwear"
    if sub_cat in dresses: return "dresses"
    if sub_cat in footwear: return "footwear"
    return "tops"

def send_telegram(msg):
    try:
        requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
            json={"chat_id": TELEGRAM_CHAT, "text": msg},
            timeout=10
        )
    except:
        pass

def load_crop_index():
    """Map crop filenames (without ext) to their paths."""
    crops = {}
    for f in os.listdir(CROPS_DIR):
        if f.endswith(".webp"):
            stem = f[:-5]  # remove .webp
            crops[stem] = os.path.join(CROPS_DIR, f)
    return crops

def load_product_categories():
    """Load product_id -> sub_category from CSV."""
    products = {}
    with open(CSV_PATH) as f:
        for row in csv.DictReader(f):
            pid = row.get("product_id", "").strip()
            sub = row.get("sub_category", "").strip()
            if pid and sub:
                products[pid] = sub
    return products

def select_samples(crops, products, already_labeled):
    """Stratified sampling: pick samples across categories."""
    by_category = defaultdict(list)
    for stem, path in crops.items():
        if stem in already_labeled:
            continue
        sub = products.get(stem, "")
        if sub in CLOTHING_CATEGORIES:
            by_category[sub].append(stem)

    # Distribute budget
    total_cats = len(by_category)
    remaining = TARGET_TOTAL - len(already_labeled)
    if remaining <= 0:
        return []

    per_cat = max(MIN_PER_CATEGORY, remaining // total_cats)
    per_cat = min(per_cat, MAX_PER_CATEGORY)

    samples = []
    for sub, pids in sorted(by_category.items()):
        random.shuffle(pids)
        n = min(per_cat, len(pids))
        for pid in pids[:n]:
            samples.append((pid, sub, crops[pid]))

    random.shuffle(samples)
    return samples[:remaining]

def build_prompt(sub_cat, cat_type):
    """Build the labeling prompt for a given category."""
    cut_opts = CUT_GUIDE.get(cat_type, CUT_GUIDE["tops"])
    length_opts = LENGTH_GUIDE.get(cat_type, LENGTH_GUIDE["tops"])

    fields = [
        f'"category":"{sub_cat}"',
        f'"cut":"ONE OF: {cut_opts}"',
        f'"length":"ONE OF: {length_opts}"',
    ]
    if cat_type in ("bottoms", "dresses"):
        fields.append(f'"rise":"ONE OF: {RISE_GUIDE}"')
    fields.append(f'"style":"ONE OF: {STYLE_GUIDE}"')

    json_template = "{" + ",".join(fields) + "}"

    return (
        f"ONLY JSON. NO other text.\n"
        f"{json_template}"
    )

def parse_response(text, sub_cat):
    """Parse JSON response from Haiku."""
    text = text.strip()
    # Try to extract JSON
    if "{" in text:
        start = text.index("{")
        end = text.rindex("}") + 1
        text = text[start:end]
    try:
        data = json.loads(text)
        return {k: v.strip().lower().replace(" ", "_") for k, v in data.items() if isinstance(v, str)}
    except:
        # Fallback: treat whole response as cut label
        return {"cut": text.lower().strip(), "category": sub_cat}

def call_haiku(client, pid, sub_cat, img_path):
    """Send one image to Haiku and get structured labels."""
    cat_type = get_category_type(sub_cat)

    with open(img_path, "rb") as f:
        img_data = base64.b64encode(f.read()).decode()

    prompt = build_prompt(sub_cat, cat_type)

    resp = client.messages.create(
        model=MODEL,
        max_tokens=100,
        messages=[{
            "role": "user",
            "content": [
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/webp",
                        "data": img_data,
                    }
                },
                {"type": "text", "text": prompt}
            ]
        }]
    )
    raw = resp.content[0].text.strip()
    labels = parse_response(raw, sub_cat)
    labels["sub_category"] = sub_cat
    labels["input_tokens"] = resp.usage.input_tokens
    labels["output_tokens"] = resp.usage.output_tokens
    return labels

def label_one(client, pid, sub_cat, img_path):
    """Label one image with retry on rate limit."""
    try:
        return call_haiku(client, pid, sub_cat, img_path)
    except anthropic.RateLimitError:
        print("  Rate limited, waiting 30s...")
        time.sleep(30)
        try:
            return call_haiku(client, pid, sub_cat, img_path)
        except Exception as e:
            print(f"  Retry failed for {pid}: {e}")
            return None
    except Exception as e:
        print(f"  Error for {pid}: {e}")
        return None

def main():
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        # Try .env
        env_path = "/home/fashion-search/.env"
        if os.path.exists(env_path):
            with open(env_path) as f:
                for line in f:
                    if line.startswith("ANTHROPIC_API_KEY="):
                        api_key = line.strip().split("=", 1)[1]
        if not api_key:
            print("No ANTHROPIC_API_KEY found")
            sys.exit(1)

    client = anthropic.Anthropic(api_key=api_key)

    print("Loading crop index...")
    crops = load_crop_index()
    print(f"  {len(crops):,} crops found")

    print("Loading product categories...")
    products = load_product_categories()
    print(f"  {len(products):,} products with sub_categories")

    # Load checkpoint
    already_labeled = {}
    if os.path.exists(CHECKPOINT_PATH):
        with open(CHECKPOINT_PATH) as f:
            already_labeled = json.load(f)
        print(f"  Resuming from checkpoint: {len(already_labeled):,} already labeled")

    print("Selecting stratified samples...")
    samples = select_samples(crops, products, already_labeled)
    print(f"  {len(samples):,} samples to label")

    if not samples:
        print("Nothing to label!")
        return

    send_telegram(f"🏷 Haiku labeling started: {len(samples)} crops to label")

    total_input_tokens = 0
    total_output_tokens = 0
    start_time = time.time()
    labeled = dict(already_labeled)

    # Process one by one with progress logging
    SAVE_EVERY = 100
    for i, (pid, sub_cat, img_path) in enumerate(samples):
        result = label_one(client, pid, sub_cat, img_path)
        if result:
            labeled[pid] = result
            total_input_tokens += result.get("input_tokens", 0)
            total_output_tokens += result.get("output_tokens", 0)

        if (i + 1) % SAVE_EVERY == 0:
            # Save checkpoint
            with open(CHECKPOINT_PATH, "w") as f:
                json.dump(labeled, f)

            elapsed = time.time() - start_time
            rate = (i + 1) / elapsed
            eta = (len(samples) - i - 1) / rate / 60 if rate > 0 else 0
            cost_in = total_input_tokens / 1_000_000 * 0.80
            cost_out = total_output_tokens / 1_000_000 * 4.00
            cost = cost_in + cost_out

            new_labeled = len(labeled) - len(already_labeled)
            msg = (f"[{new_labeled}/{len(samples)}] "
                   f"rate={rate:.1f}/s ETA={eta:.0f}min "
                   f"cost=${cost:.2f} "
                   f"tokens_in={total_input_tokens:,} tokens_out={total_output_tokens:,}")
            print(f"  {msg}")

        if (i + 1) % 250 == 0:
            elapsed = time.time() - start_time
            cost_in = total_input_tokens / 1_000_000 * 0.80
            cost_out = total_output_tokens / 1_000_000 * 4.00
            cost = cost_in + cost_out
            total_done = len(labeled)
            goal = TARGET_TOTAL
            pct = total_done / goal * 100
            rate = (i + 1) / elapsed
            eta = (len(samples) - i - 1) / rate / 60 if rate > 0 else 0
            send_telegram(
                f"🏷 {total_done}/{goal} ({pct:.0f}%)\n"
                f"💰 ${cost:.2f}\n"
                f"⏱ {eta:.0f} min left"
            )

    # Final save
    with open(CHECKPOINT_PATH, "w") as f:
        json.dump(labeled, f)
    with open(OUTPUT_PATH, "w") as f:
        json.dump(labeled, f)

    elapsed = time.time() - start_time
    cost_in = total_input_tokens / 1_000_000 * 0.80
    cost_out = total_output_tokens / 1_000_000 * 4.00
    cost = cost_in + cost_out
    new_labeled = len(labeled) - len(already_labeled)

    summary = (
        f"✅ Haiku labeling done!\n"
        f"Labeled: {new_labeled} crops in {elapsed/60:.0f} min\n"
        f"Total labeled: {len(labeled)}\n"
        f"Cost: ${cost:.2f} (in: {total_input_tokens:,} out: {total_output_tokens:,})\n"
        f"Saved to: {OUTPUT_PATH}"
    )
    print(summary)
    send_telegram(summary)

    # Print label distributions
    for field in ["cut", "length", "style", "rise"]:
        counts = Counter()
        for v in labeled.values():
            val = v.get(field, "")
            if val and val not in ("", "n/a"):
                counts[val] += 1
        if counts:
            print(f"\n{field.upper()} distribution:")
            for label, cnt in counts.most_common(20):
                print(f"  {label}: {cnt}")

if __name__ == "__main__":
    main()
