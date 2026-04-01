"""Shared DB connection helpers for catalog scripts.

Supports:
- SQLite (default)
- PostgreSQL (when DATABASE_URL is set to postgres/postgresql URL)
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

DEFAULT_SQLITE_PATH = str(Path(__file__).resolve().parent.parent / "data" / "catalog.db")


def is_postgres_url(url: str) -> bool:
    u = (url or "").strip().lower()
    return u.startswith("postgresql://") or u.startswith("postgres://")


def _adapt_qmark_placeholders(query: str) -> str:
    # Existing scripts use sqlite-style "?" params. Psycopg expects "%s".
    return query.replace("?", "%s")


@dataclass
class CatalogDB:
    conn: Any
    backend: str  # "sqlite" | "postgres"

    @property
    def is_sqlite(self) -> bool:
        return self.backend == "sqlite"

    @property
    def is_postgres(self) -> bool:
        return self.backend == "postgres"

    def execute(self, query: str, params: Sequence[Any] | None = None):
        sql = _adapt_qmark_placeholders(query) if self.is_postgres else query
        if params is None:
            return self.conn.execute(sql)
        return self.conn.execute(sql, tuple(params))

    def executemany(self, query: str, param_seq: Iterable[Sequence[Any]]):
        sql = _adapt_qmark_placeholders(query) if self.is_postgres else query
        return self.conn.executemany(sql, param_seq)

    def commit(self) -> None:
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()


def connect_catalog_db(
    *,
    database_url: str | None = None,
    sqlite_path: str | None = None,
) -> CatalogDB:
    db_url = (database_url or os.getenv("DATABASE_URL", "")).strip()
    if is_postgres_url(db_url):
        fallback_to_sqlite = os.getenv("DB_AUTO_FALLBACK_SQLITE", "").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        try:
            import psycopg
        except ImportError as exc:
            if not fallback_to_sqlite:
                raise RuntimeError(
                    "DATABASE_URL points to PostgreSQL, but psycopg is not installed. "
                    "Install dependency: psycopg[binary]."
                ) from exc
        else:
            try:
                conn = psycopg.connect(db_url)
                return CatalogDB(conn=conn, backend="postgres")
            except Exception:
                if not fallback_to_sqlite:
                    raise

    db_path = (sqlite_path or os.getenv("CATALOG_DB_PATH", DEFAULT_SQLITE_PATH)).strip()
    conn = sqlite3.connect(db_path)
    return CatalogDB(conn=conn, backend="sqlite")
