import streamlit as st
from utils import setup_page

setup_page("Data Cleaning Tools")

pages = st.navigation([
    st.Page("_pages/1_Data_Standardization.py", title="Data Standardization", icon="🔄"),
    st.Page("_pages/2_Data_Reconciliation.py", title="Data Reconciliation", icon="📊"),
])
pages.run()
