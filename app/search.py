"""Multi-signal fashion search engine.

Pipeline:
  1. Preprocess query image (rembg + crop + pad)
  2. CLIP embedding
  3. Qdrant vector search → top 200 candidates
  4. Multi-signal re-ranking:
     - 0.55 × image_similarity  (CLIP cosine)
     - 0.20 × text_similarity   (CLIP cross-modal: query image ↔ product name)
     - 0.10 × category_match    (detected category vs product category)
     - 0.05 × color_match       (dominant color palette similarity)
     - 0.05 × brand_match       (brand hint from user or detected)
     - 0.05 × popularity_score  (price tier / data completeness proxy)
  5. Return top K with score breakdown
"""

import re
import time
from collections import Counter
from pathlib import Path

import numpy as np
import open_clip
import psycopg2
import torch
from PIL import Image
from qdrant_client import QdrantClient, models

from app.pipeline import preprocess_query

DB_DSN = "dbname=fashion_search user=fashion_user host=/var/run/postgresql"

QDRANT_PATH = Path("data/qdrant_db")
COLLECTION_NAME = "fashion_items"

# Default model — overridden by data/qdrant_db/model_config.txt if exists
MODEL_NAME = "ViT-B-32"
PRETRAINED = "laion2b_s34b_b79k"
EMBED_DIM = 512


CHECKPOINT_PATH = None

def _load_model_config():
    """Load model config written by gpu_build_vectors.py."""
    global MODEL_NAME, PRETRAINED, EMBED_DIM, CHECKPOINT_PATH
    cfg_path = QDRANT_PATH / "model_config.txt"
    if cfg_path.exists():
        cfg = {}
        for line in cfg_path.read_text().strip().splitlines():
            k, v = line.split("=", 1)
            cfg[k.strip()] = v.strip()
        if "model" in cfg:
            MODEL_NAME = cfg["model"]
        if "pretrained" in cfg:
            PRETRAINED = cfg["pretrained"]
        if "dim" in cfg:
            EMBED_DIM = int(cfg["dim"])
        if "checkpoint" in cfg:
            CHECKPOINT_PATH = cfg["checkpoint"]
        ckpt_info = f" + checkpoint" if CHECKPOINT_PATH else ""
        print(f"[search] Model config loaded: {MODEL_NAME} ({EMBED_DIM}d){ckpt_info}")


_load_model_config()

VECTOR_GROUPS = [
    "shoes", "bag", "outerwear", "top", "bottom",
    "dress", "accessory", "underwear", "swimwear", "activewear",
]

# ── Re-ranking weights ──────────────────────────────────────────────────
W_IMAGE = 0.62
W_TEXT = 0.13
W_CATEGORY = 0.12
W_COLOR = 0.08
W_BRAND = 0.05
W_TIER = 0.00
W_POPULARITY = 0.00

# ── Category detection from product names ────────────────────────────────
CATEGORY_KEYWORDS = {
    "shoes": ["sneaker", "boot", "shoe", "sandal", "loafer", "heel", "pump",
              "flat", "mule", "slipper", "trainer", "derby", "clog",
              "schuh", "stiefel", "espadrille"],
    "bag": ["bag", "handbag", "tote", "clutch", "backpack", "wallet",
            "purse", "tasche", "rucksack", "pouch", "satchel"],
    "outerwear": ["coat", "jacket", "blazer", "parka", "puffer", "trench",
                  "bomber", "vest", "cardigan", "cape", "anorak",
                  "mantel", "jacke", "sakko"],
    "top": ["shirt", "blouse", "t-shirt", "polo", "tank", "top", "tee",
            "pullover", "sweater", "hoodie", "sweatshirt", "jersey", "knit",
            "hemd", "tunic", "longsleeve", "long-sleeve", "long sleeve",
            "henley", "crewneck", "crew neck", "raglan"],
    "bottom": ["pants", "pant", "trousers", "jeans", "shorts", "skirt", "legging",
               "chino", "jogger", "hose", "rock", "slacks", "chinos", "sweatpants"],
    "dress": ["dress", "gown", "jumpsuit", "romper", "kleid", "overall"],
    "accessory": ["hat", "scarf", "belt", "glove", "tie", "sunglasses",
                  "watch", "jewelry", "necklace", "bracelet", "ring",
                  "earring", "brille", "hut", "schal"],
}

# ── Material keywords ───────────────────────────────────────────────────
MATERIAL_KEYWORDS = [
    "leather", "leder", "suede", "canvas", "denim", "silk", "seide",
    "cotton", "baumwolle", "wool", "wolle", "cashmere", "kaschmir",
    "linen", "leinen", "velvet", "samt", "nylon", "polyester",
    "satin", "mesh", "knit", "strick", "tweed", "chiffon", "organza",
    "rubber", "gummi", "patent", "lack", "fur", "pelz", "shearling",
]

# ── Category similarity matrix ──────────────────────────────────────────
# Related categories get partial credit
CATEGORY_RELATED = {
    "shoes": {"shoes": 1.0, "accessory": 0.3},
    "bag": {"bag": 1.0, "accessory": 0.4},
    "outerwear": {"outerwear": 1.0, "top": 0.4, "dress": 0.2},
    "top": {"top": 1.0, "outerwear": 0.3, "dress": 0.3},
    "bottom": {"bottom": 1.0, "dress": 0.2},
    "dress": {"dress": 1.0, "top": 0.3, "bottom": 0.3},
    "accessory": {"accessory": 1.0, "bag": 0.3, "shoes": 0.2},
    "underwear": {"underwear": 1.0, "swimwear": 0.4},
    "swimwear": {"swimwear": 1.0, "underwear": 0.3, "activewear": 0.3},
    "activewear": {"activewear": 1.0, "top": 0.3, "bottom": 0.3},
}


def extract_dominant_colors(img: Image.Image, n: int = 5) -> list[list[float]]:
    small = img.resize((64, 64), Image.LANCZOS).convert("RGB")
    pixels = list(small.getdata())
    if not pixels:
        return []
    quantized = [(r // 8 * 8, g // 8 * 8, b // 8 * 8) for r, g, b in pixels]
    counter = Counter(quantized)
    filtered = {
        c: cnt for c, cnt in counter.items()
        if not (c[0] > 240 and c[1] > 240 and c[2] > 240)
        and not (c[0] < 15 and c[1] < 15 and c[2] < 15)
    }
    if not filtered:
        filtered = dict(counter)
    top = sorted(filtered.items(), key=lambda x: -x[1])[:n]
    return [[r / 255.0, g / 255.0, b / 255.0] for (r, g, b), _ in top]


def color_similarity(a: list[list[float]], b: list[list[float]]) -> float:
    if not a or not b:
        return 0.5
    total = 0.0
    for ca in a:
        best = max(
            1.0 - (sum((x - y) ** 2 for x, y in zip(ca, cb)) ** 0.5) / 1.732
            for cb in b
        )
        total += max(0.0, best)
    return total / len(a)


def detect_category_from_name(name: str) -> str:
    """Detect vector_group from product name."""
    text = name.lower()
    for group, keywords in CATEGORY_KEYWORDS.items():
        for kw in keywords:
            if kw in text:
                return group
    return ""


def detect_material_from_name(name: str) -> list[str]:
    """Extract material keywords from product name."""
    text = name.lower()
    return [m for m in MATERIAL_KEYWORDS if m in text]


def category_match_score(cat_a: str, cat_b: str) -> float:
    """Score category match using similarity matrix."""
    if not cat_a or not cat_b:
        return 0.5
    if cat_a == cat_b:
        return 1.0
    related = CATEGORY_RELATED.get(cat_a, {})
    return related.get(cat_b, 0.0)


class SearchEngine:
    def __init__(self) -> None:
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        self.model, _, self.preprocess = open_clip.create_model_and_transforms(
            MODEL_NAME, pretrained=PRETRAINED, device=self.device
        )
        self.tokenizer = open_clip.get_tokenizer(MODEL_NAME)

        # Load fine-tuned checkpoint if configured
        if CHECKPOINT_PATH:
            ckpt_path = Path(CHECKPOINT_PATH)
            if ckpt_path.exists():
                print(f"[search] Loading fine-tuned checkpoint: {ckpt_path}")
                ckpt = torch.load(ckpt_path, map_location=self.device, weights_only=False)
                state_dict = ckpt.get("model_state_dict", ckpt)
                # Strip 'model.' prefix if present (from CLIPFineTuner wrapper)
                clean_state = {}
                for k, v in state_dict.items():
                    clean_key = k[6:] if k.startswith("model.") else k
                    clean_state[clean_key] = v
                model_state = self.model.state_dict()
                loaded = 0
                for key, value in clean_state.items():
                    if key in model_state and model_state[key].shape == value.shape:
                        model_state[key] = value
                        loaded += 1
                self.model.load_state_dict(model_state)
                print(f"[search] Loaded {loaded}/{len(model_state)} tensors from fine-tuned model")

        self.model.eval()
        self.last_query_vector = None

        self.client = QdrantClient(path=str(QDRANT_PATH))
        info = self.client.get_collection(COLLECTION_NAME)
        print(f"Qdrant loaded: {info.points_count} points in '{COLLECTION_NAME}'")

        # Cache text embeddings for category prompts
        self._category_vectors = {}
        for cat in VECTOR_GROUPS:
            self._category_vectors[cat] = self._embed_text(f"a photo of {cat}")

    def _embed_image(self, img: Image.Image) -> np.ndarray:
        # Database vectors were built with proper open_clip preprocess
        # (resize shortest side to 224 + center crop, preserving aspect ratio).
        # Apply the same preprocess to query images — no manual squash.
        img_rgb = img.convert("RGB")
        tensor = self.preprocess(img_rgb).unsqueeze(0).to(self.device)
        with torch.no_grad():
            features = self.model.encode_image(tensor)
            features = features / features.norm(dim=-1, keepdim=True)
        return features.cpu().numpy().astype(np.float32).flatten()

    def _embed_text(self, text: str) -> np.ndarray:
        tokens = self.tokenizer([text]).to(self.device)
        with torch.no_grad():
            features = self.model.encode_text(tokens)
            features = features / features.norm(dim=-1, keepdim=True)
        return features.cpu().numpy().astype(np.float32).flatten()

    def _embed_texts_batch(self, texts: list[str]) -> np.ndarray:
        """Batch encode multiple texts at once for efficiency."""
        if not texts:
            return np.array([])
        tokens = self.tokenizer(texts).to(self.device)
        with torch.no_grad():
            features = self.model.encode_text(tokens)
            features = features / features.norm(dim=-1, keepdim=True)
        return features.cpu().numpy().astype(np.float32)

    def embed_image_vector(self, img: Image.Image) -> np.ndarray:
        return self._embed_image(img)

    def _detect_query_category(self, query_vector: np.ndarray) -> tuple[str, float]:
        """Detect what category the query image belongs to using CLIP zero-shot."""
        best_cat = ""
        best_score = 0.0
        for cat, cat_vec in self._category_vectors.items():
            sim = float(np.dot(query_vector, cat_vec))
            if sim > best_score:
                best_score = sim
                best_cat = cat
        return best_cat, best_score

    def _build_filter(self, category: str | None = None, brand: str | None = None,
                      gender: str | None = None, price_min: float | None = None,
                      price_max: float | None = None) -> models.Filter | None:
        conditions = []
        if category:
            conditions.append(
                models.FieldCondition(key="vector_group",
                                      match=models.MatchValue(value=category.lower())))
        if brand:
            conditions.append(
                models.FieldCondition(key="brand",
                                      match=models.MatchValue(value=brand)))
        if gender:
            conditions.append(
                models.FieldCondition(key="gender",
                                      match=models.MatchValue(value=gender.lower())))
        if price_min is not None or price_max is not None:
            conditions.append(
                models.FieldCondition(key="price",
                                      range=models.Range(gte=price_min, lte=price_max)))
        if not conditions:
            return None
        return models.Filter(must=conditions)

    def _points_to_results(self, points) -> list[dict]:
        results = []
        for point in points:
            p = point.payload or {}
            results.append({
                "id": p.get("item_id", ""),
                "product_id": p.get("product_id", ""),
                "image_url": p.get("image_url", ""),
                "name": p.get("name", ""),
                "brand": p.get("brand", ""),
                "category": p.get("category", "unknown"),
                "vector_group": p.get("vector_group", ""),
                "color": p.get("color", ""),
                "price": p.get("price", 0),
                "currency": p.get("currency", ""),
                "url": p.get("url", ""),
                "source": p.get("source", ""),
                "gender": p.get("gender", ""),
                "score": round(float(point.score), 4),
                "dominant_colors": p.get("dominant_colors", []),
                "dominant_colors_hex": p.get("dominant_colors_hex", []),
                "cut": p.get("cut", "") if p.get("cut_conf", 0) >= 0.5 else "",
                "style": p.get("style", "") if p.get("style_conf", 0) >= 0.5 else "",
                "length": p.get("length", ""),
                "pattern": p.get("pattern", ""),
                "material_look": p.get("material_look", ""),
            })
        return results

    def _fetch_enrichment(self, product_ids: list[str]) -> dict:
        """Fetch enrichment + QA data from PostgreSQL for rerank."""
        if not product_ids:
            return {}
        try:
            conn = psycopg2.connect(DB_DSN)
            cur = conn.cursor()
            cur.execute("""
                SELECT pe.product_id, pe.dominant_colors, pe.style_tags,
                       qa.qa_score, qa.is_duplicate, qa.is_not_fashion
                FROM product_enrichment pe
                LEFT JOIN product_qa qa ON qa.product_id = pe.product_id
                WHERE pe.product_id = ANY(%s)
            """, (product_ids,))
            data = {}
            for row in cur.fetchall():
                data[row[0]] = {
                    "dominant_colors": row[1] or [],
                    "style_tags": row[2] or [],
                    "qa_score": row[3] if row[3] is not None else 1.0,
                    "is_duplicate": row[4] or False,
                    "is_not_fashion": row[5] or False,
                }
            cur.close()
            conn.close()
            return data
        except Exception:
            return {}

    def _rerank(
        self,
        results: list[dict],
        query_vector: np.ndarray,
        query_colors: list[list[float]],
        query_category: str,
        brand_hint: str = "",
        price_min: float | None = None,
        price_max: float | None = None,
    ) -> list[dict]:
        """Two-pass multi-signal re-ranking.

        Pass 1: compute image + text similarity for all candidates,
                determine price-tier anchor from top visual matches.
        Pass 2: compute all 7 signals including tier, score and sort.
        """
        if not results:
            return results

        import math

        # ── Fetch enrichment + QA data ────────────────────────────────
        product_ids = [r.get("product_id", "") for r in results if r.get("product_id")]
        enrichment = self._fetch_enrichment(product_ids)

        # Inject enrichment data into results and filter out garbage
        filtered = []
        for r in results:
            pid = r.get("product_id", "")
            enr = enrichment.get(pid, {})
            # Skip duplicates and non-fashion items
            if enr.get("is_not_fashion"):
                continue
            if enr.get("is_duplicate"):
                continue
            # Inject colors from enrichment if not already in Qdrant payload
            if not r.get("dominant_colors") and enr.get("dominant_colors"):
                r["dominant_colors"] = enr["dominant_colors"]
            r["style_tags"] = enr.get("style_tags", [])
            r["qa_score"] = enr.get("qa_score", 1.0)
            filtered.append(r)
        results = filtered

        # ── Batch text embeddings ────────────────────────────────────
        descriptions = []
        for r in results:
            parts = []
            if r.get("brand"):
                parts.append(r["brand"])
            if r.get("name"):
                parts.append(r["name"])
            if r.get("color"):
                parts.append(r["color"])
            descriptions.append(" ".join(parts) if parts else "fashion item")

        text_vectors = self._embed_texts_batch(descriptions)

        # ── Pass 1: image + text similarity ──────────────────────────
        img_sims = []
        text_sims = []
        for i, r in enumerate(results):
            img_sim = max(0.0, min(1.0, r["score"]))
            img_sims.append(img_sim)

            if len(text_vectors) > 0:
                ts = float(np.dot(query_vector, text_vectors[i]))
                ts = max(0.0, min(1.0, (ts + 1.0) / 2.0))
            else:
                ts = 0.5
            text_sims.append(ts)

        # ── Price-tier anchoring ─────────────────────────────────────
        # Strategy 1: if brand hint given → look up avg price from DB
        # Strategy 2: fallback → 75th percentile of top visual matches
        #             (biased toward higher-end to avoid fast-fashion flood)
        price_anchor = 0
        brand_hint_lower = brand_hint.strip().lower() if brand_hint else ""
        if brand_hint_lower:
            try:
                conn = psycopg2.connect(DB_DSN)
                cur = conn.cursor()
                cur.execute(
                    "SELECT AVG(price) FROM products WHERE LOWER(brand) = %s AND price > 0",
                    (brand_hint_lower,),
                )
                row = cur.fetchone()
                if row and row[0]:
                    price_anchor = float(row[0])
                cur.close()
                conn.close()
            except Exception:
                pass

        if price_anchor == 0:
            # Fallback: 75th percentile of top-20 visual matches
            scored = []
            for i, r in enumerate(results):
                p = r.get("price", 0)
                if p and p > 0:
                    visual_score = img_sims[i] * 0.7 + text_sims[i] * 0.3
                    scored.append((visual_score, p))
            scored.sort(key=lambda x: -x[0])
            anchor_prices = [p for _, p in scored[:20]]
            if anchor_prices:
                price_anchor = float(np.percentile(anchor_prices, 75))

        # ── Pass 2: full scoring ─────────────────────────────────────
        for i, r in enumerate(results):
            img_sim = img_sims[i]
            text_sim = text_sims[i]

            # 3. Category match (hard penalty for wrong category)
            result_cat = (r.get("vector_group", "")
                          or detect_category_from_name(r.get("name", "")))
            cat_score = category_match_score(query_category, result_cat)

            # Hard penalty for incompatible categories
            category_penalty = 1.0
            if query_category and result_cat and cat_score == 0.0:
                # Completely unrelated (e.g. watch when searching tops)
                category_penalty = 0.15
            elif query_category and result_cat and cat_score < 0.3:
                # Somewhat related but still wrong
                category_penalty = 0.5

            # 4. Color match
            col_score = color_similarity(
                query_colors, r.get("dominant_colors", []))

            # 5. Brand match
            if brand_hint_lower:
                result_brand = (r.get("brand") or "").lower()
                if brand_hint_lower == result_brand:
                    brand_score = 1.0
                elif (brand_hint_lower in result_brand
                      or result_brand in brand_hint_lower):
                    brand_score = 0.7
                else:
                    brand_score = 0.0
            else:
                brand_score = 0.5  # neutral

            # 6. Price-tier match
            # How close is this item's price to the anchor?
            # Same tier → 1.0, 2x diff → 0.5, 10x diff → 0.23
            p = r.get("price", 0) or 0
            if price_anchor > 0 and p > 0:
                ratio = max(p / price_anchor, price_anchor / p)
                tier_score = 1.0 / (1.0 + math.log2(max(1.0, ratio)))
            else:
                tier_score = 0.5  # neutral if price unknown

            # 7. Data completeness / popularity
            pop_score = 0.3
            if r.get("color"):
                pop_score += 0.2
            if r.get("name") and len(r["name"]) > 5:
                pop_score += 0.2
            if r.get("url"):
                pop_score += 0.1
            if r.get("brand"):
                pop_score += 0.2
            pop_score = min(1.0, pop_score)
            # Budget filter penalty
            if price_min is not None and p > 0 and p < price_min:
                pop_score *= 0.3
            if price_max is not None and p > 0 and p > price_max:
                pop_score *= 0.3

            # ── Combined score ───────────────────────────────────────
            final = (
                W_IMAGE * img_sim
                + W_TEXT * text_sim
                + W_CATEGORY * cat_score
                + W_COLOR * col_score
                + W_BRAND * brand_score
                + W_TIER * tier_score
                + W_POPULARITY * pop_score
            ) * category_penalty

            r["final_score"] = round(final, 4)
            r["scores"] = {
                "image": round(img_sim, 4),
                "text": round(text_sim, 4),
                "category": round(cat_score, 4),
                "color": round(col_score, 4),
                "brand": round(brand_score, 4),
                "tier": round(tier_score, 4),
                "popularity": round(pop_score, 4),
            }
            r["price_anchor"] = round(price_anchor, 0)
            r["detected_category"] = result_cat
            r["detected_materials"] = detect_material_from_name(
                r.get("name", ""))

        results.sort(key=lambda x: x["final_score"], reverse=True)
        return results

    @staticmethod
    def _dedup_and_main_image(results: list[dict]) -> list[dict]:
        """Deduplicate by product_id (keep best score) and replace image_url
        with the main catalog image from the products table."""
        if not results:
            return results

        # Dedup: keep first (best scored) per product_id
        seen = {}
        deduped = []
        for r in results:
            pid = r.get("product_id", "")
            if not pid or pid not in seen:
                seen[pid] = len(deduped)
                deduped.append(r)

        # Fetch main images from PostgreSQL (prefer local, fallback to CDN)
        product_ids = [r["product_id"] for r in deduped if r.get("product_id")]
        if product_ids:
            try:
                conn = psycopg2.connect(DB_DSN)
                cur = conn.cursor()
                cur.execute(
                    "SELECT id, local_image_path, image_url FROM products WHERE id = ANY(%s)",
                    (product_ids,),
                )
                rows = cur.fetchall()
                cur.close()
                conn.close()
                img_map = {row[0]: (row[1], row[2]) for row in rows}
                for r in deduped:
                    entry = img_map.get(r.get("product_id", ""))
                    if entry:
                        local_path, cdn_url = entry
                        if local_path:
                            r["image_url"] = local_path  # /images/xxx.jpg
                            r["image_local"] = True
                        elif cdn_url:
                            r["image_url"] = cdn_url
            except Exception:
                pass  # fallback to original image_url

        return deduped

    def search_pipeline(
        self,
        img: Image.Image,
        top_k_retrieve: int = 200,
        top_k_final: int = 30,
        category_filter: str | None = None,
        brand_hint: str = "",
        price_min: float | None = None,
        price_max: float | None = None,
    ) -> dict:
        """Dual-vector search pipeline.

        Two tracks run in parallel:
          Track A (segmented): rembg → crop → embed → search
            Matches garment shape, silhouette, details
          Track B (original): center-crop → embed → search
            Matches color palette, style, overall look

        Results from both tracks are merged, deduplicated, and re-ranked
        with 6 signals.
        """
        timing = {}
        t0 = time.time()

        # ── Step 1: Preprocess ───────────────────────────────────────
        # Database vectors were built from raw images (no rembg).
        # Using segmented query causes mismatch → skip segmentation.
        t1 = time.time()
        processed = preprocess_query(img)
        timing["preprocess_ms"] = round((time.time() - t1) * 1000, 1)
        timing["preprocess_detail"] = processed.steps
        timing["seg_quality"] = processed.seg_quality

        # ── Step 2: CLIP embeddings — use original only ───────────────
        # vec_orig matches database preprocessing (no background removal)
        t2 = time.time()
        vec_orig = self._embed_image(processed.original)
        vec_seg = vec_orig  # same vector, no mismatch
        self.last_query_vector = vec_orig
        timing["embed_ms"] = round((time.time() - t2) * 1000, 1)

        # ── Step 3: Detect query category from top raw results ───────
        # More reliable than CLIP zero-shot: get top 30 raw results,
        # take majority vote of their vector_group to determine category.
        t3 = time.time()

        base_filter = self._build_filter(
            category=category_filter,
            price_min=price_min,
            price_max=price_max if category_filter else None,
        )

        # First pass: get 30 results without category filter
        probe_points = self.client.query_points(
            collection_name=COLLECTION_NAME,
            query=vec_orig.tolist(),
            query_filter=base_filter,
            limit=30,
        ).points

        # Majority vote category from probe results
        from collections import Counter as _Counter
        cat_votes = _Counter()
        for p in probe_points:
            vg = p.payload.get("vector_group", "") or \
                 detect_category_from_name(p.payload.get("name", ""))
            if vg:
                cat_votes[vg] += 1

        # Use detected category if it has strong majority (>40% of probe)
        query_category = ""
        cat_confidence = 0.0
        if cat_votes and not category_filter:
            top_cat, top_count = cat_votes.most_common(1)[0]
            cat_confidence = top_count / len(probe_points)
            if cat_confidence >= 0.35:
                query_category = top_cat

        timing["detected_category"] = query_category
        timing["cat_confidence"] = round(cat_confidence, 3)

        # Second pass: retrieve with category filter if confident
        if query_category and cat_confidence >= 0.35:
            cat_filter = self._build_filter(
                category=query_category,
                price_min=price_min,
                price_max=price_max,
            )
            points_main = self.client.query_points(
                collection_name=COLLECTION_NAME,
                query=vec_orig.tolist(),
                query_filter=cat_filter,
                limit=top_k_retrieve,
            ).points
            # Fallback if too few results
            if len(points_main) < 20:
                points_main = self.client.query_points(
                    collection_name=COLLECTION_NAME,
                    query=vec_orig.tolist(),
                    query_filter=base_filter,
                    limit=top_k_retrieve,
                ).points
        else:
            points_main = self.client.query_points(
                collection_name=COLLECTION_NAME,
                query=vec_orig.tolist(),
                query_filter=base_filter,
                limit=top_k_retrieve,
            ).points

        points_seg = points_main
        points_orig = points_main

        # Merge: union of both result sets, keep best raw score
        seen_ids = {}
        merged_points = []
        for p in points_seg:
            pid = p.id
            seen_ids[pid] = len(merged_points)
            merged_points.append(p)
        for p in points_orig:
            pid = p.id
            if pid in seen_ids:
                idx = seen_ids[pid]
                if p.score > merged_points[idx].score:
                    merged_points[idx] = p
            else:
                seen_ids[pid] = len(merged_points)
                merged_points.append(p)

        timing["retrieve_ms"] = round((time.time() - t3) * 1000, 1)
        timing["candidates_seg"] = len(points_seg)
        timing["candidates_orig"] = len(points_orig)
        timing["candidates_merged"] = len(merged_points)

        # ── Step 5: Extract colors from segmented image ──────────────
        query_colors = extract_dominant_colors(processed.segmented, n=5)

        # ── Step 6: Multi-signal re-ranking ──────────────────────────
        vec_blend = vec_orig

        t4 = time.time()
        results = self._points_to_results(merged_points)
        results = self._rerank(
            results,
            query_vector=vec_blend,
            query_colors=query_colors,
            query_category=query_category,
            brand_hint=brand_hint,
            price_min=price_min,
            price_max=price_max,
        )

        # ── Step 7: Dedup by product_id + main catalog image ─────────
        results = self._dedup_and_main_image(results)
        final = results[:top_k_final]

        timing["rerank_ms"] = round((time.time() - t4) * 1000, 1)
        timing["candidates_after_rerank"] = len(final)
        timing["total_ms"] = round((time.time() - t0) * 1000, 1)

        return {
            "results": final,
            "pipeline": timing,
            "query_info": {
                "original_size": list(processed.original_size),
                "cropped_size": list(processed.cropped_size),
                "bg_removed": processed.bg_removed,
                "seg_quality": processed.seg_quality,
                "detected_category": query_category,
                "category_confidence": round(cat_confidence, 4),
                "dominant_colors_hex": [
                    f"#{int(c[0]*255):02x}{int(c[1]*255):02x}{int(c[2]*255):02x}"
                    for c in query_colors
                ],
            },
        }

    # ── Convenience methods ───────────────────────────────────────────────

    def search(self, img: Image.Image, top_k: int = 10) -> list[dict]:
        vector = self._embed_image(img)
        points = self.client.query_points(
            collection_name=COLLECTION_NAME,
            query=vector.tolist(),
            limit=top_k,
        ).points
        return self._points_to_results(points)

    def search_by_text(self, text: str, top_k: int = 10) -> list[dict]:
        vector = self._embed_text(text)
        self.last_query_vector = vector
        # Fetch more candidates for keyword reranking
        fetch_k = max(top_k * 5, 200)
        points = self.client.query_points(
            collection_name=COLLECTION_NAME,
            query=vector.tolist(),
            limit=fetch_k,
        ).points
        results = self._points_to_results(points)

        # Keyword boost: word match + phrase match + brand detection
        query_lower = text.lower().strip()
        query_words = [w for w in query_lower.split() if len(w) >= 2]
        if query_words:
            for r in results:
                name_lower = (r.get("name", "") or "").lower()
                brand_lower = (r.get("brand", "") or "").lower()
                haystack = name_lower + " " + brand_lower

                # Word match: each word found = partial boost
                matched = sum(1 for w in query_words if w in haystack)
                keyword_boost = matched / len(query_words) * 0.20

                # Phrase match: bonus if full query appears in name
                if query_lower in name_lower:
                    keyword_boost += 0.10
                # Partial phrase: 2+ consecutive words match
                elif len(query_words) >= 2:
                    for j in range(len(query_words) - 1):
                        bigram = query_words[j] + " " + query_words[j + 1]
                        if bigram in name_lower:
                            keyword_boost += 0.05
                            break

                # Brand match: if a word matches brand exactly, extra boost
                for w in query_words:
                    if w == brand_lower or w in brand_lower.split():
                        keyword_boost += 0.05
                        break

                r["score"] = r["score"] + keyword_boost
            results.sort(key=lambda r: r["score"], reverse=True)

        return results[:top_k]

    def search_by_vector(self, vector: np.ndarray, top_k: int = 10) -> list[dict]:
        points = self.client.query_points(
            collection_name=COLLECTION_NAME,
            query=vector.tolist(),
            limit=top_k,
        ).points
        return self._points_to_results(points)
