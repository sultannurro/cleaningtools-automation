import io
import re
import streamlit as st
import pandas as pd
from utils import (
    detect_header_row,
    map_account_to_id,
    map_branch_to_id,
    setup_page,
)

_NONE = "\u2014 Tidak ada \u2014"


def _guess_col(cols, keywords):
    """Index of first column whose name contains any keyword (0 fallback)."""
    for i, c in enumerate(cols):
        c_low = str(c).lower()
        if any(k in c_low for k in keywords):
            return i
    return 0


def _guess_opt(cols, keywords):
    """Index in an optional list (0 = none). Searches cols[1:] onwards."""
    for i, c in enumerate(cols[1:], 1):
        if any(k in str(c).lower() for k in keywords):
            return i
    return 0


def _sanitize_sheet_name(name, used):
    """Make an Excel-safe, unique sheet name (<=31 chars)."""
    clean = re.sub(r"[\[\]\:\*\?\/\\]", " ", str(name)).strip() or "Sheet"
    clean = clean[:31]
    base = clean
    n = 1
    while clean.lower() in used:
        suffix = f"_{n}"
        clean = (base[: 31 - len(suffix)]) + suffix
        n += 1
    used.add(clean.lower())
    return clean


def _build_pivot_clean(pivot_file, cfg):
    """Read + filter + map + aggregate the pivot to ONE row per (account_id, branch_id).

    Mirrors Page 4's engine exactly. Returns (df_pivot_clean, val_cols) or raises ValueError.
    """
    df_pivot = pd.read_excel(
        pivot_file, sheet_name=cfg["p_sheet"], header=cfg["p_header"]
    )

    needed = [cfg["p_acct"], cfg["p_branch"]] + cfg["p_val"]
    missing = [c for c in needed if c not in df_pivot.columns]
    if missing:
        raise ValueError(f"Kolom Pivot tidak ditemukan: {missing}")

    # Optional filters (generic; NOT channel/MT-GT)
    if cfg.get("p_area") and cfg.get("p_area_val"):
        df_pivot = df_pivot[
            df_pivot[cfg["p_area"]].astype(str).str.strip().str.upper()
            == cfg["p_area_val"].upper()
        ].copy()
    if cfg.get("p_year_col") and cfg.get("p_year_val"):
        df_pivot = df_pivot[
            df_pivot[cfg["p_year_col"]].astype(str).str.strip().str.lower()
            == cfg["p_year_val"].lower()
        ].copy()
    if cfg.get("p_month_col") and cfg.get("p_month_val"):
        df_pivot = df_pivot[
            df_pivot[cfg["p_month_col"]].astype(str).str.strip().str.lower()
            == cfg["p_month_val"].lower()
        ].copy()

    # Forward-fill Branch (merged cells), then map
    df_pivot[cfg["p_branch"]] = df_pivot[cfg["p_branch"]].ffill()
    df_pivot["branch_id"] = map_branch_to_id(df_pivot[cfg["p_branch"]])
    df_pivot["account_id"] = map_account_to_id(df_pivot[cfg["p_acct"]], use_fuzzy=True)

    # EXTRACT PIVOT TOTALS PER BRANCH BEFORE DROPPING
    # Search for "Total" ONLY in the branch column to avoid grabbing accounts like "TOTAL BUAH"
    mask_total = df_pivot[cfg["p_branch"]].astype(str).str.lower().str.contains("total", na=False)
    
    val_cols = cfg["p_val"]
    
    pivot_branch_totals = {}
    pivot_totals_df = df_pivot[mask_total & df_pivot["branch_id"].notna()].copy()
    if not pivot_totals_df.empty:
        # Group by branch_id and take the first total encountered
        first_totals = pivot_totals_df.groupby("branch_id").first()
        for b_id, row in first_totals.iterrows():
            pivot_branch_totals[b_id] = {vc: row[vc] for vc in val_cols}

    df_pivot_clean = df_pivot[["account_id", "branch_id"] + val_cols].copy()
    df_pivot_clean = df_pivot_clean.dropna(subset=["account_id"])
    df_pivot_clean["account_id"] = pd.to_numeric(df_pivot_clean["account_id"], errors="coerce")
    df_pivot_clean = df_pivot_clean.dropna(subset=["account_id"])
    df_pivot_clean["account_id"] = df_pivot_clean["account_id"].astype(int)
    df_pivot_clean["branch_id"] = pd.to_numeric(df_pivot_clean["branch_id"], errors="coerce")

    for vc in val_cols:
        df_pivot_clean[vc] = pd.to_numeric(df_pivot_clean[vc], errors="coerce")

    # Anti row-explosion: aggregate BEFORE join.
    df_pivot_clean = (
        df_pivot_clean
        .groupby(["account_id", "branch_id"], as_index=False)[val_cols]
        .sum(min_count=1)
    )
    
    # Explicitly rename to ensure _pivot suffix exists regardless of collision
    for vc in val_cols:
        df_pivot_clean.rename(columns={vc: vc + "_pivot"}, inplace=True)
        
    return df_pivot_clean, val_cols, pivot_branch_totals


def _reconcile_one(target_file_bytes, scfg, df_pivot_clean, val_cols, maintain_template=False, pivot_branch_totals=None, calc_others=False):
    """Reconcile a single target sheet against the shared pivot. Returns dict result."""
    import io
    df_target = pd.read_excel(
        io.BytesIO(target_file_bytes), sheet_name=scfg["sheet"], header=scfg["t_header"]
    )

    if scfg["t_cabang"] not in df_target.columns or scfg["t_acct"] not in df_target.columns:
        return {"error": f"Kolom Target tidak ditemukan pada sheet '{scfg['sheet']}'."}

    # --- Skip subtotal / header / empty rows in target ---
    # Rows where account column is blank, or contains subtotal keywords, are NOT real accounts.
    _SUBTOTAL_PATTERNS = [
        "grand total", "total", "total east", "total west", "total mt nas",
        "total direct", "total distributor", "subtotal",
    ]
    _raw_acct = df_target[scfg["t_acct"]].astype(str).str.strip()
    _is_subtotal = (
        _raw_acct.str.lower().isin(_SUBTOTAL_PATTERNS) |  # exact subtotal labels
        (_raw_acct == "") |                                # completely blank
        (_raw_acct == "nan")                               # NaN cast to string
    )
    
    # Don't drop, just filter for valid rows, preserving original index
    valid_target = df_target[~_is_subtotal].copy()
    valid_target["_orig_idx"] = valid_target.index

    valid_target[scfg["t_cabang"]] = valid_target[scfg["t_cabang"]].ffill()
    valid_target["branch_id"] = map_branch_to_id(valid_target[scfg["t_cabang"]])
    valid_target["account_id"] = map_account_to_id(valid_target[scfg["t_acct"]], use_fuzzy=True)

    target_row_count = len(valid_target)
    valid_target["account_id"] = pd.to_numeric(valid_target["account_id"], errors="coerce")
    valid_target["branch_id"] = pd.to_numeric(valid_target["branch_id"], errors="coerce")

    result_df = pd.merge(
        valid_target, df_pivot_clean,
        on=["account_id", "branch_id"], how="left"
    )

    row_warning = None
    if len(result_df) != target_row_count:
        row_warning = (
            f"Row count berubah setelah join ({target_row_count} \u2192 {len(result_df)}). "
            "Periksa duplikasi key pada data Pivot."
        )

    # -------------------------------------------------------------
    # DYNAMIC "OTHERS" CALCULATION
    # -------------------------------------------------------------
    others_debug_info = []
    if calc_others and pivot_branch_totals:
        is_others_row = result_df[scfg["t_acct"]].astype(str).str.strip().str.upper().str.contains(r"OTHERS MTKA|OTHERS MTI")
        
        for pivot_col in val_cols:
            pivot_vc = pivot_col + "_pivot"
            if pivot_vc not in result_df.columns:
                continue
                
            for b_id, totals in pivot_branch_totals.items():
                target_branch_mask = result_df["branch_id"] == b_id
                others_mask = target_branch_mask & is_others_row
                
                if others_mask.any():
                    mapped_mask = target_branch_mask & ~is_others_row
                    sum_mapped = pd.to_numeric(result_df.loc[mapped_mask, pivot_vc], errors="coerce").fillna(0).sum()
                    
                    pivot_total = pd.to_numeric(totals.get(pivot_col, 0), errors="coerce")
                    if pd.isna(pivot_total):
                        pivot_total = 0
                        
                    others_val = pivot_total - sum_mapped
                    result_df.loc[others_mask, pivot_vc] = others_val
                    
                    others_debug_info.append({
                        "Branch ID": b_id,
                        "Value Column": pivot_col,
                        "Pivot Total (Detected)": pivot_total,
                        "Mapped Target Sum": sum_mapped,
                        "Calculated Others": others_val
                    })

        # Debug all extracted pivot branch totals
        others_debug_pivot = []
        for b_id, p_row in pivot_branch_totals.items():
            others_debug_pivot.append({
                "Branch ID": b_id,
                **p_row
            })
            
        # Debug all found others rows in target
        others_debug_target = []
        found_others = result_df[is_others_row]
        for _, r in found_others.iterrows():
            others_debug_target.append({
                "Raw Cabang": r.get(scfg.get("t_cabang"), "N/A"),
                "Branch ID": r.get("branch_id"),
                "Raw Account": r.get(scfg.get("t_acct"))
            })

    result_df.drop(columns=["account_id", "branch_id"], inplace=True, errors="ignore")
    
    # Restore original index
    result_df.index = result_df["_orig_idx"]
    result_df.drop(columns=["_orig_idx"], inplace=True)

    overwrite_mode = scfg.get("overwrite_mode", True)
    new_cols_added = []
    overwrite_map = {}
    
    val_mapping = scfg.get("val_mapping", {vc: vc for vc in val_cols})

    for pivot_col, target_col in val_mapping.items():
        pivot_vc = pivot_col + "_pivot"
        if pivot_vc in result_df.columns:
            if overwrite_mode and target_col != "[Buat Kolom Baru]":
                result_df[target_col] = result_df[pivot_vc]
                if pivot_vc != target_col:
                    result_df.drop(columns=[pivot_vc], inplace=True, errors="ignore")
                overwrite_map[pivot_vc] = target_col
            else:
                # Add as new column
                new_col_name = f"{pivot_col} (Pivot)" if target_col == "[Buat Kolom Baru]" else f"{target_col} (Pivot)"
                result_df.rename(columns={pivot_vc: new_col_name}, inplace=True)
                new_cols_added.append(new_col_name)

    # Calculate match status
    if overwrite_mode:
        check_cols = [t for t in val_mapping.values() if t != "[Buat Kolom Baru]"]
    else:
        check_cols = new_cols_added
        
    if not check_cols:
        check_cols = new_cols_added

    if check_cols:
        any_val_matched = result_df[check_cols].notna().any(axis=1)
    else:
        any_val_matched = pd.Series([False]*len(result_df), index=result_df.index)

    matched_count = int(any_val_matched.sum())
    unmatched_count = int((~any_val_matched).sum())

    result_df["Data Status"] = "Has Pivot Data"
    result_df.loc[~any_val_matched, "Data Status"] = "No Pivot Data (Zero)"
    
    # Fill NA for check cols
    for col in check_cols:
        if col in result_df.columns:
            result_df[col] = result_df[col].fillna("N/A")

    if overwrite_mode:
        dict_overwrite = {t: t for t in val_mapping.values() if t != "[Buat Kolom Baru]"}
        dict_new = list(new_cols_added)
    else:
        dict_overwrite = {}
        dict_new = list(new_cols_added)
        
    if not maintain_template:
        dict_new.append("Data Status")

    # --- Extract mapping for verification ---
    mapping_df = valid_target[[scfg["t_acct"], "account_id"]].drop_duplicates().copy()
    mapping_df.rename(columns={scfg["t_acct"]: "Target Account", "account_id": "Mapped SAP ID"}, inplace=True)
    
    from utils import load_table
    master_acc = load_table("master_account_standard")
    master_acc["account_id"] = pd.to_numeric(master_acc["account_id"], errors="coerce")
    mapping_df = pd.merge(
        mapping_df, master_acc[["account_id", "sesuai_nama_sap"]], 
        left_on="Mapped SAP ID", right_on="account_id", how="left"
    )
    mapping_df.rename(columns={"sesuai_nama_sap": "Mapped SAP Name"}, inplace=True)
    mapping_df.drop(columns=["account_id"], inplace=True, errors="ignore")
    mapping_df["Mapped SAP ID"] = mapping_df["Mapped SAP ID"].fillna("").astype(str).str.replace(".0", "", regex=False)

    return {
        "result": result_df,
        "target_rows": target_row_count,
        "matched": matched_count,
        "unmatched": unmatched_count,
        "warning": row_warning,
        "others_debug": others_debug_info,
        "others_debug_pivot": others_debug_pivot if calc_others and pivot_branch_totals else [],
        "others_debug_target": others_debug_target if calc_others and pivot_branch_totals else [],
        "dict_overwrite": dict_overwrite,
        "dict_new": dict_new,
        "mapping_df": mapping_df,
    }


def _download_multi_excel(results, filename, label):
    """results: list of (sheet_name, DataFrame). Writes one sheet per result."""
    from openpyxl.utils import get_column_letter

    buffer = io.BytesIO()
    used = set()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        for name, df in results:
            df_out = df.copy()
            df_out.columns = df_out.columns.astype(str)
            # de-duplicate column names
            cols = pd.Series(df_out.columns)
            for dup in cols[cols.duplicated()].unique():
                idx = cols[cols == dup].index.values.tolist()
                cols[idx] = [f"{dup}_{i}" if i else dup for i in range(len(idx))]
            df_out.columns = cols

            sheet_name = _sanitize_sheet_name(name, used)
            df_out.to_excel(writer, index=False, sheet_name=sheet_name)
            ws = writer.sheets[sheet_name]
            for i, col in enumerate(df_out.columns):
                max_len = max(
                    (df_out[col].astype(str).map(len).max() if not df_out.empty else 0),
                    len(str(col)),
                ) + 2
                ws.column_dimensions[get_column_letter(i + 1)].width = min(max_len, 40)

    st.download_button(
        label=label,
        data=buffer.getvalue(),
        file_name=filename,
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def page_data_reconciliation():
    setup_page("Data Reconciliation")
    st.title("\U0001F4CA Data Reconciliation")
    st.caption(
        "Rekonsiliasi data Target terhadap file Pivot lewat account_id + branch_id "
        "(agregasi sebelum join \u2014 anti row-explosion). "
        "Pilih **1 sheet** (mis. satu cabang) atau **banyak sheet sekaligus** (mis. EAST & WEST); "
        "tiap sheet punya deteksi header + pemetaan kolom sendiri."
    )

    st.info(
        "\u2139\uFE0F **Filter MT / GT tetap harus dilakukan di Excel sebelum upload.** "
        "Channel (MT/GT) pada file Pivot berada di area PivotTable (slicer/filter), bukan kolom data, "
        "sehingga tidak dapat difilter dari aplikasi."
    )

    col_up1, col_up2 = st.columns(2)
    with col_up1:
        target_file = st.file_uploader(
            "\U0001F4C2 Upload **Target** File (Excel)", type=["xlsx", "xls"], key="ms_target"
        )
    with col_up2:
        pivot_file = st.file_uploader(
            "\U0001F4C2 Upload **Pivot** File (Excel)", type=["xlsx", "xls"], key="ms_pivot"
        )

    if target_file is None or pivot_file is None:
        st.info("Upload kedua file (Target & Pivot) untuk lanjut.")
        st.stop()

    target_xl = pd.ExcelFile(target_file)
    target_sheets = target_xl.sheet_names
    pivot_xl = pd.ExcelFile(pivot_file)
    pivot_sheets = pivot_xl.sheet_names

    # --- Pick multiple target sheets ---
    st.divider()
    st.subheader("\U0001F4D1 Pilih Sheet Target (boleh lebih dari satu)")
    selected_target_sheets = st.multiselect(
        "Target Sheets", target_sheets, default=target_sheets, key="ms_target_sheets"
    )
    if not selected_target_sheets:
        st.warning("\u26A0\uFE0F Pilih minimal satu sheet target.")
        st.stop()

    # --- Pivot config (shared) ---
    st.divider()
    st.subheader("\U0001F4CB Konfigurasi Pivot (dipakai untuk semua sheet target)")
    default_pivot_idx = 0
    for i, s in enumerate(pivot_sheets):
        if "customer" in s.lower():
            default_pivot_idx = i
            break
    selected_pivot_sheet = st.selectbox(
        "\U0001F4D1 Pivot Sheet", pivot_sheets, index=default_pivot_idx, key="ms_p_sheet"
    )
    auto_pivot_hr = detect_header_row(pivot_file, sheet=selected_pivot_sheet)
    pivot_header_row = st.number_input(
        "\U0001F4CD Pivot \u2014 Header Row", min_value=1, value=auto_pivot_hr,
        help="Baris di Excel yang berisi nama kolom (1-indexed)", key="ms_p_header",
    )
    pivot_preview = pd.read_excel(
        pivot_file, sheet_name=selected_pivot_sheet, header=pivot_header_row - 1, nrows=5
    )
    pivot_cols = pivot_preview.columns.tolist()
    opt_pivot_cols = [_NONE] + pivot_cols

    pc1, pc2 = st.columns(2)
    with pc1:
        pivot_account_col = st.selectbox(
            "Account Name (Pivot)", pivot_cols,
            index=_guess_col(pivot_cols, ["account", "customer", "cust", "pelanggan", "nama akun"]),
            key="ms_p_acct",
        )
    with pc2:
        pivot_branch_col = st.selectbox(
            "Branch (Pivot)", pivot_cols,
            index=_guess_col(pivot_cols, ["branch", "cabang", "wilayah"]),
            key="ms_p_branch",
        )
    pivot_value_cols = st.multiselect(
        "Value (Pivot) \u2014 pilih satu atau lebih", pivot_cols,
        default=[pivot_cols[_guess_col(pivot_cols, ["total", "value", "nilai", "amount", "net", "gross"])]] if pivot_cols else [],
        key="ms_p_val",
    )

    with st.expander("\U0001F50D Optional Filters Pivot (Area / Year / Month) \u2014 bisa dilewati"):
        of1, of2, of3 = st.columns(3)
        with of1:
            pivot_area_col = st.selectbox(
                "Area Column", opt_pivot_cols,
                index=_guess_opt(opt_pivot_cols, ["area", "region", "zona"]), key="ms_p_area",
            )
            filter_area_val = st.text_input("Filter Area (e.g. WEST)", key="ms_area_val") if pivot_area_col != _NONE else ""
        with of2:
            pivot_year_col = st.selectbox(
                "Year Column", opt_pivot_cols,
                index=_guess_opt(opt_pivot_cols, ["year", "tahun"]), key="ms_p_year_col",
            )
            filter_year_val = st.text_input("Filter Year (e.g. 2026)", key="ms_year_val") if pivot_year_col != _NONE else ""
        with of3:
            pivot_month_col = st.selectbox(
                "Month Column", opt_pivot_cols,
                index=_guess_opt(opt_pivot_cols, ["month", "bulan"]), key="ms_p_month_col",
            )
            filter_month_val = st.text_input("Filter Month (e.g. Jun)", key="ms_month_val") if pivot_month_col != _NONE else ""

    if not pivot_value_cols:
        st.warning("\u26A0\uFE0F Pilih minimal satu kolom Value dari Pivot.")
        st.stop()

    # --- Per-sheet target column mapping ---
    st.divider()
    st.subheader("\U0001F3AF Pemetaan Kolom per Sheet Target")
    st.caption("Setiap sheet bisa beda nama/posisi kolom. Sesuaikan di sini.")

    sheet_cfgs = {}
    for sh in selected_target_sheets:
        with st.expander(f"\U0001F4C4 Sheet: {sh}", expanded=True):
            auto_hr = detect_header_row(target_file, sheet=sh)
            t_header = st.number_input(
                "\U0001F4CD Header Row", min_value=1, value=auto_hr,
                help="Baris di Excel yang berisi nama kolom (1-indexed)",
                key=f"ms_t_header_{sh}",
            )
            preview = pd.read_excel(target_file, sheet_name=sh, header=t_header - 1, nrows=5)
            tcols = preview.columns.tolist()
            mc1, mc2 = st.columns(2)
            with mc1:
                t_acct = st.selectbox(
                    "Account / Distributor", tcols,
                    index=_guess_col(tcols, ["account", "distributor", "customer", "cust", "pelanggan"]),
                    key=f"ms_t_acct_{sh}",
                )
            with mc2:
                t_cabang = st.selectbox(
                    "Cabang", tcols,
                    index=_guess_col(tcols, ["cabang", "branch", "wilayah", "region"]),
                    key=f"ms_t_cabang_{sh}",
                )
                
            st.markdown("##### 📌 Pemetaan Kolom Value (Pivot ➡ Target)")
            val_mapping = {}
            for p_col in pivot_value_cols:
                opt_tcols = tcols + ["[Buat Kolom Baru]"]
                idx = len(opt_tcols) - 1 # Default to [Buat Kolom Baru]
                for i, c in enumerate(tcols):
                    if str(c).strip().lower() == str(p_col).strip().lower():
                        idx = i
                        break
                
                t_val = st.selectbox(
                    f"🎯 Pivot '{p_col}' ditulis ke:",
                    opt_tcols,
                    index=idx,
                    key=f"ms_map_{sh}_{p_col}"
                )
                val_mapping[p_col] = t_val

            sheet_cfgs[sh] = {
                "sheet": sh, 
                "t_header": t_header - 1, 
                "t_acct": t_acct, 
                "t_cabang": t_cabang,
                "val_mapping": val_mapping
            }

    st.divider()
    st.subheader("⚙️ Opsi Output")
    maintain_template = st.checkbox("Pertahankan Template Excel Asli (Rumus, Warna, & Sheet lain tetap aman)", value=True, help="Membutuhkan waktu proses lebih lama. Data hanya menimpa/mengisi sel.")
    calc_others = st.checkbox("☑️ Hitung 'Others MTKA/MTI' otomatis dari selisih Total Pivot per Cabang", value=False)
    overwrite_mode_ui = st.radio("Mode Pengisian Pivot Value:", ["Timpa data target yang ada (Default)", "Tambahkan sebagai kolom baru di ujung kanan"], index=0)
    overwrite_mode = True if "Timpa" in overwrite_mode_ui else False

    for sh in sheet_cfgs:
        sheet_cfgs[sh]["overwrite_mode"] = overwrite_mode

    st.divider()
    if st.button("🚀 Run Reconciliation", type="primary", key="ms_run"):
        target_file.seek(0)
        raw_bytes = target_file.read()
        target_file_name = target_file.name

        st.session_state["ms_running"] = True
        st.session_state.pop("ms_excel_result_bytes", None)  # clear cached excel output
        st.session_state["ms_cfg"] = {
            "p_sheet": selected_pivot_sheet,
            "p_header": pivot_header_row - 1,
            "p_acct": pivot_account_col,
            "p_branch": pivot_branch_col,
            "p_val": pivot_value_cols,
            "p_area": pivot_area_col if pivot_area_col != _NONE else None,
            "p_area_val": filter_area_val.strip() if filter_area_val else None,
            "p_year_col": pivot_year_col if pivot_year_col != _NONE else None,
            "p_year_val": filter_year_val.strip() if filter_year_val else None,
            "p_month_col": pivot_month_col if pivot_month_col != _NONE else None,
            "p_month_val": filter_month_val.strip() if filter_month_val else None,
            "sheets": sheet_cfgs,
            "maintain_template": maintain_template,
            "calc_others": calc_others,
            "raw_bytes": raw_bytes,
            "target_file_name": target_file_name,
        }

    if not st.session_state.get("ms_running"):
        st.stop()

    cfg = st.session_state["ms_cfg"]

    # --- Process pivot once ---
    with st.spinner("Processing Pivot data\u2026"):
        try:
            df_pivot_clean, val_cols, pivot_branch_totals = _build_pivot_clean(pivot_file, cfg)
        except ValueError as e:
            st.warning(str(e))
            st.session_state["ms_running"] = False
            st.stop()

    st.success(f"Pivot siap: {len(df_pivot_clean)} baris unik (account_id + branch_id).")

    # --- Loop target sheets ---
    download_payload = []
    dict_final_dfs = {}
    dict_overwrite_cols = {}
    dict_new_cols = {}

    # --- Parallel Processing Target Sheets ---
    from concurrent.futures import ThreadPoolExecutor, as_completed
    
    # Run reconciliation in parallel
    results = {}
    with st.spinner("Reconciling multiple sheets in parallel..."):
        with ThreadPoolExecutor() as executor:
            futures = {
                executor.submit(_reconcile_one, cfg["raw_bytes"], scfg, df_pivot_clean, val_cols, cfg["maintain_template"], pivot_branch_totals, cfg["calc_others"]): sh
                for sh, scfg in cfg["sheets"].items()
            }
            for future in as_completed(futures):
                sh = futures[future]
                results[sh] = future.result()

    # --- Render Results (Main Thread) ---
    # To maintain original order, iterate over cfg["sheets"].keys()
    for sh in cfg["sheets"].keys():
        out = results[sh]
        st.divider()
        st.markdown(f"### 📄 {sh}")

        if "error" in out:
            st.warning(out["error"])
            continue

        if out.get("warning"):
            st.warning(out["warning"])
            
        if out.get("others_debug"):
            st.info("ℹ️ Debug Kalkulasi 'Others MTKA/MTI' (Berhasil Terhitung):")
            st.dataframe(pd.DataFrame(out["others_debug"]), use_container_width=True)
            
        if out.get("others_debug_pivot") or out.get("others_debug_target"):
            with st.expander("🛠️ Advanced Debug: Kenapa Cabang Lain Tidak Muncul?"):
                st.write("**1. Total Cabang yang BERHASIL ditangkap dari file Pivot:**")
                if out.get("others_debug_pivot"):
                    st.dataframe(pd.DataFrame(out["others_debug_pivot"]))
                else:
                    st.write("Tidak ada subtotal cabang yang terdeteksi di Pivot.")
                    
                st.write("**2. Baris 'Others' yang BERHASIL ditemukan di file Target (sheet ini):**")
                if out.get("others_debug_target"):
                    st.dataframe(pd.DataFrame(out["others_debug_target"]))
                else:
                    st.write("Tidak ada satupun teks 'Others MTKA/MTI' yang ditemukan di kolom Account Target.")

        m1, m2, m3 = st.columns(3)
        m1.metric("Target Rows", out["target_rows"])
        m2.metric("Target with Data", out["matched"])
        m3.metric("Target with NO Data", out["unmatched"])
        st.dataframe(out["result"], use_container_width=True)
        
        # --- VERIFICATION & CORRECTION ---
        with st.expander("🕵️ Verifikasi & Koreksi Mapping Account", expanded=False):
            st.info("Koreksi 'Mapped SAP ID' jika keliru. Tekan Enter untuk selesai mengedit sel, lalu klik Simpan.")
            
            mapping_df = out["mapping_df"]
            # Setup column config for editor
            edited_map = st.data_editor(
                mapping_df,
                hide_index=True,
                use_container_width=True,
                key=f"editor_{sh}",
                column_config={
                    "Target Account": st.column_config.TextColumn("Target Account (Dari Excel)", disabled=True),
                    "Mapped SAP Name": st.column_config.TextColumn("Mapped SAP Name", disabled=True),
                    "Mapped SAP ID": st.column_config.TextColumn("Mapped SAP ID (Klik untuk Edit)"),
                }
            )
            
            # Check for changes
            diff_mask = edited_map["Mapped SAP ID"] != mapping_df["Mapped SAP ID"]
            if diff_mask.any():
                st.warning("⚠️ Ada perubahan mapping yang belum disimpan!")
                if st.button("💾 Simpan Koreksi & Re-run", key=f"save_{sh}", type="primary"):
                    changes = edited_map[diff_mask]
                    from db import insert_store_alias
                    for _, row in changes.iterrows():
                        raw_str = str(row["Target Account"]).lower().strip()
                        new_id = str(row["Mapped SAP ID"]).strip()
                        if new_id and new_id != "nan":
                            insert_store_alias(raw_str, new_id)
                    
                    st.rerun()

        download_payload.append((sh, out["result"]))
        dict_final_dfs[sh] = out["result"]
        dict_overwrite_cols[sh] = out["dict_overwrite"]
        dict_new_cols[sh] = out["dict_new"]

    if download_payload:
        st.divider()
        st.subheader("⬇️ Download Hasil")

        if cfg.get("maintain_template", False):
            from utils import build_template_excel_bytes
            raw_bytes = cfg.get("raw_bytes")
            fname = cfg.get("target_file_name", "target.xlsx")
            out_filename = "reconciled_" + fname
            dict_header_rows = {sh: cfg["sheets"][sh]["t_header"] + 1 for sh in dict_final_dfs.keys()}

            st.info("💡 Mode Pertahankan Template Aktif. File asli beserta rumus dan format akan disimpan utuh.")

            # Pre-compute bytes in Python (no st calls), THEN render button.
            # This avoids Streamlit's RerunException interrupting openpyxl mid-process.
            cache_key = "ms_excel_result_bytes"
            if cache_key not in st.session_state:
                with st.spinner("Membangun file Excel dari template..."):
                    excel_bytes, err = build_template_excel_bytes(
                        raw_bytes, dict_final_dfs, dict_new_cols,
                        dict_header_rows, dict_overwrite_cols
                    )
                st.session_state[cache_key] = (excel_bytes, err)
            else:
                excel_bytes, err = st.session_state[cache_key]

            if err or excel_bytes is None:
                st.warning(f"⚠️ Gagal memproses template ({err}). Download tanpa template:")
                _download_multi_excel(download_payload, out_filename,
                                      label="⬇️ Download Excel (Pandas Engine)")
            else:
                st.download_button(
                    label="⬇️ Download Excel (Pertahankan Template)",
                    data=excel_bytes,
                    file_name=out_filename,
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    key="dl_template_btn",
                )
        else:
            _download_multi_excel(
                download_payload, "multisheet_reconciliation.xlsx",
                label="⬇️ Download Semua Sheet (Pandas Engine)",
            )


page_data_reconciliation()
