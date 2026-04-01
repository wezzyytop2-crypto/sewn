#!/usr/bin/env python3
"""
Rules-based enrichment — style tags, fit, occasion, material from product name + brand.
No API calls, runs in seconds.

Usage: python3 scripts/agents/rules_enrichment.py
"""
import os
import sys
import re
import json
import time
from pathlib import Path

import psycopg2
import psycopg2.extras

ROOT = Path(__file__).resolve().parent.parent.parent
DB_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://fashion_user:Aeu53WRTsFyKpSdPerNXEeGM@127.0.0.1:5432/fashion_search",
)

# ── FIT RULES ──
FIT_PATTERNS = {
    "oversized": r"\boversiz",
    "slim": r"\b(slim|skinny|tight)\b",
    "relaxed": r"\b(relax|loose|wide.?leg|baggy)\b",
    "cropped": r"\bcrop",
    "regular": r"\b(regular|classic|standard)\b",
    "tapered": r"\btaper",
    "straight": r"\bstraight\b",
}

# ── MATERIAL RULES ──
MATERIAL_PATTERNS = {
    "leather": r"\bleather\b",
    "denim": r"\b(denim|jean)\b",
    "cotton": r"\bcotton\b",
    "wool": r"\b(wool|merino|cashmere|lambswool)\b",
    "silk": r"\bsilk\b",
    "linen": r"\blinen\b",
    "nylon": r"\bnylon\b",
    "polyester": r"\bpolyester\b",
    "synthetic": r"\b(synthetic|tech|neoprene|gore.?tex)\b",
    "suede": r"\bsuede\b",
    "canvas": r"\bcanvas\b",
    "fleece": r"\bfleece\b",
    "velvet": r"\bvelvet\b",
    "corduroy": r"\bcord(uroy)?\b",
    "mesh": r"\bmesh\b",
    "knit": r"\b(knit|crochet)\b",
}

# ── OCCASION RULES ──
OCCASION_KEYWORDS = {
    "sport": ["sport", "athletic", "training", "running", "gym", "workout", "performance", "track"],
    "formal": ["formal", "suit", "tuxedo", "dress shoe", "oxford", "derby", "evening"],
    "beach": ["swim", "beach", "surf", "board short", "bikini", "trunks"],
    "work": ["office", "business", "professional", "workwear"],
    "party": ["party", "club", "sequin", "glitter", "sparkle", "evening"],
    "outdoor": ["hiking", "trail", "outdoor", "mountain", "camping", "waterproof", "gore-tex"],
    "everyday": [],  # default fallback
}

# ── STYLE RULES BY BRAND ──
BRAND_STYLES = {
    # Streetwear
    "stussy": ["streetwear"], "supreme": ["streetwear"], "palace": ["streetwear"],
    "bape": ["streetwear"], "off-white": ["streetwear", "luxury"],
    "corteiz": ["streetwear"], "daily paper": ["streetwear"],
    "eric emanuel": ["streetwear"], "kith": ["streetwear"],
    "fear of god": ["streetwear", "luxury"], "essentials": ["streetwear"],
    "cole buxton": ["streetwear", "minimalist"],
    # Sporty
    "nike": ["sporty"], "adidas": ["sporty"], "new balance": ["sporty"],
    "puma": ["sporty"], "reebok": ["sporty"], "asics": ["sporty"],
    "jordan": ["sporty", "streetwear"], "arc'teryx": ["sporty", "outdoor"],
    "arcteryx": ["sporty", "outdoor"], "salomon": ["sporty", "outdoor"],
    "the north face": ["sporty", "outdoor"], "patagonia": ["sporty", "outdoor"],
    "on running": ["sporty"], "hoka": ["sporty"],
    "h&m": ["casual"], "uniqlo": ["casual", "minimalist"], "zara": ["casual"],
    # Luxury
    "gucci": ["luxury"], "prada": ["luxury"], "louis vuitton": ["luxury"],
    "balenciaga": ["luxury", "avant-garde"], "bottega veneta": ["luxury", "minimalist"],
    "saint laurent": ["luxury"], "dior": ["luxury"], "celine": ["luxury", "minimalist"],
    "loewe": ["luxury"], "valentino": ["luxury"], "versace": ["luxury"],
    "burberry": ["luxury"], "fendi": ["luxury"], "tom ford": ["luxury"],
    "givenchy": ["luxury"], "alexander mcqueen": ["luxury"],
    "rick owens": ["luxury", "avant-garde"], "maison margiela": ["luxury", "avant-garde"],
    # Minimalist
    "cos": ["minimalist"], "apc": ["minimalist"], "a.p.c.": ["minimalist"],
    "acne studios": ["minimalist"], "jil sander": ["minimalist", "luxury"],
    "lemaire": ["minimalist", "luxury"], "the row": ["minimalist", "luxury"],
    "ami": ["minimalist"], "our legacy": ["minimalist"],
    "helmut lang": ["minimalist"], "norse projects": ["minimalist"],
    "margaret howell": ["minimalist"], "studio nicholson": ["minimalist"],
    "everlane": ["minimalist", "casual"],
    # Preppy
    "polo ralph lauren": ["preppy"], "ralph lauren": ["preppy"],
    "tommy hilfiger": ["preppy"], "brooks brothers": ["preppy"],
    "lacoste": ["preppy"], "j.crew": ["preppy"],
    "club monaco": ["preppy", "minimalist"],
    # Vintage
    "vintage": ["vintage"],
    # Avant-garde
    "comme des garcons": ["avant-garde"], "cdg": ["avant-garde"],
    "yohji yamamoto": ["avant-garde"], "julius": ["avant-garde"],
    "issey miyake": ["avant-garde"], "raf simons": ["avant-garde"],
    "undercover": ["avant-garde"], "sacai": ["avant-garde"],
    "a-cold-wall": ["streetwear", "avant-garde"], "a-cold-wall*": ["streetwear", "avant-garde"],
    # Workwear
    "carhartt": ["workwear"], "carhartt wip": ["workwear", "streetwear"],
    "dickies": ["workwear"], "filson": ["workwear"],
    # Bohemian
    "free people": ["bohemian"], "anthropologie": ["bohemian"],
    "isabel marant": ["bohemian", "luxury"],
    # Outdoor
    "stone island": ["streetwear", "outdoor"],
    "cp company": ["streetwear", "outdoor"],
    "and wander": ["outdoor", "minimalist"],
}

# ── STYLE RULES BY KEYWORDS ──
STYLE_KEYWORDS = {
    "streetwear": ["graphic tee", "hoodie", "cargo", "jogger", "snapback", "bucket hat", "track"],
    "formal": ["blazer", "suit", "tie", "dress shirt", "tuxedo", "cufflink"],
    "sporty": ["sneaker", "trainer", "runner", "jersey", "track", "legging", "sports"],
    "vintage": ["vintage", "retro", "archive", "deadstock", "90s", "80s", "70s"],
    "minimalist": ["minimal", "clean", "essential", "basic"],
    "casual": ["t-shirt", "tee", "jeans", "chino", "polo", "sweatshirt", "shorts"],
    "luxury": ["gold", "silver", "diamond", "crystal"],
    "workwear": ["workwear", "utility", "canvas", "chore"],
    "bohemian": ["boho", "floral", "crochet", "fringe", "embroidered"],
}


def extract_fit(name_lower: str) -> str:
    for fit, pattern in FIT_PATTERNS.items():
        if re.search(pattern, name_lower):
            return fit
    return ""


def extract_material(name_lower: str) -> str:
    for mat, pattern in MATERIAL_PATTERNS.items():
        if re.search(pattern, name_lower):
            return mat
    return ""


def extract_occasion(name_lower: str, category: str) -> list[str]:
    occasions = []
    for occ, keywords in OCCASION_KEYWORDS.items():
        if occ == "everyday":
            continue
        for kw in keywords:
            if kw in name_lower:
                occasions.append(occ)
                break

    if not occasions:
        if category in ("shoes",) and ("sneaker" in name_lower or "runner" in name_lower):
            occasions = ["everyday", "sport"]
        elif category in ("outerwear",):
            occasions = ["everyday"]
        else:
            occasions = ["everyday"]
    return list(set(occasions))


def extract_style(name_lower: str, brand_lower: str) -> list[str]:
    styles = set()

    # Brand-based
    for brand_key, brand_styles in BRAND_STYLES.items():
        if brand_key in brand_lower or brand_lower in brand_key:
            styles.update(brand_styles)

    # Keyword-based
    for style, keywords in STYLE_KEYWORDS.items():
        for kw in keywords:
            if kw in name_lower:
                styles.add(style)
                break

    if not styles:
        styles.add("casual")

    return sorted(styles)


def run(batch_size=50000):
    conn = psycopg2.connect(DB_URL)
    cur = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)

    cur.execute("""
        SELECT pe.product_id, lp.name, lp.brand, lp.category_norm
        FROM product_enrichment pe
        JOIN legal_products lp ON lp.id = pe.product_id
        WHERE pe.style_tags = '{}'
        LIMIT %s
    """, (batch_size,))

    rows = cur.fetchall()
    if not rows:
        print("No products to enrich with rules.")
        return 0

    print(f"Rules enrichment for {len(rows)} products...")
    t0 = time.time()

    update_sql = """
        UPDATE product_enrichment SET
            style_tags = %s,
            fit = %s,
            occasion = %s,
            material_impression = %s,
            enriched_by = 'rules',
            enriched_at = CURRENT_TIMESTAMP
        WHERE product_id = %s
    """

    stats = {"fit": 0, "material": 0, "style": 0, "occasion": 0}

    for i, row in enumerate(rows):
        name_lower = (row["name"] or "").lower()
        brand_lower = (row["brand"] or "").lower()
        category = row["category_norm"] or ""

        fit = extract_fit(name_lower)
        material = extract_material(name_lower)
        occasion = extract_occasion(name_lower, category)
        style = extract_style(name_lower, brand_lower)

        if fit:
            stats["fit"] += 1
        if material:
            stats["material"] += 1
        if style:
            stats["style"] += 1
        if occasion:
            stats["occasion"] += 1

        cur.execute(update_sql, (style, fit, occasion, material, row["product_id"]))

        if (i + 1) % 10000 == 0:
            conn.commit()
            elapsed = time.time() - t0
            print(f"  [{i+1}/{len(rows)}] {(i+1)/elapsed:.0f}/sec")

    conn.commit()
    elapsed = time.time() - t0

    print(f"\nDone in {elapsed:.1f}s — {len(rows)} products:")
    print(f"  fit detected:      {stats['fit']:,} ({stats['fit']*100//len(rows)}%)")
    print(f"  material detected: {stats['material']:,} ({stats['material']*100//len(rows)}%)")
    print(f"  style detected:    {stats['style']:,} ({stats['style']*100//len(rows)}%)")
    print(f"  occasion detected: {stats['occasion']:,} ({stats['occasion']*100//len(rows)}%)")

    cur.close()
    conn.close()
    return len(rows)


if __name__ == "__main__":
    total = 0
    while True:
        n = run()
        total += n
        if n == 0:
            break
    print(f"\nTotal rules-enriched: {total:,}")
