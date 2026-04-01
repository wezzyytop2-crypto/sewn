#!/usr/bin/env python3
"""Haiku vision labeling - lightweight version."""
import anthropic, base64, csv, json, os, sys, time, random, requests
from collections import defaultdict, Counter

API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
CSV_PATH = "/home/fashion-search/data/legal_items_clean_final.csv"
CROPS_DIR = "/home/fashion-search/data/images_cropped"
CHECKPOINT = "/home/fashion-search/data/haiku_labels_checkpoint.json"
OUTPUT = "/home/fashion-search/data/haiku_labels.json"
TG_TOKEN = os.getenv("TG_BOT_TOKEN", "")
TG_CHAT = os.getenv("TG_CHAT_ID", "")
MODEL = "claude-haiku-4-5-20251001"
TARGET = 3000

CLOTHING = {
    "tshirt","shirt","hoodie","longsleeve","jersey","blouse","polo","crewneck",
    "sweater","cardigan","tank","pullover","turtleneck","crop_top","henley",
    "zip_up","fleece","bodysuit","sweatshirt",
    "pants","jeans","shorts","trousers","cargo","sweatpants","joggers","skirt",
    "leggings","chinos","culottes",
    "jacket","coat","bomber","blazer","vest","puffer","parka","windbreaker",
    "trench","anorak","gilet",
    "dress","jumpsuit","overalls","romper",
    "sneakers","boots","loafers","sandals","heels","mules","flats","slippers",
    "clogs","derby","slides",
}

TOPS = {"tshirt","shirt","hoodie","longsleeve","jersey","blouse","polo","crewneck",
        "sweater","cardigan","tank","pullover","turtleneck","crop_top","henley",
        "zip_up","fleece","bodysuit","sweatshirt"}
BOTTOMS = {"pants","jeans","shorts","trousers","cargo","sweatpants","joggers",
           "skirt","leggings","chinos","culottes"}
OUTER = {"jacket","coat","bomber","blazer","vest","puffer","parka","windbreaker",
         "trench","anorak","gilet"}
DRESSES = {"dress","jumpsuit","overalls","romper"}
FOOT = {"sneakers","boots","loafers","sandals","heels","mules","flats","slippers",
        "clogs","derby","slides"}

def cat_type(s):
    if s in TOPS: return "tops"
    if s in BOTTOMS: return "bottoms"
    if s in OUTER: return "outerwear"
    if s in DRESSES: return "dresses"
    if s in FOOT: return "footwear"
    return "tops"

CUT = {"tops":"oversized, boxy, fitted, slim, regular, cropped, relaxed, longline",
       "bottoms":"skinny, slim, straight, wide_leg, baggy, tapered, relaxed, bootcut, flared",
       "outerwear":"oversized, fitted, tailored, cropped, longline, boxy, relaxed",
       "dresses":"bodycon, fitted, a_line, oversized, shift, wrap, flared",
       "footwear":"chunky, platform, sleek, minimal, bulky, streamlined"}
LEN = {"tops":"cropped, regular, longline",
       "bottoms":"short, knee, ankle, full_length",
       "outerwear":"cropped, hip_length, mid_thigh, knee_length, long",
       "dresses":"mini, midi, maxi, knee_length",
       "footwear":"low_top, mid_top, high_top, ankle, knee_high"}

def tg(msg):
    try: requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                       json={"chat_id":TG_CHAT,"text":msg}, timeout=10)
    except: pass

PATTERN = "solid, striped, plaid, graphic, floral, camo, tie_dye, geometric, animal_print, abstract, polka_dot, logo_print"
MATERIAL = "denim, leather, knit, cotton, nylon, polyester, wool, silk, velvet, corduroy, fleece, mesh, linen, suede, canvas, satin"

def prompt(sub):
    ct = cat_type(sub)
    parts = [f'"category":"{sub}"',
             f'"cut":"ONE OF: {CUT[ct]}"',
             f'"length":"ONE OF: {LEN[ct]}"']
    if ct in ("bottoms","dresses"):
        parts.append('"rise":"ONE OF: high_rise, mid_rise, low_rise"')
    parts.append('"style":"ONE OF: streetwear, minimalist, formal, sporty, vintage, workwear, avant_garde, casual, preppy, bohemian, techwear, grunge"')
    parts.append(f'"pattern":"ONE OF: {PATTERN}"')
    parts.append(f'"material_look":"ONE OF: {MATERIAL}"')
    return "ONLY JSON. NO other text.\n{" + ",".join(parts) + "}"

def parse(text, sub):
    text = text.strip()
    if "{" in text:
        text = text[text.index("{"):text.rindex("}")+1]
    try:
        d = json.loads(text)
        return {k: v.strip().lower().replace(" ","_") for k,v in d.items() if isinstance(v,str)}
    except:
        return {"cut": text.lower().strip(), "category": sub}

def main():
    client = anthropic.Anthropic(api_key=API_KEY)

    # Load checkpoint
    labeled = {}
    if os.path.exists(CHECKPOINT):
        with open(CHECKPOINT) as f:
            labeled = json.load(f)
    print(f"Checkpoint: {len(labeled)} labeled")

    if len(labeled) >= TARGET:
        print("Already done!")
        with open(OUTPUT, "w") as f:
            json.dump(labeled, f)
        return

    # Load CSV product_id -> (sub_category, brand)
    products = {}
    with open(CSV_PATH) as f:
        for row in csv.DictReader(f):
            pid = row.get("product_id","").strip()
            sub = row.get("sub_category","").strip()
            brand = row.get("source","").strip()
            if pid and sub and sub in CLOTHING:
                products[pid] = (sub, brand)

    # Build sample list: stratify by (sub_category, brand) for max diversity
    by_cat_brand = defaultdict(list)
    for fname in os.listdir(CROPS_DIR):
        if not fname.endswith(".webp"): continue
        stem = fname[:-5]
        if stem in labeled: continue
        info = products.get(stem)
        if info:
            sub, brand = info
            by_cat_brand[(sub, brand)].append(stem)

    # Spread evenly across (category, brand) combos, then fill to target
    remaining = TARGET - len(labeled)
    n_groups = len(by_cat_brand)
    per_group = max(5, remaining // max(n_groups, 1) + 1)

    samples = []
    for (sub, brand), pids in by_cat_brand.items():
        random.shuffle(pids)
        samples.extend((p, sub) for p in pids[:per_group])
    random.shuffle(samples)

    # If not enough, add more from larger groups
    if len(samples) < remaining:
        used = set(p for p, _ in samples)
        for (sub, brand), pids in sorted(by_cat_brand.items(), key=lambda x: -len(x[1])):
            for p in pids:
                if p not in used:
                    samples.append((p, sub))
                    used.add(p)
                    if len(samples) >= remaining:
                        break
            if len(samples) >= remaining:
                break

    samples = samples[:remaining]

    # Stats
    cats_covered = len(set(s for _, s in samples))
    brands_covered = len(set(products[p][1] for p, _ in samples if p in products))
    print(f"To label: {len(samples)}, {cats_covered} categories, {brands_covered} brands, {n_groups} cat×brand combos")
    tg(f"🏷 Labeling: {len(samples)} to go, {len(labeled)} done")

    # Free memory
    del by_cat_brand, products

    t0 = time.time()
    tin = tout = 0
    errs = 0

    for i, (pid, sub) in enumerate(samples):
        img_path = os.path.join(CROPS_DIR, pid + ".webp")
        if not os.path.exists(img_path):
            continue

        try:
            with open(img_path, "rb") as f:
                b64 = base64.b64encode(f.read()).decode()

            resp = client.messages.create(
                model=MODEL, max_tokens=100,
                messages=[{"role":"user","content":[
                    {"type":"image","source":{"type":"base64","media_type":"image/webp","data":b64}},
                    {"type":"text","text":prompt(sub)}
                ]}])

            labels = parse(resp.content[0].text, sub)
            labels["sub_category"] = sub
            labels["input_tokens"] = resp.usage.input_tokens
            labels["output_tokens"] = resp.usage.output_tokens
            labeled[pid] = labels
            tin += resp.usage.input_tokens
            tout += resp.usage.output_tokens

        except anthropic.RateLimitError:
            print(f"  Rate limit, sleeping 30s...")
            time.sleep(30)
            errs += 1
        except Exception as e:
            print(f"  Error {pid}: {e}")
            errs += 1

        # Save every 50
        if (i+1) % 50 == 0:
            with open(CHECKPOINT, "w") as f:
                json.dump(labeled, f)

        # Log every 100
        if (i+1) % 100 == 0:
            el = time.time() - t0
            rate = (i+1)/el
            eta = (len(samples)-i-1)/rate/60 if rate>0 else 0
            cost = tin/1e6*0.80 + tout/1e6*4.00
            total = len(labeled)
            pct = total/TARGET*100
            print(f"  [{total}/{TARGET} {pct:.0f}%] rate={rate:.1f}/s eta={eta:.0f}m cost=${cost:.2f} errs={errs}")

        # Telegram every 250
        if (i+1) % 250 == 0:
            el = time.time() - t0
            rate = (i+1)/el
            eta = (len(samples)-i-1)/rate/60 if rate>0 else 0
            cost = tin/1e6*0.80 + tout/1e6*4.00
            total = len(labeled)
            pct = total/TARGET*100
            tg(f"🏷 {total}/{TARGET} ({pct:.0f}%)\n💰 ${cost:.2f}\n⏱ {eta:.0f} min")

    # Final save
    with open(CHECKPOINT, "w") as f:
        json.dump(labeled, f)
    with open(OUTPUT, "w") as f:
        json.dump(labeled, f)

    el = time.time() - t0
    cost = tin/1e6*0.80 + tout/1e6*4.00
    msg = f"✅ Done! {len(labeled)}/{TARGET} labeled in {el/60:.0f}m, ${cost:.2f}"
    print(msg)
    tg(msg)

    # Print coverage stats
    cats = Counter(v.get("sub_category","") for v in labeled.values())
    cuts = Counter(v.get("cut","") for v in labeled.values())
    styles = Counter(v.get("style","") for v in labeled.values())
    print(f"\nCoverage: {len(cats)} categories, {len(cuts)} cuts, {len(styles)} styles")
    print(f"Top cuts: {cuts.most_common(10)}")
    print(f"Top styles: {styles.most_common(10)}")
    tg(f"📊 Coverage: {len(cats)} categories, {len(cuts)} cuts, {len(styles)} styles")

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        import traceback
        err = traceback.format_exc()
        print(f"FATAL: {err}")
        tg(f"❌ Labeling crashed: {e}")
