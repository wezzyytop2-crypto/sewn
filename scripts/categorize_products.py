#!/usr/bin/env python3
"""
Batch-categorize products using Claude Haiku API.
Adds main_category, sub_category, style columns to legal_items_clean.csv.

Usage:
    python3 scripts/categorize_products.py                # full run
    python3 scripts/categorize_products.py --dry-run      # estimate cost only
    python3 scripts/categorize_products.py --sample 500   # test on 500 items first
    python3 scripts/categorize_products.py --resume       # resume from checkpoint
"""
import csv
import json
import time
import argparse
import sys
from pathlib import Path
from datetime import datetime

import anthropic

# ── Paths ──
DATA_DIR = Path("/home/fashion-search/data")
INPUT_CSV = DATA_DIR / "legal_items_clean.csv"
OUTPUT_CSV = DATA_DIR / "legal_items_clean_categorized.csv"
CHECKPOINT = DATA_DIR / "categorize_checkpoint.json"
ERRORS_LOG = DATA_DIR / "categorize_errors.jsonl"

# ── API Config ──
MODEL = "claude-haiku-4-5-20251001"
BATCH_SIZE = 200  # items per API call
MAX_RETRIES = 3
RETRY_DELAY = 5  # seconds

# ── Taxonomy ──
SYSTEM_PROMPT = """You are a fashion product classifier. For each numbered item output main_category, sub_category, and style.

CATEGORIES (code - main: sub_categories):

T - tops: tshirt, shirt, polo, tank, blouse, crop_top, jersey, henley, tunic, longsleeve
B - bottoms: pants, shorts, jeans, skirt, leggings, joggers, cargo, chinos, sweatpants, culottes, trousers
O - outerwear: jacket, coat, vest, blazer, bomber, puffer, parka, windbreaker, trench, cape, poncho, gilet, anorak, shearling
K - knitwear: sweater, hoodie, cardigan, pullover, turtleneck, crewneck, zip_up, fleece
D - dresses: dress, jumpsuit, romper, gown, playsuit, coverall, overalls
S - shoes: sneakers, boots, sandals, loafers, heels, flats, mules, slides, slippers, derby, oxford, pumps, clogs, espadrilles
G - bags: backpack, tote, crossbody, clutch, shoulder, belt_bag, duffle, pouch, briefcase, wallet, cardholder
J - jewelry: ring, necklace, bracelet, earring, chain, pendant, brooch, cufflink, anklet, choker, bangle
A - accessories: hat, cap, scarf, gloves, belt, sunglasses, socks, tie, watch, headband, beanie, mask, earmuff, keyring
U - underwear: bra, briefs, boxers, lingerie, bodysuit, thermal, hosiery, tights, stockings, shapewear, robe, pajama
W - swimwear: bikini, trunks, one_piece, boardshorts, rashguard, sarong, coverup
X - remove: NOT fashion (home, decor, candle, book, toy, electronics, food, beauty, skincare, sports_equipment, stationery, pet, collectible)

STYLE is the specific cut/fit/silhouette extracted from the product name:
- bottoms: skinny, slim, straight, wide, baggy, flare, bootcut, tapered, relaxed, cropped, high_waist, low_rise, pleated, distressed, raw_hem
- tops: oversized, fitted, boxy, cropped, longline, henley, graphic, striped, tie_dye, v_neck, mock_neck
- outerwear: cropped, oversized, longline, belted, hooded, double_breasted, single_breasted, quilted, waxed, leather, denim, fur
- knitwear: cable_knit, ribbed, chunky, fine_knit, mohair, cashmere, oversized, cropped, zip, half_zip, quarter_zip
- shoes: high_top, low_top, mid_top, platform, chunky, retro, slip_on, lace_up, chelsea, combat, western, knee_high, ankle
- dresses: mini, midi, maxi, a_line, wrap, slip, shirt_dress, bodycon, tiered, halter, strapless, backless
- If no clear style in the name, output "-"

FORMAT — one per line, nothing else:
1:T/tshirt/oversized
2:B/jeans/baggy
3:S/sneakers/low_top
4:O/jacket/-
5:X/collectible/-

RULES:
- Use EXACT codes above. Pick closest match.
- Children's items use same categories.
- Sports jerseys = T/jersey. Tracksuits: top=K/zip_up, pants=B/joggers.
- NO explanations. ONLY numbered lines."""


def load_products():
    """Load all products from CSV."""
    products = []
    with open(INPUT_CSV, "r") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames
        for row in reader:
            products.append(row)
    return products, fieldnames


def load_checkpoint():
    """Load progress checkpoint."""
    if CHECKPOINT.exists():
        with open(CHECKPOINT) as f:
            return json.load(f)
    return {"completed_batches": 0, "results": {}}


def save_checkpoint(state):
    """Save progress."""
    with open(CHECKPOINT, "w") as f:
        json.dump(state, f)


def build_batch_prompt(products):
    """Build a compact prompt for a batch of products."""
    lines = []
    for i, p in enumerate(products):
        name = p.get("name", "").strip()[:80]
        brand = p.get("brand", "").strip()[:30]
        cat = (p.get("category_norm") or p.get("category") or "").strip()[:30]
        lines.append(f"{i+1}: {brand} | {name} [{cat}]")
    return "\n".join(lines)


def parse_response(text, batch_size):
    """Parse model response into {index: (main, sub, style)} dict."""
    results = {}
    main_map = {
        "T": "tops", "B": "bottoms", "O": "outerwear",
        "K": "knitwear", "D": "dresses", "S": "shoes",
        "G": "bags", "J": "jewelry", "A": "accessories",
        "U": "underwear", "W": "swimwear", "X": "remove",
    }
    for line in text.strip().split("\n"):
        line = line.strip()
        if not line or ":" not in line:
            continue
        try:
            num_part, rest = line.split(":", 1)
            num = int(num_part.strip()) - 1
            parts = rest.strip().split("/")
            main_code = parts[0].strip().upper() if len(parts) >= 1 else "X"
            sub = parts[1].strip().lower() if len(parts) >= 2 else "other"
            style = parts[2].strip().lower() if len(parts) >= 3 else "-"
            if style == "-":
                style = ""
            main = main_map.get(main_code, "unknown")
            if 0 <= num < batch_size:
                results[num] = (main, sub, style)
        except (ValueError, IndexError):
            continue
    return results


def classify_batch(client, products, batch_num, total_batches):
    """Classify a single batch with retries."""
    prompt = build_batch_prompt(products)

    for attempt in range(MAX_RETRIES):
        try:
            response = client.messages.create(
                model=MODEL,
                max_tokens=BATCH_SIZE * 18,
                system=[{
                    "type": "text",
                    "text": SYSTEM_PROMPT,
                    "cache_control": {"type": "ephemeral"},
                }],
                messages=[{"role": "user", "content": prompt}],
            )
            text = response.content[0].text
            results = parse_response(text, len(products))

            cached = getattr(response.usage, "cache_read_input_tokens", 0)
            input_tok = response.usage.input_tokens
            output_tok = response.usage.output_tokens
            parsed = len(results)
            expected = len(products)

            print(
                f"  Batch {batch_num+1}/{total_batches}: "
                f"{parsed}/{expected} parsed | "
                f"in={input_tok} out={output_tok} cached={cached}"
            )

            if parsed < expected * 0.8:
                print(f"  ⚠ Low parse rate ({parsed}/{expected}), retrying...")
                if attempt < MAX_RETRIES - 1:
                    time.sleep(RETRY_DELAY)
                    continue

            return results, input_tok, output_tok, cached

        except anthropic.RateLimitError:
            wait = RETRY_DELAY * (attempt + 1) * 2
            print(f"  Rate limited, waiting {wait}s...")
            time.sleep(wait)
        except anthropic.APIError as e:
            print(f"  API error: {e}")
            if attempt < MAX_RETRIES - 1:
                time.sleep(RETRY_DELAY)
            else:
                with open(ERRORS_LOG, "a") as ef:
                    ef.write(json.dumps({"batch": batch_num, "error": str(e)}) + "\n")
                return {}, 0, 0, 0

    return {}, 0, 0, 0


def estimate_cost(n_products):
    """Estimate API cost."""
    n_batches = (n_products + BATCH_SIZE - 1) // BATCH_SIZE
    sys_tokens = 1000
    input_per_batch = BATCH_SIZE * 15
    output_per_batch = BATCH_SIZE * 10  # slightly more output with style field

    cached_cost = n_batches * sys_tokens * 0.08 / 1_000_000
    input_cost = n_batches * input_per_batch * 0.80 / 1_000_000
    output_cost = n_batches * output_per_batch * 4.00 / 1_000_000
    total = cached_cost + input_cost + output_cost

    print(f"\n{'='*50}")
    print(f"Cost estimate for {n_products:,} products:")
    print(f"  Batches:      {n_batches:,} × {BATCH_SIZE} items")
    print(f"  Cached input: ${cached_cost:.2f}")
    print(f"  Fresh input:  ${input_cost:.2f}")
    print(f"  Output:       ${output_cost:.2f}")
    print(f"  TOTAL:        ${total:.2f}")
    print(f"{'='*50}\n")
    return total


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="Estimate cost only")
    parser.add_argument("--sample", type=int, default=0, help="Test on N items")
    parser.add_argument("--resume", action="store_true", help="Resume from checkpoint")
    args = parser.parse_args()

    print("Loading products...")
    products, fieldnames = load_products()
    n_total = len(products)
    print(f"Loaded {n_total:,} products")

    if args.sample:
        import random
        random.seed(42)
        products = random.sample(products, min(args.sample, n_total))
        n_total = len(products)
        print(f"Sampled {n_total} products for testing")

    cost = estimate_cost(n_total)

    if args.dry_run:
        return

    # Load checkpoint
    state = load_checkpoint() if args.resume else {"completed_batches": 0, "results": {}}
    start_batch = state["completed_batches"]

    # Build batches
    batches = []
    for i in range(0, n_total, BATCH_SIZE):
        batches.append(products[i : i + BATCH_SIZE])

    if start_batch > 0:
        print(f"Resuming from batch {start_batch}/{len(batches)}")

    client = anthropic.Anthropic()

    total_input = 0
    total_output = 0
    total_cached = 0
    all_results = state["results"]
    start_time = time.time()
    unclassified = 0

    for batch_idx in range(start_batch, len(batches)):
        batch = batches[batch_idx]
        global_offset = batch_idx * BATCH_SIZE

        results, inp, out, cached = classify_batch(
            client, batch, batch_idx, len(batches)
        )

        total_input += inp
        total_output += out
        total_cached += cached

        for local_idx, (main, sub, style) in results.items():
            global_idx = global_offset + local_idx
            all_results[str(global_idx)] = [main, sub, style]

        batch_unclassified = len(batch) - len(results)
        unclassified += batch_unclassified

        # Checkpoint every 10 batches
        if (batch_idx + 1) % 10 == 0:
            state["completed_batches"] = batch_idx + 1
            state["results"] = all_results
            save_checkpoint(state)

            elapsed = time.time() - start_time
            done = batch_idx + 1 - start_batch
            total_to_do = len(batches) - start_batch
            eta = elapsed / done * (total_to_do - done) if done > 0 else 0
            real_cost = (total_input * 0.80 + total_output * 4.00 + total_cached * 0.08) / 1_000_000
            print(
                f"  💾 Checkpoint | {batch_idx+1}/{len(batches)} | "
                f"ETA: {eta/60:.0f}min | Cost so far: ${real_cost:.2f}"
            )

        time.sleep(0.15)

    # Final checkpoint
    state["completed_batches"] = len(batches)
    state["results"] = all_results
    save_checkpoint(state)

    # Write output CSV
    print(f"\nWriting {OUTPUT_CSV}...")
    new_fields = list(fieldnames) + ["main_category", "sub_category", "style"]

    classified = 0
    removed = 0
    with open(OUTPUT_CSV, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=new_fields)
        writer.writeheader()
        for i, product in enumerate(products):
            cat = all_results.get(str(i))
            if cat:
                main, sub, style = cat
                if main == "remove":
                    removed += 1
                    continue
                product["main_category"] = main
                product["sub_category"] = sub
                product["style"] = style
                classified += 1
            else:
                product["main_category"] = ""
                product["sub_category"] = ""
                product["style"] = ""
                classified += 1
            writer.writerow(product)

    elapsed = time.time() - start_time
    real_cost = (total_input * 0.80 + total_output * 4.00 + total_cached * 0.08) / 1_000_000

    print(f"\n{'='*50}")
    print(f"DONE in {elapsed/60:.1f} minutes")
    print(f"  Classified: {classified:,}")
    print(f"  Removed (non-fashion): {removed:,}")
    print(f"  Unclassified: {unclassified:,}")
    print(f"  Total API cost: ${real_cost:.2f}")
    print(f"  Output: {OUTPUT_CSV}")
    print(f"{'='*50}")


if __name__ == "__main__":
    main()
