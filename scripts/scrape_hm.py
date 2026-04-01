#!/usr/bin/env python3
"""H&M API scraper → PostgreSQL."""

import asyncio
import aiohttp
import time
import sys
import psycopg2

DB_DSN = "dbname=fashion_search user=postgres"
API_URL = "https://api.hm.com/search-services/v1/en_US/listing/resultpage"
PAGE_SIZE = 72

# Categories: (pageId, categoryId, gender)
CATEGORIES = [
    ("/men/view-all", "men_all", "MEN"),
    ("/women/view-all", "ladies_all", "WOMEN"),
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
}


async def fetch_page(session: aiohttp.ClientSession, page_id: str, category_id: str, page: int) -> dict:
    """Fetch one page of H&M products."""
    params = {
        "pageSource": "PLP",
        "page": page,
        "sort": "RELEVANCE",
        "pageId": page_id,
        "categoryId": category_id,
        "touchPoint": "DESKTOP",
        "page-size": PAGE_SIZE,
    }
    try:
        async with session.get(API_URL, params=params, headers=HEADERS,
                               timeout=aiohttp.ClientTimeout(total=20)) as resp:
            if resp.status != 200:
                return {"pagination": {}, "plpList": {"productList": []}}
            return await resp.json()
    except Exception as e:
        print(f"  Error page {page}: {e}")
        return {"pagination": {}, "plpList": {"productList": []}}


def guess_category(name: str) -> str:
    """Guess category from product name."""
    n = name.lower()
    if any(w in n for w in ["jacket", "coat", "blazer", "parka", "vest", "gilet"]):
        return "outerwear"
    if any(w in n for w in ["pants", "trousers", "jeans", "shorts", "chinos", "joggers"]):
        return "bottoms"
    if any(w in n for w in ["shirt", "top", "blouse", "tee", "t-shirt", "polo", "tank", "camisole"]):
        return "tops"
    if any(w in n for w in ["dress", "skirt"]):
        return "dresses"
    if any(w in n for w in ["sweater", "hoodie", "sweatshirt", "cardigan", "knit", "pullover"]):
        return "knitwear"
    if any(w in n for w in ["shoe", "sneaker", "boot", "sandal", "loafer", "heel", "mule", "slipper"]):
        return "shoes"
    if any(w in n for w in ["bag", "hat", "scarf", "belt", "sunglasses", "watch", "jewelry", "earring", "necklace"]):
        return "accessories"
    return ""


def save_to_db(products: list[dict], gender: str, conn) -> tuple[int, int]:
    """Save H&M products to PostgreSQL."""
    cur = conn.cursor()
    inserted = 0
    skipped = 0

    for p in products:
        article_id = p.get("id", "")
        if not article_id:
            skipped += 1
            continue

        pid = f"hm_{article_id}"
        name = p.get("productName", "")
        brand = p.get("brandName", "H&M")

        # Price
        prices = p.get("prices", [])
        price = 0
        original_price = None
        for pr in prices:
            if pr.get("priceType") == "redPrice":
                price = pr.get("price", 0)
            elif pr.get("priceType") == "whitePrice":
                if price == 0:
                    price = pr.get("price", 0)
                original_price = pr.get("price")

        # Main image
        images = p.get("images", [])
        image_url = images[0]["url"] if images else ""
        if not image_url:
            swatches = p.get("swatches", [])
            if swatches:
                image_url = swatches[0].get("productImage", "")

        # Color
        color = ""
        swatches = p.get("swatches", [])
        if swatches:
            color = swatches[0].get("colorName", "")

        # URL
        url_path = p.get("url", "")
        url = f"https://www2.hm.com{url_path}" if url_path else ""

        category = guess_category(name)

        try:
            cur.execute("""
                INSERT INTO products (id, name, brand, category, color, gender,
                    price, original_price, currency, image_url, url, source, product_type)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'USD', %s, %s, 'hm', %s)
                ON CONFLICT (id) DO NOTHING
            """, (
                pid, name, brand, category, color, gender,
                price, original_price, image_url, url, category,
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


async def scrape_category(session: aiohttp.ClientSession, page_id: str, category_id: str,
                          gender: str, conn, max_pages: int = 0) -> tuple[int, int]:
    """Scrape all pages for a category."""
    data = await fetch_page(session, page_id, category_id, 1)
    total_pages = data.get("pagination", {}).get("totalPages", 0)
    products = data.get("plpList", {}).get("productList", [])

    if max_pages > 0:
        total_pages = min(total_pages, max_pages)

    print(f"  [{page_id}] {total_pages} pages (~{total_pages * PAGE_SIZE} products)")

    total_inserted = 0
    total_skipped = 0

    ins, skip = save_to_db(products, gender, conn)
    total_inserted += ins
    total_skipped += skip

    for page in range(2, total_pages + 1):
        data = await fetch_page(session, page_id, category_id, page)
        products = data.get("plpList", {}).get("productList", [])

        if not products:
            print(f"  [{page_id}] Empty page {page}, stopping")
            break

        ins, skip = save_to_db(products, gender, conn)
        total_inserted += ins
        total_skipped += skip

        if page % 100 == 0:
            print(f"  [{page_id}] Page {page}/{total_pages}: +{total_inserted} new", flush=True)

        await asyncio.sleep(0.1)

    print(f"  [{page_id}] DONE: {total_inserted} new, {total_skipped} dup")
    return total_inserted, total_skipped


async def main():
    conn = psycopg2.connect(DB_DSN)

    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM products WHERE source='hm'")
    existing = cur.fetchone()[0]
    cur.close()
    print(f"Existing H&M products: {existing}")

    max_pages = 0
    if len(sys.argv) > 1:
        max_pages = int(sys.argv[1])
        print(f"Limiting to {max_pages} pages per category")

    total_ins = 0
    total_skip = 0

    async with aiohttp.ClientSession() as session:
        for page_id, category_id, gender in CATEGORIES:
            print(f"\nScraping {page_id} ({gender})...")
            ins, skip = await scrape_category(session, page_id, category_id, gender, conn, max_pages)
            total_ins += ins
            total_skip += skip

    conn.close()
    print(f"\nDone! Inserted: {total_ins}, Skipped: {total_skip}")
    print(f"Total H&M products: {existing + total_ins}")


if __name__ == "__main__":
    asyncio.run(main())
