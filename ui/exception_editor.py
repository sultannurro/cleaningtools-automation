"""
ui/exception_editor.py — Exception Editor for unmatched store/product rows.

Renders the manual mapping interface with:
  - Account exceptions: exact-grouped store names → selectbox to master account
  - Product exceptions: grammage-safe clustered products → selectbox to master product
  - Ollama auto-map button for AI-assisted product mapping
  - Smart keyword quick-add for recurring account patterns

Design decisions:
  - Product cluster save validates grammage for EVERY member before persisting.
    Members with grammage mismatching the selected master product are SKIPPED
    and a warning is displayed.
  - Batch insert is used for product aliases (single DB transaction vs N writes).
  - After save, only lookups are invalidated (not the entire result set), so the
    user doesn't need to re-upload the file.
"""

import os
import re

import pandas as pd
import streamlit as st

from db import (
    load_table,
    insert_store_alias,
    insert_product_alias,
    batch_insert_product_aliases,
    invalidate_caches,
    ALIAS_DIR,
    load_account_keywords,
    insert_account_keyword,
)
from clustering.product_cluster import cluster_unmatched_products
from clustering.ollama_mapper import ask_ollama_to_map
from normalization import extract_grammage, extract_pieces, token_sort_ratio, fuzzy_key


# ---------------------------------------------------------------------------
# HELPERS
# ---------------------------------------------------------------------------

def _option_label_to_id(label):
    """Robustly parse a leading integer id from an option label like '123 — Name (...)'."""
    if not label or not str(label).strip():
        return None
    head = re.split(r'[\u2014\-]', str(label), maxsplit=1)[0].strip()
    try:
        return int(head)
    except (ValueError, TypeError):
        return None


def _extract_grammage_from_option(option_label: str):
    """Extract grammage from a master product option label.
    E.g. '12010606 — CHAMP CRUNCHY NUGGET 225G (CHAMP | FURTHER)' -> 225
    """
    if not option_label:
        return None
    # Remove SAP code prefix and brand suffix
    cleaned = re.sub(r'^\d+\s*—\s*', '', option_label)
    cleaned = re.sub(r'\s*\(.*?\)$', '', cleaned)
    return extract_grammage(cleaned)


def _is_grammage_compatible(member_str: str, target_grammage) -> bool:
    """Check if a product string's grammage is compatible with a target grammage.
    
    Compatible means: same grammage, OR either side has no grammage info.
    """
    member_g = extract_grammage(member_str)
    if member_g is None or target_grammage is None:
        return True  # No grammage info = allow
    return member_g == target_grammage


# ---------------------------------------------------------------------------
# MAIN EXCEPTION EDITOR
# ---------------------------------------------------------------------------

def render_exception_editor(result_df, unmatched_df, store_col, product_col,
                            mode="full", key_suffix=""):
    """Render the manual mapping editor with Clustering for unmatched rows.
    
    Args:
        result_df: Full result DataFrame (for context)
        unmatched_df: Filtered DataFrame of unmatched rows only
        store_col: Column name for store/account names
        product_col: Column name for product names
        mode: 'full', 'account', or 'product'
        key_suffix: Unique suffix for Streamlit widget keys
    """
    master_accounts = load_table("master_account_standard")
    master_products = load_table("master_product_standard")

    account_label_to_id = {
        f"{row['account_id']} — {row['sesuai_nama_sap']} ({row['group_channel']})": int(row['account_id'])
        for _, row in master_accounts.iterrows()
    }
    product_label_to_id = {
        (f"{row['sap_code']} — {row['standard_product_name']} ({row['brand_name']}"
         + (f" | {row['category']}" if 'category' in master_products.columns and pd.notna(row.get('category')) else "") + ")"): int(row['sap_code'])
        for _, row in master_products.iterrows()
    }
    account_options = [""] + list(account_label_to_id.keys())
    product_options = [""] + list(product_label_to_id.keys())

    tab1, tab2 = st.tabs(["🏬 Account Exceptions", "📦 Product Exceptions"])

    # ===== ACCOUNT EXCEPTIONS =====
    with tab1:
        if mode in ["full", "account"]:
            if "_mapped_account_id" in unmatched_df.columns:
                unmapped_stores = unmatched_df[unmatched_df["_mapped_account_id"].isna()]
            else:
                unmapped_stores = unmatched_df

            if not unmapped_stores.empty and "_cleaned_store" in unmapped_stores.columns:
                st.write("**Account Mapping (Exact Grouping)**")
                store_cache_key = f"store_map_{key_suffix}"
                if store_cache_key not in st.session_state:
                    store_counts = unmapped_stores.groupby("_cleaned_store").size().reset_index(name="Occurrences")
                    store_counts["Map Account"] = ""
                    st.session_state[store_cache_key] = store_counts

                store_df = st.session_state[store_cache_key]

                with st.form(key=f"acct_form_{key_suffix}"):
                    edited_acct_dict = {}
                    for i, row in store_df.iterrows():
                        colA, colB = st.columns([1, 2])
                        with colA:
                            st.markdown(f"**Store:** `{row['_cleaned_store']}` (Count: {row['Occurrences']})")
                        with colB:
                            current_val = row["Map Account"]
                            idx = account_options.index(current_val) if current_val in account_options else 0
                            sel = st.selectbox(
                                "Select Account",
                                options=account_options,
                                index=idx,
                                key=f"acct_sel_{key_suffix}_{i}",
                                label_visibility="collapsed"
                            )
                            edited_acct_dict[i] = sel

                    submit_acct_btn = st.form_submit_button("✅ Save Account Mappings", type="primary")

                if submit_acct_btn:
                    saved = 0
                    for i, row in store_df.iterrows():
                        sel = edited_acct_dict[i]
                        store_df.at[i, "Map Account"] = sel
                        if sel:
                            acct_id = account_label_to_id.get(sel)
                            clean_store = row["_cleaned_store"]
                            if acct_id and clean_store:
                                insert_store_alias(clean_store, acct_id)
                                saved += 1

                    st.session_state[store_cache_key] = store_df
                    if saved:
                        st.success(f"Saved {saved} account mappings! Please re-run to see changes.")
                        st.session_state.pop("std_dict_results", None)
                        st.rerun()
            else:
                st.success("No Account exceptions!")

    # ===== PRODUCT EXCEPTIONS =====
    with tab2:
        if mode in ["full", "product"]:
            if "standard_product_name" in unmatched_df.columns:
                unmapped_prods = unmatched_df[unmatched_df["standard_product_name"].isna()]
            elif "_mapped_sap_code" in unmatched_df.columns:
                unmapped_prods = unmatched_df[unmatched_df["_mapped_sap_code"].isna()]
            else:
                unmapped_prods = unmatched_df

            if not unmapped_prods.empty and "_cleaned_product" in unmapped_prods.columns:
                st.write("**Product Mapping (AI Clustering — Grammage-Safe)**")
                prod_counts = unmapped_prods.groupby("_cleaned_product").size().reset_index(name="Occurrences")
                unique_prods = prod_counts["_cleaned_product"].tolist()

                cluster_cache_key = f"cluster_{key_suffix}"
                if cluster_cache_key not in st.session_state:
                    with st.spinner("Clustering exceptions (grammage-aware)..."):
                        clusters = cluster_unmatched_products(unique_prods)

                        cluster_rows = []
                        for cid, members in clusters.items():
                            leader = members[0]
                            tot = sum(
                                prod_counts[prod_counts["_cleaned_product"] == m]["Occurrences"].iloc[0]
                                for m in members
                            )
                            # Show grammage info for transparency
                            leader_g = extract_grammage(leader)
                            g_label = f"{leader_g}g" if leader_g else "N/A"
                            
                            cluster_rows.append({
                                "Cluster ID": cid,
                                "Cluster Leader": leader,
                                "Members": " | ".join(members),
                                "Grammage": g_label,
                                "Occurrences": tot,
                                "Map Product": ""
                            })
                        st.session_state[cluster_cache_key] = {
                            "clusters": clusters,
                            "df": pd.DataFrame(cluster_rows)
                        }

                state_data = st.session_state[cluster_cache_key]
                clusters = state_data["clusters"]
                cluster_df = state_data["df"]

                col1, col2 = st.columns([1, 1])
                with col1:
                    if st.button("🤖 Auto-Map with Qwen (Ollama)", key=f"qwen_btn_{key_suffix}"):
                        with st.spinner("Asking Ollama (grammage-aware)..."):
                            mapped_count = 0
                            for i, row in cluster_df.iterrows():
                                if not row["Map Product"]:
                                    res = ask_ollama_to_map(row["Cluster Leader"], product_options)
                                    if res:
                                        cluster_df.at[i, "Map Product"] = res
                                        mapped_count += 1
                            st.session_state[cluster_cache_key]["df"] = cluster_df
                            st.toast(f"Ollama mapped {mapped_count} clusters")
                            st.rerun()
                with col2:
                    if st.button("🔄 Reset Clusters", key=f"reset_btn_{key_suffix}"):
                        del st.session_state[cluster_cache_key]
                        st.rerun()

                with st.form(key=f"prod_form_{key_suffix}"):
                    edited_prod_dict = {}
                    for i, row in cluster_df.iterrows():
                        colA, colB = st.columns([1, 2])
                        with colA:
                            st.markdown(f"**Leader:** `{row['Cluster Leader']}`")
                            st.caption(f"Grammage: {row['Grammage']} | Count: {row['Occurrences']} | Members: {row['Members']}")
                        with colB:
                            current_val = row["Map Product"]
                            
                            # Custom sorting for this specific row using fuzzy match
                            cluster_leader = row['Cluster Leader']
                            input_key = fuzzy_key(cluster_leader).lower() if fuzzy_key(cluster_leader) else cluster_leader.lower()
                            input_grammage = extract_grammage(cluster_leader)
                            
                            scored = []
                            for opt in product_options:
                                if not opt:
                                    scored.append((opt, -1)) # keep empty option low in raw score
                                    continue
                                opt_clean = re.sub(r'^\d+\s*—\s*', '', opt)
                                opt_clean = re.sub(r'\s*\(.*?\)$', '', opt_clean).strip()
                                score = token_sort_ratio(input_key, opt_clean.lower())
                                opt_g = extract_grammage(opt_clean)
                                
                                # Boost score if grammage matches perfectly
                                if input_grammage and opt_g and input_grammage == opt_g:
                                    score += 20
                                    
                                scored.append((opt, score))
                            
                            scored.sort(key=lambda x: x[1], reverse=True)
                            sorted_options = [x[0] for x in scored]
                            
                            # If Ollama mapped it, or it was mapped before, bring it to the very front
                            if current_val and current_val in sorted_options:
                                sorted_options.remove(current_val)
                                sorted_options.insert(0, current_val)
                            # Ensure the empty option (if exists) is at the top if nothing is selected
                            elif "" in sorted_options and not current_val:
                                sorted_options.remove("")
                                sorted_options.insert(0, "")

                            idx = sorted_options.index(current_val) if current_val in sorted_options else 0
                            sel = st.selectbox(
                                "Select Product",
                                options=sorted_options,
                                index=idx,
                                key=f"prod_sel_{key_suffix}_{i}",
                                label_visibility="collapsed"
                            )
                            edited_prod_dict[i] = sel

                    submit_prod_btn = st.form_submit_button("✅ Save Product Mappings", type="primary")

                if submit_prod_btn:
                    saved = 0
                    skipped = 0
                    alias_pairs = []  # Collect for batch insert
                    
                    for i, row in cluster_df.iterrows():
                        sel = edited_prod_dict[i]
                        cluster_df.at[i, "Map Product"] = sel
                        if sel:
                            sap_code = product_label_to_id.get(sel)
                            target_grammage = _extract_grammage_from_option(sel)
                            cid = row["Cluster ID"]
                            if sap_code and cid in clusters:
                                for member in clusters[cid]:
                                    # GRAMMAGE VALIDATION: skip members with incompatible grammage
                                    if _is_grammage_compatible(member, target_grammage):
                                        alias_pairs.append((member, sap_code))
                                        saved += 1
                                    else:
                                        skipped += 1

                    # Batch insert all at once
                    if alias_pairs:
                        batch_insert_product_aliases(alias_pairs)

                    st.session_state[cluster_cache_key]["df"] = cluster_df
                    if saved:
                        msg = f"Saved {saved} product mappings!"
                        if skipped:
                            msg += f" ⚠️ Skipped {skipped} members (grammage mismatch)."
                        st.success(msg)
                        st.session_state.pop("std_dict_results", None)
                        st.rerun()
                    elif skipped:
                        st.warning(f"All {skipped} members skipped due to grammage mismatch.")
            else:
                st.success("No Product exceptions!")

    # ===== SMART KEYWORD QUICK-ADD =====
    st.divider()
    st.markdown("**⚡ Bikin Aturan Cepat (Smart Keyword)**")
    st.caption("Ada banyak awalan toko yang sama (misal Pepito)? Daripada map satu per satu di tabel atas, daftarkan saja kata kuncinya di sini!")

    col_q1, col_q2, col_q3 = st.columns([2, 3, 2])
    with col_q1:
        quick_kw = st.text_input("Kata Kunci (Misal: pepito)", key=f"fp_quick_kw{key_suffix}")
    with col_q2:
        quick_acct = st.selectbox("Arahkan ke Master Account", account_options, key=f"fp_quick_acct{key_suffix}")
    with col_q3:
        st.write("")
        st.write("")
        if st.button("✅ Simpan Keyword", key=f"fp_save_kw{key_suffix}"):
            kw = quick_kw.strip().lower()
            if kw and quick_acct:
                acct_id = account_label_to_id.get(quick_acct)
                if acct_id:
                    df_kw = load_account_keywords()
                    if kw in df_kw["keyword"].values:
                        st.warning(f"Keyword '{kw}' sudah ada!")
                    else:
                        insert_account_keyword(kw, acct_id, quick_acct)
                        st.success(f"Keyword '{kw}' ditambahkan!")
                        st.rerun()
            else:
                st.error("Isi kata kunci dan pilih Master Account!")
