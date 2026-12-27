"""
db.py — Database helpers for the Entity Resolution Pipeline.

Centralizes all database connection management, table loading, caching,
and alias insert operations. Every other module that needs DB access
imports from here instead of touching the database directly.

Supports two backends:
  - **Turso (libsql)** — for cloud deployment (Streamlit Cloud).
    Configured via TURSO_DATABASE_URL + TURSO_AUTH_TOKEN in
    Streamlit secrets or environment variables.
  - **Local SQLite** — fallback for local development when Turso
    credentials are not set.

All bulk operations use executemany() for atomic transactions.
"""

import logging
import os
from contextlib import closing

import pandas as pd
import streamlit as st

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# CONFIG
# ---------------------------------------------------------------------------
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(_BASE_DIR, "master_data.db")
ALIAS_DIR = os.path.join(_BASE_DIR, "data", "alias")

# Columns from raw distributor files that should be dropped on ingestion
DROP_COLS_PATTERNS = [
    "GROUP", "NAMA SAP", "NAMA_SAP", "CHANNEL", "KATEGORI",
    "GRUP", "GROUP_CHANNEL", "SESUAI_NAMA_SAP",
]


# ---------------------------------------------------------------------------
# CONNECTION  (Turso → local SQLite fallback)
# ---------------------------------------------------------------------------

def _get_turso_config():
    """Read Turso credentials from Streamlit secrets or env vars."""
    url, token = "", ""
    # Streamlit secrets (for Streamlit Cloud deployment)
    try:
        url = st.secrets.get("TURSO_DATABASE_URL", "")
        token = st.secrets.get("TURSO_AUTH_TOKEN", "")
    except Exception:
        pass
    # Environment variables (fallback / CI)
    if not url:
        url = os.environ.get("TURSO_DATABASE_URL", "")
    if not token:
        token = os.environ.get("TURSO_AUTH_TOKEN", "")
    return url, token


def _is_turso():
    """Return True if Turso credentials are configured."""
    url, token = _get_turso_config()
    return bool(url and token)


def get_connection():
    """Return a database connection (Turso or local SQLite).

    On Streamlit Cloud (Linux): uses Turso via libsql_experimental.
    On Windows / local dev: falls back to local SQLite if libsql is unavailable.
    """
    url, token = _get_turso_config()
    if url and token:
        try:
            import libsql_experimental as libsql
            return libsql.connect(database=url, auth_token=token)
        except ImportError:
            logger.warning(
                "libsql_experimental not installed — falling back to local SQLite. "
                "This is normal on Windows. Turso will be used on Streamlit Cloud."
            )
    import sqlite3
    return sqlite3.connect(DB_PATH)


# ---------------------------------------------------------------------------
# CACHED TABLE LOADING
# ---------------------------------------------------------------------------

@st.cache_data(show_spinner=False)
def load_table(table_name: str) -> pd.DataFrame:
    """Load a full table from the database.

    Cached for performance. Any write (alias insert) must call
    `invalidate_caches()` so subsequent reads see fresh data.
    """
    conn = get_connection()
    try:
        try:
            df = pd.read_sql(f"SELECT * FROM {table_name}", conn)
        except Exception:
            # Fallback: manually build DataFrame if pd.read_sql is unsupported
            cursor = conn.execute(f"SELECT * FROM {table_name}")
            rows = cursor.fetchall()
            columns = [desc[0] for desc in cursor.description]
            df = pd.DataFrame(rows, columns=columns)
    finally:
        try:
            conn.close()
        except Exception:
            pass
    return df


def invalidate_caches():
    """Clear all cached DB reads/lookups after a write."""
    st.cache_data.clear()


# ---------------------------------------------------------------------------
# ALIAS INSERT OPERATIONS — Atomic Transactions via executemany()
# ---------------------------------------------------------------------------

def insert_store_alias(raw_string: str, account_id: int):
    """Persist (or update) a single store alias mapping. User mappings win over seed."""
    conn = get_connection()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO store_alias_lookup "
            "(raw_store_string, account_id, source) VALUES (?, ?, 'user')",
            (raw_string, int(account_id)),
        )
        conn.commit()
    finally:
        try:
            conn.close()
        except Exception:
            pass
    invalidate_caches()


def batch_insert_store_aliases(pairs: list):
    """Batch insert multiple (raw_string, account_id) store alias mappings.

    Uses executemany() for O(1) transaction overhead instead of N+1 queries.
    """
    if not pairs:
        return
    conn = get_connection()
    try:
        conn.executemany(
            "INSERT OR REPLACE INTO store_alias_lookup "
            "(raw_store_string, account_id, source) VALUES (?, ?, 'user')",
            [(raw, int(acct)) for raw, acct in pairs],
        )
        conn.commit()
    finally:
        try:
            conn.close()
        except Exception:
            pass
    logger.info("Batch inserted %d store aliases", len(pairs))
    invalidate_caches()


def insert_product_alias(raw_string: str, sap_code: int):
    """Persist (or update) a single product alias mapping. User mappings win over seed."""
    conn = get_connection()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO product_alias_lookup "
            "(raw_product_string, sap_code, source) VALUES (?, ?, 'user')",
            (raw_string, int(sap_code)),
        )
        conn.commit()
    finally:
        try:
            conn.close()
        except Exception:
            pass
    invalidate_caches()


def batch_insert_product_aliases(pairs: list):
    """Batch insert multiple (raw_string, sap_code) product alias mappings.

    Uses executemany() for O(1) transaction overhead instead of N+1 queries.
    """
    if not pairs:
        return
    conn = get_connection()
    try:
        conn.executemany(
            "INSERT OR REPLACE INTO product_alias_lookup "
            "(raw_product_string, sap_code, source) VALUES (?, ?, 'user')",
            [(raw, int(sap)) for raw, sap in pairs],
        )
        conn.commit()
    finally:
        try:
            conn.close()
        except Exception:
            pass
    logger.info("Batch inserted %d product aliases", len(pairs))
    invalidate_caches()


# ---------------------------------------------------------------------------
# ACCOUNT KEYWORD OPERATIONS  (moved from CSV to DB — Opsi A)
# ---------------------------------------------------------------------------

def _ensure_keyword_table():
    """Create account_keyword_lookup table if it doesn't exist."""
    conn = get_connection()
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS account_keyword_lookup (
                keyword TEXT,
                account_id INTEGER,
                description TEXT,
                UNIQUE(keyword)
            )
        """)
        conn.commit()
    finally:
        try:
            conn.close()
        except Exception:
            pass


def load_account_keywords() -> pd.DataFrame:
    """Load keyword -> account_id lookup from the database.

    Falls back to CSV for backwards compatibility (local dev without Turso).
    """
    _ensure_keyword_table()
    try:
        df = load_table("account_keyword_lookup")
        if not df.empty:
            return df
    except Exception:
        pass

    # Fallback: try CSV (for local dev / first-time migration)
    csv_path = os.path.join(ALIAS_DIR, "account_keyword_lookup.csv")
    try:
        return pd.read_csv(csv_path)
    except FileNotFoundError:
        return pd.DataFrame(columns=["keyword", "account_id", "description"])


def insert_account_keyword(keyword: str, account_id: int, description: str = ""):
    """Insert a single keyword -> account_id mapping."""
    _ensure_keyword_table()
    conn = get_connection()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO account_keyword_lookup "
            "(keyword, account_id, description) VALUES (?, ?, ?)",
            (keyword, int(account_id), description),
        )
        conn.commit()
    finally:
        try:
            conn.close()
        except Exception:
            pass
    invalidate_caches()
