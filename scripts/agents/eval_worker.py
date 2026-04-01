#!/usr/bin/env python3
"""
Evaluation Worker — runs benchmark queries against search API,
measures quality metrics, saves to eval_results table.

Usage: python3 scripts/agents/eval_worker.py
"""
import os
import sys
import json
import time
import requests
from pathlib import Path

import psycopg2
import psycopg2.extras

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

DB_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://fashion_user:Aeu53WRTsFyKpSdPerNXEeGM@127.0.0.1:5432/fashion_search",
)

SEARCH_URL = "http://127.0.0.1:8000"

# Benchmark queries: (query_text, expected_categories, expected_colors)
BENCHMARK_QUERIES = [
    {
        "text": "white longsleeve",
        "expected_categories": ["tops", "knitwear"],
        "expected_colors": ["white", "cream"],
        "type": "text",
    },
    {
        "text": "black sneakers",
        "expected_categories": ["shoes"],
        "expected_colors": ["black"],
        "type": "text",
    },
    {
        "text": "blue denim jacket",
        "expected_categories": ["outerwear"],
        "expected_colors": ["blue"],
        "type": "text",
    },
    {
        "text": "red dress",
        "expected_categories": ["dresses"],
        "expected_colors": ["red", "burgundy"],
        "type": "text",
    },
    {
        "text": "beige cargo pants",
        "expected_categories": ["bottoms"],
        "expected_colors": ["beige", "cream", "brown"],
        "type": "text",
    },
    {
        "text": "black leather bag",
        "expected_categories": ["bags", "accessories"],
        "expected_colors": ["black"],
        "type": "text",
    },
    {
        "text": "grey hoodie",
        "expected_categories": ["tops", "knitwear"],
        "expected_colors": ["grey"],
        "type": "text",
    },
    {
        "text": "white sneakers",
        "expected_categories": ["shoes"],
        "expected_colors": ["white", "cream"],
        "type": "text",
    },
    {
        "text": "navy wool coat",
        "expected_categories": ["outerwear"],
        "expected_colors": ["navy", "blue"],
        "type": "text",
    },
    {
        "text": "pink t-shirt",
        "expected_categories": ["tops"],
        "expected_colors": ["pink"],
        "type": "text",
    },
    {
        "text": "brown leather boots",
        "expected_categories": ["shoes"],
        "expected_colors": ["brown"],
        "type": "text",
    },
    {
        "text": "green puffer jacket",
        "expected_categories": ["outerwear"],
        "expected_colors": ["green", "olive"],
        "type": "text",
    },
]


def search_text(query: str, limit: int = 12) -> list[dict]:
    """Call search API with text query."""
    try:
        resp = requests.post(
            f"{SEARCH_URL}/api/search",
            json={"query": query, "limit": limit},
            timeout=30,
        )
        if resp.status_code == 200:
            data = resp.json()
            return data.get("results", [])
    except Exception as e:
        print(f"  Search error: {e}")
    return []


def calc_category_accuracy(results: list[dict], expected_cats: list[str]) -> float:
    """What fraction of results have an expected category."""
    if not results:
        return 0.0
    hits = 0
    for r in results:
        cat = (r.get("category_norm") or r.get("category") or "").lower()
        if any(ec in cat for ec in expected_cats):
            hits += 1
    return hits / len(results)


def calc_color_accuracy(results: list[dict], expected_colors: list[str]) -> float:
    """What fraction of results have an expected color."""
    if not results:
        return 0.0
    hits = 0
    for r in results:
        color = (r.get("color_norm") or r.get("color") or "").lower()
        name = (r.get("name") or "").lower()
        if any(ec in color or ec in name for ec in expected_colors):
            hits += 1
    return hits / len(results)


def calc_recall_at_k(results: list[dict], expected_cats: list[str], k: int) -> float:
    """Recall@K — did at least one relevant result appear in top K?"""
    for r in results[:k]:
        cat = (r.get("category_norm") or r.get("category") or "").lower()
        if any(ec in cat for ec in expected_cats):
            return 1.0
    return 0.0


def calc_ndcg_at_k(results: list[dict], expected_cats: list[str], k: int) -> float:
    """Simplified NDCG@K — relevance = 1 if category matches, 0 otherwise."""
    import math
    dcg = 0.0
    for i, r in enumerate(results[:k]):
        cat = (r.get("category_norm") or r.get("category") or "").lower()
        rel = 1.0 if any(ec in cat for ec in expected_cats) else 0.0
        dcg += rel / math.log2(i + 2)

    # Ideal DCG: all relevant first
    idcg = sum(1.0 / math.log2(i + 2) for i in range(min(k, len(results))))
    return dcg / idcg if idcg > 0 else 0.0


def run_eval():
    conn = get_conn()
    cur = conn.cursor()

    print(f"Running {len(BENCHMARK_QUERIES)} benchmark queries...")
    print("-" * 80)

    all_cat_acc = []
    all_color_acc = []
    all_recall5 = []
    all_recall12 = []
    all_ndcg12 = []

    for bq in BENCHMARK_QUERIES:
        results = search_text(bq["text"], limit=12)

        cat_acc = calc_category_accuracy(results, bq["expected_categories"])
        color_acc = calc_color_accuracy(results, bq["expected_colors"])
        recall5 = calc_recall_at_k(results, bq["expected_categories"], 5)
        recall12 = calc_recall_at_k(results, bq["expected_categories"], 12)
        ndcg12 = calc_ndcg_at_k(results, bq["expected_categories"], 12)

        all_cat_acc.append(cat_acc)
        all_color_acc.append(color_acc)
        all_recall5.append(recall5)
        all_recall12.append(recall12)
        all_ndcg12.append(ndcg12)

        status = "✓" if cat_acc > 0.7 else "✗"
        print(f"  {status} \"{bq['text']}\" cat={cat_acc:.0%} color={color_acc:.0%} ndcg={ndcg12:.2f}")

        # Top 3 results for debug
        for i, r in enumerate(results[:3]):
            name = (r.get("name") or "")[:50]
            cat = r.get("category_norm") or r.get("category") or "?"
            color = r.get("color_norm") or r.get("color") or "?"
            score = r.get("score", 0)
            print(f"    {i+1}. [{cat}/{color}] {name} ({score:.3f})")

        # Save to DB
        cur.execute("""
            INSERT INTO eval_results
                (query_type, query_text, recall_at_5, recall_at_12, ndcg_at_12,
                 category_accuracy, color_accuracy)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
        """, (bq["type"], bq["text"], recall5, recall12, ndcg12, cat_acc, color_acc))

    conn.commit()

    # Summary
    n = len(BENCHMARK_QUERIES)
    avg = lambda lst: sum(lst) / len(lst) if lst else 0
    print("\n" + "=" * 80)
    print(f"RESULTS ({n} queries):")
    print(f"  Recall@5:           {avg(all_recall5):.0%}")
    print(f"  Recall@12:          {avg(all_recall12):.0%}")
    print(f"  NDCG@12:            {avg(all_ndcg12):.2f}")
    print(f"  Category accuracy:  {avg(all_cat_acc):.0%}")
    print(f"  Color accuracy:     {avg(all_color_acc):.0%}")
    print("=" * 80)

    cur.close()
    conn.close()


def get_conn():
    return psycopg2.connect(DB_URL)


if __name__ == "__main__":
    run_eval()
