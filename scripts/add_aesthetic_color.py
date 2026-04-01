#!/usr/bin/env python3
"""
Add normalized color and aesthetic columns to categorized CSV.
No API calls — pure brand→aesthetic mapping + color normalization.
"""
import csv
import re
from pathlib import Path

INPUT_CSV = Path("/home/fashion-search/data/legal_items_clean_categorized.csv")
OUTPUT_CSV = Path("/home/fashion-search/data/legal_items_clean_final.csv")

# ── Brand → Aesthetic mapping ──
# Covers top ~200 brands by volume

AESTHETIC_MAP = {
    # streetwear
    "streetwear": [
        "Supreme", "Stussy", "BAPE", "A Bathing Ape", "Bape", "Palace",
        "Palace Skateboards", "Kith", "Kith Women", "Kith Kids",
        "Human Made", "Neighborhood", "WTAPS", "Wtaps", "OBEY Clothing",
        "The Hundreds", "Billionaire Boys Club", "Icecream", "HUF", "Huf",
        "Noah", "Brain Dead", "Pleasures", "Eric Emanuel", "Honor The Gift",
        "Rhude", "Palm Angels", "BODE New York", "Gallery Dept.",
        "Aries Arise", "Online Ceramics", "Online Ceramics Too",
        "Enfants Riches Deprimes", "Essentials", "Fear of God Essentials",
        "Carhartt WIP", "C.P. Company", "Stone Island", "PANGAIA",
        "OFF-WHITE", "Off-White", "Vetements", "Feature", "RETURNS V2",
    ],
    # luxury
    "luxury": [
        "Prada", "Gucci", "Louis Vuitton", "Dior", "Fendi", "Versace",
        "Balenciaga", "Bottega Veneta", "Alexander McQueen", "Valentino",
        "Celine", "Saint Laurent", "Saint Laurent Paris", "Givenchy",
        "Moncler", "Burberry", "Tom Ford", "Dolce & Gabbana", "Moschino",
        "Brunello Cucinelli", "Hermes", "Chanel", "LOEWE", "Loewe",
        "Marni", "Simone Rocha", "Isabel Marant",
    ],
    # avant_garde
    "avant_garde": [
        "RICK OWENS", "Rick Owens", "Rick Owens Drkshdw",
        "Yohji Yamamoto", "Yohji Yamamoto POUR HOMME", "Y's", "LIMI feu", "S'YTE",
        "Comme des Garcons", "Comme des Garcons Homme Plus", "Comme des Garcons PLAY",
        "Rei Kawakubo", "Junya Watanabe", "Sacai", "Issey Miyake",
        "Maison Margiela", "Ann Demeulemeester", "ANN DEMEULEMEESTER",
        "Helmut Lang", "Raf Simons", "Julius", "Boris Bidjan Saberi",
        "Carol Christian Poell", "Takahiromiyashita The Soloist.",
        "Undercover", "Number (N)ine", "AMIRI", "Amiri",
        "Acne Studios", "Our Legacy", "Lemaire", "LEMAIRE",
        "JW Anderson", "Dries Van Noten", "Thom Browne, Inc",
        "Jil Sander", "The Row", "Toteme - INT", "A.P.C.",
        "Ami Paris", "Casablanca", "MSGM Markets",
        "Kapital", "Visvim", "Needles", "DOSHABURI",
    ],
    # sportswear
    "sportswear": [
        "Nike", "NIKE", "Adidas", "adidas", "Adidas Originals",
        "Jordan", "New Balance", "ASICS", "Asics", "Puma",
        "Salomon", "On", "Converse", "Vans", "Arc'teryx",
        "The North Face", "Moose Knuckles",
    ],
    # minimalist
    "minimalist": [
        "Everlane", "The Frankie Shop", "CLUB MONACO", "Uniqlo",
        "AGOLDE", "Merz b. Schwanen", "Freitag",
    ],
    # fast_fashion
    "fast_fashion": [
        "H&M",
    ],
    # americana
    "americana": [
        "Polo Ralph Lauren", "RRL", "Ralph Lauren",
    ],
    # vintage
    "vintage": [
        "Vintage", "Japanese Brand", "Band Tees × Vintage", "Designer",
        "New Lobster Limited",
    ],
    # outdoor
    "outdoor": [
        "Dr. Martens", "Birkenstock",
    ],
}

# Invert: brand_name -> aesthetic
BRAND_TO_AESTHETIC = {}
for aesthetic, brands in AESTHETIC_MAP.items():
    for brand in brands:
        BRAND_TO_AESTHETIC[brand.lower()] = aesthetic

# ── Color normalization ──
COLOR_MAP = {
    # black
    "black": ["black", "noir", "nero", "schwarz", "blk", "onyx", "charcoal", "jet", "ebony", "midnight"],
    # white
    "white": ["white", "blanc", "bianco", "weiss", "wht", "ivory", "cream", "off-white", "off white",
              "chalk", "pearl", "snow", "bone", "ecru", "natural", "sail", "alabaster"],
    # gray
    "gray": ["gray", "grey", "gris", "grigio", "grau", "silver", "ash", "slate", "cement",
             "heather", "pewter", "steel", "graphite", "smoke", "fog", "stone"],
    # navy
    "navy": ["navy", "navy blue", "dark blue", "marine"],
    # blue
    "blue": ["blue", "bleu", "blu", "azul", "cobalt", "royal", "indigo", "denim", "sky",
             "teal", "aqua", "turquoise", "sapphire", "cyan", "ocean", "atlantic", "pacific",
             "azure", "cerulean", "cornflower", "periwinkle"],
    # red
    "red": ["red", "rouge", "rosso", "rot", "crimson", "scarlet", "burgundy", "maroon",
            "wine", "cherry", "ruby", "cardinal", "vermillion", "oxblood", "brick", "rust"],
    # pink
    "pink": ["pink", "rose", "rosa", "blush", "coral", "salmon", "fuchsia", "magenta",
             "mauve", "dusty rose", "hot pink", "bubblegum"],
    # green
    "green": ["green", "vert", "verde", "grün", "olive", "khaki", "sage", "mint", "forest",
              "emerald", "lime", "moss", "army", "hunter", "jade", "pine", "spruce", "teal green"],
    # brown
    "brown": ["brown", "brun", "marrone", "braun", "tan", "camel", "cognac", "chocolate",
              "espresso", "mocha", "coffee", "walnut", "chestnut", "tobacco", "taupe",
              "sand", "beige", "khaki brown", "sienna", "umber", "hazel", "amber"],
    # beige
    "beige": ["beige", "nude", "oatmeal", "wheat", "linen", "vanilla", "champagne",
              "biscuit", "caramel", "butterscotch", "honey", "straw"],
    # yellow
    "yellow": ["yellow", "jaune", "giallo", "gelb", "gold", "golden", "mustard", "lemon",
               "canary", "saffron", "amber", "marigold", "ochre"],
    # orange
    "orange": ["orange", "tangerine", "peach", "apricot", "terracotta", "copper", "burnt orange",
               "pumpkin", "papaya", "mango", "clay"],
    # purple
    "purple": ["purple", "violet", "lilac", "lavender", "plum", "mauve", "eggplant",
               "amethyst", "grape", "orchid", "aubergine", "iris", "wisteria"],
    # multi
    "multi": ["multi", "multicolor", "multicolour", "tie dye", "tie-dye", "rainbow",
              "patchwork", "camo", "camouflage", "print", "pattern", "floral", "plaid",
              "check", "stripe", "animal"],
}

# Build lookup: keyword -> normalized color
COLOR_LOOKUP = {}
for norm_color, keywords in COLOR_MAP.items():
    for kw in keywords:
        COLOR_LOOKUP[kw.lower()] = norm_color


def normalize_color(raw_color: str) -> str:
    """Normalize a color string to a standard color name."""
    if not raw_color:
        return ""
    raw = raw_color.strip().lower()

    # Direct match
    if raw in COLOR_LOOKUP:
        return COLOR_LOOKUP[raw]

    # Check if any keyword is contained in the raw color
    # Prioritize longer matches first
    sorted_keywords = sorted(COLOR_LOOKUP.keys(), key=len, reverse=True)
    for kw in sorted_keywords:
        if kw in raw:
            return COLOR_LOOKUP[kw]

    return ""


def get_aesthetic(brand: str) -> str:
    """Get aesthetic from brand name."""
    if not brand:
        return ""
    return BRAND_TO_AESTHETIC.get(brand.strip().lower(), "")


def main():
    print(f"Reading {INPUT_CSV}...")

    rows = []
    with open(INPUT_CSV) as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames
        for row in reader:
            rows.append(row)

    print(f"Loaded {len(rows):,} products")

    # Add new columns
    new_fields = list(fieldnames) + ["color_norm", "aesthetic"]

    stats_color = 0
    stats_aesthetic = 0

    for row in rows:
        color = normalize_color(row.get("color", ""))
        aesthetic = get_aesthetic(row.get("brand", ""))

        row["color_norm"] = color
        row["aesthetic"] = aesthetic

        if color:
            stats_color += 1
        if aesthetic:
            stats_aesthetic += 1

    print(f"\nWriting {OUTPUT_CSV}...")
    with open(OUTPUT_CSV, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=new_fields)
        writer.writeheader()
        writer.writerows(rows)

    print(f"\nDone!")
    print(f"  Color normalized: {stats_color:,} / {len(rows):,} ({stats_color*100//len(rows)}%)")
    print(f"  Aesthetic mapped: {stats_aesthetic:,} / {len(rows):,} ({stats_aesthetic*100//len(rows)}%)")
    print(f"  Output: {OUTPUT_CSV}")


if __name__ == "__main__":
    main()
