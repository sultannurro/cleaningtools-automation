import io
import os
import tempfile
import streamlit as st
import pandas as pd
from openpyxl.utils import get_column_letter
from utils import (
    setup_page,
    detect_header_row,
    msr_extract_source,
    msr_fill_template,
    msr_list_pivot_axis,
    msr_preview_results,
    map_account_to_id,
)
from msr_profiles import list_profiles, save_profile, load_profile, delete_profile


# ---------------------------------------------------------------------------
# Cached readers
# ---------------------------------------------------------------------------
@st.cache_data(show_spinner=False)
def _read_grid(file_bytes: bytes, sheet):
    return pd.read_excel(io.BytesIO(file_bytes), sheet_name=sheet, header=None)


@st.cache_data(show_spinner=False)
def _sheet_names(file_bytes: bytes):
    return pd.ExcelFile(io.BytesIO(file_bytes)).sheet_names


def _header_map(file_bytes: bytes, sheet, header_row_1idx: int):
    """Return {excel_col_1idx: header_name} for a target sheet header row."""
    grid = _read_grid(file_bytes, sheet)
    out = {}
    if header_row_1idx - 1 < len(grid):
        row = grid.iloc[header_row_1idx - 1]
        for i, v in enumerate(row):
            if pd.notna(v) and str(v).strip() != "":
                out[i + 1] = str(v).strip()
    return out


def _col_label(col_1idx, name):
    return f"{get_column_letter(col_1idx)} · {name}"


def _src_col_options(grid, sample_row_1idx):
    """Build friendly dropdown: 'idx · sample'."""
    n = grid.shape[1]
    row = None
    if 0 <= sample_row_1idx - 1 < len(grid):
        row = grid.iloc[sample_row_1idx - 1]
    labels, m = [], {}
    for c in range(n):
        s = ""
        if row is not None:
            v = row.iloc[c]
            if pd.notna(v):
                s = str(v)[:24]
        lbl = f"{c} · {s}" if s else f"{c}"
        labels.append(lbl)
        m[lbl] = c
    return labels, m


def _guess_idx(options, keywords, default_idx=0):
    for idx, opt in enumerate(options):
        opt_low = opt.lower()
        if any(k in opt_low for k in keywords):
            return idx
    return min(default_idx, len(options) - 1)


def _cleanup_temp(path):
    """Safely remove temp file."""
    try:
        if path and os.path.exists(path):
            os.unlink(path)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# MAIN PAGE
# ---------------------------------------------------------------------------
def page_multi_source_reconciler():
    setup_page("Multi-Source Reconciler")
    st.title("🔗 Multi-Source Reconciler")
    st.caption(
        "Gabungkan beberapa file sumber ke dalam SATU file target. "
        "Format & kosmetik file target dipertahankan (warna, border, rumus). "
        "Dilengkapi fitur standardisasi data on-the-fly."
    )

    # =================================================================
    # PROFILE MANAGEMENT
    # =================================================================
    with st.expander("📂 Profil Konfigurasi (Simpan/Muat Setting)", expanded=False):
        profiles = list_profiles()
        profile_names = ["— Buat Baru —"] + [p["name"] for p in profiles]

        pc1, pc2, pc3 = st.columns([3, 1, 1])
        sel_profile = pc1.selectbox(
            "Pilih profil", profile_names, key="msr_profile_sel"
        )

        if sel_profile != "— Buat Baru —":
            profile_file = next(
                (p["filename"] for p in profiles if p["name"] == sel_profile), None
            )
            if pc2.button("📥 Muat", key="msr_load_profile", use_container_width=True):
                if profile_file:
                    cfg = load_profile(profile_file)
                    if cfg:
                        st.session_state["msr_loaded_profile"] = cfg
                        st.success(f"Profil '{sel_profile}' dimuat!")
                        st.rerun()
            if pc3.button("🗑️ Hapus", key="msr_del_profile", use_container_width=True):
                if profile_file and delete_profile(profile_file):
                    st.success(f"Profil '{sel_profile}' dihapus.")
                    st.rerun()

        save_name = st.text_input(
            "Nama profil baru", value=sel_profile if sel_profile != "— Buat Baru —" else "",
            key="msr_save_name", placeholder="Contoh: Laporan Stok Bulanan"
        )

    loaded = st.session_state.get("msr_loaded_profile", {})

    # =================================================================
    # STEP 1: TARGET
    # =================================================================
    st.header("① Target (Template Output)")
    tgt_file = st.file_uploader(
        "📂 Upload file Target (Excel)", type=["xlsx"], key="msr_tgt"
    )
    if not tgt_file:
        st.info("Menunggu file target…")
        st.stop()
    tgt_bytes = tgt_file.getvalue()
    tgt_sheets = _sheet_names(tgt_bytes)

    saved_sheets = loaded.get("sel_sheets", tgt_sheets[:1])
    valid_defaults = [s for s in saved_sheets if s in tgt_sheets]
    if not valid_defaults and tgt_sheets:
        valid_defaults = tgt_sheets[:1]

    sel_sheets = st.multiselect(
        "📑 Sheet target yang ingin diisi",
        tgt_sheets,
        default=valid_defaults,
        key="msr_tgt_sheets",
    )
    if not sel_sheets:
        st.warning("Pilih minimal satu sheet target.")
        st.stop()

    sheet_settings = {}
    for sh in sel_sheets:
        sh_loaded = loaded.get("sheets", {}).get(sh, {})
        with st.expander(f"⚙️ Setting sheet: **{sh}**", expanded=True):
            try:
                guessed = detect_header_row(io.BytesIO(tgt_bytes), sheet=sh) + 1
            except Exception:
                guessed = 1
            c1, c2 = st.columns(2)
            hr = c1.number_input(
                "Baris header", min_value=1,
                value=sh_loaded.get("header_row", int(guessed)),
                key=f"msr_hr_{sh}",
            )
            dsr = c2.number_input(
                "Baris data mulai", min_value=1,
                value=sh_loaded.get("data_start_row", int(hr) + 1),
                key=f"msr_dsr_{sh}",
            )

            g = _read_grid(tgt_bytes, sh)
            prev = g.head(max(15, int(dsr) + 3)).astype(str)
            prev.index = range(1, len(prev) + 1)
            prev.columns = [get_column_letter(c + 1) for c in range(len(prev.columns))]
            st.caption("Preview — nomor baris di kiri, huruf kolom di atas.")
            st.dataframe(prev, use_container_width=True, height=250)

            hmap = _header_map(tgt_bytes, sh, int(hr))
            if not hmap:
                st.warning("Header belum terbaca. Sesuaikan 'Baris header'.")
                st.stop()
            labels = {_col_label(c, n): c for c, n in hmap.items()}
            opts = list(labels.keys())

            cab_default = _guess_idx(opts, ["cabang", "branch", "wilayah"], 0)
            acc_default = _guess_idx(opts, ["account", "distributor", "pelanggan", "cust", "nama"], min(1, len(opts) - 1))

            c3, c4 = st.columns(2)
            cab_lbl = c3.selectbox("Kolom Cabang", opts, index=cab_default, key=f"msr_cab_{sh}")
            acc_lbl = c4.selectbox("Kolom Account", opts, index=acc_default, key=f"msr_acc_{sh}")

            sheet_settings[sh] = {
                "header_row": int(hr), "data_start_row": int(dsr),
                "cabang_col": labels[cab_lbl], "account_col": labels[acc_lbl],
                "hmap": hmap, "labels": labels, "opts": opts,
                "cab_lbl": cab_lbl, "acc_lbl": acc_lbl,
            }

    # =================================================================
    # STEP 2: SOURCES
    # =================================================================
    st.header("② Sumber Data")
    n_src = st.number_input(
        "Jumlah file sumber", min_value=1, max_value=6,
        value=loaded.get("n_src", 2), key="msr_nsrc"
    )

    source_defs = []
    for i in range(int(n_src)):
        src_loaded = loaded.get("sources", {}).get(str(i), {})
        with st.expander(f"📦 Sumber #{i + 1}", expanded=True):
            sid = f"S{i + 1}"
            name = st.text_input(
                "Nama sumber", value=src_loaded.get("name", f"Sumber {i + 1}"),
                key=f"msr_sname_{i}",
            )
            sf = st.file_uploader(
                "📂 Upload file sumber (Excel)", type=["xlsx"],
                key=f"msr_sf_{i}",
            )
            if not sf:
                st.info("Menunggu file sumber…")
                continue
            sbytes = sf.getvalue()
            ssheets = _sheet_names(sbytes)
            sheet_default = src_loaded.get("sheet", ssheets[0]) if src_loaded.get("sheet") in ssheets else ssheets[0]
            sheet = st.selectbox("📑 Sheet sumber", ssheets, index=ssheets.index(sheet_default), key=f"msr_ssheet_{i}")
            grid = _read_grid(sbytes, sheet)

            mode_default = src_loaded.get("mode", "direct")
            mode_idx = 0 if mode_default == "direct" else 1
            mode = st.radio(
                "Mode ekstraksi", ["direct", "pivot"], index=mode_idx,
                format_func=lambda m: (
                    "📋 Kolom langsung" if m == "direct"
                    else "📊 Pivot (Tahun + Bulan)"
                ),
                horizontal=True, key=f"msr_mode_{i}",
            )

            try:
                auto_dsr = detect_header_row(io.BytesIO(sbytes), sheet=sheet) + 2
            except Exception:
                auto_dsr = 2
            dsr = st.number_input(
                "Baris data mulai (1-idx)", min_value=1,
                value=src_loaded.get("data_start_row", 14 if mode == "pivot" else auto_dsr),
                key=f"msr_sdsr_{i}",
            )

            prev = grid.head(max(16, int(dsr) + 2)).astype(str)
            prev.index = range(1, len(prev) + 1)
            prev.columns = [str(c) for c in range(len(prev.columns))]
            st.dataframe(prev, use_container_width=True, height=200)

            col_labels, col_map = _src_col_options(grid, int(dsr))
            b_lbl_def = src_loaded.get("b_lbl", col_labels[0])
            a_lbl_def = src_loaded.get("a_lbl", col_labels[min(2, len(col_labels) - 1)])
            b_idx = col_labels.index(b_lbl_def) if b_lbl_def in col_labels else 0
            a_idx = col_labels.index(a_lbl_def) if a_lbl_def in col_labels else min(2, len(col_labels) - 1)

            pc1, pc2 = st.columns(2)
            b_lbl = pc1.selectbox("Kolom Branch", col_labels, index=b_idx, key=f"msr_sb_{i}")
            a_lbl = pc2.selectbox("Kolom Account", col_labels, index=a_idx, key=f"msr_sa_{i}")

            cfg = {
                "sheet": sheet, "mode": mode, "data_start_row": int(dsr),
                "branch_col_idx": col_map[b_lbl], "account_col_idx": col_map[a_lbl],
                "use_fuzzy": st.checkbox(
                    "🔍 Fuzzy match akun", value=src_loaded.get("use_fuzzy", False),
                    key=f"msr_fuzzy_{i}",
                ),
                "channel_col_idx": -1, "channel_val": "",
            }

            use_filter = st.checkbox("🏷️ Filter kolom tambahan (channel MT/GT)", value=src_loaded.get("use_filter", False), key=f"msr_usefilter_{i}")
            f_lbl = col_labels[0]
            ch_val = ""
            if use_filter:
                fc1, fc2 = st.columns(2)
                f_lbl_def = src_loaded.get("f_lbl", col_labels[0])
                f_idx = col_labels.index(f_lbl_def) if f_lbl_def in col_labels else 0
                f_lbl = fc1.selectbox("Kolom filter", col_labels, index=f_idx, key=f"msr_ch_{i}")
                ch_val = fc2.text_input("Nilai filter", value=src_loaded.get("ch_val", ""), key=f"msr_chv_{i}")
                cfg["channel_col_idx"] = col_map[f_lbl]
                cfg["channel_val"] = ch_val.strip()

            st.markdown("**📊 Nilai yang diambil:**")
            
            # Retrieve saved values
            saved_vals = src_loaded.get("values", [])
            init_data = []

            if mode == "pivot":
                pcol1, pcol2 = st.columns(2)
                yr_row = pcol1.number_input("Baris header TAHUN", min_value=1, value=src_loaded.get("year_row", 12), key=f"msr_yr_{i}")
                mo_row = pcol2.number_input("Baris header BULAN", min_value=1, value=src_loaded.get("month_row", 13), key=f"msr_mo_{i}")
                cfg["year_row"] = int(yr_row)
                cfg["month_row"] = int(mo_row)
                years = msr_list_pivot_axis(grid, int(yr_row), ffill=True)
                months = msr_list_pivot_axis(grid, int(mo_row))
                if not years or not months:
                    st.warning("Tahun/Bulan tak terbaca. Cek nomor barisnya.")
                
                if saved_vals:
                    for sv in saved_vals:
                        init_data.append({"Nama Nilai": sv.get("name", ""), "Tahun": sv.get("year", ""), "Bulan": sv.get("month", "")})
                if not init_data:
                    init_data = [{"Nama Nilai": "", "Tahun": years[0] if years else "", "Bulan": months[0] if months else ""}]
                
                ed = st.data_editor(
                    pd.DataFrame(init_data),
                    column_config={
                        "Nama Nilai": st.column_config.TextColumn(required=True,
                            help="Julukan bebas, mis. 'Sales Mei 2026'."),
                        "Tahun": st.column_config.SelectboxColumn(options=years, required=True),
                        "Bulan": st.column_config.SelectboxColumn(options=months, required=True),
                    },
                    num_rows="dynamic", use_container_width=True, key=f"msr_ved_{i}",
                )
                vals = []
                for _, r in ed.dropna().iterrows():
                    if str(r["Nama Nilai"]).strip():
                        vals.append({"name": str(r["Nama Nilai"]).strip(),
                                     "year": r["Tahun"], "month": r["Bulan"]})
            else:
                if saved_vals:
                    for sv in saved_vals:
                        col_src = sv.get("col_lbl", col_labels[0])
                        if col_src in col_map:
                            init_data.append({"Nama Nilai": sv.get("name", ""), "Kolom Sumber": col_src})
                if not init_data:
                    init_data = [{"Nama Nilai": "", "Kolom Sumber": col_labels[0]}]
                
                ed = st.data_editor(
                    pd.DataFrame(init_data),
                    column_config={
                        "Nama Nilai": st.column_config.TextColumn(required=True,
                            help="Julukan bebas, mis. 'Total PO'."),
                        "Kolom Sumber": st.column_config.SelectboxColumn(
                            options=col_labels, required=True),
                    },
                    num_rows="dynamic", use_container_width=True, key=f"msr_ved_{i}",
                )
                vals = []
                # Reconstruct values with col_lbl so we can save it later
                for _, r in ed.dropna().iterrows():
                    if str(r["Nama Nilai"]).strip() and r["Kolom Sumber"] in col_map:
                        vals.append({"name": str(r["Nama Nilai"]).strip(),
                                     "col_idx": col_map[r["Kolom Sumber"]],
                                     "col_lbl": r["Kolom Sumber"]})
            cfg["values"] = vals
            
            # Save UI state variables so we can serialize them when saving profile
            ui_state = {
                "sheet": sheet,
                "mode": mode,
                "b_lbl": b_lbl,
                "a_lbl": a_lbl,
                "use_filter": use_filter,
                "f_lbl": f_lbl,
                "ch_val": ch_val,
            }
            if mode == "pivot":
                ui_state["year_row"] = int(yr_row)
                ui_state["month_row"] = int(mo_row)
                
            source_defs.append({
                "id": sid, "name": name, "bytes": sbytes, "cfg": cfg,
                "value_names": [v["name"] for v in vals],
                "ui_state": ui_state,
            })

    ready_sources = [s for s in source_defs if s["value_names"]]
    if not ready_sources:
        st.warning("Tambahkan minimal satu sumber lengkap dengan nilai yang diambil.")
        st.stop()

    # =================================================================
    # STEP 3: MAPPING + OPTIONS
    # =================================================================
    st.header("③ Pemetaan Nilai → Kolom Target")

    val_opts = {}
    for s in ready_sources:
        for vn in s["value_names"]:
            val_opts[f"{s['name']} · {vn}"] = (s["id"], vn)
    val_opt_list = list(val_opts.keys())

    # Load saved fill mappings from profile
    saved_fills = loaded.get("fill_mappings", {})

    fill_editors = {}
    for sh in sel_sheets:
        st.markdown(f"**Sheet: {sh}**")
        opts = sheet_settings[sh]["opts"]
        # Use saved fill mapping if available
        if sh in saved_fills and saved_fills[sh]:
            init_data = []
            for fm in saved_fills[sh]:
                t_col = fm.get("kolom_target", opts[0])
                i_dari = fm.get("isi_dari", val_opt_list[0])
                # Validate options still exist
                if t_col in opts and i_dari in val_opt_list:
                    init_data.append({"Kolom Target": t_col, "Isi Dari": i_dari})
            if not init_data:
                init_data = [{"Kolom Target": opts[0], "Isi Dari": val_opt_list[0]}]
            init = pd.DataFrame(init_data)
        else:
            init = pd.DataFrame([{"Kolom Target": opts[0], "Isi Dari": val_opt_list[0]}])

        fill_editors[sh] = st.data_editor(
            init,
            column_config={
                "Kolom Target": st.column_config.SelectboxColumn(options=opts, required=True),
                "Isi Dari": st.column_config.SelectboxColumn(options=val_opt_list, required=True),
            },
            num_rows="dynamic", use_container_width=True, key=f"msr_fill_{sh}",
        )

    # Options
    st.markdown("---")
    st.markdown("**⚙️ Opsi**")
    oc1, oc2 = st.columns(2)
    na_marker = oc1.text_input("Penanda TAK ketemu", value=loaded.get("na_marker", "N/A"), key="msr_na")
    empty_marker = oc2.text_input("Penanda KOSONG", value=loaded.get("empty_marker", "-"), key="msr_empty")

    oc3, oc4, oc5 = st.columns(3)
    skip_aggregate = oc3.checkbox("Lewati baris TOTAL/subtotal", value=loaded.get("skip_aggregate", True), key="msr_skipagg")
    skip_nonempty = oc4.checkbox("Jangan timpa sel terisi", value=loaded.get("skip_nonempty", False), key="msr_skipne")
    calc_others = oc5.checkbox("☑️ Hitung 'Others' otomatis", value=loaded.get("calc_others", False), key="msr_calcothers",
                               help="Hitung selisih Grand Total Pivot - total toko yg cocok, tulis ke baris 'Others'.")

    # =================================================================
    # SAVE PROFILE (includes fill mappings now)
    # =================================================================
    if st.button("💾 Simpan Profil Konfigurasi Saat Ini", key="msr_save_btn"):
        pname = st.session_state.get("msr_save_name", "").strip()
        if not pname:
            st.error("Isi nama profil terlebih dahulu.")
        else:
            # Collect fill mappings
            fill_map_data = {}
            for sh in sel_sheets:
                fm_list = []
                for _, r in fill_editors[sh].dropna().iterrows():
                    fm_list.append({
                        "kolom_target": r.get("Kolom Target", ""),
                        "isi_dari": r.get("Isi Dari", ""),
                    })
                fill_map_data[sh] = fm_list

            profile_data = {
                "sel_sheets": sel_sheets,
                "n_src": int(n_src),
                "sheets": {
                    sh: {
                        "header_row": sheet_settings[sh]["header_row"],
                        "data_start_row": sheet_settings[sh]["data_start_row"],
                        "cab_lbl": sheet_settings[sh].get("cab_lbl", ""),
                        "acc_lbl": sheet_settings[sh].get("acc_lbl", ""),
                    }
                    for sh in sel_sheets
                },
                "sources": {
                    str(i): {
                        "name": s.get("name", ""),
                        "data_start_row": s["cfg"].get("data_start_row"),
                        "use_fuzzy": s["cfg"].get("use_fuzzy", False),
                        "sheet": s["ui_state"].get("sheet", ""),
                        "mode": s["ui_state"].get("mode", "direct"),
                        "b_lbl": s["ui_state"].get("b_lbl", ""),
                        "a_lbl": s["ui_state"].get("a_lbl", ""),
                        "use_filter": s["ui_state"].get("use_filter", False),
                        "f_lbl": s["ui_state"].get("f_lbl", ""),
                        "ch_val": s["ui_state"].get("ch_val", ""),
                        "year_row": s["ui_state"].get("year_row", 12),
                        "month_row": s["ui_state"].get("month_row", 13),
                        "values": s["cfg"].get("values", []),
                    }
                    for i, s in enumerate(source_defs)
                },
                "fill_mappings": fill_map_data,
                "na_marker": na_marker,
                "empty_marker": empty_marker,
                "skip_aggregate": skip_aggregate,
                "skip_nonempty": skip_nonempty,
                "calc_others": calc_others,
            }
            save_profile(pname, profile_data)
            st.success(f"✅ Profil '{pname}' tersimpan!")

    # =================================================================
    # STEP 4: PROCESS & PREVIEW
    # =================================================================
    st.header("④ Proses & Preview")

    if st.button("🚀 Proses & Preview Hasil", type="primary", key="msr_run"):
        with st.spinner("Mengekstrak sumber…"):
            sources = {}
            for s in ready_sources:
                try:
                    sources[s["id"]] = msr_extract_source(io.BytesIO(s["bytes"]), s["cfg"])
                except Exception as e:
                    st.error(f"Gagal mengekstrak '{s['name']}': {e}")
                    st.stop()

            sheets_cfg = []
            for sh in sel_sheets:
                labels = sheet_settings[sh]["labels"]
                fills = []
                for _, r in fill_editors[sh].dropna().iterrows():
                    tcol = labels.get(r["Kolom Target"])
                    pick = val_opts.get(r["Isi Dari"])
                    if tcol is None or pick is None:
                        continue
                    fills.append({
                        "target_col": tcol, "source_id": pick[0],
                        "value_name": pick[1], "skip_nonempty": skip_nonempty,
                    })
                if not fills:
                    continue
                sheets_cfg.append({
                    "sheet": sh,
                    "header_row": sheet_settings[sh]["header_row"],
                    "data_start_row": sheet_settings[sh]["data_start_row"],
                    "cabang_col": sheet_settings[sh]["cabang_col"],
                    "account_col": sheet_settings[sh]["account_col"],
                    "fills": fills,
                })

            if not sheets_cfg:
                st.error("Belum ada pemetaan yang valid.")
                st.stop()

            st.session_state["msr_sources"] = sources
            st.session_state["msr_sheets_cfg"] = sheets_cfg
            st.session_state["msr_tgt_bytes"] = tgt_bytes

            preview_path = None
            try:
                with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tin:
                    tin.write(tgt_bytes)
                    preview_path = tin.name

                preview_results = msr_preview_results(
                    preview_path, sheets_cfg, sources,
                    na_marker=na_marker, skip_aggregate=skip_aggregate,
                    calc_others=calc_others,
                )
                st.session_state["msr_preview"] = preview_results
                st.session_state["msr_calc_others"] = calc_others
            finally:
                _cleanup_temp(preview_path)

    # =================================================================
    # DISPLAY PREVIEW RESULTS
    # =================================================================
    if "msr_preview" in st.session_state:
        preview_results = st.session_state["msr_preview"]

        for pr in preview_results:
            st.divider()
            st.subheader(f"📄 {pr['sheet']}")

            stats = pr["stats"]
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Total Baris", stats["data_rows"])
            m2.metric("✅ Cocok", stats["matched"])
            m3.metric("❌ Tidak Cocok", stats["unmatched"])
            m4.metric("⏭️ Dilewati", stats["skipped"])

            if not pr["preview_df"].empty:
                st.dataframe(pr["preview_df"], use_container_width=True)

            # Others debug
            if pr.get("others_debug"):
                st.info("ℹ️ Debug Kalkulasi 'Others' (Berhasil Terhitung):")
                st.dataframe(pd.DataFrame(pr["others_debug"]), use_container_width=True)

            # -------------------------------------------------------
            # INLINE STANDARDIZATION (Page 1 feature)
            # -------------------------------------------------------
            unmatched_accts = pr.get("unmatched_accounts", [])
            if unmatched_accts:
                with st.expander(
                    f"🔧 Standardisasi Akun: {len(unmatched_accts)} akun TIDAK DIKENALI — perbaiki di sini",
                    expanded=True,
                ):
                    st.warning(
                        f"Ada **{len(unmatched_accts)}** nama akun di file Target yang tidak cocok "
                        "dengan database master. Anda bisa menambahkan alias baru langsung di sini."
                    )

                    # Load master for dropdown options
                    from db import load_table, insert_store_alias, invalidate_caches
                    master_acct = load_table("master_account_standard")
                    acct_options = {
                        f"{r['account_id']} — {r['sesuai_nama_sap']} ({r['group_channel']})": int(r['account_id'])
                        for _, r in master_acct.iterrows()
                    }
                    dropdown_opts = ["— Lewati (Jangan simpan) —"] + list(acct_options.keys())

                    with st.form(key=f"msr_std_acct_{pr['sheet']}"):
                        acct_edits = {}
                        for ui, raw_name in enumerate(unmatched_accts[:30]):  # limit 30
                            cA, cB = st.columns([1, 2])
                            with cA:
                                st.markdown(f"`{raw_name}`")
                            with cB:
                                sel = st.selectbox(
                                    "Pilih akun master", dropdown_opts, index=0,
                                    key=f"msr_astd_{pr['sheet']}_{ui}",
                                    label_visibility="collapsed",
                                )
                                acct_edits[raw_name] = sel

                        if st.form_submit_button("💾 Simpan Alias & Re-run", type="primary"):
                            saved = 0
                            for raw_name, sel in acct_edits.items():
                                if sel == dropdown_opts[0]:
                                    continue
                                aid = acct_options.get(sel)
                                if aid and raw_name.strip():
                                    insert_store_alias(raw_name.lower().strip(), aid)
                                    saved += 1
                            if saved:
                                invalidate_caches()
                                st.success(f"💾 {saved} alias baru disimpan! Memproses ulang…")
                                st.session_state.pop("msr_preview", None)
                                st.rerun()

            # -------------------------------------------------------
            # VERIFICATION & CORRECTION (Page 2 feature)
            # -------------------------------------------------------
            if not pr["mapping_df"].empty:
                with st.expander("🕵️ Verifikasi & Koreksi Mapping Account", expanded=False):
                    st.info("Koreksi 'Mapped SAP ID' jika keliru. Tekan Enter, lalu klik Simpan.")
                    mapping_df = pr["mapping_df"]
                    edited_map = st.data_editor(
                        mapping_df,
                        hide_index=True,
                        use_container_width=True,
                        key=f"msr_editor_{pr['sheet']}",
                        column_config={
                            "Target Account": st.column_config.TextColumn(
                                "Target Account (Dari Excel)", disabled=True),
                            "Cabang": st.column_config.TextColumn(
                                "Cabang", disabled=True),
                            "Mapped SAP ID": st.column_config.TextColumn(
                                "Mapped SAP ID (Klik untuk Edit)"),
                        }
                    )
                    diff_mask = edited_map["Mapped SAP ID"] != mapping_df["Mapped SAP ID"]
                    if diff_mask.any():
                        st.warning("⚠️ Ada perubahan mapping yang belum disimpan!")
                        if st.button("💾 Simpan Koreksi & Re-run", key=f"msr_save_{pr['sheet']}", type="primary"):
                            from db import insert_store_alias, invalidate_caches
                            changes = edited_map[diff_mask]
                            for _, row in changes.iterrows():
                                raw_str = str(row["Target Account"]).lower().strip()
                                new_id = str(row["Mapped SAP ID"]).strip()
                                if new_id and new_id != "nan":
                                    insert_store_alias(raw_str, new_id)
                            invalidate_caches()
                            st.session_state.pop("msr_preview", None)
                            st.rerun()

        # =============================================================
        # STEP 5: DOWNLOAD
        # =============================================================
        st.divider()
        st.header("⑤ Download Hasil")
        st.info(
            "💡 Jika preview di atas sudah sesuai, klik tombol di bawah untuk "
            "menulis hasilnya ke dalam salinan file Target (format & warna dipertahankan)."
        )

        if st.button("⬇️ Generate & Download Excel", type="primary", key="msr_download"):
            sources = st.session_state["msr_sources"]
            sheets_cfg = st.session_state["msr_sheets_cfg"]
            tgt_bytes = st.session_state["msr_tgt_bytes"]
            do_others = st.session_state.get("msr_calc_others", False)

            in_path = out_path = None
            try:
                with st.spinner("Menulis ke template Excel…"):
                    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tin:
                        tin.write(tgt_bytes)
                        in_path = tin.name
                    out_path = in_path.replace(".xlsx", "_filled.xlsx")
                    write_stats = msr_fill_template(
                        in_path, out_path, sheets_cfg, sources,
                        na_marker=na_marker, empty_marker=empty_marker,
                        skip_aggregate=skip_aggregate,
                        calc_others=do_others,
                    )
                    with open(out_path, "rb") as fh:
                        out_bytes = fh.read()
            except Exception as e:
                st.error(f"Gagal menulis ke template: {e}")
                st.stop()
            finally:
                _cleanup_temp(in_path)
                _cleanup_temp(out_path)

            st.success("✅ Selesai! Format & kosmetik file target dipertahankan.")

            for sdict in write_stats:
                st.markdown(f"**{sdict['sheet']}**")
                c1, c2, c3, c4 = st.columns(4)
                c1.metric("Baris akun", sdict["data_rows"])
                c2.metric("Sel terisi", sdict["cells_written"])
                c3.metric(f"Sel {na_marker or 'N/A'}", sdict["cells_na"])
                c4.metric(f"Sel {empty_marker or '-'}", sdict["cells_empty"])

            st.download_button(
                "⬇️ Download Excel Hasil",
                data=out_bytes,
                file_name="Hasil_Multi_Source_Reconciler.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )


page_multi_source_reconciler()
