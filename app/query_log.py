"""Anonymous query logging for search quality analysis.

Stores: query vector (768 floats), query type, top results, timestamps.
No IP, no photos, no cookies. ~5KB per query.
"""
import json
import sqlite3
import time
from pathlib import Path

import numpy as np

DB_PATH = Path("data/query_log.db")
MAX_QUERIES = 50_000  # stop logging after this many — enough for fine-tune


def _get_conn():
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    conn = _get_conn()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS queries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            query_type TEXT NOT NULL,
            text_query TEXT,
            query_vector BLOB,
            detected_category TEXT,
            category_confidence REAL,
            top_results TEXT,
            result_count INTEGER,
            total_ms REAL
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_queries_ts ON queries(ts)
    """)
    conn.commit()
    conn.close()


def log_query(
    query_type: str,
    query_vector: np.ndarray | None = None,
    text_query: str = "",
    detected_category: str = "",
    category_confidence: float = 0.0,
    results: list[dict] | None = None,
    total_ms: float = 0.0,
):
    try:
        conn = _get_conn()
        count = conn.execute("SELECT COUNT(*) FROM queries").fetchone()[0]
        if count >= MAX_QUERIES:
            conn.close()
            return
        conn.close()

        top10 = []
        for r in (results or [])[:10]:
            top10.append({
                "pid": r.get("product_id", ""),
                "score": round(r.get("score", 0), 4),
                "cat": r.get("category", ""),
                "cut": r.get("cut", ""),
                "style": r.get("style", ""),
                "brand": r.get("brand", ""),
            })

        vec_blob = None
        if query_vector is not None:
            vec_blob = query_vector.astype(np.float32).tobytes()

        conn = _get_conn()
        conn.execute(
            """INSERT INTO queries
               (ts, query_type, text_query, query_vector, detected_category,
                category_confidence, top_results, result_count, total_ms)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                time.time(),
                query_type,
                text_query or None,
                vec_blob,
                detected_category or None,
                category_confidence,
                json.dumps(top10),
                len(results) if results else 0,
                total_ms,
            ),
        )
        conn.commit()
        conn.close()
    except Exception:
        pass  # never break search because of logging
