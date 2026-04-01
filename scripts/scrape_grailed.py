#!/usr/bin/env python3
"""Grailed Algolia scraper → PostgreSQL."""

import asyncio
import aiohttp
import json
import time
import sys
import psycopg2
from urllib.parse import quote_plus

DB_DSN = "dbname=fashion_search user=postgres"
ALGOLIA_URL = "https://mnrwefss2q-dsn.algolia.net/1/indexes/Listing_production/query"
ALGOLIA_HEADERS = {
    "Content-Type": "application/json",
    "X-Algolia-Application-Id": "MNRWEFSS2Q",
    "X-Algolia-API-Key": "a3a4de2e05d9e9b463911705fb6323ad",
}

# Searches covering archive, designer, streetwear, etc.
SEARCH_QUERIES = [
    # Archive / Avant-garde
    "raf simons archive", "raf simons", "helmut lang vintage", "helmut lang",
    "martin margiela", "maison margiela", "comme des garcons", "cdg",
    "yohji yamamoto", "issey miyake", "undercover jun takahashi",
    "number nine", "julius", "carol christian poell", "boris bidjan saberi",
    "ann demeulemeester", "dries van noten", "rick owens",
    "rick owens drkshdw", "raf simons x fred perry",
    # Japanese designers
    "kapital", "needles", "visvim", "neighborhood", "wtaps",
    "sacai", "junya watanabe", "comme des garcons homme plus",
    "takahiromiyashita thesoloist",
    # Luxury
    "gucci", "prada", "louis vuitton", "balenciaga", "bottega veneta",
    "saint laurent", "celine", "dior homme", "tom ford", "givenchy",
    "valentino", "versace", "fendi", "loewe", "burberry",
    "alexander mcqueen", "chrome hearts",
    # Quiet luxury
    "loro piana", "brunello cucinelli", "the row", "lemaire",
    "jil sander", "acne studios", "our legacy", "apc",
    # Streetwear
    "supreme", "palace", "stussy", "bape", "human made",
    "off-white", "fear of god", "essentials", "gallery dept",
    "rhude", "amiri", "palm angels", "vetements",
    "stone island", "cp company", "arc'teryx",
    # ERD and niche
    "erd", "enfants riches deprimes",
    # Categories
    "leather jacket", "denim jacket vintage", "bomber jacket",
    "military jacket", "varsity jacket",
    "cargo pants", "flared pants", "wide leg pants",
    "vintage band tee", "graphic tee",
    "designer boots", "platform shoes",
    "archive hoodie", "distressed sweater",
    # Styles
    "avant garde", "grunge", "punk", "goth",
    "workwear vintage", "military surplus",
]


async def search_algolia(session: aiohttp.ClientSession, query: str, page: int = 0,
                         hits_per_page: int = 100) -> dict:
    """Query Grailed's Algolia index."""
    params = (f"query={quote_plus(query)}&hitsPerPage={hits_per_page}&page={page}")
    payload = {"params": params}
    try:
        async with session.post(ALGOLIA_URL, json=payload, headers=ALGOLIA_HEADERS,
                                timeout=aiohttp.ClientTimeout(total=15)) as resp:
            if resp.status != 200:
                return {"hits": [], "nbPages": 0}
            return await resp.json()
    except Exception as e:
        print(f"  Error: {e}")
        return {"hits": [], "nbPages": 0}


def save_to_db(hits: list[dict], conn) -> tuple[int, int]:
    """Save Grailed listings to PostgreSQL."""
    cur = conn.cursor()
    inserted = 0
    skipped = 0

    for h in hits:
        pid = f"grailed_{h['id']}"
        cover = h.get("cover_photo", {})
        image_url = cover.get("url") or cover.get("image_url") or ""

        designer = h.get("designer_names", "")
        title = h.get("title", "")
        category = h.get("category", "")
        color = h.get("color", "")
        price = h.get("price", 0)
        condition = h.get("condition", "")
        styles = ", ".join(h.get("styles", []))
        department = h.get("department", "")
        strata = h.get("strata", "")  # grailed / hype / sartorial

        # Map department to gender
        gender = ""
        if department == "menswear":
            gender = "MEN"
        elif department == "womenswear":
            gender = "WOMEN"

        # Build description from available data
        desc_parts = [title]
        if condition:
            desc_parts.append(f"Condition: {condition.replace('is_', '').replace('_', ' ')}")
        if styles:
            desc_parts.append(f"Style: {styles}")
        if strata:
            desc_parts.append(f"Market: {strata}")
        description = " | ".join(desc_parts)

        url = f"https://www.grailed.com/listings/{h['id']}"

        try:
            cur.execute("""
                INSERT INTO products (id, name, brand, category, color, gender,
                    price, currency, image_url, url, source, product_type, description)
                VALUES (%s, %s, %s, %s, %s, %s, %s, 'USD', %s, %s, 'grailed', %s, %s)
                ON CONFLICT (id) DO NOTHING
            """, (
                pid, title, designer, category, color, gender,
                price, image_url, url, category, description,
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


async def main():
    queries = SEARCH_QUERIES
    if len(sys.argv) > 1:
        queries = sys.argv[1:]

    conn = psycopg2.connect(DB_DSN)

    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM products WHERE source='grailed'")
    existing = cur.fetchone()[0]
    cur.close()
    print(f"Existing Grailed products: {existing}")

    total_inserted = 0
    total_skipped = 0
    seen_ids = set()
    max_pages = 10  # 100 hits/page × 10 = 1000 per query

    async with aiohttp.ClientSession() as session:
        for i, query in enumerate(queries):
            print(f"[{i+1}/{len(queries)}] {query}...", end=" ", flush=True)
            query_new = 0

            for page in range(max_pages):
                data = await search_algolia(session, query, page=page)
                hits = data.get("hits", [])
                nb_pages = data.get("nbPages", 0)

                if not hits:
                    break

                # Filter sold/deleted, deduplicate
                unique = [h for h in hits
                          if h["id"] not in seen_ids
                          and not h.get("sold")
                          and not h.get("deleted")]
                for h in unique:
                    seen_ids.add(h["id"])

                ins, skip = save_to_db(unique, conn)
                total_inserted += ins
                total_skipped += skip
                query_new += ins

                if page + 1 >= nb_pages or page + 1 >= max_pages:
                    break

                await asyncio.sleep(0.1)

            print(f"pages={min(page+1, max_pages)}, new={query_new}")
            await asyncio.sleep(0.2)

    conn.close()
    print(f"\nDone! Inserted: {total_inserted}, Skipped: {total_skipped}")
    print(f"Total unique: {len(seen_ids)}")


if __name__ == "__main__":
    asyncio.run(main())
