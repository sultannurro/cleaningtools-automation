"""
matching/account_matcher.py — Account / Store name mapping engine.

Matching cascade (ordered by priority):
  1. Exact alias lookup (store_alias_lookup table)
  2. Master account name lookup (master_account_standard table)
  3. Smart keyword matching (account_keyword_lookup.csv) — opt-in via use_fuzzy
  4. TF-IDF char n-gram fuzzy matching — opt-in via use_fuzzy
  5. Fallback to OTHERS (account_id 276) — opt-in via use_fuzzy

Design decisions:
  - Keyword and fuzzy matching are ONLY enabled in standardization (Page 1),
    NEVER in reconciliation (Page 2) which needs exact precision.
  - Keywords use WORD BOUNDARY matching for ALL keywords to prevent
    partial matches like "lotte" matching "lotte mart" when it should be
    "lotte shopping".
  - All deterministic lookups use vectorized pd.Series.map() — zero iterrows().
"""

import logging
import os
import re

import numpy as np
import pandas as pd
import streamlit as st
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from db import load_table, ALIAS_DIR, load_account_keywords
from normalization import account_fuzzy_key

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# CONSTANTS
# ---------------------------------------------------------------------------
ACCOUNT_FUZZY_THRESHOLD = 85.0  # TF-IDF cosine sim * 100
FALLBACK_OTHERS_ID = 276


# ---------------------------------------------------------------------------
# STORE NAME CLEANING
# ---------------------------------------------------------------------------

def clean_store_name(raw: str) -> str:
    """Normalize a raw store name string for lookup.

    Lowercases, strips whitespace, and removes common noise characters.
    """
    if pd.isna(raw):
        return ""
    t = str(raw).strip().lower()
    # Remove leading/trailing punctuation and quotes
    t = re.sub(r'^[\"\'\-\.]+|[\"\'\-\.]+$', '', t).strip()
    return t


# ---------------------------------------------------------------------------
# KEYWORD MATCHING  (load_account_keywords imported from db.py)
# ---------------------------------------------------------------------------


@st.cache_data(show_spinner=False)
def _build_keyword_list():
    """Build a cached list of (keyword, account_id, regex_pattern) tuples.

    ALL keywords use word-boundary matching to prevent partial matches.
    Vectorized construction — no iterrows().
    """
    kw_df = load_account_keywords()
    if kw_df.empty:
        return []
    keywords = kw_df["keyword"].astype(str).str.strip().str.lower()
    acct_ids = kw_df["account_id"].astype(int)
    patterns = [re.compile(rf'\b{re.escape(kw)}\b') for kw in keywords]
    return list(zip(keywords, acct_ids, patterns))


def _smart_keyword_match_account(raw_value):
    """Fallback keyword matcher. Uses word-boundary regex for ALL keywords.

    Returns matched account_id or None.
    """
    val = str(raw_value).lower()
    for _kw, acct_id, pattern in _build_keyword_list():
        if pattern.search(val):
            return acct_id
    return None


# ---------------------------------------------------------------------------
# TF-IDF FUZZY MATCHING
# ---------------------------------------------------------------------------

@st.cache_data(show_spinner=False)
def _build_account_fuzzy_candidates():
    """Build (fuzzy_key, account_id) candidates from master accounts + aliases.

    Vectorized construction — no iterrows().
    """
    store_lookup = load_table("store_alias_lookup")
    master_accounts = load_table("master_account_standard")

    cands = {}

    # Master accounts
    keys = master_accounts["sesuai_nama_sap"].apply(account_fuzzy_key)
    ids = master_accounts["account_id"].astype(int)
    for k, v in zip(keys, ids):
        if k:
            cands[k] = v

    # Store aliases (don't overwrite master)
    valid = store_lookup["account_id"].notna()
    keys = store_lookup.loc[valid, "raw_store_string"].apply(account_fuzzy_key)
    ids = store_lookup.loc[valid, "account_id"].astype(int)
    for k, v in zip(keys, ids):
        if k and k not in cands:
            cands[k] = v

    return [(k, v) for k, v in cands.items()]


@st.cache_data(show_spinner=False)
def _build_account_tfidf_index():
    """Pre-compute TF-IDF vectorizer + candidate matrix for account fuzzy matching."""
    candidates = _build_account_fuzzy_candidates()
    if not candidates:
        return None, None, candidates

    cand_keys = [c[0] for c in candidates]
    vec = TfidfVectorizer(analyzer='char_wb', ngram_range=(3, 3))
    vec.fit(cand_keys)
    cand_matrix = vec.transform(cand_keys)
    return vec, cand_matrix, candidates


def _bulk_tfidf_match_accounts(raw_values, threshold=None):
    """Bulk TF-IDF match for accounts. Returns list of (id, score) or (None, 0.0).

    Uses pre-computed vectorizer and candidate matrix for performance.
    """
    if threshold is None:
        threshold = ACCOUNT_FUZZY_THRESHOLD

    vec, cand_matrix, candidates = _build_account_tfidf_index()

    if vec is None or not raw_values:
        return [(None, 0.0)] * len(raw_values)

    # Vectorized pre-processing
    processed_raw = [account_fuzzy_key(r) or "" for r in raw_values]

    target_matrix = vec.transform(processed_raw)
    sims = cosine_similarity(target_matrix, cand_matrix) * 100

    best_indices = sims.argmax(axis=1)
    best_scores = sims[np.arange(len(raw_values)), best_indices]

    results = []
    for i in range(len(raw_values)):
        if not processed_raw[i]:
            results.append((None, 0.0))
        elif best_scores[i] >= threshold:
            results.append((candidates[best_indices[i]][1], float(best_scores[i])))
        else:
            results.append((None, float(best_scores[i])))

    return results


# ---------------------------------------------------------------------------
# CORE MAPPING ENGINE — fully vectorized
# ---------------------------------------------------------------------------

def _map_account_with_method(raw_series: pd.Series, use_fuzzy: bool = False, fallback_others: bool = True):
    """Map account strings to ids, returning (ids_series, method_series).

    method is one of: 'alias', 'master', 'keyword', 'fuzzy', 'fallback_others' or '' (unmatched).
    Fuzzy is an opt-in fallback (used by standardization pages, NOT reconciliation).

    All deterministic lookups use vectorized pd.Series.map() — zero iterrows().
    """
    store_lookup = load_table("store_alias_lookup")
    master_accounts = load_table("master_account_standard")

    # Build lookup dicts — vectorized dict(zip()), no iterrows()
    store_raw_keys = store_lookup["raw_store_string"].astype(str).str.strip().str.lower()
    store_map = dict(zip(store_raw_keys, store_lookup["account_id"]))

    master_raw_keys = master_accounts["sesuai_nama_sap"].astype(str).str.strip().str.lower()
    master_acct_map = dict(zip(master_raw_keys, master_accounts["account_id"]))

    # Vectorized cleaning - Optimized with unique mapping
    unique_raw = raw_series.dropna().unique()
    clean_dict = {x: clean_store_name(x) for x in unique_raw}
    cleaned_series = raw_series.map(clean_dict).fillna("")

    # Vectorized map — single pass per dict, no redundant .fillna() chaining
    alias_hit = cleaned_series.map(store_map)
    master_hit = cleaned_series.map(master_acct_map)

    mapped = pd.to_numeric(alias_hit.fillna(master_hit), errors="coerce")

    method = pd.Series("", index=raw_series.index)
    method = np.where(master_hit.notna(), "master", method)
    method = np.where(alias_hit.notna(), "alias", method)
    method = pd.Series(method, index=raw_series.index)

    if use_fuzzy:
        # 1. Smart Keyword Match
        unmatched_mask = mapped.isna()
        if unmatched_mask.any():
            kw_results = raw_series[unmatched_mask].apply(_smart_keyword_match_account)
            kw_hit = kw_results.notna()
            mapped.loc[kw_results.index[kw_hit]] = kw_results[kw_hit]
            method.loc[kw_results.index[kw_hit]] = "keyword"

        # 2. TF-IDF Fuzzy Match & Fallback to OTHERS
        unmatched_mask = mapped.isna()
        unmatched_indices = raw_series.index[unmatched_mask]

        if len(unmatched_indices) > 0:
            raw_vals = [str(raw_series.at[i]) for i in unmatched_indices]
            results = _bulk_tfidf_match_accounts(raw_vals)

            for idx, (acct_id, score) in zip(unmatched_indices, results):
                if acct_id is not None:
                    mapped.at[idx] = acct_id
                    method.at[idx] = "fuzzy"
                elif fallback_others:
                    mapped.at[idx] = FALLBACK_OTHERS_ID
                    method.at[idx] = "fallback_others"

    return pd.to_numeric(mapped, errors="coerce"), method


def map_account_to_id(raw_series: pd.Series, use_fuzzy: bool = False, fallback_others: bool = True) -> pd.Series:
    """Map account strings to ids. Exact alias + master by default.

    Set use_fuzzy=True (standardization pages only) to enable the
    keyword + fuzzy + fallback cascade for unmatched names.
    Reconciliation keeps the default (exact-only) for precision.
    """
    ids, _method = _map_account_with_method(raw_series, use_fuzzy=use_fuzzy, fallback_others=fallback_others)
    return ids


# ---------------------------------------------------------------------------
# HIGH-LEVEL STORE MAPPING (with master data enrichment)
# ---------------------------------------------------------------------------

def map_stores(df: pd.DataFrame, store_col: str, use_fuzzy: bool = False,
               group_mti_others: bool = False, fallback_others: bool = True) -> pd.DataFrame:
    """Match cleaned store strings against store_alias_lookup and enrich
    with master_account_standard fields.

    use_fuzzy=True enables the keyword + fuzzy fallback (standardization pages).
    Adds a hidden "_account_match_method" column ('alias'/'master'/'fuzzy'/'').
    """
    master_account = load_table("master_account_standard")

    df["_cleaned_store"] = df[store_col].apply(clean_store_name)
    ids, method = _map_account_with_method(df[store_col], use_fuzzy=use_fuzzy, fallback_others=fallback_others)
    df["_mapped_account_id"] = ids
    df["_account_match_method"] = method.values

    # Join master data
    master_account = master_account.rename(columns={"account_id": "_mapped_account_id"})
    df["_mapped_account_id"] = pd.to_numeric(df["_mapped_account_id"], errors="coerce")
    master_account["_mapped_account_id"] = pd.to_numeric(master_account["_mapped_account_id"], errors="coerce")
    df = df.merge(master_account, on="_mapped_account_id", how="left")

    if group_mti_others and "group_channel" in df.columns:
        mti_mask = df["group_channel"].str.startswith("MTI ", na=False) & (df["group_channel"] != "MTI Premium")
        df.loc[mti_mask, "group_channel"] = "MTI Others"

    return df
