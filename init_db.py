"""
init_db.py — Entity Resolution Pipeline: Database Initializer

Reads the seed CSV files and writes them into a SQLite database (master_data.db).

Key behaviour:
- Master/reference tables are always fully refreshed from the seed CSVs.
- Alias tables (store_alias_lookup, product_alias_lookup) carry a `source`
  column ('seed' vs 'user') and a UNIQUE constraint on the raw string.
  By default seeding is NON-DESTRUCTIVE: only rows with source='seed' are
  refreshed, so manual mappings added by users in the app survive a re-seed.
- Product-name normalization is imported from normalization.py so the keys
  produced here are identical to the keys produced at runtime (utils.py).
- All row iteration uses vectorized pd.Series.map() — zero iterrows().
- All DB writes use executemany() for atomic transactions.
- All output uses structured logging.

Usage:
    python init_db.py            # non-destructive refresh (keeps user aliases)
    python init_db.py --reset    # delete master_data.db and rebuild from scratch
"""

import argparse
import logging
import os
import sqlite3
from difflib import SequenceMatcher

import pandas as pd

from normalization import normalize_product_name

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "master_data.db")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Master account data (semicolon-separated)
MASTER_ACCOUNT_CSV = "data/master/master_data_account.csv"
MASTER_ACCOUNT_TABLE = "master_account_standard"
ACCOUNT_COL_RENAME = {"nama_sap": "sesuai_nama_sap"}

# Store alias lookup (semicolon-separated)
STORE_ALIAS_CSV = "data/alias/store_alias_lookup.csv"
STORE_ALIAS_TABLE = "store_alias_lookup"

# Master product (semicolon separator)
MASTER_PRODUCT_CSV = "data/master/Master_Data_Product.csv"
MASTER_PRODUCT_TABLE = "master_product_standard"

# Product alias lookup (semicolon separator)
PRODUCT_ALIAS_CSV = "data/alias/product_alias_lookup.csv"
PRODUCT_ALIAS_TABLE = "product_alias_lookup"

PRODUCT_COL_RENAME = {
    "SAP-Code": "sap_code",
    "ProductName": "standard_product_name",
    "Brand": "brand_name",
    "Category": "category",
    # NOTE: kg/pcs, kg/Carton, and pcs/carton are kept AS-IS from the CSV.
    # They are three distinct measures (kg per piece, kg per carton, pcs per
    # carton) and must NOT be collapsed into a single "pack size" column.
}

MASTER_BRANCH_CSV = "data/master/master_data_branch.csv"
MASTER_BRANCH_TABLE = "master_branch_standard"
BRANCH_ALIAS_CSV = "data/alias/branch_alias_lookup.csv"
BRANCH_ALIAS_TABLE = "branch_alias_lookup"

# Account keyword lookup (comma-separated)
ACCOUNT_KEYWORD_CSV = "data/alias/account_keyword_lookup.csv"
ACCOUNT_KEYWORD_TABLE = "account_keyword_lookup"

# Alias-table schema (carries source + UNIQUE so user mappings can be preserved
# and INSERT OR REPLACE / INSERT OR IGNORE behave deterministically).
ALIAS_DDL = {
    STORE_ALIAS_TABLE: f"""
        CREATE TABLE IF NOT EXISTS {STORE_ALIAS_TABLE} (
            raw_store_string TEXT,
            account_id INTEGER,
            sesuai_nama_sap TEXT,
            source TEXT DEFAULT 'seed',
            UNIQUE(raw_store_string)
        )
    """,
    PRODUCT_ALIAS_TABLE: f"""
        CREATE TABLE IF NOT EXISTS {PRODUCT_ALIAS_TABLE} (
            raw_product_string TEXT,
            sap_code INTEGER,
            source TEXT DEFAULT 'seed',
            UNIQUE(raw_product_string)
        )
    """,
    ACCOUNT_KEYWORD_TABLE: f"""
        CREATE TABLE IF NOT EXISTS {ACCOUNT_KEYWORD_TABLE} (
            keyword TEXT,
            account_id INTEGER,
            description TEXT,
            UNIQUE(keyword)
        )
    """,
}


def _fuzzy_match_sap(raw_name, master_name_map, threshold=0.75):
    """Fuzzy match a raw product name against master product names."""
    norm = normalize_product_name(raw_name)
    if not norm:
        return None
    best_score = 0
    best_code = None
    for master_norm, sap_code in master_name_map.items():
        score = SequenceMatcher(None, norm, master_norm).ratio()
        if score > best_score:
            best_score = score
            best_code = sap_code
    if best_score >= threshold:
        return best_code
    return None


def _table_exists(conn, table):
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def _has_source_column(conn, table):
    cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
    return "source" in cols


def _fix_sap_code(code, valid_sap_codes):
    """Normalize a raw SAP code string; fix 9-digit (trailing 0) -> 8-digit."""
    if pd.isna(code) or code == "":
        return None
    code = str(code).strip()
    if len(code) == 9 and code.endswith("0"):
        fixed = code[:8]
        if fixed in valid_sap_codes:
            return fixed
    return code


def _seed_store_alias(conn):
    path = os.path.join(BASE_DIR, STORE_ALIAS_CSV)
    df = pd.read_csv(path, sep=";", dtype=str)
    df.columns = df.columns.str.strip()
    df["raw_store_string"] = df["raw_store_string"].str.strip()

    # Load master accounts to autofill missing account_ids
    master_accounts = pd.read_sql("SELECT * FROM master_account_standard", conn)

    # Attempt to fill missing account_id based on nama_sesuai_sap
    if "nama_sesuai_sap" in df.columns:
        master_map = dict(zip(
            master_accounts["sesuai_nama_sap"].astype(str).str.strip().str.lower(),
            master_accounts["account_id"]
        ))

        # Replace empty strings with NaN first
        df["account_id"] = df["account_id"].replace(r'^\s*$', float('nan'), regex=True)
        missing_mask = pd.isna(df["account_id"])

        if missing_mask.any():
            clean_names = df.loc[missing_mask, "nama_sesuai_sap"].astype(str).str.strip().str.lower()
            df.loc[missing_mask, "account_id"] = clean_names.map(master_map)

    # Keep only rows with valid account_id
    df["account_id"] = pd.to_numeric(df["account_id"], errors="coerce")
    valid_mask = pd.notna(df["account_id"])
    dropped = (~valid_mask).sum()

    df = df[valid_mask].copy()
    df["account_id"] = df["account_id"].astype(int)
    df["raw_store_string"] = df["raw_store_string"].str.strip()
    df = df.drop_duplicates(subset=["raw_store_string"])

    # Ensure nama_sesuai_sap is fully populated — vectorized dict(zip())
    master_id_map = dict(zip(
        master_accounts["account_id"],
        master_accounts["sesuai_nama_sap"]
    ))
    df["sesuai_nama_sap"] = df["account_id"].map(master_id_map)

    conn.execute(f"DELETE FROM {STORE_ALIAS_TABLE} WHERE source='seed'")
    conn.executemany(
        f"INSERT OR IGNORE INTO {STORE_ALIAS_TABLE} "
        f"(raw_store_string, account_id, sesuai_nama_sap, source) VALUES (?, ?, ?, 'seed')",
        list(zip(df["raw_store_string"], df["account_id"], df["sesuai_nama_sap"])),
    )
    conn.commit()
    if dropped > 0:
        logger.warning("Dropped %d store alias rows (no account_id / duplicates)", dropped)
    logger.info("Seeded %s (%d seed rows; user rows preserved)", STORE_ALIAS_TABLE, len(df))


def _seed_product_alias(conn, valid_sap_codes, master_name_map):
    path = os.path.join(BASE_DIR, PRODUCT_ALIAS_CSV)
    df = pd.read_csv(path, sep=";", dtype=str)
    df.columns = df.columns.str.strip()
    df["raw_product_string"] = df["raw_product_string"].str.strip()
    if "sap_code" in df.columns:
        df["sap_code"] = df["sap_code"].str.strip()

    # Vectorized SAP code fix
    df["sap_code"] = df["sap_code"].apply(lambda c: _fix_sap_code(c, valid_sap_codes))

    # Vectorized exact fill for missing SAP codes
    missing_mask = df["sap_code"].isna() | (df["sap_code"].astype(str).str.strip() == "")
    if missing_mask.any():
        norm_series = df.loc[missing_mask, "raw_product_string"].apply(normalize_product_name)
        exact_fill = norm_series.map(master_name_map)
        filled_exact = exact_fill.notna().sum()
        df.loc[exact_fill.index[exact_fill.notna()], "sap_code"] = exact_fill[exact_fill.notna()]

        # Fuzzy fill for remaining (can't fully vectorize SequenceMatcher)
        still_missing = df["sap_code"].isna() | (df["sap_code"].astype(str).str.strip() == "")
        still_missing = still_missing & missing_mask
        filled_fuzzy = 0
        if still_missing.any():
            fuzzy_fills = df.loc[still_missing, "raw_product_string"].apply(
                lambda x: _fuzzy_match_sap(x, master_name_map, threshold=0.75)
            )
            fuzzy_hit = fuzzy_fills.notna()
            filled_fuzzy = fuzzy_hit.sum()
            df.loc[fuzzy_fills.index[fuzzy_hit], "sap_code"] = fuzzy_fills[fuzzy_hit]
    else:
        filled_exact = 0
        filled_fuzzy = 0

    before = len(df)
    df = df.dropna(subset=["sap_code"])
    df = df[df["sap_code"] != ""]
    df["sap_code"] = pd.to_numeric(df["sap_code"], errors="coerce")
    df = df.dropna(subset=["sap_code"])
    df["sap_code"] = df["sap_code"].astype(int)
    df = df.drop_duplicates(subset=["raw_product_string"])
    removed = before - len(df)

    conn.execute(f"DELETE FROM {PRODUCT_ALIAS_TABLE} WHERE source='seed'")
    conn.executemany(
        f"INSERT OR IGNORE INTO {PRODUCT_ALIAS_TABLE} "
        f"(raw_product_string, sap_code, source) VALUES (?, ?, 'seed')",
        list(zip(df["raw_product_string"], df["sap_code"].astype(int))),
    )
    conn.commit()
    logger.info(
        "Seeded %s (%d seed rows; %d exact + %d fuzzy SAP fills; %d removed; user rows preserved)",
        PRODUCT_ALIAS_TABLE, len(df), filled_exact, filled_fuzzy, removed,
    )


def _seed_account_keywords(conn):
    """Seed the account_keyword_lookup table from CSV (non-destructive)."""
    path = os.path.join(BASE_DIR, ACCOUNT_KEYWORD_CSV)
    if not os.path.exists(path):
        logger.warning("%s not found, skipping keyword seeding.", ACCOUNT_KEYWORD_CSV)
        return

    df = pd.read_csv(path, dtype=str)
    df.columns = df.columns.str.strip()
    df["keyword"] = df["keyword"].str.strip().str.lower()
    df = df.dropna(subset=["keyword", "account_id"])
    df = df[df["keyword"].str.strip() != ""]
    df["account_id"] = pd.to_numeric(df["account_id"], errors="coerce")
    df = df.dropna(subset=["account_id"])
    df["account_id"] = df["account_id"].astype(int)
    df = df.drop_duplicates(subset=["keyword"])

    # Non-destructive: only insert if keyword doesn't already exist
    conn.executemany(
        f"INSERT OR IGNORE INTO {ACCOUNT_KEYWORD_TABLE} "
        f"(keyword, account_id, description) VALUES (?, ?, ?)",
        list(zip(df["keyword"], df["account_id"], df["description"].fillna(""))),
    )
    conn.commit()
    logger.info("Seeded %s (%d rows)", ACCOUNT_KEYWORD_TABLE, len(df))


def main(reset=False):
    if reset and os.path.exists(DB_PATH):
        os.remove(DB_PATH)
        logger.info("--reset: removed existing database %s", DB_PATH)

    conn = sqlite3.connect(DB_PATH)

    # --- Schema guard: refuse to seed onto an outdated alias schema ---
    if not reset:
        for table in ALIAS_DDL:
            if _table_exists(conn, table) and not _has_source_column(conn, table):
                logger.error(
                    "Table '%s' uses an outdated schema (missing 'source' column). "
                    "Run once:  python init_db.py --reset", table
                )
                conn.close()
                return

    # --- Master account data ---
    df_account = pd.read_csv(os.path.join(BASE_DIR, MASTER_ACCOUNT_CSV), sep=";")
    df_account.rename(columns=ACCOUNT_COL_RENAME, inplace=True)
    df_account.to_sql(MASTER_ACCOUNT_TABLE, conn, if_exists="replace", index=False)
    logger.info("%s (%d rows)", MASTER_ACCOUNT_TABLE, len(df_account))

    # --- Master product data (needed before product-alias seeding) ---
    df_product = pd.read_csv(os.path.join(BASE_DIR, MASTER_PRODUCT_CSV), sep=";")
    if "No" in df_product.columns:
        df_product.drop(columns=["No"], inplace=True)
    df_product.rename(columns=PRODUCT_COL_RENAME, inplace=True)
    if "brand_name" in df_product.columns:
        df_product["brand_name"] = df_product["brand_name"].str.strip()
    df_product.to_sql(MASTER_PRODUCT_TABLE, conn, if_exists="replace", index=False)
    logger.info("%s (%d rows)", MASTER_PRODUCT_TABLE, len(df_product))

    # Vectorized master_name_map construction — no iterrows()
    valid_sap_codes = set(df_product["sap_code"].astype(str).str.strip().tolist())
    norm_names = df_product["standard_product_name"].apply(normalize_product_name)
    sap_strs = df_product["sap_code"].astype(int).astype(str)
    master_name_map = dict(zip(norm_names, sap_strs))
    master_name_map.pop("", None)

    # --- Master branch data ---
    branch_path = os.path.join(BASE_DIR, MASTER_BRANCH_CSV)
    if os.path.exists(branch_path):
        df_branch = pd.read_csv(branch_path, sep=";")
        df_branch.to_sql(MASTER_BRANCH_TABLE, conn, if_exists="replace", index=False)
        logger.info("%s (%d rows)", MASTER_BRANCH_TABLE, len(df_branch))
    else:
        logger.warning("%s not found.", MASTER_BRANCH_CSV)

    # --- Branch alias lookup (reference; no in-app writes) ---
    branch_alias_path = os.path.join(BASE_DIR, BRANCH_ALIAS_CSV)
    if os.path.exists(branch_alias_path):
        df_branch_alias = pd.read_csv(branch_alias_path, sep=";", dtype=str)
        df_branch_alias.columns = df_branch_alias.columns.str.strip()
        df_branch_alias["raw_branchName"] = df_branch_alias["raw_branchName"].str.strip()
        df_branch_alias = df_branch_alias.dropna(subset=["branch_id"])
        df_branch_alias = df_branch_alias[df_branch_alias["branch_id"].str.strip() != ""]
        df_branch_alias["branch_id"] = pd.to_numeric(df_branch_alias["branch_id"], errors="coerce")
        df_branch_alias = df_branch_alias.dropna(subset=["branch_id"])
        df_branch_alias["branch_id"] = df_branch_alias["branch_id"].astype(int)
        df_branch_alias.to_sql(BRANCH_ALIAS_TABLE, conn, if_exists="replace", index=False)
        logger.info("%s (%d rows)", BRANCH_ALIAS_TABLE, len(df_branch_alias))
    else:
        logger.warning("%s not found.", BRANCH_ALIAS_CSV)

    # --- Alias tables: ensure schema, then non-destructive seed ---
    for ddl in ALIAS_DDL.values():
        conn.execute(ddl)
    conn.commit()

    _seed_store_alias(conn)
    _seed_product_alias(conn, valid_sap_codes, master_name_map)
    _seed_account_keywords(conn)

    cursor = conn.cursor()
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table';")
    tables = [row[0] for row in cursor.fetchall()]
    logger.info("Database ready at %s", DB_PATH)
    logger.info("Tables: %s", tables)
    conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Initialize / refresh master_data.db")
    parser.add_argument(
        "--reset", action="store_true",
        help="Delete master_data.db and rebuild from scratch (drops user aliases).",
    )
    args = parser.parse_args()
    main(reset=args.reset)
