"""
matching/product_matcher.py — Product name mapping engine.

Matching cascade (ordered by priority):
  1. Direct 8-digit SAP code extracted from the raw string
  2a. Exact cleaned string lookup against product_alias_lookup
  2b. Normalized alias lookup (handles grammage/abbreviation differences)
  3. Normalized string comparison against master product names
  4. (opt-in) Grammage-gated TF-IDF fuzzy match with token overlap validation

Design decisions:
  - Fuzzy matching uses TF-IDF char n-grams (NOT semantic embeddings) because
    products differ by numbers (225g vs 450g) which embeddings ignore.
  - Grammage is a HARD gate: products with different unit weight NEVER match.
  - Piece count is a secondary gate when available.
  - Token overlap ratio >= 0.8 is required as secondary validation to prevent
    false matches on products that share brand but differ in variant.
  - All deterministic lookups use vectorized pd.Series.map() — zero iterrows().
  - TF-IDF hard-gates use Boolean Array Masking on the dense similarity matrix
    BEFORE argsort, as per user specification.
"""

import logging

import numpy as np
import pandas as pd
import streamlit as st
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from db import load_table
from normalization import (
    clean_product_name,
    normalize_product_name,
    extract_grammage,
    extract_pieces,
    fuzzy_key,
    token_sort_ratio,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# CONSTANTS
# ---------------------------------------------------------------------------
PRODUCT_FUZZY_THRESHOLD = 88.0  # TF-IDF cosine sim * 100 (stricter than accounts)
PRODUCT_TOKEN_OVERLAP_MIN = 0.75  # Minimum token overlap ratio for fuzzy match


# ---------------------------------------------------------------------------
# PRODUCT LOOKUP BUILDERS (cached) — vectorized, zero iterrows()
# ---------------------------------------------------------------------------

@st.cache_data(show_spinner=False)
def _build_product_lookups():
    """Build all product lookup dicts via vectorized column ops.

    Cached: rebuilt only when caches are invalidated (after an alias write).
    """
    product_lookup = load_table("product_alias_lookup")
    master_product = load_table("master_product_standard")

    # --- alias_map_exact: cleaned string -> sap_code ---
    valid_alias = product_lookup["sap_code"].notna()
    pl = product_lookup[valid_alias].copy()
    pl["_sap_int"] = pl["sap_code"].astype(int)
    # Vectorized clean_product_name: returns (code, cleaned) tuples
    cleaned_results = pl["raw_product_string"].apply(lambda x: clean_product_name(x)[1])
    alias_map_exact = dict(zip(cleaned_results, pl["_sap_int"]))
    # Remove empty-key entries
    alias_map_exact.pop("", None)

    # --- alias_map_norm: normalized string -> sap_code ---
    norm_results = pl["raw_product_string"].apply(normalize_product_name)
    alias_map_norm = dict(zip(norm_results, pl["_sap_int"]))
    alias_map_norm.pop("", None)

    # --- sap_set ---
    sap_set = set(master_product["sap_code"].astype(int))

    # --- master_name_map: normalized master name -> sap_code ---
    master_norms = master_product["standard_product_name"].apply(normalize_product_name)
    master_saps = master_product["sap_code"].astype(int)
    master_name_map = dict(zip(master_norms, master_saps))
    master_name_map.pop("", None)

    # --- sap_to_master: sap_code -> master row dict ---
    sap_to_master = dict(zip(master_saps, master_product.to_dict("records")))

    return alias_map_exact, alias_map_norm, sap_set, master_name_map, sap_to_master, master_product


@st.cache_data(show_spinner=False)
def _build_product_fuzzy_candidates():
    """Build (fuzzy_key, sap_code, grammage, pieces) candidates.

    Vectorized construction — no iterrows().
    """
    product_lookup = load_table("product_alias_lookup")
    master_product = load_table("master_product_standard")
    cands = {}

    # Master products
    m_keys = master_product["standard_product_name"].apply(fuzzy_key)
    m_grams = master_product["standard_product_name"].apply(extract_grammage)
    m_pieces = master_product["standard_product_name"].apply(extract_pieces)
    m_saps = master_product["sap_code"].astype(int)
    for k, g, p, sap in zip(m_keys, m_grams, m_pieces, m_saps):
        if k:
            cands.setdefault((k, g, p), sap)

    # Alias products
    valid = product_lookup["sap_code"].notna()
    pl = product_lookup[valid]
    a_keys = pl["raw_product_string"].apply(fuzzy_key)
    a_grams = pl["raw_product_string"].apply(extract_grammage)
    a_pieces = pl["raw_product_string"].apply(extract_pieces)
    a_saps = pl["sap_code"].astype(int)
    for k, g, p, sap in zip(a_keys, a_grams, a_pieces, a_saps):
        if k:
            cands.setdefault((k, g, p), sap)

    return [(k, g, p, sap) for (k, g, p), sap in cands.items()]


# ---------------------------------------------------------------------------
# TF-IDF FUZZY MATCHING — Boolean Array Masking on dense sim matrix
# ---------------------------------------------------------------------------

@st.cache_data(show_spinner=False)
def _build_product_tfidf_index():
    """Pre-compute TF-IDF vectorizer + candidate matrix."""
    candidates = _build_product_fuzzy_candidates()
    if not candidates:
        return None, None, candidates

    cand_keys = [c[0] for c in candidates]
    vec = TfidfVectorizer(analyzer='char_wb', ngram_range=(2, 4))
    vec.fit(cand_keys)
    cand_matrix = vec.transform(cand_keys)
    return vec, cand_matrix, candidates


def _token_overlap_ratio(a: str, b: str) -> float:
    """Calculate the ratio of shared tokens between two strings."""
    if not a or not b:
        return 0.0
    tokens_a = set(a.lower().split())
    tokens_b = set(b.lower().split())
    if not tokens_a or not tokens_b:
        return 0.0
    intersection = tokens_a & tokens_b
    return len(intersection) / min(len(tokens_a), len(tokens_b))


def _bulk_tfidf_match_products(raw_values, threshold=None):
    """Bulk TF-IDF match for products with pre-computed hard-gates.

    Architecture (per user specification):
      1. Compute FULL cosine similarity matrix (C-level BLAS operation)
      2. Build Boolean mask arrays for grammage/pieces compatibility
      3. Apply mask BEFORE argsort to eliminate invalid candidates
      4. Validate token overlap on surviving candidates

    Returns list of (sap_code, score) or (None, 0.0).
    """
    if threshold is None:
        threshold = PRODUCT_FUZZY_THRESHOLD

    vec, cand_matrix, candidates = _build_product_tfidf_index()

    if vec is None or not raw_values:
        return [(None, 0.0)] * len(raw_values)

    # Pre-process raw values
    processed_raw = [fuzzy_key(r) or "" for r in raw_values]
    non_empty_indices = [i for i, r in enumerate(processed_raw) if r]
    non_empty_raw = [processed_raw[i] for i in non_empty_indices]

    results = [(None, 0.0)] * len(raw_values)

    if not non_empty_raw:
        return results

    # Step 1: Full cosine similarity (C-level matrix multiply)
    target_matrix = vec.transform(non_empty_raw)
    sims = cosine_similarity(target_matrix, cand_matrix) * 100

    # Pre-extract candidate grammage/pieces arrays for vectorized gating
    cand_grams = np.array([c[1] for c in candidates], dtype=object)
    cand_pieces = np.array([c[2] for c in candidates], dtype=object)

    for sims_idx, orig_idx in enumerate(non_empty_indices):
        raw_val = raw_values[orig_idx]
        g_raw = extract_grammage(raw_val)
        p_raw = extract_pieces(raw_val)

        row_sims = sims[sims_idx]

        # Step 2: Build Boolean mask — grammage hard-gate
        mask = np.ones(len(candidates), dtype=bool)

        if g_raw is not None:
            # Fail if candidate has a DIFFERENT grammage
            gram_mismatch = np.array(
                [(cg is not None and cg != g_raw) for cg in cand_grams], dtype=bool
            )
            mask &= ~gram_mismatch
            # Cross-gate: raw has grammage but candidate only has pieces
            cross_gate = np.array(
                [(cg is None and cp is not None) for cg, cp in zip(cand_grams, cand_pieces)],
                dtype=bool,
            )
            mask &= ~cross_gate

        if p_raw is not None:
            # Fail if candidate has a DIFFERENT piece count
            piece_mismatch = np.array(
                [(cp is not None and cp != p_raw) for cp in cand_pieces], dtype=bool
            )
            mask &= ~piece_mismatch
            # Cross-gate: raw has pieces but candidate only has grammage
            cross_gate = np.array(
                [(cp is None and cg is not None) for cg, cp in zip(cand_grams, cand_pieces)],
                dtype=bool,
            )
            mask &= ~cross_gate

        # Step 3: Apply threshold mask
        mask &= (row_sims >= threshold)

        # Apply combined mask — zero out invalid candidates
        masked_sims = np.where(mask, row_sims, -1.0)

        if masked_sims.max() < 0:
            continue

        # Step 4: argsort on masked result (only valid candidates survive)
        sorted_indices = masked_sims.argsort()[::-1]

        for idx in sorted_indices:
            score = float(masked_sims[idx])
            if score < 0:
                break

            cand_key = candidates[idx][0]

            # Token overlap validation
            overlap = _token_overlap_ratio(processed_raw[orig_idx], cand_key)
            if overlap < PRODUCT_TOKEN_OVERLAP_MIN:
                continue

            results[orig_idx] = (candidates[idx][3], score)
            break

    return results


# ---------------------------------------------------------------------------
# SINGLE-ROW MATCHING — backward-compatible shims
# ---------------------------------------------------------------------------

def _match_product_name_ex(raw_name, alias_map_exact, alias_map_norm, sap_set,
                           master_name_map, use_fuzzy=False, fuzzy_candidates=None):
    """Match a raw product name to a SAP code, returning (sap_code, method).

    method: 'sap_code' | 'alias' | 'normalized' | 'master' | None.
    Retained for backward compatibility with callers that need single-row matching.
    """
    if pd.isna(raw_name) or str(raw_name).strip() == "":
        return None, None

    code, cleaned = clean_product_name(raw_name)
    if code is not None and int(code) in sap_set:
        return int(code), "sap_code"

    cleaned_lower = cleaned if cleaned else str(raw_name).strip().lower()
    alias_match = alias_map_exact.get(cleaned_lower)
    if alias_match is not None:
        return int(alias_match), "alias"

    norm_raw = normalize_product_name(raw_name)
    alias_norm_match = alias_map_norm.get(norm_raw)
    if alias_norm_match is not None:
        return int(alias_norm_match), "normalized"

    master_match = master_name_map.get(norm_raw)
    if master_match is not None:
        return int(master_match), "master"

    return None, None


def _match_product_name(raw_name, alias_map_exact, alias_map_norm, sap_set,
                        master_name_map, use_fuzzy=False, fuzzy_candidates=None):
    """Single-row product name match → SAP code. Backward-compatible wrapper."""
    sap, _method = _match_product_name_ex(
        raw_name, alias_map_exact, alias_map_norm, sap_set, master_name_map,
        use_fuzzy=use_fuzzy, fuzzy_candidates=fuzzy_candidates,
    )
    return sap


# ---------------------------------------------------------------------------
# DATAFRAME-LEVEL MAPPING — fully vectorized
# ---------------------------------------------------------------------------

def map_products(df: pd.DataFrame, product_col: str, use_fuzzy: bool = False) -> pd.DataFrame:
    """Match products using a 4-priority cascade (+ opt-in fuzzy).

    All deterministic lookups are vectorized via pd.Series.map() + numpy.where().
    """
    alias_map_exact, alias_map_norm, sap_set, master_name_map, _, master_product = _build_product_lookups()

    raw_series = df[product_col]

    # Vectorized clean_product_name — Optimized with unique mapping
    unique_raw = raw_series.dropna().unique()
    clean_dict = {x: clean_product_name(x) for x in unique_raw}
    clean_results = raw_series.map(lambda x: clean_dict.get(x, (None, "")))
    extracted_codes = clean_results.map(lambda x: x[0])
    cleaned_strings = clean_results.map(lambda x: x[1])

    df["_extracted_sap_code"] = extracted_codes
    df["_cleaned_product"] = cleaned_strings

    # Priority 1: Direct SAP code (vectorized)
    sap_valid = extracted_codes.apply(lambda c: int(c) if c is not None and int(c) in sap_set else None)
    mapped = sap_valid.copy()
    method = np.where(sap_valid.notna(), "sap_code", "")

    # Priority 2a: Exact cleaned alias lookup (vectorized)
    alias_exact_hit = cleaned_strings.map(alias_map_exact)
    fill_mask = mapped.isna() & alias_exact_hit.notna()
    mapped = np.where(fill_mask, alias_exact_hit, mapped)
    mapped = pd.Series(mapped, index=df.index)
    method = np.where(fill_mask, "alias", method)

    # Priority 2b: Normalized alias lookup (vectorized, optimized)
    norm_dict = {x: normalize_product_name(x) for x in unique_raw}
    norm_series = raw_series.map(lambda x: norm_dict.get(x, ""))
    alias_norm_hit = norm_series.map(alias_map_norm)
    fill_mask = mapped.isna() & alias_norm_hit.notna()
    mapped = np.where(fill_mask, alias_norm_hit, mapped)
    mapped = pd.Series(mapped, index=df.index)
    method = np.where(fill_mask, "normalized", method)

    # Priority 3: Master name lookup (vectorized)
    master_hit = norm_series.map(master_name_map)
    fill_mask = mapped.isna() & master_hit.notna()
    mapped = np.where(fill_mask, master_hit, mapped)
    mapped = pd.Series(mapped, index=df.index)
    method = np.where(fill_mask, "master", method)

    # Priority 4: Bulk fuzzy (opt-in)
    if use_fuzzy:
        unmatched_mask = mapped.isna()
        unmatched_positions = df.index[unmatched_mask]
        if len(unmatched_positions) > 0:
            raw_vals = [str(raw_series.at[i]) for i in unmatched_positions]
            fuzzy_results = _bulk_tfidf_match_products(raw_vals)
            for idx, (sap, score) in zip(unmatched_positions, fuzzy_results):
                if sap is not None:
                    mapped.at[idx] = sap
                    method[mapped.index.get_loc(idx)] = "fuzzy"

    df["_mapped_sap_code"] = mapped
    df["_product_match_method"] = method

    # Join master data
    master_product_r = master_product.rename(columns={"sap_code": "_mapped_sap_code"})
    df["_mapped_sap_code"] = pd.to_numeric(df["_mapped_sap_code"], errors="coerce")
    master_product_r["_mapped_sap_code"] = pd.to_numeric(master_product_r["_mapped_sap_code"], errors="coerce")
    df = df.merge(master_product_r, on="_mapped_sap_code", how="left")

    # Expose SAP code as a public column
    df["sap_code"] = df["_mapped_sap_code"].astype("Int64")

    return df


def _run_product_standardization(df: pd.DataFrame, name_col, sap_col,
                                  use_fuzzy: bool = False) -> pd.DataFrame:
    """Standardize products handling 3 scenarios:
      A. Only product name → match by name → fill SAP code + standard info
      B. Only SAP code → direct lookup → fill standard name + brand + etc
      C. Both → try SAP code first, then name, fill all missing fields

    Fully vectorized: pd.Series.map() + numpy.where() cascade.
    """
    alias_map_exact, alias_map_norm, sap_set, master_name_map, sap_to_master, master_product = _build_product_lookups()

    if name_col and name_col in df.columns:
        unique_raw = df[name_col].dropna().unique()
        clean_dict = {x: clean_product_name(str(x))[1] for x in unique_raw}
        df["_cleaned_product"] = df[name_col].map(lambda x: clean_dict.get(x, "") if pd.notna(x) else "")
    else:
        df["_cleaned_product"] = ""

    # --- Vectorized SAP column lookup ---
    matched_sap = pd.Series([None] * len(df), index=df.index, dtype=object)
    match_method = pd.Series("", index=df.index)

    if sap_col and sap_col in df.columns:
        raw_sap = pd.to_numeric(df[sap_col], errors="coerce").astype("Int64")
        sap_to_master_keys = set(sap_to_master.keys())
        sap_valid = raw_sap.apply(lambda x: int(x) if pd.notna(x) and int(x) in sap_to_master_keys else None)
        sap_hit = sap_valid.notna()
        matched_sap[sap_hit] = sap_valid[sap_hit]
        match_method[sap_hit] = "sap_code"

    # --- Vectorized name matching for remaining unmatched ---
    unmatched = matched_sap.isna()
    if name_col and name_col in df.columns and unmatched.any():
        raw_names = df.loc[unmatched, name_col].astype(str)

        # Priority 1: extract 8-digit SAP code from name
        unique_unmatched = raw_names.unique()
        unmatched_clean_dict = {x: clean_product_name(x) for x in unique_unmatched}
        clean_results = raw_names.map(lambda x: unmatched_clean_dict.get(x, (None, "")))
        codes = clean_results.map(lambda x: x[0])
        cleaned = clean_results.map(lambda x: x[1])

        code_valid = codes.apply(lambda c: int(c) if pd.notna(c) and int(c) in sap_set else None)
        code_hit = code_valid.notna()
        matched_sap.loc[code_valid.index[code_hit]] = code_valid[code_hit]
        match_method.loc[code_valid.index[code_hit]] = "sap_code"

        # Priority 2a: exact cleaned alias
        still_unmatched = matched_sap.isna() & unmatched
        if still_unmatched.any():
            alias_hit = cleaned[still_unmatched.reindex(cleaned.index, fill_value=False)].map(alias_map_exact)
            hit = alias_hit.notna()
            matched_sap.loc[alias_hit.index[hit]] = alias_hit[hit]
            match_method.loc[alias_hit.index[hit]] = "alias"

        # Priority 2b: normalized alias
        still_unmatched = matched_sap.isna() & unmatched
        if still_unmatched.any():
            unmatched_norms_dict = {x: normalize_product_name(x) for x in unique_unmatched}
            norms = raw_names[still_unmatched.reindex(raw_names.index, fill_value=False)].map(lambda x: unmatched_norms_dict.get(x, ""))
            norm_hit = norms.map(alias_map_norm)
            hit = norm_hit.notna()
            matched_sap.loc[norm_hit.index[hit]] = norm_hit[hit]
            match_method.loc[norm_hit.index[hit]] = "normalized"

        # Priority 3: master name
        still_unmatched = matched_sap.isna() & unmatched
        if still_unmatched.any():
            norms2 = raw_names[still_unmatched.reindex(raw_names.index, fill_value=False)].map(lambda x: unmatched_norms_dict.get(x, ""))
            master_hit = norms2.map(master_name_map)
            hit = master_hit.notna()
            matched_sap.loc[master_hit.index[hit]] = master_hit[hit]
            match_method.loc[master_hit.index[hit]] = "master"

    # --- Bulk fuzzy for remaining unmatched ---
    if use_fuzzy and name_col and name_col in df.columns:
        still_unmatched = matched_sap.isna()
        unmatched_indices = df.index[still_unmatched]
        if len(unmatched_indices) > 0:
            raw_vals = [str(df.at[i, name_col]) if pd.notna(df.at[i, name_col]) else "" for i in unmatched_indices]
            fuzzy_results = _bulk_tfidf_match_products(raw_vals)
            for idx, (sap, score) in zip(unmatched_indices, fuzzy_results):
                if sap is not None:
                    matched_sap.at[idx] = sap
                    match_method.at[idx] = "fuzzy"

    # --- Build result columns via vectorized DataFrame join ---
    matched_sap_numeric = pd.to_numeric(matched_sap, errors="coerce").astype("Int64")
    master_df = pd.DataFrame.from_dict(sap_to_master, orient="index")
    master_df.index.name = "_sap_join_key"
    master_df = master_df.reset_index().rename(columns={"_sap_join_key": "_sap_join_key"})

    # Build a temporary join frame
    join_key = matched_sap_numeric.rename("_sap_join_key").reset_index(drop=True)
    enriched = join_key.to_frame().merge(
        master_df, left_on="_sap_join_key", right_on="_sap_join_key", how="left"
    )

    df["sap_code"] = matched_sap_numeric.values
    df["standard_product_name"] = enriched.get("standard_product_name", pd.Series([None] * len(df))).values
    df["brand_name"] = enriched.get("brand_name", pd.Series([None] * len(df))).values
    df["kg/pcs"] = enriched.get("kg/pcs", pd.Series([None] * len(df))).values
    df["kg/Carton"] = enriched.get("kg/Carton", pd.Series([None] * len(df))).values
    df["pcs/carton"] = enriched.get("pcs/carton", pd.Series([None] * len(df))).values
    df["category"] = enriched.get("category", pd.Series([None] * len(df))).values
    df["_matched"] = matched_sap.notna()
    df["_match_method"] = match_method.values

    return df
