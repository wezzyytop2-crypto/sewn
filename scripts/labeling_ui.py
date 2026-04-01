#!/usr/bin/env python3
"""
CLIP Training Data Labeling UI
Streamlit app for labeling product pairs as GOOD/BAD matches.
"""

import streamlit as st
import sqlite3
import pandas as pd
import json
import os
from pathlib import Path
from datetime import datetime
import random
from PIL import Image
import io
import time
import sys

DEBUG_LOG = Path("/tmp/labeling_debug.log")
def debug(msg):
    line = f"[DEBUG {time.strftime('%H:%M:%S')}] {msg}\n"
    with open(DEBUG_LOG, "a") as f:
        f.write(line)
    print(line, file=sys.stderr, flush=True)

debug("Script starting, imports done")

# Lazy import rembg (it's heavy)
rembg = None
def get_rembg():
    global rembg
    if rembg is None:
        debug("Importing rembg...")
        import rembg as _rembg
        rembg = _rembg
        debug("rembg imported")
    return rembg

# Paths
DATA_DIR = Path("/home/fashion-search/data")
DB_PATH = DATA_DIR / "catalog.db"
IMAGES_CACHE = DATA_DIR / "images_cache"
IMAGES_DIR = DATA_DIR / "images"
LABELS_CSV = DATA_DIR / "clip_labels_v2.csv"
LABELS_JSON = DATA_DIR / "clip_labels_v2.json"

# Config
CANDIDATES_PER_QUERY = 10
TARGET_PAIRS = 1000


def get_db_connection():
    """Get database connection (not cached to avoid context issues)."""
    debug(f"Connecting to DB: {DB_PATH}")
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    debug("DB connected")
    return conn


def _get_all_available_image_ids() -> set:
    """Get product IDs that have images. Uses cached index file for speed."""
    INDEX_FILE = DATA_DIR / ".image_index.txt"
    # Rebuild index if missing or older than 1 hour
    rebuild = not INDEX_FILE.exists() or (time.time() - INDEX_FILE.stat().st_mtime > 3600)

    if not rebuild:
        debug("Loading image index from cache...")
        available = set(INDEX_FILE.read_text().splitlines())
        debug(f"Loaded {len(available)} IDs from index cache")
        return available

    debug("Building image index (os.scandir)...")
    available = set()

    # 1. images_cache/{product_id}__0.jpg
    cache = str(IMAGES_CACHE)
    if os.path.isdir(cache):
        for entry in os.scandir(cache):
            name = entry.name
            if name.endswith("__0.jpg"):
                available.add(name[:-7])  # strip __0.jpg

    debug(f"images_cache: {len(available)}")

    # 2. images/{source}/{product_id}.jpg
    imgs = str(IMAGES_DIR)
    if os.path.isdir(imgs):
        for source_entry in os.scandir(imgs):
            if source_entry.is_dir():
                for entry in os.scandir(source_entry.path):
                    name = entry.name
                    if name.endswith(".jpg"):
                        available.add(name[:-4])  # strip .jpg

    debug(f"Total: {len(available)} IDs, saving index...")
    INDEX_FILE.write_text("\n".join(available))
    debug("Index saved")
    return available


def load_products() -> pd.DataFrame:
    """Load pre-built parquet with legal products."""
    debug("load_products() starting...")
    parquet_cache = DATA_DIR / ".legal_items_filtered.parquet"

    if not parquet_cache.exists():
        debug("ERROR: parquet cache missing! Run: python3 scripts/prebuild_cache.py")
        return pd.DataFrame()

    df = pd.read_parquet(parquet_cache)
    debug(f"Loaded {len(df)} products from parquet")
    return df


def get_image_path(product_id: str, source: str = None) -> Path:
    """Get image path: check images_cache/ first, then images/{source}/."""
    # 1. images_cache/{product_id}__0.jpg
    cache_path = IMAGES_CACHE / f"{product_id}__0.jpg"
    if cache_path.exists():
        return cache_path

    # 2. images/{source}/{product_id}.jpg
    if source:
        source_path = IMAGES_DIR / source / f"{product_id}.jpg"
        if source_path.exists():
            return source_path

    # 3. Scan all source dirs as fallback
    if IMAGES_DIR.exists():
        for source_dir in IMAGES_DIR.iterdir():
            if source_dir.is_dir():
                p = source_dir / f"{product_id}.jpg"
                if p.exists():
                    return p

    return cache_path  # fallback (will show "not found" in UI)


@st.cache_data(show_spinner=False)
def remove_background(image_bytes: bytes) -> bytes:
    """Remove background from image using rembg. Cached for performance."""
    return get_rembg().remove(image_bytes)


def display_image_with_toggle(image_path: Path, key: str, width: int = 300):
    """
    Display image with a 'Remove BG' toggle.
    When toggle is enabled, shows the image with background removed.

    Args:
        image_path: Path to the image file
        key: Unique key for the toggle widget
        width: Display width in pixels
    """
    if not image_path.exists():
        st.warning("Image not found")
        return

    # Toggle for background removal
    remove_bg = st.toggle("Remove BG", key=f"rembg_{key}", value=False)

    if remove_bg:
        # Read image bytes and process through rembg
        with open(image_path, "rb") as f:
            image_bytes = f.read()

        # Use cached background removal
        result_bytes = remove_background(image_bytes)

        # Display the processed image
        st.image(result_bytes, width=width)
    else:
        # Display original image
        st.image(str(image_path), width=width)


def load_labels() -> pd.DataFrame:
    """Load existing labels. Keeps last label per pair (supports re-labeling)."""
    if LABELS_CSV.exists():
        df = pd.read_csv(LABELS_CSV)
        # Keep last entry for each pair (re-labels override previous)
        df = df.drop_duplicates(subset=['query_product_id', 'matched_product_id'], keep='last')
        return df
    return pd.DataFrame(columns=['query_product_id', 'matched_product_id', 'label', 'timestamp'])


def save_label(query_id: str, matched_id: str, label: str):
    """Save a single label (append-only, no full rewrite)."""
    _append_labels([(query_id, matched_id, label)])


def save_labels_batch(pairs: list):
    """Save multiple labels at once. pairs = [(query_id, matched_id, label), ...]"""
    _append_labels(pairs)


def _append_labels(pairs: list):
    """Append labels to CSV efficiently."""
    ts = datetime.now().isoformat()
    write_header = not LABELS_CSV.exists() or LABELS_CSV.stat().st_size == 0
    with open(LABELS_CSV, "a") as f:
        if write_header:
            f.write("query_product_id,matched_product_id,label,timestamp\n")
        for query_id, matched_id, label in pairs:
            f.write(f"{query_id},{matched_id},{label},{ts}\n")


def export_to_json(df: pd.DataFrame):
    """Export labels to JSON format for CLIP fine-tuning."""
    records = []
    for _, row in df.iterrows():
        records.append({
            "query_id": row['query_product_id'],
            "candidate_id": row['matched_product_id'],
            "label": 1 if row['label'] == 'good' else 0,
            "query_image": str(get_image_path(row['query_product_id'])),
            "candidate_image": str(get_image_path(row['matched_product_id']))
        })

    with open(LABELS_JSON, 'w') as f:
        json.dump(records, f, indent=2)


_STOP_WORDS = {
    'the', 'a', 'an', 'in', 'on', 'of', 'for', 'with', 'and', 'or', 'to',
    'by', 'is', 'it', 'at', 'from', 'as', 'this', 'that', 'de', 'le', 'la',
    'men', 'mens', "men's", 'women', 'womens', "women's", 'unisex',
    'new', 'ss24', 'ss25', 'fw24', 'fw25', 'aw24', 'aw25', 'pre',
    'size', 'one', 'fit', 'regular', 'slim', 'relaxed', 'oversized',
}

def _name_tokens(name: str) -> set:
    """Extract meaningful tokens from product name."""
    if not isinstance(name, str):
        return set()
    # Normalize and split
    tokens = set(name.lower().replace('-', ' ').replace('/', ' ').split())
    # Remove stop words, short tokens, pure numbers
    return {t for t in tokens if len(t) > 2 and t not in _STOP_WORDS and not t.isdigit()}


def get_stratified_candidates(
    products_df: pd.DataFrame,
    query_product: pd.Series,
    n_similar: int = 8,
    n_random: int = 2
) -> pd.DataFrame:
    """
    Get candidates by matching words from product name.
    "Black Long Sleeve Tee" -> finds other items with "long", "sleeve", "tee".
    """
    query_id = query_product['id']
    query_tokens = _name_tokens(query_product['name'])
    query_cat_norm = query_product.get('category_norm')

    pool = products_df[products_df['id'] != query_id]

    selected_ids = set()
    results = []

    # 1. Score all products by token overlap with query name
    if query_tokens:
        scores = pool['name'].apply(lambda n: len(_name_tokens(n) & query_tokens))
        # Get items with at least 2 matching tokens, sorted by score
        matches = pool[scores >= 2].copy()
        matches['_score'] = scores[scores >= 2]
        if len(matches) > 0:
            # Take top matches but with some randomness
            top = matches.nlargest(min(50, len(matches)), '_score')
            n = min(n_similar, len(top))
            sampled = top.sample(n, random_state=None).drop(columns=['_score'])
            results.append(sampled)
            selected_ids.update(sampled['id'].tolist())

    # 2. Fallback: same category_norm
    needed = n_similar - len(selected_ids)
    if needed > 0 and pd.notna(query_cat_norm):
        same_cat = pool[
            (pool['category_norm'] == query_cat_norm) &
            (~pool['id'].isin(selected_ids))
        ]
        if len(same_cat) > 0:
            n = min(needed, len(same_cat))
            sampled = same_cat.sample(n, random_state=None)
            results.append(sampled)
            selected_ids.update(sampled['id'].tolist())

    # 3. Random hard negatives
    remaining = pool[~pool['id'].isin(selected_ids)]
    if len(remaining) > 0:
        n = min(n_random, len(remaining))
        sampled = remaining.sample(n, random_state=None)
        results.append(sampled)

    if results:
        return pd.concat(results, ignore_index=True).sample(frac=1, random_state=None)
    return pd.DataFrame()


def get_random_candidates(products_df: pd.DataFrame, query_id: str, n: int = CANDIDATES_PER_QUERY):
    """Get random candidate products (excluding query). DEPRECATED: use get_stratified_candidates."""
    candidates = products_df[products_df['id'] != query_id]
    if len(candidates) > 0:
        return candidates.sample(min(n, len(candidates)), random_state=None)
    return pd.DataFrame()


def get_labeled_pairs() -> dict:
    """Get dict of (query, candidate) -> label for already labeled pairs."""
    df = load_labels()
    # Keep last label for each pair (in case of updates)
    result = {}
    for _, row in df.iterrows():
        result[(row['query_product_id'], row['matched_product_id'])] = row['label']
    return result


def init_session_state():
    """Initialize session state (must be called inside main)."""
    if 'query_idx' not in st.session_state:
        st.session_state.query_idx = 0
    if 'candidates' not in st.session_state:
        st.session_state.candidates = None
    if 'current_candidate_idx' not in st.session_state:
        st.session_state.current_candidate_idx = 0
    if 'products_cache' not in st.session_state:
        st.session_state.products_cache = None


def get_products() -> pd.DataFrame:
    """Get products with session-based caching."""
    if st.session_state.products_cache is None:
        with st.spinner("Loading products..."):
            st.session_state.products_cache = load_products()
    return st.session_state.products_cache


def main():
    debug("main() starting...")
    st.set_page_config(page_title="CLIP Labeling", layout="wide")
    debug("page_config set")

    # Initialize session state first (inside Streamlit context)
    init_session_state()
    debug("session_state initialized")

    st.title("CLIP Training Data Labeling")

    # Load data using session-based caching
    debug("Calling get_products()...")
    products = get_products()
    debug(f"get_products() done: {len(products)} products")
    labels_df = load_labels()
    debug("labels loaded")
    labeled_count = len(labels_df)

    # Stats sidebar
    with st.sidebar:
        st.header("Progress")
        st.metric("Labeled Pairs", f"{labeled_count}/{TARGET_PAIRS}")
        st.progress(min(labeled_count / TARGET_PAIRS, 1.0))

        st.divider()
        st.header("Stats")
        if len(labels_df) > 0:
            good_count = len(labels_df[labels_df['label'] == 'good'])
            bad_count = len(labels_df[labels_df['label'] == 'bad'])
            st.write(f"Good: {good_count}")
            st.write(f"Bad: {bad_count}")

        st.divider()
        st.header("Labeling Rules")
        st.success("**GOOD** = покажу в поиске")
        st.markdown("""
- Та же вещь, другой цвет ✅
- Похожая вещь, похожий цвет ✅
- Похожий крой/силуэт ✅
""")
        st.error("**BAD** = не покажу")
        st.markdown("""
- Другой тип вещи ❌
- Похожая вещь, совсем другой стиль ❌
- Не одежда/обувь/аксессуар ❌
""")
        st.info("**Не уверен → Skip**")

        st.divider()
        if st.button("Export JSON"):
            export_to_json(labels_df)
            st.success(f"Exported to {LABELS_JSON}")

        st.divider()
        st.header("Navigation")
        new_query_idx = st.number_input("Query #", min_value=0, max_value=len(products)-1,
                                         value=st.session_state.query_idx)
        if new_query_idx != st.session_state.query_idx:
            st.session_state.query_idx = new_query_idx
            st.session_state.candidates = None
            st.session_state.current_candidate_idx = 0
            st.rerun()

    if len(products) == 0:
        st.error("No products with cached images found!")
        return

    # Get current query product
    query_product = products.iloc[st.session_state.query_idx]
    query_id = query_product['id']

    # Generate candidates if needed
    if st.session_state.candidates is None:
        st.session_state.candidates = get_stratified_candidates(products, query_product)
        st.session_state.current_candidate_idx = 0

    candidates = st.session_state.candidates

    # Layout
    col1, col2 = st.columns([1, 2])

    # Query product (left)
    with col1:
        st.subheader("Query Product")
        img_path = get_image_path(query_id, query_product.get('source'))
        display_image_with_toggle(img_path, key=f"query_{query_id}", width=300)

        st.write(f"**{query_product['brand']}** - {query_product['name']}")
        st.write(f"Category: {query_product['category']}")
        if 'color' in query_product and pd.notna(query_product['color']):
            st.write(f"Color: {query_product['color']}")
        if pd.notna(query_product['price']):
            st.write(f"Price: ${query_product['price']:.2f}")

        st.divider()
        col_prev, col_next = st.columns(2)
        with col_prev:
            if st.button("< Prev Query", use_container_width=True):
                st.session_state.query_idx = max(0, st.session_state.query_idx - 1)
                st.session_state.candidates = None
                st.rerun()
        with col_next:
            if st.button("Next Query >", use_container_width=True):
                st.session_state.query_idx = min(len(products)-1, st.session_state.query_idx + 1)
                st.session_state.candidates = None
                st.rerun()

        if st.button("New Stratified Candidates", use_container_width=True):
            st.session_state.candidates = get_stratified_candidates(products, query_product)
            st.session_state.current_candidate_idx = 0
            st.rerun()

    # Candidates (right)
    with col2:
        st.subheader(f"Candidates ({st.session_state.current_candidate_idx + 1}/{len(candidates)})")

        # Grid of candidates
        cols = st.columns(5)
        labeled_pairs = get_labeled_pairs()

        for i, (_, candidate) in enumerate(candidates.iterrows()):
            col_idx = i % 5
            cand_id = candidate['id']
            pair_key = (query_id, cand_id)

            with cols[col_idx]:
                img_path = get_image_path(cand_id, candidate.get('source'))
                display_image_with_toggle(img_path, key=f"cand_{i}_{cand_id}", width=150)

                st.caption(f"{candidate['brand']}")
                st.caption(f"{candidate['name'][:30]}...")

                # Check if already labeled
                current_label = labeled_pairs.get(pair_key)
                if current_label:
                    if current_label == 'good':
                        st.success("✓ Good")
                        if st.button("→ Bad", key=f"flip_{i}", use_container_width=True):
                            save_label(query_id, cand_id, "bad")
                            st.rerun()
                    else:
                        st.error("✗ Bad")
                        if st.button("→ Good", key=f"flip_{i}", type="primary", use_container_width=True):
                            save_label(query_id, cand_id, "good")
                            st.rerun()
                else:
                    c1, c2 = st.columns(2)
                    with c1:
                        if st.button("Good", key=f"good_{i}", type="primary", use_container_width=True):
                            save_label(query_id, cand_id, "good")
                            st.rerun()
                    with c2:
                        if st.button("Bad", key=f"bad_{i}", use_container_width=True):
                            save_label(query_id, cand_id, "bad")
                            st.rerun()

        # Bulk actions
        st.divider()
        col_all_bad, col_skip = st.columns(2)
        with col_all_bad:
            if st.button("Mark Remaining as BAD", use_container_width=True):
                batch = []
                for _, candidate in candidates.iterrows():
                    cand_id = candidate['id']
                    existing = labeled_pairs.get((query_id, cand_id))
                    if existing != 'good' and existing != 'bad':
                        batch.append((query_id, cand_id, "bad"))
                if batch:
                    save_labels_batch(batch)
                st.session_state.query_idx += 1
                st.session_state.candidates = None
                st.rerun()

        with col_skip:
            if st.button("Skip All (Next Query)", use_container_width=True):
                st.session_state.query_idx += 1
                st.session_state.candidates = None
                st.rerun()


if __name__ == "__main__":
    main()
