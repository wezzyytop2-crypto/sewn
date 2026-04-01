#!/usr/bin/env python3
"""Universal Shopify store scraper → PostgreSQL.
Uses the /products.json endpoint available on most Shopify stores."""

import asyncio
import aiohttp
import time
import sys
import psycopg2

DB_DSN = "dbname=fashion_search user=postgres"

# Stores to scrape: (domain, source_id, default_brand, gender_default, price_segment)
STORES = [
    # Streetwear / Hype
    ("www.kith.com", "kith", "Kith", "", "mid"),
    ("www.stussy.com", "stussy", "Stüssy", "", "mid"),
    ("www.palaceskateboards.com", "palace", "Palace", "", "mid"),
    ("www.fearofgod.com", "fearofgod", "Fear of God", "", "luxury"),
    # Designer / Luxury
    ("www.rickowens.eu", "rickowens", "Rick Owens", "", "luxury"),
    ("www.amiparis.com", "ami", "AMI Paris", "", "luxury"),
    ("www.a-cold-wall.com", "acoldwall", "A-COLD-WALL*", "", "mid"),
    # Classic / Old Money
    ("www.clubmonaco.com", "clubmonaco", "Club Monaco", "", "mid"),
    ("www.everlane.com", "everlane", "Everlane", "", "budget"),
    # Multi-brand curated stores
    ("goodhoodstore.com", "goodhood", "", "", "mid"),
    ("bdgastore.com", "bodega", "", "", "mid"),
    # Emerging / Indie brands
    ("www.colebuxton.com", "colebuxton", "Cole Buxton", "", "mid"),
    ("www.representclo.com", "represent", "Represent", "", "mid"),
    ("www.dailypaperclothing.com", "dailypaper", "Daily Paper", "", "mid"),
    ("www.aimeleondore.com", "ald", "Aimé Leon Dore", "", "mid"),
    ("www.storymfg.com", "storymfg", "Story mfg.", "", "mid"),
    ("www.fillingpieces.com", "fillingpieces", "Filling Pieces", "", "mid"),
    ("www.nahmias.com", "nahmias", "NAHMIAS", "", "luxury"),
    ("www.corteiz.com", "corteiz", "Corteiz", "", "mid"),
    ("www.pangaia.com", "pangaia", "PANGAIA", "", "mid"),
    ("www.misbhv.com", "misbhv", "MISBHV", "", "mid"),
    ("www.gcds.com", "gcds", "GCDS", "", "mid"),
    ("www.nanushka.com", "nanushka", "Nanushka", "", "mid"),
    ("www.sunnei.it", "sunnei", "Sunnei", "", "mid"),
    ("www.coperni.com", "coperni", "Coperni", "", "mid"),
    ("us.rains.com", "rains", "Rains", "", "budget"),
    ("www.bodenewyork.com", "bode", "BODE", "", "luxury"),
    ("www.heliotemil.com", "heliotemil", "HELIOT EMIL", "", "mid"),
    ("www.thefrankieshop.com", "frankieshop", "The Frankie Shop", "", "mid"),
    ("www.aninebing.com", "aninebing", "Anine Bing", "WOMEN", "mid"),
    ("www.sportyandrich.com", "sportyrich", "Sporty & Rich", "", "mid"),
    # sewn.network indie brands
    ("www.aretestudios.com", "arete", "Arete Studios", "", "mid"),
    ("twofold.la", "twofold", "TWO FOLD", "", "mid"),
    ("www.wearvybes.com", "vybes", "VYBES", "", "mid"),
    ("www.dirkdoe.com", "dirkdoe", "Dirk Doe", "", "mid"),
    ("www.heartzstudios.com", "heartz", "HEARTZ", "", "mid"),
    ("www.hidemytears.com", "hidemytears", "Hidemytears", "", "mid"),
    ("www.miqo.us", "miqo", "MIQO", "", "mid"),
    ("www.jodezi.com", "jodezi", "Jodezi", "", "mid"),
    # Avant-garde / Archive multi-brand stores
    ("www.antonioli.eu", "antonioli", "", "", "luxury"),
    ("www.hlorenzo.com", "hlorenzo", "", "", "luxury"),
    ("www.machine-a.com", "machinea", "", "", "luxury"),
    ("www.doshaburi.com", "doshaburi", "", "", "luxury"),
    ("www.brownsfashion.com", "browns", "", "", "luxury"),
    # Niche designers direct
    ("www.theshopyohjiyamamoto.com", "yohji", "Yohji Yamamoto", "", "luxury"),
    ("www.simonerocha.com", "simonerocha", "Simone Rocha", "WOMEN", "luxury"),
    ("www.ziggychen.com", "ziggychen", "Ziggy Chen", "", "luxury"),
    ("www.isaacsellam.com", "isaacsellam", "Isaac Sellam", "", "luxury"),
    ("www.taichimurakami.com", "taichimurakami", "Taichi Murakami", "", "luxury"),
    ("www.youmustcreate.com", "ymc", "YMC", "", "mid"),
    ("www.theshopcompany.com", "shopcompany", "", "", "mid"),
    # Luxury designers
    ("www.thombrowne.com", "thombrowne", "Thom Browne", "", "luxury"),
    ("www.sacai.jp", "sacai", "Sacai", "", "luxury"),
    ("www.isabelmarant.com", "isabelmarant", "Isabel Marant", "WOMEN", "luxury"),
    ("www.msgm.it", "msgm", "MSGM", "", "mid"),
    ("www.moschino.com", "moschino", "Moschino", "", "luxury"),
    ("www.lemaire.fr", "lemaire", "Lemaire", "", "luxury"),
    ("www.jwanderson.com", "jwanderson", "JW Anderson", "", "luxury"),
    ("www.amiri.com", "amiri", "AMIRI", "", "luxury"),
    ("www.hyeinseo.com", "hyeinseo", "Hyein Seo", "", "luxury"),
    ("shop.doverstreetmarket.com", "dsm", "", "", "luxury"),
    # Contemporary
    ("www.apc-us.com", "apc", "A.P.C.", "", "mid"),
    ("www.toteme-studio.com", "toteme", "TOTEME", "", "mid"),
    ("www.agolde.com", "agolde", "AGOLDE", "", "mid"),
    ("www.rouje.com", "rouje", "Rouje", "WOMEN", "mid"),
    ("www.tedbaker.com", "tedbaker", "Ted Baker", "", "mid"),
    ("www.johnelliott.com", "johnelliott", "John Elliott", "", "mid"),
    ("www.mooseknucklescanada.com", "mooseknuckles", "Moose Knuckles", "", "mid"),
    # Streetwear
    ("us.bape.com", "bape", "BAPE", "", "mid"),
    ("www.bbcicecream.com", "bbc", "Billionaire Boys Club", "", "mid"),
    ("www.thehundreds.com", "thehundreds", "The Hundreds", "", "mid"),
    ("www.undefeated.com", "undefeated", "Undefeated", "", "mid"),
    ("www.hufworldwide.com", "huf", "HUF", "", "mid"),
    ("www.obeyclothing.com", "obey", "OBEY", "", "mid"),
    ("www.wearebraindead.com", "braindead", "Brain Dead", "", "mid"),
    ("www.online-ceramics.com", "onlineceramics", "Online Ceramics", "", "mid"),
    ("www.noahny.com", "noah", "Noah", "", "mid"),
    ("www.ariesarise.com", "aries", "Aries", "", "mid"),
    # Big multi-brand boutiques
    ("www.slamjam.com", "slamjam", "", "", "mid"),
    ("www.cultizm.com", "cultizm", "", "", "mid"),
    ("www.gravitypope.com", "gravitypope", "", "", "mid"),
    ("www.feature.com", "feature", "", "", "mid"),
    ("www.havenshop.com", "haven", "", "", "mid"),
    ("www.notre-shop.com", "notre", "", "", "mid"),
    ("www.cncpts.com", "concepts", "", "", "mid"),
    ("www.packershoes.com", "packer", "", "", "mid"),
    ("www.a-ma-maniere.com", "amamaniere", "", "", "mid"),
    ("www.unionlosangeles.com", "union", "", "", "mid"),
    ("www.nomadshop.net", "nomad", "", "", "mid"),
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
}

PAGE_SIZE = 250  # Shopify max


def guess_gender(title: str, tags: list, product_type: str) -> str:
    """Guess gender from product data."""
    all_text = f"{title} {product_type} {' '.join(tags)}".lower()
    if any(w in all_text for w in ["women", "womens", "woman", "ladies", "female"]):
        return "WOMEN"
    if any(w in all_text for w in [" men ", "mens", " man ", " male"]):
        return "MEN"
    return ""


def guess_category(title: str, product_type: str) -> str:
    """Guess category from title and product_type."""
    text = f"{title} {product_type}".lower()
    if any(w in text for w in ["jacket", "coat", "blazer", "parka", "vest", "outerwear", "bomber"]):
        return "outerwear"
    if any(w in text for w in ["pants", "trousers", "jeans", "shorts", "chinos", "joggers", "bottom"]):
        return "bottoms"
    if any(w in text for w in ["shirt", "top", "blouse", "tee", "t-shirt", "polo", "tank"]):
        return "tops"
    if any(w in text for w in ["dress", "skirt"]):
        return "dresses"
    if any(w in text for w in ["sweater", "hoodie", "sweatshirt", "cardigan", "knit", "pullover", "fleece"]):
        return "knitwear"
    if any(w in text for w in ["shoe", "sneaker", "boot", "sandal", "loafer", "heel", "footwear", "runner"]):
        return "shoes"
    if any(w in text for w in ["bag", "hat", "cap", "scarf", "belt", "sunglasses", "watch", "jewelry", "accessory", "wallet", "keychain"]):
        return "accessories"
    return product_type.lower() if product_type else ""


async def fetch_page(session: aiohttp.ClientSession, domain: str, page: int) -> list:
    """Fetch one page of products from a Shopify store."""
    url = f"https://{domain}/products.json?limit={PAGE_SIZE}&page={page}"
    try:
        async with session.get(url, headers=HEADERS,
                               timeout=aiohttp.ClientTimeout(total=20)) as resp:
            if resp.status != 200:
                return []
            data = await resp.json()
            return data.get("products", [])
    except Exception as e:
        print(f"  Error {domain} p{page}: {e}")
        return []


def save_to_db(products: list, source_id: str, default_brand: str, gender_default: str, conn) -> tuple[int, int]:
    """Save Shopify products to PostgreSQL."""
    cur = conn.cursor()
    inserted = 0
    skipped = 0

    for p in products:
        shopify_id = p.get("id", "")
        if not shopify_id:
            continue

        pid = f"{source_id}_{shopify_id}"
        title = p.get("title", "")
        vendor = p.get("vendor", default_brand) or default_brand
        product_type = p.get("product_type", "")
        tags = p.get("tags", [])

        # Get first variant for price
        variants = p.get("variants", [])
        price = 0
        if variants:
            try:
                price = float(variants[0].get("price", 0))
            except (ValueError, TypeError):
                pass

        # Get first image
        images = p.get("images", [])
        image_url = images[0]["src"] if images else ""

        # Remove Shopify CDN size params for full resolution
        if image_url and "?" in image_url:
            image_url = image_url.split("?")[0]

        gender = guess_gender(title, tags, product_type) or gender_default
        category = guess_category(title, product_type)

        # URL
        handle = p.get("handle", "")
        url = f"https://{source_id}.com/products/{handle}" if handle else ""

        try:
            cur.execute("""
                INSERT INTO products (id, name, brand, category, color, gender,
                    price, currency, image_url, url, source, product_type)
                VALUES (%s, %s, %s, %s, %s, %s, %s, 'USD', %s, %s, %s, %s)
                ON CONFLICT (id) DO NOTHING
            """, (
                pid, title, vendor, category, "", gender,
                price, image_url, url, source_id, product_type.lower(),
            ))
            if cur.rowcount > 0:
                inserted += 1
            else:
                skipped += 1
        except Exception:
            conn.rollback()
            skipped += 1

    conn.commit()
    cur.close()
    return inserted, skipped


async def scrape_store(session: aiohttp.ClientSession, domain: str, source_id: str,
                       default_brand: str, gender_default: str, conn) -> tuple[int, int]:
    """Scrape all products from one Shopify store."""
    total_inserted = 0
    total_skipped = 0
    page = 1

    while True:
        products = await fetch_page(session, domain, page)
        if not products:
            break

        ins, skip = save_to_db(products, source_id, default_brand, gender_default, conn)
        total_inserted += ins
        total_skipped += skip

        if page % 10 == 0:
            print(f"  [{source_id}] Page {page}: +{total_inserted} new", flush=True)

        if len(products) < PAGE_SIZE:
            break

        page += 1
        await asyncio.sleep(0.5)  # be polite

    print(f"  [{source_id}] DONE ({page} pages): {total_inserted} new, {total_skipped} dup")
    return total_inserted, total_skipped


async def main():
    conn = psycopg2.connect(DB_DSN)

    stores = STORES
    if len(sys.argv) > 1:
        # Filter to specific store(s)
        stores = [s for s in STORES if s[1] in sys.argv[1:]]
        if not stores:
            print(f"Unknown store(s): {sys.argv[1:]}. Available: {[s[1] for s in STORES]}")
            return

    # Show existing counts
    cur = conn.cursor()
    for _, source_id, _, _, _ in stores:
        cur.execute("SELECT COUNT(*) FROM products WHERE source=%s", (source_id,))
        existing = cur.fetchone()[0]
        if existing > 0:
            print(f"  Existing {source_id}: {existing}")
    cur.close()

    total_ins = 0
    total_skip = 0

    async with aiohttp.ClientSession() as session:
        for domain, source_id, default_brand, gender_default, _ in stores:
            print(f"\nScraping {domain} ({source_id})...")
            try:
                ins, skip = await scrape_store(session, domain, source_id, default_brand, gender_default, conn)
                total_ins += ins
                total_skip += skip
            except Exception as e:
                print(f"  [{source_id}] ERROR: {e}")

    conn.close()
    print(f"\nDone! Inserted: {total_ins}, Skipped: {total_skip}")


if __name__ == "__main__":
    asyncio.run(main())
