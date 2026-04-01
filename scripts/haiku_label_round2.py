#!/usr/bin/env python3
"""Haiku vision labeling - Round 2: 10k uncertain crops, async parallel."""
import anthropic, base64, csv, json, os, sys, time, asyncio, requests
from collections import Counter

API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
CSV_PATH = "/home/fashion-search/data/legal_items_clean_final.csv"
CROPS_DIR = "/home/fashion-search/data/images_cropped"
PIDS_FILE = "/home/fashion-search/data/uncertain_5k_r5.json"
CHECKPOINT = "/home/fashion-search/data/haiku_labels_r5_checkpoint.json"
OUTPUT = "/home/fashion-search/data/haiku_labels_r5.json"
TG_TOKEN = os.getenv("TG_BOT_TOKEN", "")
TG_CHAT = os.getenv("TG_CHAT_ID", "")
MODEL = "claude-haiku-4-5-20251001"
TARGET = 10000
CONCURRENCY = 20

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

ALL_CATEGORIES = ", ".join(sorted(CLOTHING))
PATTERN = "solid, striped, plaid, graphic, floral, camo, tie_dye, geometric, animal_print, abstract, polka_dot, logo_print"
MATERIAL = "denim, leather, knit, cotton, nylon, polyester, wool, silk, velvet, corduroy, fleece, mesh, linen, suede, canvas, satin"

def tg(msg):
    try: requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                       json={"chat_id":TG_CHAT,"text":msg}, timeout=10)
    except: pass

def make_prompt(sub):
    ct = cat_type(sub)
    parts = [f'"category":"ONE OF: {ALL_CATEGORIES}"',
             f'"cut":"ONE OF: {CUT[ct]}"',
             f'"length":"ONE OF: {LEN[ct]}"']
    if ct in ("bottoms","dresses"):
        parts.append('"rise":"ONE OF: high_rise, mid_rise, low_rise"')
    parts.append('"style":"ONE OF: streetwear, minimalist, formal, sporty, vintage, workwear, avant_garde, casual, preppy, bohemian, techwear, grunge"')
    parts.append(f'"pattern":"ONE OF: {PATTERN}"')
    parts.append(f'"material_look":"ONE OF: {MATERIAL}"')
    return "Look at this clothing item. Classify it visually. ONLY JSON. NO other text.\n{" + ",".join(parts) + "}"

def parse(text, sub):
    text = text.strip()
    try:
        start = text.index("{")
        end = text.rindex("}") + 1
        d = json.loads(text[start:end])
        return {k: v.strip().lower().replace(" ","_") for k,v in d.items() if isinstance(v,str)}
    except:
        return None


async def label_one(client, sem, pid, sub):
    img_path = os.path.join(CROPS_DIR, pid + ".webp")
    if not os.path.exists(img_path):
        return pid, None, 0, 0

    with open(img_path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode()

    async with sem:
        for attempt in range(3):
            try:
                resp = await client.messages.create(
                    model=MODEL, max_tokens=120,
                    messages=[{"role":"user","content":[
                        {"type":"image","source":{"type":"base64","media_type":"image/webp","data":b64}},
                        {"type":"text","text":make_prompt(sub)}
                    ]}])
                labels = parse(resp.content[0].text, sub)
                if labels:
                    labels["csv_category"] = sub
                    return pid, labels, resp.usage.input_tokens, resp.usage.output_tokens
                return pid, None, resp.usage.input_tokens, resp.usage.output_tokens
            except anthropic.RateLimitError:
                await asyncio.sleep(10 * (attempt + 1))
            except Exception as e:
                if attempt == 2:
                    print(f"  Error {pid}: {e}", flush=True)
                return pid, None, 0, 0
    return pid, None, 0, 0


async def main():
    client = anthropic.AsyncAnthropic(api_key=API_KEY)

    with open(PIDS_FILE) as f:
        target_pids = json.load(f)

    products = {}
    with open(CSV_PATH) as f:
        for row in csv.DictReader(f):
            pid = row.get("product_id","").strip()
            sub = row.get("sub_category","").strip()
            if pid and sub:
                products[pid] = sub

    labeled = {}
    if os.path.exists(CHECKPOINT):
        with open(CHECKPOINT) as f:
            labeled = json.load(f)
    print(f"Checkpoint: {len(labeled)} already done", flush=True)

    remaining = [(p, products.get(p, "tshirt")) for p in target_pids if p not in labeled]
    print(f"Remaining: {len(remaining)}", flush=True)

    if not remaining:
        print("All done!", flush=True)
        with open(OUTPUT, "w") as f:
            json.dump(labeled, f)
        return

    tg(f"🏷 R2 async: {len(remaining)} to label, {len(labeled)} done, concurrency={CONCURRENCY}")

    sem = asyncio.Semaphore(CONCURRENCY)
    t0 = time.time()
    tin = tout = errs = 0
    BATCH = 100

    for batch_start in range(0, len(remaining), BATCH):
        batch = remaining[batch_start:batch_start + BATCH]
        tasks = [label_one(client, sem, pid, sub) for pid, sub in batch]
        results = await asyncio.gather(*tasks)

        for pid, labels, it, ot in results:
            tin += it
            tout += ot
            if labels:
                labeled[pid] = labels
            else:
                errs += 1

        with open(CHECKPOINT, "w") as f:
            json.dump(labeled, f)

        done = batch_start + len(batch)
        el = time.time() - t0
        rate = done / el if el > 0 else 0
        eta = (len(remaining) - done) / rate / 60 if rate > 0 else 0
        cost = tin / 1e6 * 0.80 + tout / 1e6 * 4.00
        print(f"  [{len(labeled)}/{TARGET}] {rate:.1f}/s eta={eta:.0f}m cost=${cost:.2f} errs={errs}", flush=True)

        if done % 500 < BATCH:
            tg(f"🏷 R2: {len(labeled)}/{TARGET}\n💰 ${cost:.2f}\n⏱ {eta:.0f}m | {rate:.1f}/s")

    with open(CHECKPOINT, "w") as f:
        json.dump(labeled, f)
    with open(OUTPUT, "w") as f:
        json.dump(labeled, f)

    el = time.time() - t0
    cost = tin / 1e6 * 0.80 + tout / 1e6 * 4.00
    msg = f"✅ R2 done! {len(labeled)} labeled in {el/60:.0f}m, ${cost:.2f}"
    print(msg, flush=True)
    tg(msg)

    cats = Counter(v.get("category","") for v in labeled.values())
    cuts = Counter(v.get("cut","") for v in labeled.values())
    print(f"Top categories: {cats.most_common(10)}", flush=True)
    print(f"Top cuts: {cuts.most_common(10)}", flush=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as e:
        import traceback
        print(f"FATAL: {traceback.format_exc()}", flush=True)
        tg(f"❌ R2 crashed: {e}")
