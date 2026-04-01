#!/usr/bin/env python3
"""
Segment clothing items from product photos using Grounding DINO + SAM2.
Crops each image to just the clothing item based on product category.
"""
import argparse, csv, json, os, sys, time
from pathlib import Path
import numpy as np
import torch
from PIL import Image

CATEGORY_PROMPTS = {
    "t-shirt": "t-shirt.", "shirt": "shirt.", "polo": "polo shirt.",
    "blouse": "blouse.", "tank_top": "tank top.", "crop_top": "crop top.",
    "sweater": "sweater.", "hoodie": "hoodie.", "cardigan": "cardigan.",
    "turtleneck": "turtleneck sweater.", "vest_knit": "knit vest.",
    "jacket": "jacket.", "coat": "coat.", "blazer": "blazer.",
    "parka": "parka jacket.", "bomber": "bomber jacket.",
    "denim_jacket": "denim jacket.", "leather_jacket": "leather jacket.",
    "puffer": "puffer jacket.", "vest": "vest.", "windbreaker": "windbreaker.",
    "overcoat": "overcoat.", "trench": "trench coat.",
    "jeans": "jeans.", "trousers": "trousers.", "pants": "pants.",
    "shorts": "shorts.", "sweatpants": "sweatpants.", "cargo": "cargo pants.",
    "chinos": "chino pants.", "leggings": "leggings.", "skirt": "skirt.",
    "dress": "dress.", "gown": "gown.", "jumpsuit": "jumpsuit.",
    "sneakers": "sneakers.", "boots": "boots.", "loafers": "loafers.",
    "sandals": "sandals.", "heels": "heels.", "slides": "slides.",
    "derby": "derby shoes.", "oxford": "oxford shoes.",
    "bag": "bag.", "backpack": "backpack.", "tote": "tote bag.",
    "clutch": "clutch bag.", "wallet": "wallet.",
    "hat": "hat.", "cap": "cap.", "beanie": "beanie.",
    "scarf": "scarf.", "belt": "belt.", "sunglasses": "sunglasses.",
    "gloves": "gloves.", "watch": "watch.", "bracelet": "bracelet.",
    "necklace": "necklace.", "ring": "ring.", "earrings": "earrings.",
    "socks": "socks.", "swimsuit": "swimsuit.", "bikini": "bikini.",
}

MAIN_CATEGORY_PROMPTS = {
    "tops": "top clothing.", "bottoms": "pants.", "outerwear": "jacket.",
    "knitwear": "sweater.", "dresses": "dress.", "shoes": "shoes.",
    "bags": "bag.", "jewelry": "jewelry.", "accessories": "accessory.",
    "underwear": "underwear.", "swimwear": "swimwear.",
}


def get_prompt(sub_category, main_category=""):
    sub = sub_category.strip().lower().replace(" ", "_") if sub_category else ""
    main = main_category.strip().lower() if main_category else ""
    if sub in CATEGORY_PROMPTS:
        return CATEGORY_PROMPTS[sub]
    for key, prompt in CATEGORY_PROMPTS.items():
        if key in sub or sub in key:
            return prompt
    if main in MAIN_CATEGORY_PROMPTS:
        return MAIN_CATEGORY_PROMPTS[main]
    return "clothing."


def load_models(device="cuda", sam_size="small", checkpoints_dir="/workspace/checkpoints"):
    ckpt = Path(checkpoints_dir)
    print("Loading Grounding DINO...")
    from groundingdino.util.inference import load_model as load_gdino
    gdino = load_gdino(
        str(ckpt / "groundingdino_swint_ogc.py"),
        str(ckpt / "groundingdino_swint_ogc.pth"),
        device=device,
    )
    print("Loading SAM2...")
    from sam2.build_sam import build_sam2
    from sam2.sam2_image_predictor import SAM2ImagePredictor
    sam_configs = {"tiny": "configs/sam2.1/sam2.1_hiera_t.yaml",
                   "small": "configs/sam2.1/sam2.1_hiera_s.yaml",
                   "base": "configs/sam2.1/sam2.1_hiera_b+.yaml",
                   "large": "configs/sam2.1/sam2.1_hiera_l.yaml"}
    config = sam_configs[sam_size]
    sam2 = build_sam2(config, str(ckpt / f"sam2.1_hiera_{sam_size[0]}.pt"), device=device)
    predictor = SAM2ImagePredictor(sam2)
    print("Models loaded.")
    return gdino, predictor


def segment_single(gdino, sam_predictor, image_path, text_prompt, box_threshold=0.25, device="cuda"):
    from groundingdino.util.inference import load_image, predict
    image_source, image_tensor = load_image(str(image_path))
    use_amp = (device == "cuda")
    with torch.amp.autocast("cuda", enabled=use_amp):
        boxes, logits, phrases = predict(
            model=gdino, image=image_tensor, caption=text_prompt,
            box_threshold=box_threshold, text_threshold=0.20, device=device,
        )
    if len(boxes) == 0:
        return None
    best_idx = logits.argmax()
    best_box = boxes[best_idx].cpu().numpy()
    h, w = image_source.shape[:2]
    cx, cy, bw, bh = best_box
    x1, y1 = int((cx - bw/2) * w), int((cy - bh/2) * h)
    x2, y2 = int((cx + bw/2) * w), int((cy + bh/2) * h)
    input_box = np.array([x1, y1, x2, y2])
    image_np = np.array(Image.open(image_path).convert("RGB"))
    sam_predictor.set_image(image_np)
    masks, scores, _ = sam_predictor.predict(box=input_box, multimask_output=False)
    mask = masks[0]
    ys, xs = np.where(mask)
    if len(ys) == 0:
        return None
    pad = 10
    cy1, cy2 = max(0, ys.min()-pad), min(h, ys.max()+pad)
    cx1, cx2 = max(0, xs.min()-pad), min(w, xs.max()+pad)
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    rgba[:,:,:3] = image_np
    rgba[:,:,3] = (mask * 255).astype(np.uint8)
    return rgba[cy1:cy2, cx1:cx2]


def build_product_map(csv_path):
    products = {}
    with open(csv_path) as f:
        for row in csv.DictReader(f):
            pid = row.get("product_id", "").strip()
            if pid:
                products[pid] = {
                    "sub_category": row.get("sub_category", ""),
                    "main_category": row.get("main_category", ""),
                }
    print(f"Loaded {len(products):,} products from CSV")
    return products


def build_image_index(images_dir):
    idx = {}
    images_dir = Path(images_dir)
    for item in images_dir.iterdir():
        if item.is_file() and item.suffix.lower() in ('.jpg', '.jpeg', '.png', '.webp'):
            idx[item.stem] = item
        elif item.is_dir():
            for f in item.iterdir():
                if f.suffix.lower() in ('.jpg', '.jpeg', '.png', '.webp'):
                    idx[f.stem] = f
    return idx


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input-dir", default="/workspace/data/images")
    parser.add_argument("--output-dir", default="/workspace/data/images_cropped")
    parser.add_argument("--csv", default="", help="Product CSV for category prompts")
    parser.add_argument("--sam-size", default="small", choices=["tiny", "small", "base", "large"])
    parser.add_argument("--box-threshold", type=float, default=0.25)
    parser.add_argument("--batch-start", type=int, default=0)
    parser.add_argument("--max-images", type=int, default=0)
    parser.add_argument("--max-hours", type=float, default=3.0)
    parser.add_argument("--test", action="store_true")
    parser.add_argument("--save-format", default="webp", choices=["png", "webp", "jpg"])
    parser.add_argument("--checkpoints-dir", default="/workspace/checkpoints")
    args = parser.parse_args()
    start_time = time.time()
    max_seconds = args.max_hours * 3600
    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"Device: {device}")
    if args.test:
        args.max_images = 10
        args.sam_size = "small"
    gdino, sam_predictor = load_models(device, args.sam_size, args.checkpoints_dir)
    print(f"Indexing images in {args.input_dir}...")
    image_index = build_image_index(args.input_dir)
    print(f"  Found {len(image_index):,} images")
    products = {}
    if args.csv and os.path.exists(args.csv):
        products = build_product_map(args.csv)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    work = []
    for pid, img_path in sorted(image_index.items()):
        if products:
            info = products.get(pid, {})
            prompt = get_prompt(info.get("sub_category", ""), info.get("main_category", ""))
        else:
            prompt = "clothing."
        work.append((pid, img_path, prompt))
    if args.max_images > 0:
        work = work[:args.max_images]
    work = work[args.batch_start:]
    print(f"Processing {len(work):,} images (from index {args.batch_start})")
    success = fail = skip = 0
    checkpoint_file = output_dir / "progress.json"
    for i, (pid, img_path, prompt) in enumerate(work):
        elapsed = time.time() - start_time
        if elapsed > max_seconds:
            print(f"\nTimeout after {elapsed/3600:.1f}h")
            break
        ext = args.save_format
        out_path = output_dir / f"{pid}.{ext}"
        if out_path.exists():
            skip += 1
            continue
        try:
            result = segment_single(gdino, sam_predictor, img_path, prompt, args.box_threshold, device)
            if result is not None:
                out_img = Image.fromarray(result, "RGBA")
                if ext == "webp":
                    out_img.save(out_path, "WEBP", quality=95)
                elif ext == "png":
                    out_img.save(out_path, "PNG")
                elif ext == "jpg":
                    bg = Image.new("RGB", out_img.size, (255, 255, 255))
                    bg.paste(out_img, mask=out_img.split()[3])
                    bg.save(out_path, "JPEG", quality=90)
                success += 1
            else:
                fail += 1
        except Exception as e:
            print(f"  ERROR {pid}: {e}")
            fail += 1
        total = i + 1
        if total % 100 == 0:
            rate = total / elapsed if elapsed > 0 else 0
            eta = (len(work) - total) / rate / 60 if rate > 0 else 0
            print(f"  [{total:,}/{len(work):,}] ok={success} fail={fail} skip={skip} "
                  f"rate={rate:.1f}/s ETA={eta:.0f}min")
            with open(checkpoint_file, "w") as f:
                json.dump({"processed": total + args.batch_start,
                           "success": success, "fail": fail, "skip": skip,
                           "elapsed_min": elapsed / 60}, f)
    elapsed = time.time() - start_time
    print(f"\n{'='*50}")
    print(f"DONE in {elapsed/60:.1f} min")
    print(f"  Success: {success:,}  Failed: {fail:,}  Skipped: {skip:,}")
    print(f"  Output: {output_dir}")
    print(f"{'='*50}")


if __name__ == "__main__":
    main()
