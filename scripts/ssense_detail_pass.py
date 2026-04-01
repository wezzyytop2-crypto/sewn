"""
SSENSE second pass: visit each product page to collect:
- All image URLs (multiple per product)
- Color
- Description
Resumable — saves progress.

Usage:
    python scripts/ssense_detail_pass.py
    python scripts/ssense_detail_pass.py --resume
"""

import argparse
import json
import re
import sqlite3
import sys
import io
import time
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

DB_PATH = str(Path(__file__).parent.parent / "data" / "catalog.db")
PROGRESS_FILE = Path(__file__).parent.parent / "data" / "ssense_detail_progress.json"


def init_db():
    conn = sqlite3.connect(DB_PATH)
    # Add description column if missing
    try:
        conn.execute("ALTER TABLE products ADD COLUMN description TEXT DEFAULT ''")
        conn.commit()
    except Exception:
        pass  # column already exists

    # Create product_images table
    conn.execute("""
        CREATE TABLE IF NOT EXISTS product_images (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id TEXT NOT NULL,
            image_url TEXT NOT NULL,
            position INTEGER DEFAULT 0,
            FOREIGN KEY (product_id) REFERENCES products(id)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_product_images_pid ON product_images(product_id)")
    conn.commit()
    return conn


def get_ssense_products(conn):
    """Get all SSENSE product IDs and URLs."""
    rows = conn.execute(
        "SELECT id, url FROM products WHERE source='ssense' AND url != '' ORDER BY id"
    ).fetchall()
    return rows


def load_progress():
    if PROGRESS_FILE.exists():
        with open(PROGRESS_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {"done_ids": []}


def save_progress(progress):
    with open(PROGRESS_FILE, "w", encoding="utf-8") as f:
        json.dump(progress, f)


def extract_product_details(page):
    """Extract images, color, description from INITIAL_STATE (no scroll needed)."""
    data = page.evaluate("""
        () => {
            const result = {images: [], color: '', description: ''};
            const state = window.INITIAL_STATE || {};
            const p = state.products?.current || {};

            // Images from INITIAL_STATE — only product images, no recommendations
            if (p.images && Array.isArray(p.images)) {
                p.images.forEach(url => {
                    if (typeof url === 'string') {
                        // Replace placeholder with actual size params
                        result.images.push(url.replace('__IMAGE_PARAMS__', 'b_white,c_lpad,g_south,h_1086,w_724'));
                    }
                });
            }

            // Color — primaryColor or extract from name
            if (p.primaryColor) {
                result.color = typeof p.primaryColor === 'string' ? p.primaryColor : (p.primaryColor.en || '');
            } else if (p.name) {
                const name = typeof p.name === 'string' ? p.name : (p.name.en || '');
                const m = name.match(/^(Black|White|Blue|Red|Green|Navy|Gray|Grey|Brown|Beige|Pink|Purple|Orange|Yellow|Multicolor|Silver|Gold|Cream|Tan|Burgundy|Khaki|Olive|Camel|Ivory|Taupe|Charcoal|SSENSE Exclusive)/i);
                if (m) result.color = m[1];
            }

            // Description
            if (p.description) {
                result.description = typeof p.description === 'string' ? p.description : (p.description.en || '');
            }

            // Composition
            if (p.composition) {
                const comp = typeof p.composition === 'string' ? p.composition : (p.composition.en || '');
                if (comp && result.description) result.description += ' | ' + comp;
                else if (comp) result.description = comp;
            }

            return result;
        }
    """)

    return data


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()

    from playwright.sync_api import sync_playwright
    from playwright_stealth import Stealth

    conn = init_db()
    products = get_ssense_products(conn)
    total = len(products)
    print(f"Total SSENSE products: {total}")

    if args.resume:
        progress = load_progress()
        done_set = set(progress["done_ids"])
        print(f"Resuming — {len(done_set)} already done")
    else:
        progress = {"done_ids": []}
        done_set = set()
        # Clear old product_images for ssense
        conn.execute("DELETE FROM product_images WHERE product_id LIKE 'ssense_%'")
        conn.commit()

    remaining = [(pid, url) for pid, url in products if pid not in done_set]
    print(f"Remaining: {len(remaining)}")

    if not remaining:
        print("Nothing to do!")
        conn.close()
        return

    updated_color = 0
    updated_desc = 0
    total_images = 0

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        stealth = Stealth()
        ctx = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        )
        stealth.apply_stealth_sync(ctx)
        page = ctx.new_page()

        # First navigation to pass Cloudflare
        page.goto("https://www.ssense.com/en-us/men", timeout=60000)
        time.sleep(10)
        print(f"Initial page: {page.title()}", flush=True)

        for i, (pid, url) in enumerate(remaining):
            try:
                print(f"  [{i+1}] {pid} ...", end=" ", flush=True)
                page.goto(url, timeout=30000)
                time.sleep(1)

                # Check Cloudflare
                title = page.title()
                if "moment" in title.lower():
                    print("CF wait...", end=" ", flush=True)
                    time.sleep(15)

                details = extract_product_details(page)
                print(f"imgs={len(details.get('images',[]))} color={details.get('color','')[:15]}", flush=True)

                # Save images
                images = details.get("images", []) if isinstance(details, dict) else []
                if not isinstance(images, list):
                    images = []
                # Deduplicate by base URL (ignore size params)
                unique_images = []
                seen_bases = set()
                for img_url in images:
                    if not isinstance(img_url, str):
                        continue
                    # Extract base image ID (e.g., 261438M176001_1)
                    base = re.search(r'/([A-Z0-9]+_\d+)\b', img_url)
                    base_key = base.group(1) if base else img_url
                    if base_key not in seen_bases:
                        seen_bases.add(base_key)
                        unique_images.append(img_url)

                for pos, img_url in enumerate(unique_images):
                    conn.execute(
                        "INSERT INTO product_images (product_id, image_url, position) VALUES (?, ?, ?)",
                        (pid, img_url, pos)
                    )
                total_images += len(unique_images)

                # Update color
                color = str(details.get("color", "") or "").strip()
                if color:
                    conn.execute("UPDATE products SET color = ? WHERE id = ?", (color, pid))
                    updated_color += 1

                # Update description
                desc = str(details.get("description", "") or "").strip()
                if desc:
                    conn.execute("UPDATE products SET description = ? WHERE id = ?", (desc, pid))
                    updated_desc += 1

                conn.commit()

                # Mark done
                progress["done_ids"].append(pid)
                done_set.add(pid)

                # Save progress every 10
                if (i + 1) % 10 == 0:
                    save_progress(progress)
                    print(f"  [{i+1}/{len(remaining)}] images: {total_images} | colors: {updated_color} | desc: {updated_desc}", flush=True)

                # Polite delay
                time.sleep(0.5)

            except Exception as e:
                print(f"ERROR: {e}", flush=True)
                # Mark as done anyway to not retry broken pages
                progress["done_ids"].append(pid)
                done_set.add(pid)
                time.sleep(3)

        browser.close()

    # Final save
    save_progress(progress)

    print(f"\n{'='*50}")
    print(f"Done!")
    print(f"Products processed: {len(remaining)}")
    print(f"Total images saved: {total_images}")
    print(f"Colors updated: {updated_color}")
    print(f"Descriptions updated: {updated_desc}")

    # Stats
    img_count = conn.execute("SELECT COUNT(*) FROM product_images WHERE product_id LIKE 'ssense_%'").fetchone()[0]
    products_with_imgs = conn.execute("SELECT COUNT(DISTINCT product_id) FROM product_images WHERE product_id LIKE 'ssense_%'").fetchone()[0]
    print(f"\nDB: {img_count} images for {products_with_imgs} products")
    print(f"Avg images per product: {img_count/products_with_imgs:.1f}" if products_with_imgs else "")

    conn.close()


if __name__ == "__main__":
    main()
