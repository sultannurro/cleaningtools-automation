import streamlit as st
import pandas as pd
from utils import *
from utils import _match_product_name, _render_exception_editor, _run_product_standardization, _option_label_to_id

def page_data_standardization():
    setup_page("Data Standardization")
    st.title("🔄 Data Standardization (Multi-Sheet)")
    st.caption("Upload file, standarisasi nama akun (toko) dan/atau nama produk ke data master SAP, lalu download hasilnya.")

    mode = st.radio(
        "Pilih Mode Standardisasi:",
        options=[
            "Full Pipeline (Account & Product)",
            "Account Standardization Only",
            "Product Standardization Only"
        ],
        horizontal=True
    )

    upload_result = handle_file_upload("📂 Upload file (CSV or Excel)", "std", return_raw=True, allow_multi_sheet=True)
    if upload_result is None or not isinstance(upload_result, tuple):
        st.stop()
    
    dict_dfs, raw_bytes, file_name, selected_sheets, dict_header_rows = upload_result

    if not dict_dfs:
        st.stop()

    maintain_template = False
    if file_name.endswith(".xlsx") or file_name.endswith(".xls"):
        maintain_template = st.checkbox("📝 Pertahankan Template & Rumus (Khusus Excel)", value=True, help="Jika dicentang, kolom hasil standardisasi akan ditambahkan ke ujung kanan file aslinya.")

    st.subheader("⚙️ Konfigurasi per Sheet")
    
    apply_to_all = False
    if len(selected_sheets) > 1:
        apply_to_all = st.checkbox("🔄 Gunakan pengaturan Sheet 1 untuk semua sheet (berlaku jika format kolom sama)", value=False)
        if apply_to_all:
            st.info(f"Konfigurasi hanya dilakukan sekali pada sheet **{selected_sheets[0]}** dan akan otomatis diterapkan ke seluruh sheet lainnya.")
    
    # Store settings per sheet
    sheet_configs = {}
    
    visible_sheets = [selected_sheets[0]] if apply_to_all else selected_sheets
    
    tabs = st.tabs(visible_sheets)
    for idx, sheet in enumerate(visible_sheets):
        with tabs[idx]:
            df = dict_dfs[sheet]
            st.caption(f"Baris: {len(df)}")
            st.dataframe(df.head(10), use_container_width=True)
            
            col_options = df.columns.tolist()
            store_col = None
            product_col = None
            sap_col = None
            
            if mode == "Full Pipeline (Account & Product)":
                col1, col2, col3 = st.columns(3)
                with col1:
                    store_col = st.selectbox(f"🏬 Store Name Column", col_options, index=0, key=f"store_{sheet}")
                with col2:
                    product_col = st.selectbox(f"📦 Product Name Column", col_options, index=min(1, len(col_options) - 1), key=f"prod_{sheet}")
                with col3:
                    sap_col_options = ["— Tidak ada —"] + col_options
                    sap_col = st.selectbox(f"🔢 Kode SAP Column (Opsional)", sap_col_options, index=0, key=f"sap_{sheet}")
                sap_col = sap_col if sap_col != "— Tidak ada —" else None

                use_fuzzy = st.checkbox("🔍 Aktifkan fuzzy matching (auto, kunci gramasi)", value=True, key=f"fuzzy_{sheet}")
                group_mti_others = st.checkbox("Grupkan semua MTI (selain Premium) ke 'MTI Others'", value=False, key=f"mti_others_{sheet}")
                fallback_others = st.checkbox("📌 Fallback ke 'OTHERS' untuk akun tidak ditemukan", value=True, key=f"fallback_{sheet}", help="Jika dicentang, akun yg tidak ditemukan di master akan otomatis masuk 'OTHERS'. Jika tidak, akan muncul di Exception Editor.")

            elif mode == "Account Standardization Only":
                store_col = st.selectbox(f"🏬 Account Name Column", col_options, index=0, key=f"store_{sheet}")
                use_fuzzy = st.checkbox("🔍 Aktifkan fuzzy matching (auto, untuk nama yang mirip)", value=True, key=f"fuzzy_{sheet}")
                group_mti_others = st.checkbox("Grupkan semua MTI (selain Premium) ke 'MTI Others'", value=False, key=f"mti_others_{sheet}")
                fallback_others = st.checkbox("📌 Fallback ke 'OTHERS' untuk akun tidak ditemukan", value=True, key=f"fallback_{sheet}", help="Jika dicentang, akun yg tidak ditemukan di master akan otomatis masuk 'OTHERS'. Jika tidak, akan muncul di Exception Editor.")

            elif mode == "Product Standardization Only":
                prod_col_options = ["— Tidak ada —"] + col_options
                col1, col2 = st.columns(2)
                with col1:
                    product_col = st.selectbox(f"📦 Nama Produk Column", prod_col_options, index=0, key=f"prod_{sheet}")
                with col2:
                    sap_col = st.selectbox(f"🔢 Kode SAP Column", prod_col_options, index=0, key=f"sap_{sheet}")
                
                has_name = product_col != "— Tidak ada —"
                has_sap = sap_col != "— Tidak ada —"
                if not has_name and not has_sap:
                    st.warning("Pilih minimal satu kolom: Nama Produk atau Kode SAP.")
                
                product_col = product_col if has_name else None
                sap_col = sap_col if has_sap else None
                use_fuzzy = st.checkbox("🔍 Aktifkan fuzzy matching (auto, kunci gramasi)", value=True, key=f"fuzzy_{sheet}")
            
            # Konversi Nilai
            st.markdown("**🧮 Kalkulasi / Konversi Nilai (Opsional)**")
            use_calc = st.checkbox("Aktifkan Konversi Nilai", key=f"use_calc_{sheet}")
            calc_configs = []
            if use_calc:
                num_calcs = st.number_input("Jumlah Konversi", min_value=1, max_value=5, value=1, step=1, key=f"num_calc_{sheet}")
                for i in range(num_calcs):
                    st.caption(f"Konversi {i+1}")
                    col1, col2, col3 = st.columns(3)
                    with col1:
                        calc_src_col = st.selectbox("Kolom Sumber Nilai", col_options, key=f"calc_src_{sheet}_{i}")
                    with col2:
                        calc_type = st.selectbox(
                            "Tipe Konversi", 
                            ["Carton ke KG", "Pcs ke KG", "KG ke Carton", "KG ke Pcs"], 
                            key=f"calc_type_{sheet}_{i}"
                        )
                    with col3:
                        calc_target_col = st.text_input("Nama Kolom Hasil", value=f"{calc_src_col}_{calc_type.split()[0]}", key=f"calc_target_{sheet}_{i}")
                    calc_configs.append({
                        "src_col": calc_src_col,
                        "type": calc_type,
                        "target_col": calc_target_col
                    })

            out_account = None
            out_group = None
            out_product = None
            out_sap = None
            if maintain_template:
                st.markdown("**🎯 Penempatan Hasil (Opsional)**")
                target_options = ["— Tambah di ujung kanan (Default) —"] + col_options
                col1, col2 = st.columns(2)
                if mode in ["Full Pipeline (Account & Product)", "Account Standardization Only"]:
                    with col1:
                        out_account = st.selectbox("Timpa kolom untuk 'Nama Toko SAP'", target_options, index=0, key=f"tgt_acc_{sheet}")
                        out_group = st.selectbox("Timpa kolom untuk 'Group Channel'", target_options, index=0, key=f"tgt_grp_{sheet}")
                if mode in ["Full Pipeline (Account & Product)", "Product Standardization Only"]:
                    with col2:
                        out_product = st.selectbox("Timpa kolom untuk 'Nama Produk SAP'", target_options, index=0, key=f"tgt_prod_{sheet}")
                        out_sap = st.selectbox("Timpa kolom untuk 'Kode SAP'", target_options, index=0, key=f"tgt_sap_{sheet}")

            sheet_configs[sheet] = {
                "store_col": store_col,
                "product_col": product_col,
                "sap_col": sap_col,
                "use_fuzzy": use_fuzzy,
                "group_mti_others": group_mti_others if mode in ["Full Pipeline (Account & Product)", "Account Standardization Only"] else False,
                "fallback_others": fallback_others if mode in ["Full Pipeline (Account & Product)", "Account Standardization Only"] else True,
                "use_calc": use_calc,
                "calc_configs": calc_configs,
                "out_account": out_account if out_account != "— Tambah di ujung kanan (Default) —" else None,
                "out_group": out_group if out_group != "— Tambah di ujung kanan (Default) —" else None,
                "out_product": out_product if out_product != "— Tambah di ujung kanan (Default) —" else None,
                "out_sap": out_sap if out_sap != "— Tambah di ujung kanan (Default) —" else None,
                "original_cols": col_options,
                "original_row_count": len(df)
            }

    if apply_to_all and len(selected_sheets) > 1:
        base_config = sheet_configs[selected_sheets[0]]
        for sheet in selected_sheets[1:]:
            df_other = dict_dfs[sheet]
            new_config = base_config.copy()
            new_config["original_cols"] = df_other.columns.tolist()
            new_config["original_row_count"] = len(df_other)
            sheet_configs[sheet] = new_config

    if st.button("🚀 Run Standardization", type="primary", use_container_width=True):
        st.session_state["std_running"] = True
        st.session_state["std_mode"] = mode
        st.session_state["std_configs"] = sheet_configs
        st.session_state["std_maintain_template"] = maintain_template
        st.session_state["std_raw_bytes"] = raw_bytes
        st.session_state["std_file_name"] = file_name
        st.session_state["std_selected_sheets"] = selected_sheets
        st.session_state["std_header_rows"] = dict_header_rows
        st.session_state["std_dfs"] = dict_dfs
        # Clear cache to force recalculation
        st.session_state.pop("std_dict_results", None)

    if not st.session_state.get("std_running"):
        st.stop()

    run_mode = st.session_state["std_mode"]
    r_configs = st.session_state["std_configs"]
    r_maintain_template = st.session_state["std_maintain_template"]
    r_raw_bytes = st.session_state["std_raw_bytes"]
    r_file_name = st.session_state["std_file_name"]
    r_selected_sheets = st.session_state["std_selected_sheets"]
    r_header_rows = st.session_state["std_header_rows"]
    r_dfs = st.session_state["std_dfs"]

    if run_mode != mode: 
        st.session_state["std_running"] = False
        st.rerun()

    if "std_dict_results" not in st.session_state:
        dict_results = {}
        dict_store_matched = {}
        dict_product_matched = {}

        
        from concurrent.futures import ThreadPoolExecutor, as_completed
        
        def _process_sheet(sheet):
            conf = r_configs[sheet]
            raw_df = r_dfs[sheet].copy()
            
            # Drop irrelevant categorization columns like in original Full Pipeline
            if run_mode == "Full Pipeline (Account & Product)":
                cols_upper = {str(c).upper().strip(): c for c in raw_df.columns}
                drop_targets = []
                for pattern in DROP_COLS_PATTERNS:
                    for col_upper, col_orig in cols_upper.items():
                        if pattern in col_upper:
                            drop_targets.append(col_orig)
                drop_targets = list(set(drop_targets))
                if drop_targets:
                    raw_df.drop(columns=drop_targets, inplace=True, errors="ignore")
            
            # Validate columns
            r_store_col = conf["store_col"]
            r_product_col = conf["product_col"]
            r_sap_col = conf["sap_col"]
            r_use_fuzzy = conf["use_fuzzy"]
            
            missing_cols = [c for c in [r_store_col, r_product_col, r_sap_col] if c and c not in raw_df.columns]
            if missing_cols:
                return sheet, None, None, None, f"Kolom {missing_cols} tidak ditemukan."
                
            if r_store_col: raw_df[r_store_col] = raw_df[r_store_col].ffill()
    
            result_df = raw_df.copy()
    
            if run_mode in ["Full Pipeline (Account & Product)", "Account Standardization Only"]:
                result_df = map_stores(result_df, r_store_col, use_fuzzy=r_use_fuzzy, group_mti_others=conf.get("group_mti_others", False), fallback_others=conf.get("fallback_others", True))
    
            if run_mode in ["Full Pipeline (Account & Product)", "Product Standardization Only"]:
                result_df = _run_product_standardization(result_df, r_product_col, r_sap_col, use_fuzzy=r_use_fuzzy)
                if "_match_method" in result_df.columns and "_product_match_method" not in result_df.columns:
                    result_df["_product_match_method"] = result_df["_match_method"]
    
            # Kalkulasi (Konversi Nilai)
            if conf.get("use_calc") and conf.get("calc_configs"):
                for calc in conf["calc_configs"]:
                    src_col = calc["src_col"]
                    tgt_col = calc["target_col"]
                    ctype = calc["type"]
                    
                    result_df[src_col] = parse_id_numeric(result_df[src_col]).fillna(0)
                    
                    if ctype == "Carton ke KG":
                        mult_col = "kg/Carton"
                        if mult_col in result_df.columns:
                            multiplier = parse_id_numeric(result_df[mult_col]).fillna(0)
                            result_df[tgt_col] = result_df[src_col] * multiplier
                    elif ctype == "Pcs ke KG":
                        mult_col = "kg/pcs"
                        if mult_col in result_df.columns:
                            multiplier = parse_id_numeric(result_df[mult_col]).fillna(0)
                            result_df[tgt_col] = result_df[src_col] * multiplier
                    elif ctype == "KG ke Carton":
                        mult_col = "kg/Carton"
                        if mult_col in result_df.columns:
                            denom = parse_id_numeric(result_df[mult_col])
                            result_df[tgt_col] = result_df[src_col] / denom.replace({0: pd.NA})
                    elif ctype == "KG ke Pcs":
                        mult_col = "kg/pcs"
                        if mult_col in result_df.columns:
                            denom = parse_id_numeric(result_df[mult_col])
                            result_df[tgt_col] = result_df[src_col] / denom.replace({0: pd.NA})
    
            # Expose match method untuk verifikasi user
            if "_account_match_method" in result_df.columns:
                result_df["account_match_method"] = result_df["_account_match_method"]
            if "_product_match_method" in result_df.columns:
                result_df["product_match_method"] = result_df["_product_match_method"]
            elif "_match_method" in result_df.columns:
                result_df["product_match_method"] = result_df["_match_method"]

            store_matched = result_df["_mapped_account_id"].notna() if "_mapped_account_id" in result_df.columns else pd.Series(True, index=result_df.index)
            
            if run_mode in ["Product Standardization Only", "Full Pipeline (Account & Product)"]:
                product_matched = (result_df["_matched"].fillna(False) & result_df["standard_product_name"].notna()) if "_matched" in result_df.columns else pd.Series(True, index=result_df.index)
            else:
                product_matched = pd.Series(True, index=result_df.index)
                
            return sheet, result_df, store_matched, product_matched, None

        with st.spinner("Memproses seluruh sheet secara paralel (Multicore)..."):
            with ThreadPoolExecutor() as executor:
                futures = {executor.submit(_process_sheet, sheet): sheet for sheet in r_selected_sheets}
                for future in as_completed(futures):
                    sheet, res_df, s_match, p_match, err = future.result()
                    if err:
                        st.error(f"Sheet '{sheet}': {err}")
                    else:
                        dict_results[sheet] = res_df
                        dict_store_matched[sheet] = s_match
                        dict_product_matched[sheet] = p_match

        st.session_state["std_dict_results"] = dict_results
        st.session_state["std_dict_store_matched"] = dict_store_matched
        st.session_state["std_dict_product_matched"] = dict_product_matched
    else:
        dict_results = st.session_state["std_dict_results"]
        dict_store_matched = st.session_state["std_dict_store_matched"]
        dict_product_matched = st.session_state["std_dict_product_matched"]

    if not dict_results:
        st.stop()

    st.divider()
    st.subheader("📊 Hasil Standardisasi")

    res_tabs = st.tabs(list(dict_results.keys()))
    
    dict_final_dfs = {}
    dict_new_cols = {}
    dict_overwrite_cols = {}

    for idx, sheet in enumerate(dict_results.keys()):
        with res_tabs[idx]:
            result_df = dict_results[sheet]
            conf = r_configs[sheet]
            store_matched = dict_store_matched[sheet]
            product_matched = dict_product_matched[sheet]
            fully_matched = store_matched & product_matched
            
            # Surface fuzzy-matched rows for quick review
            _fuzzy_store = pd.DataFrame()
            _fuzzy_prod = pd.DataFrame()
            
            if "_account_match_method" in result_df.columns:
                _fuzzy_store = result_df[result_df["_account_match_method"] == "fuzzy"]
            if "_product_match_method" in result_df.columns:
                _fuzzy_prod = result_df[result_df["_product_match_method"] == "fuzzy"]
            elif "_match_method" in result_df.columns:
                _fuzzy_prod = result_df[result_df["_match_method"] == "fuzzy"]

            if len(_fuzzy_store) or len(_fuzzy_prod):
                with st.expander(f"🔍 Fuzzy auto-match: {len(_fuzzy_store)} akun, {len(_fuzzy_prod)} produk — review & edit", expanded=True):

                    # --- ACCOUNT FUZZY REVIEW ---
                    if len(_fuzzy_store) and run_mode in ["Full Pipeline (Account & Product)", "Account Standardization Only"]:
                        st.markdown("**🏬 Akun (fuzzy) — konfirmasi atau ubah target**")
                        _ma_fz = load_table("master_account_standard")
                        _acct_lm = {
                            f"{r['account_id']} — {r['sesuai_nama_sap']} ({r['group_channel']})": int(r['account_id'])
                            for _, r in _ma_fz.iterrows()
                        }
                        _acct_opts = ["— Tidak diubah (simpan hasil fuzzy) —", "— Abaikan / Tolak (Jangan Disimpan) —"] + list(_acct_lm.keys())

                        _sg = _fuzzy_store.groupby("_cleaned_store").agg(
                            _count=("_cleaned_store", "size"),
                            _aid=("_mapped_account_id", "first"),
                            _sap_name=("sesuai_nama_sap", "first"),
                        ).reset_index()

                        with st.form(key=f"fuzzy_acct_edit_{sheet}"):
                            _acct_edits = {}
                            for _fi, _fr in _sg.iterrows():
                                _cA, _cB = st.columns([1, 2])
                                with _cA:
                                    st.markdown(f"`{_fr['_cleaned_store']}` ({_fr['_count']} rows)")
                                    st.caption(f"Saat ini → {_fr['_sap_name']}")
                                with _cB:
                                    _sel = st.selectbox("Override", _acct_opts, index=0,
                                                       key=f"fz_a_{sheet}_{_fi}", label_visibility="collapsed")
                                    _acct_edits[_fi] = _sel

                            if st.form_submit_button("💾 Simpan Akun Fuzzy", type="primary"):
                                _n = 0
                                for _fi, _fr in _sg.iterrows():
                                    _sel = _acct_edits.get(_fi, _acct_opts[0])
                                    _cl = str(_fr["_cleaned_store"]).strip()
                                    if _sel == _acct_opts[0]:
                                        _aid = _fr["_aid"]
                                        if _cl and pd.notna(_aid):
                                            insert_store_alias(_cl, int(_aid))
                                            _n += 1
                                    elif _sel == _acct_opts[1]:
                                        continue
                                    else:
                                        _aid = _acct_lm.get(_sel)
                                        if _cl and _aid:
                                            insert_store_alias(_cl, _aid)
                                            _n += 1
                                if _n:
                                    st.success(f"💾 {_n} alias akun disimpan.")
                                    st.session_state.pop("std_dict_results", None)
                                    st.rerun()

                    # --- PRODUCT FUZZY REVIEW ---
                    if len(_fuzzy_prod) and run_mode in ["Full Pipeline (Account & Product)", "Product Standardization Only"] and conf.get("product_col"):
                        st.markdown("**📦 Produk (fuzzy) — konfirmasi atau ubah target (validasi gramasi)**")
                        _mp_fz = load_table("master_product_standard")
                        _prod_lm = {
                            (f"{r['sap_code']} — {r['standard_product_name']}"
                             + f" ({r['brand_name']}" + (f" | {r['category']}" if pd.notna(r.get('category')) else "") + ")")
                            : int(r['sap_code'])
                            for _, r in _mp_fz.iterrows()
                        }
                        _prod_opts = ["— Tidak diubah (simpan hasil fuzzy) —", "— Abaikan / Tolak (Jangan Disimpan) —"] + list(_prod_lm.keys())

                        _pcol_fz = conf["product_col"]
                        _gcol = "_cleaned_product" if "_cleaned_product" in _fuzzy_prod.columns else _pcol_fz
                        _pg = _fuzzy_prod.groupby(_gcol).agg(
                            _count=(_gcol, "size"),
                            _raw=(_pcol_fz, "first"),
                            _sap=("sap_code", "first"),
                            _std_name=("standard_product_name", "first"),
                        ).reset_index()

                        with st.form(key=f"fuzzy_prod_edit_{sheet}"):
                            _prod_edits = {}
                            for _fi, _fr in _pg.iterrows():
                                _cA, _cB = st.columns([1, 2])
                                with _cA:
                                    _rd = _fr.get("_raw", _fr.get(_gcol, ""))
                                    st.markdown(f"`{_rd}`")
                                    _cn = _fr.get("_std_name", "N/A")
                                    _cs = _fr.get("_sap", "")
                                    _gm = extract_grammage(str(_rd))
                                    _gl = f"{_gm}g" if _gm else "N/A"
                                    st.caption(f"→ {_cn} ({_cs}) | Gramasi: {_gl} | {_fr['_count']} rows")
                                with _cB:
                                    _sel = st.selectbox("Override", _prod_opts, index=0,
                                                       key=f"fz_p_{sheet}_{_fi}", label_visibility="collapsed")
                                    _prod_edits[_fi] = _sel

                            if st.form_submit_button("💾 Simpan Produk Fuzzy (validasi gramasi)", type="primary"):
                                _saved = 0
                                _skipped = 0
                                for _fi, _fr in _pg.iterrows():
                                    _sel = _prod_edits.get(_fi, _prod_opts[0])
                                    if _sel == _prod_opts[0]:
                                        _ts = int(_fr["_sap"]) if pd.notna(_fr["_sap"]) else None
                                        _mn = str(_fr.get("_std_name", ""))
                                    elif _sel == _prod_opts[1]:
                                        continue
                                    else:
                                        _ts = _prod_lm.get(_sel)
                                        _mn = _sel
                                        
                                    if not _ts:
                                        continue
                                    _tg = extract_grammage(_mn)
                                    _graws = _fuzzy_prod.loc[_fuzzy_prod[_gcol] == _fr[_gcol], _pcol_fz].unique()
                                    for _rs in _graws:
                                        _rs = str(_rs).strip()
                                        if not _rs:
                                            continue
                                        _mg = extract_grammage(_rs)
                                        if _mg is not None and _tg is not None and _mg != _tg:
                                            _skipped += 1
                                            continue
                                        insert_product_alias(_rs, _ts)
                                        _saved += 1
                                if _saved:
                                    _msg = f"💾 {_saved} alias produk disimpan."
                                    if _skipped:
                                        _msg += f" ⚠️ {_skipped} dilewati (gramasi berbeda)."
                                    st.success(_msg)
                                    st.session_state.pop("std_dict_results", None)
                                    st.rerun()
                                elif _skipped:
                                    st.warning(f"⚠️ Semua {_skipped} dilewati karena gramasi tidak cocok.")

            matched_df = result_df[fully_matched].copy()
            unmatched_df = result_df[~fully_matched].copy()

            metrics_cols = st.columns(4)
            metrics_cols[0].metric("Total Rows", conf["original_row_count"])
            metrics_cols[1].metric("Fully Matched", len(matched_df))
            
            if run_mode in ["Full Pipeline (Account & Product)", "Account Standardization Only"]:
                metrics_cols[2].metric("Unmatched Accounts", int((~store_matched).sum()))
            if run_mode in ["Full Pipeline (Account & Product)", "Product Standardization Only"]:
                metrics_cols[3].metric("Unmatched Products", int((~product_matched).sum()))

            if not matched_df.empty:
                st.subheader("✅ Matched Records")
                display_cols = [c for c in matched_df.columns if not c.startswith("_")]
                st.dataframe(matched_df[display_cols].head(50), use_container_width=True)

            if not unmatched_df.empty:
                st.divider()
                st.subheader("⚠️ Exceptions — Manual Mapping Required")
                
                if run_mode == "Full Pipeline (Account & Product)":
                    _render_exception_editor(result_df, unmatched_df, conf["store_col"], conf["product_col"], mode="full", key_suffix=f"_{sheet}")
                elif run_mode == "Account Standardization Only":
                    _render_exception_editor(result_df, unmatched_df, conf["store_col"], conf["product_col"], mode="account", key_suffix=f"_{sheet}")
                elif run_mode == "Product Standardization Only":
                    _render_exception_editor(result_df, unmatched_df, conf["store_col"], conf["product_col"], mode="product", key_suffix=f"_{sheet}")
            
            output_cols = [c for c in result_df.columns if not c.startswith("_")]
            dict_final_dfs[sheet] = result_df[output_cols].copy()
            
            ow = {}
            if conf.get("out_account"): ow["sesuai_nama_sap"] = conf["out_account"]
            if conf.get("out_group"): ow["group_channel"] = conf["out_group"]
            if conf.get("out_product"): ow["standard_product_name"] = conf["out_product"]
            if conf.get("out_sap"): ow["sap_code"] = conf["out_sap"]
            dict_overwrite_cols[sheet] = ow
            
            new_c = []
            for c in output_cols:
                if c not in conf["original_cols"] and c not in ow.values():
                    new_c.append(c)
            dict_new_cols[sheet] = new_c

    # Match rate summary
    _total_all = sum(r_configs[s]["original_row_count"] for s in dict_results)
    _total_matched = sum(len(dict_results[s][dict_store_matched[s] & dict_product_matched[s]]) for s in dict_results)
    _match_pct = (_total_matched / _total_all * 100) if _total_all else 0

    if _match_pct == 100:
        st.success(f"✅ Semua {_total_all} baris berhasil di-match (100%).")
    elif _match_pct >= 80:
        st.info(f"📊 Match rate: **{_total_matched}/{_total_all}** ({_match_pct:.1f}%). Sisa {_total_all - _total_matched} baris perlu mapping manual di Exception Editor.")
    else:
        st.warning(f"⚠️ Match rate rendah: **{_total_matched}/{_total_all}** ({_match_pct:.1f}%). Pertimbangkan menambah alias sebelum download.")

    st.divider()
    st.subheader("📥 Download Final Output")
    
    if r_maintain_template and r_file_name.endswith(".xlsx") and r_raw_bytes:
        download_excel_template_button(
            r_raw_bytes, 
            dict_final_dfs, 
            dict_new_cols, 
            r_header_rows, 
            "standardized_output_template.xlsx",
            dict_overwrite_cols=dict_overwrite_cols
        )
    else:
        # If single sheet or multi-sheet but without template
        if len(dict_final_dfs) == 1:
            sheet = list(dict_final_dfs.keys())[0]
            download_excel_button(dict_final_dfs[sheet], "standardized_output.xlsx")
        else:
            download_multi_sheet_excel_button(dict_final_dfs, "standardized_output_multisheet.xlsx")


page_data_standardization()
