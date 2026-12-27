import streamlit as st
import pandas as pd
from utils import *
from utils import _build_product_lookups, _match_product_name

# ---------------------------------------------------------------------------
# PAGE 6: UNIVERSAL RECONCILER
#
# A flexible, config-driven reconciliation engine that generalizes Page 4
# (lookup into a target template) and Page 5 (pivot extraction). The user is
# free to define:
#   - any composite key (one or more column pairs target<->source)
#   - the standardization applied per key column (NONE / BRANCH / ACCOUNT / PRODUCT)
#   - which source value columns to pull, and how to aggregate them
#   - subtotal ("Total") row removal, join type, and overwrite behaviour
#
# Core invariant (anti row-explosion): the SOURCE is always aggregated to one
# row per composite key BEFORE the join, so a left join can never multiply the
# target rows.
# ---------------------------------------------------------------------------

STD_OPTIONS = ["NONE", "BRANCH", "ACCOUNT", "PRODUCT"]
AGG_OPTIONS = ["sum", "mean", "max", "min", "median", "first", "count"]
NUMERIC_AGGS = {"sum", "mean", "max", "min", "median"}


def _standardize_key(series, mode):
    """Standardize a raw key column into a canonical, joinable key."""
    mode = (mode or "NONE").upper()
    if mode == "BRANCH":
        return pd.to_numeric(map_branch_to_id(series), errors="coerce")
    if mode == "ACCOUNT":
        return pd.to_numeric(map_account_to_id(series), errors="coerce")
    if mode == "PRODUCT":
        alias_exact, alias_norm, sap_set, master_name_map, _, _ = _build_product_lookups()
        return series.apply(
            lambda v: _match_product_name(v, alias_exact, alias_norm, sap_set, master_name_map)
        )
    # NONE: normalized free-text key
    return series.astype(str).str.strip().str.lower()


def _is_subtotal_row(df, raw_key_cols, keyword):
    """Return a boolean mask marking subtotal rows (any key col starts with keyword)."""
    kw = str(keyword).strip().lower()
    mask = pd.Series(False, index=df.index)
    if not kw:
        return mask
    for col in raw_key_cols:
        col_vals = df[col].astype(str).str.strip().str.lower()
        mask = mask | col_vals.str.startswith(kw) | (col_vals == kw)
    return mask


def page_universal_reconciler():
    setup_page("Universal Reconciler")
    st.title("🧩 Universal Reconciler")
    st.caption(
        "Reconciler serbaguna: definisikan key komposit, standardisasi per kolom, "
        "pilih nilai & agregasi, lalu tarik nilai dari Source ke Target."
    )

    st.info(
        "ℹ️ **Filter channel (MT/GT) lakukan di Excel sebelum upload** jika channel berada "
        "di area PivotTable. Engine ini mengagregasi Source per-key SEBELUM join sehingga "
        "jumlah baris Target tidak akan bertambah (anti row-explosion)."
    )

    # --- Uploads ---
    col_u1, col_u2 = st.columns(2)
    with col_u1:
        st.markdown("##### 🎯 Target File")
        target_df = handle_file_upload("📂 Upload Target (CSV/Excel)", "ur_t")
    with col_u2:
        st.markdown("##### 📦 Source File")
        source_df = handle_file_upload("📂 Upload Source (CSV/Excel)", "ur_s")

    target_cols = target_df.columns.tolist()
    source_cols = source_df.columns.tolist()

    st.subheader("📊 Data Preview")
    pv1, pv2 = st.columns(2)
    pv1.dataframe(target_df.head(10), use_container_width=True)
    pv2.dataframe(source_df.head(10), use_container_width=True)

    # --- Presets ---
    st.divider()
    preset = st.selectbox(
        "⚡ Preset (opsional)",
        ["— Manual —", "Replicate Page 4 (Account + Branch)", "Branch + Account + Description"],
        key="ur_preset",
        help="Preset hanya mengisi nilai awal editor key di bawah. Anda tetap bisa menyesuaikan.",
    )

    def _guess(cols, keywords, fallback=0):
        for i, c in enumerate(cols):
            if any(k in str(c).lower() for k in keywords):
                return i
        return fallback if cols else 0

    if st.button("🔄 Terapkan Preset ke Editor Key", key="ur_apply_preset"):
        rows = []
        if preset == "Replicate Page 4 (Account + Branch)":
            rows = [
                {"Target Column": target_cols[_guess(target_cols, ["account", "customer", "pelanggan", "cust"])],
                 "Source Column": source_cols[_guess(source_cols, ["account", "customer", "pelanggan", "cust"])],
                 "Standardization": "ACCOUNT"},
                {"Target Column": target_cols[_guess(target_cols, ["cabang", "branch", "wilayah"])],
                 "Source Column": source_cols[_guess(source_cols, ["branch", "cabang", "wilayah"])],
                 "Standardization": "BRANCH"},
            ]
        elif preset == "Branch + Account + Description":
            rows = [
                {"Target Column": target_cols[_guess(target_cols, ["cabang", "branch", "wilayah"])],
                 "Source Column": source_cols[_guess(source_cols, ["branch", "cabang", "wilayah"])],
                 "Standardization": "BRANCH"},
                {"Target Column": target_cols[_guess(target_cols, ["account", "customer", "pelanggan", "cust"])],
                 "Source Column": source_cols[_guess(source_cols, ["account", "customer", "pelanggan", "cust"])],
                 "Standardization": "ACCOUNT"},
                {"Target Column": target_cols[_guess(target_cols, ["description", "product", "produk", "item", "sku", "sap"])],
                 "Source Column": source_cols[_guess(source_cols, ["description", "product", "produk", "item", "sku", "sap"])],
                 "Standardization": "PRODUCT"},
            ]
        if rows:
            st.session_state["ur_keys"] = rows
            st.rerun()

    # --- Composite Key Editor ---
    st.divider()
    st.subheader("🗝️ 1. Composite Key Mapping")
    st.markdown(
        "Tentukan pasangan kolom **Target ↔ Source** yang membentuk key. "
        "`Standardization`: `NONE` (teks apa adanya), `BRANCH`, `ACCOUNT`, atau `PRODUCT` "
        "(Description/Product → SAP code via master produk)."
    )

    if "ur_keys" not in st.session_state:
        st.session_state["ur_keys"] = [
            {"Target Column": target_cols[0] if target_cols else "",
             "Source Column": source_cols[0] if source_cols else "",
             "Standardization": "NONE"}
        ]

    key_editor = st.data_editor(
        pd.DataFrame(st.session_state["ur_keys"]),
        column_config={
            "Target Column": st.column_config.SelectboxColumn("Target Column", options=target_cols, required=True),
            "Source Column": st.column_config.SelectboxColumn("Source Column", options=source_cols, required=True),
            "Standardization": st.column_config.SelectboxColumn("Standardization", options=STD_OPTIONS, required=True),
        },
        num_rows="dynamic",
        use_container_width=True,
        key="ur_key_editor",
    )

    # --- Value & Aggregation ---
    st.divider()
    st.subheader("🔢 2. Value Columns & Aggregation")
    col_v1, col_v2 = st.columns([3, 1])
    with col_v1:
        value_cols = st.multiselect(
            "Kolom nilai dari **Source** yang ingin ditarik", source_cols, key="ur_vals"
        )
    with col_v2:
        agg_func = st.selectbox("Agregasi per key", AGG_OPTIONS, index=0, key="ur_agg")

    target_value_names = st.text_input(
        "Nama kolom hasil di Target (opsional, pisahkan dengan koma; kosongkan = pakai nama Source)",
        key="ur_target_names",
    )

    # --- Options ---
    st.divider()
    st.subheader("⚙️ 3. Options")
    col_o1, col_o2, col_o3 = st.columns(3)
    with col_o1:
        remove_subtotal = st.checkbox("Hapus baris subtotal", value=True, key="ur_rm_sub")
        subtotal_kw = st.text_input("Keyword subtotal", value="Total", key="ur_sub_kw")
    with col_o2:
        join_type = st.selectbox("Join type", ["left", "inner"], index=0, key="ur_join")
        overwrite = st.checkbox("Overwrite kolom Target jika bentrok", value=True, key="ur_overwrite")
    with col_o3:
        fill_na = st.text_input("Isi nilai kosong dengan", value="", key="ur_fillna")

    # --- Run ---
    if st.button("🚀 Run Universal Reconciliation", type="primary", key="ur_run"):
        st.session_state["ur_running"] = True
        st.session_state["ur_cfg"] = {
            "keys": key_editor.dropna(subset=["Target Column", "Source Column"]).to_dict("records"),
            "value_cols": value_cols,
            "agg": agg_func,
            "target_names": [s.strip() for s in target_value_names.split(",")] if target_value_names.strip() else [],
            "remove_subtotal": remove_subtotal,
            "subtotal_kw": subtotal_kw,
            "join": join_type,
            "overwrite": overwrite,
            "fill_na": fill_na,
        }

    if not st.session_state.get("ur_running"):
        st.stop()

    cfg = st.session_state["ur_cfg"]
    keys = cfg["keys"]
    value_cols = cfg["value_cols"]

    if not keys:
        st.error("Tambahkan minimal satu pasangan key.")
        st.session_state["ur_running"] = False
        st.stop()
    if not value_cols:
        st.error("Pilih minimal satu kolom nilai dari Source.")
        st.session_state["ur_running"] = False
        st.stop()

    # Validate columns still exist
    for k in keys:
        if k["Target Column"] not in target_df.columns or k["Source Column"] not in source_df.columns:
            st.error("Beberapa kolom key tidak ditemukan di file. Periksa kembali pilihan kolom.")
            st.session_state["ur_running"] = False
            st.stop()
    if any(v not in source_df.columns for v in value_cols):
        st.error("Beberapa kolom nilai tidak ditemukan di Source.")
        st.session_state["ur_running"] = False
        st.stop()

    with st.spinner("Reconciling…"):
        tdf = target_df.copy()
        sdf = source_df.copy()

        target_raw_keys = [k["Target Column"] for k in keys]
        source_raw_keys = [k["Source Column"] for k in keys]

        # Remove subtotal rows (on source; also on target to avoid matching junk)
        if cfg["remove_subtotal"]:
            s_mask = _is_subtotal_row(sdf, source_raw_keys, cfg["subtotal_kw"])
            t_mask = _is_subtotal_row(tdf, target_raw_keys, cfg["subtotal_kw"])
            sdf = sdf[~s_mask].copy()
            tdf = tdf[~t_mask].copy()

        # Forward-fill raw key columns to handle Excel merged cells
        for col in target_raw_keys:
            tdf[col] = tdf[col].ffill()
        for col in source_raw_keys:
            sdf[col] = sdf[col].ffill()

        # Build canonical key columns on both sides
        key_names = []
        for i, k in enumerate(keys):
            kn = f"_key_{i}"
            key_names.append(kn)
            tdf[kn] = _standardize_key(tdf[k["Target Column"]], k["Standardization"])
            sdf[kn] = _standardize_key(sdf[k["Source Column"]], k["Standardization"])

        # Coerce value columns for numeric aggregations
        if cfg["agg"] in NUMERIC_AGGS:
            for vc in value_cols:
                sdf[vc] = pd.to_numeric(sdf[vc], errors="coerce")

        # Drop source rows with any unmapped key (cannot be matched)
        sdf_keyed = sdf.dropna(subset=key_names).copy()

        # AGGREGATE SOURCE PER KEY *BEFORE* THE JOIN (anti row-explosion)
        src_agg = (
            sdf_keyed.groupby(key_names, as_index=False)[value_cols].agg(cfg["agg"])
        )

        # Rename source value columns to desired target names
        rename_map = {}
        target_names = cfg["target_names"]
        for i, vc in enumerate(value_cols):
            if i < len(target_names) and target_names[i]:
                rename_map[vc] = target_names[i]
        out_value_names = [rename_map.get(vc, vc) for vc in value_cols]
        src_agg = src_agg.rename(columns=rename_map)

        # JOIN target <- aggregated source
        target_row_count = len(tdf)
        result_df = tdf.merge(src_agg, on=key_names, how=cfg["join"], suffixes=("", "_src"))

        if cfg["join"] == "left" and len(result_df) != target_row_count:
            st.warning(
                f"⚠️ Row count berubah setelah left join "
                f"({target_row_count} → {len(result_df)}). Periksa duplikasi key pada Source."
            )

        # Resolve collisions: prefer source values when overwrite enabled
        for name in out_value_names:
            src_col = name + "_src"
            if src_col in result_df.columns:
                if cfg["overwrite"]:
                    result_df[name] = result_df[src_col]
                result_df.drop(columns=[src_col], inplace=True)

        # Matched flag (any pulled value present)
        present_value_cols = [c for c in out_value_names if c in result_df.columns]
        result_df["_matched"] = result_df[present_value_cols].notna().any(axis=1)
        matched_count = int(result_df["_matched"].sum())
        unmatched_count = int((~result_df["_matched"]).sum())

        # Fill NA on output value columns if requested
        if cfg["fill_na"] != "":
            for c in present_value_cols:
                result_df[c] = result_df[c].fillna(cfg["fill_na"])

        # Drop helper key columns and the internal flag from the export
        export_df = result_df.drop(columns=key_names, errors="ignore").copy()
        export_df["Match Status"] = export_df["_matched"].map({True: "Matched", False: "No Data"})
        export_df.drop(columns=["_matched"], inplace=True, errors="ignore")

    # --- Results ---
    st.divider()
    st.subheader("📊 Reconciliation Summary")
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Target Rows", target_row_count)
    m2.metric("Source Keys", len(src_agg))
    m3.metric("Matched", matched_count)
    m4.metric("No Data", unmatched_count)

    st.subheader("📋 Result Preview")
    st.dataframe(export_df, use_container_width=True)

    st.divider()
    download_excel_button(
        export_df, "universal_reconciliation.xlsx",
        label="⬇️ Download Universal Reconciliation Result",
    )


page_universal_reconciler()
