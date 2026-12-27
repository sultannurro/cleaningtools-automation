import streamlit as st
import pandas as pd
import os
from utils import ALIAS_DIR, load_table, setup_page

KEYWORD_CSV_PATH = os.path.join(ALIAS_DIR, "account_keyword_lookup.csv")

def load_keywords():
    try:
        return pd.read_csv(KEYWORD_CSV_PATH)
    except FileNotFoundError:
        return pd.DataFrame(columns=["keyword", "account_id", "description"])

def save_keywords(df):
    df.to_csv(KEYWORD_CSV_PATH, index=False)

def page_keyword_dictionary():
    setup_page("Keyword Dictionary")
    st.title("📖 Keyword Dictionary")
    st.caption("Kelola aturan 'Smart Keyword' untuk memetakan nama toko secara otomatis. (Misal: Semua toko yang mengandung kata 'Pepito' langsung masuk OTHERS).")

    df = load_keywords()
    
    # Load master accounts for the dropdown
    master_accounts = load_table("master_account_standard")
    account_options = ["— Pilih Master Account —"] + master_accounts.apply(
        lambda r: f"{r['account_id']} | {r['sesuai_nama_sap']}", axis=1
    ).tolist()

    # --- ADD NEW KEYWORD ---
    with st.expander("➕ Tambah Aturan Keyword Baru", expanded=True):
        with st.form("add_keyword_form", clear_on_submit=True):
            col1, col2 = st.columns(2)
            with col1:
                new_kw = st.text_input("Kata Kunci (Keyword)", help="Contoh: pepito, clandys, idm")
            with col2:
                new_acct = st.selectbox("Arahkan ke Account (Master)", account_options)
            
            new_desc = st.text_input("Keterangan (Opsional)", help="Contoh: Semua toko pepito lempar ke OTHERS")
            
            submit_btn = st.form_submit_button("Tambah Aturan")
            if submit_btn:
                if not new_kw.strip():
                    st.error("Kata kunci tidak boleh kosong!")
                elif new_acct == "— Pilih Master Account —":
                    st.error("Silakan pilih Master Account tujuan!")
                else:
                    acct_id = new_acct.split(" | ")[0]
                    acct_desc = new_acct.split(" | ")[1]
                    
                    # Cek duplikat
                    if new_kw.strip().lower() in df["keyword"].str.lower().values:
                        st.error(f"Keyword '{new_kw}' sudah ada di kamus!")
                    else:
                        new_row = {
                            "keyword": new_kw.strip().lower(),
                            "account_id": int(acct_id),
                            "description": new_desc.strip() if new_desc.strip() else acct_desc
                        }
                        df = pd.concat([df, pd.DataFrame([new_row])], ignore_index=True)
                        save_keywords(df)
                        from utils import load_account_keywords
                        load_account_keywords.clear()
                        st.success(f"Berhasil menambahkan aturan untuk '{new_kw}'!")
                        st.rerun()

    st.divider()

    # --- VIEW & DELETE KEYWORDS ---
    st.subheader("📚 Daftar Aturan Saat Ini")
    
    if df.empty:
        st.info("Belum ada aturan keyword yang terdaftar.")
    else:
        # Merge with master data to show friendly names
        df_display = df.copy()
        
        # Prepare a map for nice names
        acct_map = dict(zip(master_accounts["account_id"], master_accounts["sesuai_nama_sap"]))
        df_display["Target Account"] = df_display["account_id"].map(acct_map)
        
        # Display as a dataframe
        st.dataframe(
            df_display[["keyword", "account_id", "Target Account", "description"]],
            use_container_width=True,
            hide_index=True
        )
        
        # DELETE Keyword
        with st.expander("🗑️ Hapus Aturan Keyword"):
            del_kw = st.selectbox("Pilih keyword yang ingin dihapus:", ["— Pilih Keyword —"] + df["keyword"].tolist())
            if st.button("Hapus Keyword", type="secondary"):
                if del_kw != "— Pilih Keyword —":
                    df = df[df["keyword"] != del_kw]
                    save_keywords(df)
                    from utils import load_account_keywords
                    load_account_keywords.clear()
                    st.success(f"Keyword '{del_kw}' berhasil dihapus!")
                    st.rerun()

if __name__ == "__main__":
    page_keyword_dictionary()
