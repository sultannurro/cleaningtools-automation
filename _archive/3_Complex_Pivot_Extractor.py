import streamlit as st
import pandas as pd
from utils import *

def page_complex_pivot_extractor():
    setup_page("Complex Pivot Extractor")
    st.title("🧩 Complex Pivot Extractor")
    st.caption("Extract specific month/year values from multi-level Excel Pivot files into a standard Target template.")

    st.subheader("1. Target File Configuration")
    st.info(
        "ℹ️ Filter MT/GT (channel) sebaiknya dilakukan di Excel sebelum upload, "
        "karena channel umumnya berada di area PivotTable (slicer/filter), bukan kolom data biasa. "
        "Filter Channel opsional di bawah hanya berlaku jika channel benar-benar tersedia sebagai kolom."
    )
    target_df = handle_file_upload("📂 Upload Target Template (Excel)", "cpe_t")
    target_cols = target_df.columns.tolist()
    
    col_t1, col_t2 = st.columns(2)
    target_account_col = col_t1.selectbox("Target Account Column", target_cols, key="cpe_t_acct")
    target_branch_col = col_t2.selectbox("Target Branch Column", target_cols, key="cpe_t_branch")
    
    st.divider()
    st.subheader("2. Source Complex Pivot Configuration")
    
    pivot_uploaded = st.file_uploader("📂 Upload Complex Pivot File (Excel)", type=["xlsx", "xls"], key="cpe_p_upload")
    if not pivot_uploaded:
        st.info("Waiting for Pivot file upload…")
        st.stop()
        
    file_name = pivot_uploaded.name.lower()
    selected_sheet = 0
    if file_name.endswith(".xlsx") or file_name.endswith(".xls"):
        pivot_uploaded.seek(0)
        xl = pd.ExcelFile(pivot_uploaded)
        selected_sheet = st.selectbox("📑 Select Pivot Sheet", xl.sheet_names, key="cpe_p_sheet")
        pivot_uploaded.seek(0)
    
    col_p1, col_p2, col_p3 = st.columns(3)
    year_row = col_p1.number_input("Year Header Row (e.g. 13)", min_value=1, value=13, key="cpe_y_row")
    month_row = col_p2.number_input("Month Header Row (e.g. 14)", min_value=1, value=14, key="cpe_m_row")
    data_row = col_p3.number_input("Data Start Row (e.g. 15)", min_value=1, value=15, key="cpe_d_row")
    
    # Read grid
    pivot_uploaded.seek(0)
    pivot_grid = pd.read_excel(pivot_uploaded, sheet_name=selected_sheet, header=None)
    
    st.markdown("**Pivot Data Preview (Top 20 rows)**")
    st.dataframe(pivot_grid.head(20).astype(str), use_container_width=True)
    
    try:
        years_series = pivot_grid.iloc[year_row - 1].ffill().astype(str).str.strip()
        months_series = pivot_grid.iloc[month_row - 1].astype(str).str.strip()
    except IndexError:
        st.error("Row indices out of bounds. Please check your row numbers.")
        st.stop()
        
    unique_years = [y for y in years_series.unique() if y and str(y).lower() != 'nan']
    unique_months = [m for m in months_series.unique() if m and str(m).lower() != 'nan']
    
    col_p4, col_p5 = st.columns(2)
    pivot_account_col_idx = col_p4.number_input("Column Index for Account/SoldTo (0-indexed, e.g. A=0, B=1)", min_value=0, value=2, key="cpe_p_acct")
    pivot_branch_col_idx = col_p5.number_input("Column Index for Branch (0-indexed, e.g. A=0, B=1)", min_value=0, value=0, key="cpe_p_branch")
    
    st.markdown("**(Optional) Filter**")
    col_f1, col_f2 = st.columns(2)
    pivot_channel_col_idx = col_f1.number_input("Column Index for Channel (-1 if none)", min_value=-1, value=-1, key="cpe_p_chan_idx")
    pivot_channel_val = col_f2.text_input("Filter Channel Value", value="MT", key="cpe_p_chan_val")
    
    st.divider()
    st.subheader("3. Value Extraction Mapping (Multiple)")
    st.markdown("Tambahkan baris di bawah ini untuk memetakan nilai dari Pivot ke Target:")
    
    if "cpe_mapping_data" not in st.session_state:
        st.session_state["cpe_mapping_data"] = [{"Target Column": target_cols[0] if target_cols else "", "Source Year": unique_years[0] if unique_years else "", "Source Month": unique_months[0] if unique_months else ""}]
        
    mapping_df_init = pd.DataFrame(st.session_state["cpe_mapping_data"])
    
    edited_mapping = st.data_editor(
        mapping_df_init,
        column_config={
            "Target Column": st.column_config.SelectboxColumn("Target Column (To Fill)", options=target_cols, required=True),
            "Source Year": st.column_config.SelectboxColumn("Source Year", options=unique_years, required=True),
            "Source Month": st.column_config.SelectboxColumn("Source Month", options=unique_months, required=True)
        },
        num_rows="dynamic",
        use_container_width=True,
        key="cpe_map_editor"
    )
    
    if st.button("🚀 Extract & Reconcile Multiple", type="primary", key="cpe_run"):
        st.session_state["cpe_mapping_data"] = edited_mapping.to_dict("records")
        valid_mappings = edited_mapping.dropna()
        if valid_mappings.empty:
            st.error("Please add at least one mapping row.")
            st.stop()
            
        with st.spinner("Extracting data..."):
            
            # Target Data Prep
            target_df[target_branch_col] = target_df[target_branch_col].ffill()
            target_df[target_account_col] = target_df[target_account_col].ffill()
            
            target_df["branch_id"] = map_branch_to_id(target_df[target_branch_col])
            target_df["account_id"] = map_account_to_id(target_df[target_account_col])
            
            result_df = target_df.copy()
            target_idx = target_df.set_index(["account_id", "branch_id"]).index
            extracted_cols_count = 0
            
            for idx, row in valid_mappings.iterrows():
                target_col = row["Target Column"]
                s_year = row["Source Year"]
                s_month = row["Source Month"]
                
                mask = (years_series == s_year) & (months_series == s_month)
                if not mask.any():
                    st.warning(f"Skipping '{target_col}': Could not find column for Year={s_year}, Month={s_month}.")
                    continue
                    
                value_col_idx = mask.idxmax()
                
                df_pivot_data = pivot_grid.iloc[data_row - 1:].copy()
                
                if pivot_channel_col_idx >= 0:
                    df_pivot_data = df_pivot_data[[pivot_account_col_idx, pivot_branch_col_idx, pivot_channel_col_idx, value_col_idx]].copy()
                    df_pivot_data.columns = ["raw_acct", "raw_branch", "raw_channel", "pivot_val"]
                    if pivot_channel_val:
                        df_pivot_data = df_pivot_data[
                            df_pivot_data["raw_channel"].astype(str).str.strip().str.upper() == pivot_channel_val.strip().upper()
                        ]
                else:
                    df_pivot_data = df_pivot_data[[pivot_account_col_idx, pivot_branch_col_idx, value_col_idx]].copy()
                    df_pivot_data.columns = ["raw_acct", "raw_branch", "pivot_val"]
                
                df_pivot_data["raw_acct"] = df_pivot_data["raw_acct"].ffill()
                df_pivot_data["raw_branch"] = df_pivot_data["raw_branch"].ffill()
                
                df_pivot_data.dropna(subset=["raw_acct"], inplace=True)
                
                df_pivot_data["branch_id"] = map_branch_to_id(df_pivot_data["raw_branch"])
                df_pivot_data["account_id"] = map_account_to_id(df_pivot_data["raw_acct"])
                
                df_pivot_data.dropna(subset=["account_id"], inplace=True)
                df_pivot_data["account_id"] = pd.to_numeric(df_pivot_data["account_id"], errors="coerce")
                
                df_pivot_data["pivot_val"] = pd.to_numeric(df_pivot_data["pivot_val"], errors="coerce")
                df_pivot_clean = df_pivot_data.groupby(["account_id", "branch_id"], as_index=False)["pivot_val"].sum(min_count=1)
                
                df_pivot_clean.set_index(["account_id", "branch_id"], inplace=True)
                mapped_values = target_idx.map(df_pivot_clean["pivot_val"])
                
                if target_col in result_df.columns:
                    mask_notna = mapped_values.notna()
                    result_df.loc[mask_notna, target_col] = mapped_values[mask_notna].values
                else:
                    result_df[target_col] = mapped_values.values
                    
                extracted_cols_count += 1
                
            result_df.drop(columns=["account_id", "branch_id"], inplace=True, errors="ignore")
            


            st.divider()
            st.subheader("📊 Extraction Summary")
            m1, m2 = st.columns(2)
            m1.metric("Target Rows", len(target_df))
            m2.metric("Columns Extracted", extracted_cols_count)
            
            st.subheader("📋 Result Preview")
            st.dataframe(result_df, use_container_width=True)
            
            st.divider()
            download_excel_button(
                result_df, "extracted_multiple.xlsx",
                label="⬇️ Download Extracted Result",
            )

page_complex_pivot_extractor()
