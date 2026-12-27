import streamlit as st
import pandas as pd
from utils import *

# ---------------------------------------------------------------------------
# PAGE 7: EXCEL MERGER
#
# Gabungkan banyak file Excel/CSV sekaligus dengan dua mode:
#   1. STACK (append / union) -> tumpuk baris dari semua file menjadi satu
#      tabel panjang. Cocok untuk menggabungkan file per-bulan / per-cabang
#      yang strukturnya sama.
#   2. JOIN (merge by key)    -> gabungkan kolom antar file berdasarkan key
#      (mirip VLOOKUP antar file), file pertama jadi acuan.
# ---------------------------------------------------------------------------


def _list_sheets(file):
    """Return sheet names for Excel, or None for CSV."""
    name = file.name.lower()
    if name.endswith(".csv"):
        return None
    try:
        file.seek(0)
    except Exception:
        pass
    return pd.ExcelFile(file).sheet_names


def _read_one(file, sheet, header_row):
    """Read a single uploaded file into a DataFrame."""
    try:
        file.seek(0)
    except Exception:
        pass
    name = file.name.lower()
    if name.endswith(".csv"):
        return pd.read_csv(file, header=header_row - 1, sep=None, engine="python")
    return pd.read_excel(file, sheet_name=sheet, header=header_row - 1)


def page_excel_merger():
    setup_page("Excel Merger")
    st.title("📑 Excel Merger")
    st.caption(
        "Gabungkan beberapa file Excel/CSV sekaligus — tumpuk baris (Stack) "
        "atau gabung kolom berdasarkan key (Join)."
    )

    files = st.file_uploader(
        "📂 Upload beberapa file (Excel/CSV) — bisa pilih banyak sekaligus",
        type=["xlsx", "xls", "csv"],
        accept_multiple_files=True,
        key="merge_files",
    )

    if not files:
        st.info("Upload minimal 2 file untuk digabungkan.")
        st.stop()
    if len(files) < 2:
        st.warning("Upload minimal 2 file agar bisa digabungkan.")
        st.stop()

    # --- Per-file configuration (sheet + header row) ---
    st.divider()
    st.subheader("⚙️ 1. Konfigurasi per File")

    same_header = st.checkbox(
        "Header row sama untuk semua file", value=True, key="merge_same_header"
    )
    global_header = 1
    if same_header:
        global_header = st.number_input(
            "Header Row (berlaku untuk semua file, 1-indexed)",
            min_value=1, value=1, key="merge_global_header",
        )

    file_cfgs = []
    for i, f in enumerate(files):
        with st.expander(f"📄 {f.name}", expanded=(len(files) <= 3)):
            sheets = _list_sheets(f)
            if sheets is None:
                sheet = None
                st.caption("File CSV — tidak ada sheet.")
            else:
                sheet = st.selectbox(
                    "Sheet", sheets, key=f"merge_sheet_{i}"
                )
            if same_header:
                header_row = global_header
            else:
                header_row = st.number_input(
                    "Header Row (1-indexed)", min_value=1, value=1,
                    key=f"merge_header_{i}",
                )
            file_cfgs.append({"file": f, "sheet": sheet, "header": header_row})

    # --- Read all files ---
    
    dfs = [None] * len(file_cfgs)
    read_errors = []
    
    def _read_cfg(idx, cfg):
        try:
            df = _read_one(cfg["file"], cfg["sheet"], cfg["header"])
            df.columns = [str(c).strip() for c in df.columns]
            return idx, df, None
        except Exception as exc:
            return idx, None, f"{cfg['file'].name}: {exc}"

    with st.spinner("Membaca file Excel secara paralel (Multicore)..."):
        from concurrent.futures import ThreadPoolExecutor, as_completed
        with ThreadPoolExecutor() as executor:
            futures = [executor.submit(_read_cfg, i, cfg) for i, cfg in enumerate(file_cfgs)]
            for future in as_completed(futures):
                idx, df, err = future.result()
                if err:
                    read_errors.append(err)
                else:
                    dfs[idx] = df


    if read_errors:
        st.error("Gagal membaca beberapa file:\n\n- " + "\n- ".join(read_errors))
        st.stop()

    # Column overview
    with st.expander("🔎 Lihat kolom tiap file", expanded=False):
        for cfg, df in zip(file_cfgs, dfs):
            st.markdown(f"**{cfg['file'].name}** — {len(df)} baris, {len(df.columns)} kolom")
            st.caption(", ".join(df.columns.tolist()))

    common_cols = set(dfs[0].columns)
    for df in dfs[1:]:
        common_cols &= set(df.columns)
    common_cols = [c for c in dfs[0].columns if c in common_cols]

    all_cols_union = []
    for df in dfs:
        for c in df.columns:
            if c not in all_cols_union:
                all_cols_union.append(c)

    # --- Merge mode ---
    st.divider()
    st.subheader("🧩 2. Mode Penggabungan")
    mode = st.radio(
        "Pilih mode",
        ["Stack (tumpuk baris / append)", "Join (gabung kolom by key)"],
        key="merge_mode",
        horizontal=True,
    )

    if mode.startswith("Stack"):
        st.markdown(
            "Menumpuk semua baris dari semua file menjadi satu tabel panjang. "
            "Kolom diselaraskan berdasarkan **nama kolom**."
        )
        col_s1, col_s2 = st.columns(2)
        with col_s1:
            add_source = st.checkbox(
                "Tambah kolom asal file (Source File)", value=True, key="merge_add_src"
            )
            drop_dup = st.checkbox(
                "Hapus baris duplikat", value=False, key="merge_drop_dup"
            )
        with col_s2:
            col_strategy = st.radio(
                "Kolom yang dipakai",
                ["Semua kolom (outer)", "Hanya kolom yang sama di semua file (inner)"],
                key="merge_col_strategy",
            )
        if col_strategy.startswith("Hanya") and not common_cols:
            st.warning("Tidak ada kolom yang sama di semua file untuk mode inner.")

        if st.button("🚀 Gabungkan (Stack)", type="primary", key="merge_run_stack"):
            parts = []
            for cfg, df in zip(file_cfgs, dfs):
                d = df.copy()
                if add_source:
                    d.insert(0, "Source File", cfg["file"].name)
                parts.append(d)
            join_type = "outer" if col_strategy.startswith("Semua") else "inner"
            result = pd.concat(parts, ignore_index=True, join=join_type)
            if drop_dup:
                before = len(result)
                result = result.drop_duplicates().reset_index(drop=True)
                st.caption(f"Dihapus {before - len(result)} baris duplikat.")
            _show_result(result, dfs)

    else:  # JOIN
        st.markdown(
            "Menggabungkan kolom antar file berdasarkan **key**. File pertama "
            "menjadi acuan; file berikutnya ditempelkan berdasarkan key yang cocok."
        )
        if not common_cols:
            st.error(
                "Tidak ada kolom dengan nama yang sama di semua file, "
                "sehingga tidak ada kandidat key untuk Join. "
                "Pastikan kolom key punya nama identik di semua file."
            )
            st.stop()

        keys = st.multiselect(
            "Key columns (harus ada di semua file)", common_cols, key="merge_keys"
        )
        col_j1, col_j2 = st.columns(2)
        with col_j1:
            how = st.selectbox(
                "Join type", ["outer", "left", "inner"], index=0, key="merge_how",
                help="outer = semua baris dari semua file; left = ikuti file pertama; inner = hanya yang cocok di semua",
            )
        with col_j2:
            normalize_keys = st.checkbox(
                "Samakan key (trim + huruf kecil)", value=True, key="merge_norm_keys",
                help="Disarankan agar 'PT ABC ' dan 'pt abc' tetap dianggap sama. Nilai key akan tampil dalam huruf kecil.",
            )

        if st.button("🚀 Gabungkan (Join)", type="primary", key="merge_run_join"):
            if not keys:
                st.error("Pilih minimal satu key column.")
                st.stop()

            work = [df.copy() for df in dfs]
            if normalize_keys:
                for df in work:
                    for k in keys:
                        df[k] = df[k].astype(str).str.strip().str.lower()

            base = work[0]
            for i, df in enumerate(work[1:], start=1):
                suffix = "__" + file_cfgs[i]["file"].name.rsplit(".", 1)[0][:15]
                base = base.merge(df, on=keys, how=how, suffixes=("", suffix))
            _show_result(base, dfs)


def _show_result(result, source_dfs):
    st.divider()
    st.subheader("📊 Hasil Penggabungan")
    m1, m2, m3 = st.columns(3)
    m1.metric("Jumlah File", len(source_dfs))
    m2.metric("Total Baris Hasil", len(result))
    m3.metric("Total Kolom Hasil", len(result.columns))

    st.subheader("📋 Preview")
    st.dataframe(result, use_container_width=True)

    st.divider()
    download_excel_button(
        result, "merged_output.xlsx",
        label="⬇️ Download Hasil Gabungan",
    )


page_excel_merger()
