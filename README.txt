CleaningTools — Data Cleaning & Reconciliation (Streamlit)
==========================================================

STRUKTUR FOLDER
---------------
CleaningTools/
├── app.py                  (entry point Streamlit)
├── utils.py                (fungsi bersama: matching, caching, alias, dll)
├── normalization.py        (sumber tunggal normalisasi produk -> SAP)
├── init_db.py              (membangun master_data.db dari folder data/)
├── requirements.txt        (daftar dependency Python)
├── master_data.db          (DIHASILKAN oleh init_db.py — jangan diedit manual)
├── data/
│   ├── master/             (master_data_account.csv, Master_Data_Product.csv, master_data_branch.csv)
│   └── alias/              (store_alias_lookup.csv, product_alias_lookup.csv, branch_alias_lookup.csv)
└── pages/
    ├── 1_Full_Pipeline.py
    ├── 2_Account_Standardization.py
    ├── 3_Product_Standardization.py
    ├── 4_Data_Reconciliation.py
    ├── 5_Complex_Pivot_Extractor.py
    ├── 6_Universal_Reconciler.py
    ├── 7_Excel_Merger.py
    └── 8_Multi_Source_Reconciler.py

PENTING: normalization.py WAJIB berada di ROOT (sejajar utils.py & init_db.py),
BUKAN di dalam folder pages/.

CARA MENJALANKAN
----------------
1. (Opsional) buat virtual environment.
2. Install dependency:
     pip install -r requirements.txt
   (atau manual: pip install streamlit pandas openpyxl xlsxwriter)
3. Bangun database (SEKALI saja saat pertama / setelah ganti skema):
     python init_db.py --reset
   Untuk refresh master tanpa menghapus alias buatan user (non-destruktif):
     python init_db.py
4. Jalankan aplikasi:
     streamlit run app.py

RINGKASAN HALAMAN
-----------------
1. Full Pipeline           — pipeline standardisasi end-to-end.
2. Account Standardization — petakan nama distributor/akun -> account_id (simpan alias).
3. Product Standardization — petakan nama produk -> SAP code (simpan alias).
4. Data Reconciliation     — lookup nilai Pivot ke Target via account_id + branch_id
                             (agregasi sebelum join; anti row-explosion). Bisa proses
                             1 sheet ATAU banyak sheet target sekaligus (mis. EAST &
                             WEST); tiap sheet punya deteksi header + pemetaan kolom
                             sendiri; output 1 Excel berisi 1 sheet hasil per target.
5. Complex Pivot Extractor — ekstrak nilai bulan/periode dari pivot multi-level.
6. Universal Reconciler    — reconciler serbaguna: key komposit + standardisasi
                             per-kolom (NONE/BRANCH/ACCOUNT/PRODUCT) + agregasi.
7. Excel Merger            — gabungkan banyak file: Stack (tumpuk baris) atau
                             Join (gabung kolom by key).
8. Multi-Source Reconciler — gabungkan BEBERAPA sumber ke SATU target sekaligus.
                             Tiap sumber punya mode ekstraksi sendiri: "Kolom
                             langsung" (ala Reconciliation) atau "Sel pivot
                             Tahun+Bulan" (ala Complex Pivot). Cocokkan per Cabang +
                             Account (standardisasi -> account_id/branch_id, agregasi
                             sebelum join). Hasil DITULIS ke salinan file target,
                             sehingga FORMAT & KOSMETIK target dipertahankan persis.

(Catatan: halaman "Multi-Sheet Reconciliation" lama kini sudah DISATUKAN ke dalam
 halaman 4 Data Reconciliation — pilih 1 atau banyak sheet di sana.)

CATATAN
-------
- Filter MT/GT lakukan di Excel (slicer PivotTable) SEBELUM upload.
- Alias yang disimpan lewat halaman 2 & 3 bertanda source='user' dan TIDAK akan
  terhapus saat menjalankan `python init_db.py` (tanpa --reset).
- `python init_db.py --reset` akan MENGHAPUS dan membangun ulang master_data.db.
- Master produk menyimpan tiga ukuran terpisah: kg/pcs, kg/Carton, pcs/carton
  (BUKAN satu kolom "pack size"). Ketiganya ikut pada hasil standardisasi produk.
- Halaman 2 & 3: tombol "Simpan semua match fuzzy sebagai alias" untuk
  mempromosikan hasil fuzzy jadi alias permanen (exact match di lain waktu).
- Kolom identitas "Account / Distributor" TIDAK lagi ikut terbuang otomatis.
