#!/usr/bin/env python3
"""StockX GraphQL scraper → PostgreSQL."""

import asyncio
import aiohttp
import json
import time
import sys
import os
import hashlib
import psycopg2
from pathlib import Path

DB_DSN = "dbname=fashion_search user=postgres host=/var/run/postgresql"
GRAPHQL_URL = "https://gateway.stockx.com/api/graphql"
HEADERS = {
    "Content-Type": "application/json",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "apollographql-client-name": "iron-atlas",
}

QUERY = """
query Browse($q: String!, $pg: BrowsePageInput) {
  browse(query: $q, page: $pg) {
    results {
      pageInfo { limit page }
      edges {
        node {
          ... on Product {
            id title brand primaryCategory urlKey
            media { thumbUrl smallImageUrl imageUrl }
            market {
              salesInformation { lastSale lastSaleDate salesLast72Hours }
            }
            traits { name value }
          }
        }
      }
    }
  }
}
"""

# Search queries covering different styles/categories
SEARCH_QUERIES = [
    # Luxury / Designer
    "rick owens", "balenciaga", "gucci", "prada", "louis vuitton",
    "bottega veneta", "saint laurent", "givenchy", "valentino", "versace",
    "alexander mcqueen", "burberry", "fendi", "loewe", "celine",
    "dior", "tom ford", "off-white", "palm angels", "amiri",
    "chrome hearts", "rhude", "fear of god", "essentials fog",
    "vetements", "maison margiela", "jil sander", "acne studios",
    "our legacy", "lemaire", "comme des garcons", "undercover",
    "raf simons", "helmut lang", "issey miyake", "yohji yamamoto",
    # Old Money / Quiet Luxury
    "loro piana", "brunello cucinelli", "the row", "zegna",
    "ralph lauren", "polo ralph lauren", "brooks brothers",
    "barbour", "moncler",
    # Streetwear
    "supreme", "stussy", "palace", "a bathing ape bape",
    "human made", "neighborhood japan", "wtaps",
    "gallery dept", "eric emanuel", "kith",
    # Sneakers (major)
    "jordan 1", "jordan 4", "jordan 11", "jordan 3",
    "yeezy 350", "yeezy 500", "yeezy 700", "yeezy slide",
    "nike dunk", "nike air force 1", "nike air max 1",
    "nike air max 90", "nike air max 97",
    "new balance 550", "new balance 2002r", "new balance 990",
    "adidas samba", "adidas gazelle", "adidas campus",
    "asics gel kayano", "asics gel lyte",
    "salomon xt-6", "salomon speedcross",
    # Apparel categories
    "hoodie", "crewneck sweatshirt", "varsity jacket",
    "leather jacket", "denim jacket", "puffer jacket",
    "cargo pants", "track pants", "jeans baggy",
    "graphic tee vintage", "flannel shirt",
    # Accessories
    "sunglasses designer", "belt designer", "scarf luxury",
    "watch luxury", "cap snapback", "beanie designer",
    "backpack designer", "crossbody bag",
    # Archive / Grail pieces
    "erd", "rick owens ramones", "rick owens geobasket",
    "number nine", "kapital",
    "stone island", "cp company",
    "arc'teryx", "acronym",
]


def get_image_url(media: dict) -> str:
    """Get best quality image URL, remove size params for full res."""
    url = media.get("imageUrl") or media.get("smallImageUrl") or media.get("thumbUrl") or ""
    # Get clean URL without resize params
    if "?" in url:
        base = url.split("?")[0]
        return base + "?fit=fill&bg=FFFFFF&w=700&h=500&fm=webp&auto=compress&q=90&trim=color"
    return url


def make_product_id(stockx_id: str) -> str:
    return f"stockx_{stockx_id.replace('-', '')[:16]}"


async def fetch_page(session: aiohttp.ClientSession, query: str, page: int) -> list[dict]:
    """Fetch one page of results."""
    payload = {
        "query": QUERY,
        "variables": {"q": query, "pg": {"index": page, "limit": 40}},
    }
    try:
        async with session.post(GRAPHQL_URL, json=payload, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=15)) as resp:
            if resp.status != 200:
                return []
            data = await resp.json()
            edges = data.get("data", {}).get("browse", {}).get("results", {}).get("edges", [])
            return [e["node"] for e in edges if e.get("node", {}).get("id")]
    except Exception as e:
        print(f"  Error fetching {query} p{page}: {e}")
        return []


async def scrape_query(session: aiohttp.ClientSession, query: str, max_pages: int = 25) -> list[dict]:
    """Scrape all pages for a query."""
    all_products = []
    for page in range(1, max_pages + 1):
        products = await fetch_page(session, query, page)
        if not products:
            break
        all_products.extend(products)
        if len(products) < 40:
            break
        await asyncio.sleep(0.3)  # rate limiting
    return all_products


def save_to_db(products: list[dict], conn) -> tuple[int, int]:
    """Save products to PostgreSQL. Returns (inserted, skipped)."""
    cur = conn.cursor()
    inserted = 0
    skipped = 0

    for p in products:
        pid = make_product_id(p["id"])
        traits = {t["name"]: t["value"] for t in (p.get("traits") or [])}
        media = p.get("media", {})
        market = p.get("market", {}).get("salesInformation", {})

        image_url = get_image_url(media)
        price = market.get("lastSale") or 0
        retail_price = None
        try:
            retail_price = float(traits.get("Retail Price", 0))
        except (ValueError, TypeError):
            pass

        color = traits.get("Color", traits.get("Colorway", ""))
        gender = traits.get("Gender", "")
        category = p.get("primaryCategory", "")
        url = f"https://stockx.com/{p.get('urlKey', '')}"

        try:
            cur.execute("""
                INSERT INTO products (id, name, brand, category, color, gender,
                    price, original_price, currency, image_url, url, source, product_type)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'USD', %s, %s, 'stockx', %s)
                ON CONFLICT (id) DO NOTHING
            """, (
                pid,
                p.get("title", ""),
                p.get("brand", ""),
                category,
                color,
                gender,
                price if price else (retail_price or 0),
                retail_price,
                image_url,
                url,
                category,
            ))
            if cur.rowcount > 0:
                inserted += 1
            else:
                skipped += 1
        except Exception as e:
            conn.rollback()
            skipped += 1
            continue

    conn.commit()
    cur.close()
    return inserted, skipped


async def main():
    queries = SEARCH_QUERIES
    if len(sys.argv) > 1:
        queries = sys.argv[1:]

    conn = psycopg2.connect(DB_DSN)
    total_inserted = 0
    total_skipped = 0
    seen_ids = set()

    # Check existing stockx products
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM products WHERE source='stockx'")
    existing = cur.fetchone()[0]
    cur.close()
    print(f"Existing StockX products: {existing}")

    async with aiohttp.ClientSession() as session:
        for i, query in enumerate(queries):
            print(f"[{i+1}/{len(queries)}] Searching: {query}...", end=" ", flush=True)
            products = await scrape_query(session, query)

            # Deduplicate within this run
            unique = []
            for p in products:
                if p["id"] not in seen_ids:
                    seen_ids.add(p["id"])
                    unique.append(p)

            ins, skip = save_to_db(unique, conn)
            total_inserted += ins
            total_skipped += skip
            print(f"got {len(products)}, unique {len(unique)}, new {ins}")

            await asyncio.sleep(0.5)  # pause between queries

    conn.close()
    print(f"\nDone! Inserted: {total_inserted}, Skipped: {total_skipped}")
    print(f"Total unique scraped: {len(seen_ids)}")


if __name__ == "__main__":
    asyncio.run(main())
