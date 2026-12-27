"""
utils.py — Entity Resolution Pipeline: public API facade.

This module re-exports all public functions from the modular sub-packages
so that existing pages (which do `from utils import *`) continue to work
without any import changes.

The actual implementations live in:
  - db.py               — database helpers, alias inserts
  - matching/            — account + product matching engines
  - clustering/          — product clustering + Ollama AI mapper
  - ui/                  — exception editor + download helpers
  - msr_engine.py        — multi-source reconciler engine
  - normalization.py     — product name normalization (unchanged)
"""

# ---------------------------------------------------------------------------
# Re-export: Database helpers
# ---------------------------------------------------------------------------
from db import (
    DB_PATH,
    ALIAS_DIR,
    get_connection,
    load_table,
    invalidate_caches,
    insert_store_alias,
    insert_product_alias,
    batch_insert_product_aliases,
    DROP_COLS_PATTERNS,
    load_account_keywords,
    insert_account_keyword,
)

# ---------------------------------------------------------------------------
# Re-export: Normalization (unchanged)
# ---------------------------------------------------------------------------
from normalization import (
    standardize_grammage,
    extract_sap_code,
    clean_product_name,
    normalize_product_name,
    extract_grammage,
    fuzzy_key,
    account_fuzzy_key,
    token_sort_ratio,
)

# Backward-compatible alias
_normalize_for_matching = normalize_product_name

# ---------------------------------------------------------------------------
# Re-export: Account matching
# ---------------------------------------------------------------------------
from matching.account_matcher import (
    clean_store_name,
    map_account_to_id,
    map_stores,
    load_account_keywords,
    _map_account_with_method,
    _smart_keyword_match_account,
    _build_account_fuzzy_candidates,
    _bulk_tfidf_match_accounts,
    ACCOUNT_FUZZY_THRESHOLD,
)

# ---------------------------------------------------------------------------
# Re-export: Product matching
# ---------------------------------------------------------------------------
from matching.product_matcher import (
    map_products,
    _build_product_lookups,
    _build_product_fuzzy_candidates,
    _match_product_name,
    _match_product_name_ex,
    _run_product_standardization,
    _bulk_tfidf_match_products,
    PRODUCT_FUZZY_THRESHOLD,
)

# ---------------------------------------------------------------------------
# Re-export: Branch mapping + MSR engine
# ---------------------------------------------------------------------------
from msr_engine import (
    map_branch_to_id,
    msr_resolve_pivot_col,
    msr_list_pivot_axis,
    msr_extract_source,
    msr_map_target_rows,
    msr_fill_template,
    msr_preview_results,
)

# ---------------------------------------------------------------------------
# Re-export: UI helpers
# ---------------------------------------------------------------------------
from ui.exception_editor import (
    render_exception_editor as _render_exception_editor,
    _option_label_to_id,
)
from ui.download_helpers import (
    download_excel_button,
    download_excel_template_button,
    build_template_excel_bytes,
    download_multi_sheet_excel_button,
)

# ---------------------------------------------------------------------------
# Clustering (for direct access if needed)
# ---------------------------------------------------------------------------
from clustering.product_cluster import cluster_unmatched_products as _cluster_unmatched_products
from clustering.ollama_mapper import ask_ollama_to_map as _ask_ollama_to_map

# ---------------------------------------------------------------------------
# SHARED UI HELPERS (kept here as they are small and used everywhere)
# ---------------------------------------------------------------------------
import streamlit as st
import pandas as pd
import re
import os
import io


def parse_id_numeric(series: pd.Series) -> pd.Series:
    """Robustly parse mixed Indonesian/US number formats to float series."""
    def _parse_val(v):
        if pd.isna(v) or v == "":
            return pd.NA
        v_str = str(v).strip()

        dot_count = v_str.count(".")
        comma_count = v_str.count(",")

        if dot_count > 0 and comma_count > 0:
            last_dot = v_str.rfind(".")
            last_comma = v_str.rfind(",")
            if last_comma > last_dot:
                v_str = v_str.replace(".", "").replace(",", ".")
            else:
                v_str = v_str.replace(",", "")
        elif comma_count > 0:
            if comma_count > 1:
                v_str = v_str.replace(",", "")
            else:
                v_str = v_str.replace(",", ".")
        elif dot_count > 1:
            v_str = v_str.replace(".", "")

        try:
            return float(v_str)
        except ValueError:
            return pd.NA

    return series.apply(_parse_val)


def detect_header_row(uploaded, sheet=0, max_scan=20, excel_file=None):
    """Scan up to max_scan rows and return the best header row (1-indexed)."""
    file_name = uploaded.name.lower()
    uploaded.seek(0)
    try:
        if file_name.endswith(".csv"):
            raw = pd.read_csv(uploaded, header=None, nrows=max_scan)
        else:
            if excel_file is not None:
                raw = excel_file.parse(sheet_name=sheet, header=None, nrows=max_scan)
            else:
                raw = pd.read_excel(uploaded, sheet_name=sheet, header=None, nrows=max_scan)
    except Exception:
        uploaded.seek(0)
        return 1

    best_row, best_score = 0, 0
    for r in range(len(raw)):
        row_vals = raw.iloc[r].astype(str)
        named = sum(1 for v in row_vals if v.strip() and not v.startswith("Unnamed") and v != "nan")
        if named > best_score:
            best_score = named
            best_row = r

    uploaded.seek(0)
    return best_row + 1


def read_uploaded_file(uploaded, header=0, sheet=0, excel_file=None) -> pd.DataFrame:
    """Read an uploaded CSV or Excel file into a DataFrame."""
    file_name = uploaded.name.lower()
    uploaded.seek(0)
    if file_name.endswith(".csv"):
        return pd.read_csv(uploaded, header=header)
    else:
        if excel_file is not None:
            return excel_file.parse(sheet_name=sheet, header=header)
        return pd.read_excel(uploaded, header=header, sheet_name=sheet)


def handle_file_upload(uploader_label, key_prefix, return_raw=False, allow_multi_sheet=False):
    """Standardized UI for file upload, sheet selection, and header detection."""
    uploaded = st.file_uploader(uploader_label, type=["csv", "xlsx", "xls"], key=f"{key_prefix}_upload")
    if uploaded is None:
        st.info("Waiting for file upload…")
        st.stop()

    file_name = uploaded.name.lower()

    if file_name.endswith(".xlsx") or file_name.endswith(".xls"):
        uploaded.seek(0)
        xl = pd.ExcelFile(uploaded)
        if allow_multi_sheet:
            selected_sheets = st.multiselect("📑 Select Sheets to Process", xl.sheet_names, default=[xl.sheet_names[0]], key=f"{key_prefix}_sheets")
            if not selected_sheets:
                st.warning("Pilih minimal satu sheet.")
                st.stop()

            dfs = {}
            header_rows = {}
            for sheet in selected_sheets:
                with st.expander(f"⚙️ Konfigurasi Header: {sheet}", expanded=False):
                    auto_hr = detect_header_row(uploaded, sheet=sheet, excel_file=xl)
                    header_row = st.number_input(
                        f"📍 Header Row ({sheet})", min_value=1, value=auto_hr,
                        help="Baris yang berisi nama kolom (1-indexed)", key=f"{key_prefix}_header_{sheet}"
                    )
                    header_rows[sheet] = header_row
                    uploaded.seek(0)
                    dfs[sheet] = read_uploaded_file(uploaded, header=header_row - 1, sheet=sheet, excel_file=xl)

            if return_raw:
                uploaded.seek(0)
                return dfs, uploaded.getvalue(), file_name, selected_sheets, header_rows
            return dfs
        else:
            selected_sheet = st.selectbox("📑 Select Sheet", xl.sheet_names, key=f"{key_prefix}_sheet")
            uploaded.seek(0)
            auto_hr = detect_header_row(uploaded, sheet=selected_sheet, excel_file=xl)
            header_row = st.number_input(
                "📍 Header Row", min_value=1, value=auto_hr,
                help="Baris yang berisi nama kolom (1-indexed)", key=f"{key_prefix}_header"
            )
            uploaded.seek(0)
            df = read_uploaded_file(uploaded, header=header_row - 1, sheet=selected_sheet, excel_file=xl)
            if return_raw:
                uploaded.seek(0)
                return df, uploaded.getvalue(), file_name, selected_sheet, header_row
            return df
    else:
        # CSV handling
        selected_sheet = 0
        auto_hr = detect_header_row(uploaded, sheet=selected_sheet)
        header_row = st.number_input(
            "📍 Header Row", min_value=1, value=auto_hr,
            help="Baris yang berisi nama kolom (1-indexed)", key=f"{key_prefix}_header"
        )
        df = read_uploaded_file(uploaded, header=header_row - 1, sheet=selected_sheet)

        if allow_multi_sheet:
            dfs = {"CSV": df}
            header_rows = {"CSV": header_row}
            if return_raw:
                uploaded.seek(0)
                return dfs, uploaded.getvalue(), file_name, ["CSV"], header_rows
            return dfs
        else:
            if return_raw:
                uploaded.seek(0)
                return df, uploaded.getvalue(), file_name, selected_sheet, header_row
            return df


# ---------------------------------------------------------------------------
# PAGE SETUP & THEME
# ---------------------------------------------------------------------------
_THEME_CSS = """
<style>
/* Basic Theme Setup */
</style>
"""

def setup_page(page_title="Data Cleaning Tools"):
    """Apply consistent page config + theme. Call this FIRST in every page."""
    try:
        st.set_page_config(page_title=page_title, page_icon="\U0001F9F9", layout="wide")
    except Exception:
        pass
    st.markdown(_THEME_CSS, unsafe_allow_html=True)
