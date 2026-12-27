import os
import shutil
import tempfile
import streamlit as st
import pandas as pd
from utils import setup_page
from bulk_copier_engine import run_bulk_copy, create_zip_archive

def page_bulk_copier():
    setup_page("Bulk 1-to-1 Copier")
    st.title("📂 Bulk 1-to-1 Copier")
    st.caption(
        "Copy-Paste data mentah dari BANYAK file sumber ke BANYAK file target (Template) sekaligus. "
        "Mempertahankan seluruh rumus, Pivot Table, dan kosmetik pada file target."
    )

    st.header("1. Upload File")
    c1, c2 = st.columns(2)
    with c1:
        st.subheader("📥 File Sumber (Raw Data)")
        src_files = st.file_uploader("Upload banyak file sumber", type=["xlsx"], accept_multiple_files=True, key="src_files")
    with c2:
        st.subheader("📤 File Target (Template Output)")
        tgt_files = st.file_uploader("Upload banyak file target", type=["xlsx", "xlsm"], accept_multiple_files=True, key="tgt_files")

    if not src_files or not tgt_files:
        st.info("Silakan upload minimal 1 file sumber dan 1 file target untuk mulai.")
        st.stop()

    if len(src_files) != len(tgt_files):
        st.warning(f"⚠️ Jumlah file tidak sama! Sumber: {len(src_files)} file, Target: {len(tgt_files)} file. Beberapa file mungkin tidak memiliki pasangan.")

    st.header("2. Pemasangan File (File Matching)")
    st.write("Aplikasi telah mencoba memasangkan file sumber dan target berdasarkan urutan abjad. Silakan koreksi jika ada yang salah.")
    
    # Sort files alphabetically to auto-match
    src_sorted = sorted(src_files, key=lambda x: x.name)
    tgt_sorted = sorted(tgt_files, key=lambda x: x.name)
    
    tgt_names = [f.name for f in tgt_sorted]
    
    pairs = []
    with st.expander("Tabel Pemasangan File", expanded=True):
        for i, src_file in enumerate(src_sorted):
            col_a, col_b = st.columns([1, 1])
            with col_a:
                st.markdown(f"**Sumber:** `{src_file.name}`")
            with col_b:
                # Default to the same index if available, else first target
                default_idx = i if i < len(tgt_names) else 0
                selected_tgt_name = st.selectbox(
                    f"Pasangkan dengan:", 
                    options=tgt_names, 
                    index=default_idx, 
                    key=f"match_{i}",
                    label_visibility="collapsed"
                )
                
                # Find the actual target file object
                matched_tgt_file = next((f for f in tgt_sorted if f.name == selected_tgt_name), None)
                pairs.append({
                    "src": src_file,
                    "tgt": matched_tgt_file
                })

    st.header("3. Pengaturan Area Copy-Paste")
    st.info("Pengaturan ini akan diterapkan ke **SEMUA** pasangan file di atas.")
    
    sc1, sc2 = st.columns(2)
    src_sheet = sc1.text_input("Nama Sheet SUMBER (Kosongkan = Sheet Pertama)", value="", placeholder="Otomatis", help="Ketik nama sheet secara spesifik, atau biarkan kosong agar aplikasi mengambil sheet pertama.")
    tgt_sheet = sc2.text_input("Nama Sheet TARGET (Kosongkan = Samakan dgn Sumber)", value="", placeholder="Otomatis", help="Ketik nama sheet target, atau biarkan kosong agar otomatis menyamakan dengan sumber.")
    
    sc3, sc4 = st.columns(2)
    src_range = sc3.text_input("Area yang di-copy (Kosongkan = Auto Detect)", value="", placeholder="Auto (Seluruh area yang ada data)", help="Kosongkan untuk otomatis mendeteksi blok data, ATAU isi manual contoh: A1:Z1000")
    tgt_start_cell = sc4.text_input("Mulai paste di sel (Kosongkan = Samakan dgn Sumber)", value="", placeholder="Otomatis", help="Kosongkan agar letak paste sama persis dengan posisi awal di Sumber, ATAU isi manual contoh: A2")

    st.header("4. Eksekusi")
    if st.button("🚀 Mulai Proses Bulk Copy", type="primary", use_container_width=True):
            
        with st.spinner(f"Memproses {len(pairs)} file (menggunakan Engine C++ Excel)..."):
            # Create a master temp directory
            temp_dir = tempfile.mkdtemp()
            src_dir = os.path.join(temp_dir, "sources")
            tgt_dir = os.path.join(temp_dir, "targets")
            out_dir = os.path.join(temp_dir, "outputs")
            os.makedirs(src_dir, exist_ok=True)
            os.makedirs(tgt_dir, exist_ok=True)
            os.makedirs(out_dir, exist_ok=True)
            
            try:
                tasks = []
                # Write all uploaded bytes to disk
                for idx, p in enumerate(pairs):
                    s_path = os.path.join(src_dir, f"SRC_{idx}_{p['src'].name}")
                    t_path = os.path.join(tgt_dir, f"TGT_{idx}_{p['tgt'].name}")
                    o_path = os.path.join(out_dir, p['tgt'].name) # Keep original target name for output
                    
                    with open(s_path, "wb") as f:
                        f.write(p["src"].getvalue())
                    with open(t_path, "wb") as f:
                        f.write(p["tgt"].getvalue())
                        
                    tasks.append({
                        "source_path": s_path,
                        "target_path": t_path,
                        "out_path": o_path,
                        "src_sheet": src_sheet,
                        "tgt_sheet": tgt_sheet,
                        "src_range": src_range,
                        "tgt_start_cell": tgt_start_cell
                    })
                    
                # Setup progress bar
                progress_bar = st.progress(0)
                status_text = st.empty()
                
                def update_progress(current, total, msg):
                    progress = int((current / total) * 100) if total > 0 else 100
                    progress_bar.progress(progress)
                    status_text.text(msg)
                    
                # Run engine with progress callback
                results = run_bulk_copy(tasks, progress_callback=update_progress)
                
                # Show results
                status_text.empty()
                progress_bar.empty()
                st.session_state["bulk_copier_results"] = results
                
                success_count = sum(1 for r in results if r["status"] == "success")
                if success_count > 0:
                    zip_path = os.path.join(temp_dir, "Hasil_Bulk_Copy.zip")
                    create_zip_archive(out_dir, zip_path)
                    
                    with open(zip_path, "rb") as f:
                        st.session_state["bulk_copier_zip_bytes"] = f.read()
            finally:
                # Point 4: Storage leak patch - destroy temp dir immediately
                try:
                    shutil.rmtree(temp_dir)
                except:
                    pass

    # Point 5: UI Lifecycle Fix - Display results and download button from session state
    if "bulk_copier_results" in st.session_state:
        st.subheader("Laporan Eksekusi")
        res_df = pd.DataFrame(st.session_state["bulk_copier_results"])
        
        success_count = len(res_df[res_df["status"] == "success"])
        error_count = len(res_df[res_df["status"] == "error"])
        
        if error_count == 0:
            st.success(f"✅ Semua {success_count} file berhasil diproses tanpa error!")
        else:
            st.warning(f"⚠️ Berhasil: {success_count}, Error: {error_count}")
            
        st.dataframe(res_df[["file", "status", "msg"]], use_container_width=True)
        
        if "bulk_copier_zip_bytes" in st.session_state:
            st.download_button(
                label="⬇️ Download Semua File Hasil (ZIP)",
                data=st.session_state["bulk_copier_zip_bytes"],
                file_name="Hasil_Bulk_Copy.zip",
                mime="application/zip",
                type="primary",
                use_container_width=True
            )
            
page_bulk_copier()
