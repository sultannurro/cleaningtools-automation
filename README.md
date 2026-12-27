# 🧹 Data Cleaning & Entity Resolution Suite

Aplikasi **Data Cleaning Tools** adalah solusi berbasis *Streamlit* yang dirancang khusus untuk mengotomatisasi pembersihan data, standardisasi entitas (Akun/Produk), rekonsiliasi data kompleks, hingga manipulasi dan penyuntikan data tingkat lanjut langsung ke dalam template file Excel (OpenXML) secara presisi.

Aplikasi ini menggunakan antarmuka interaktif yang mudah digunakan, dengan *backend* SQLite (`master_data.db`) sebagai *single source of truth* dan sistem pencocokan *Fuzzy String Matching* untuk memetakan data kotor ke data *Master*.

## ✨ Fitur & Modul Utama

Aplikasi ini memiliki 7 modul utama yang dapat diakses melalui menu navigasi di sebelah kiri:

1. **Data Standardization**
   Memetakan dan menstandardisasi nama akun (distributor/toko) maupun produk kotor ke data Master / sistem SAP secara otomatis menggunakan sistem pencocokan *Exact* dan *Fuzzy Matching*.
2. **Data Reconciliation**
   Membandingkan data Target operasional versus Pivot penjualan (mendukung satu atau multi-sheet).
3. **Complex Pivot Extractor**
   Mengekstrak data dari format grid tabel Pivot yang rumit (contoh: ekstraksi bulan/tahun yang digabung).
4. **Universal Reconciler**
   Modul rekonsiliasi serbaguna yang mendukung penggabungan (aggregasi) data dengan kunci komposit (*composite key*).
5. **Excel Merger**
   Menggabungkan banyak file Excel sekaligus menggunakan metode *Stacking* (baris ke bawah) atau *Join by Key* (relasional).
6. **Multi-Source Reconciler**
   Fitur paling mutakhir yang mampu menggabungkan *N* sumber file Excel (kolom langsung + sel pivot bersarang) dan **menyuntikkannya secara langsung** ke *template* Excel target. Format visual dan rumus *template* tetap dipertahankan 100%.
7. **Keyword Dictionary**
   Antarmuka manajemen data master untuk mengelola referensi alias akun dan produk secara terpusat.

## 🏗️ Teknologi & Arsitektur Inti

*   **UI Framework:** [Streamlit](https://streamlit.io/)
*   **Data Processing:** Pandas, NumPy, RapidFuzz (Fuzzy Matching)
*   **Database Engine:** SQLite (lokal `master_data.db`)
*   **Excel DOM Injector:** Modul khusus yang dibangun di atas `xml.etree.ElementTree` untuk membongkar Zip OpenXML dan menyisipkan data pada *template* Excel tanpa merusak format aslinya (Bebas dari *corrupt file error* yang umumnya menimpa *writer* standar).

## 🚀 Cara Instalasi & Menjalankan

1. **Persiapan Environtment**
   Pastikan Anda telah menginstal Python 3.8+ dan library yang dibutuhkan.
   ```bash
   pip install -r requirements.txt
   ```
   *(Pastikan paket seperti `streamlit`, `pandas`, `openpyxl`, `thefuzz` atau `rapidfuzz` sudah terinstal)*

2. **Inisialisasi Database**
   Sistem membutuhkan tabel Master untuk berjalan. Jalankan skrip inisiasi untuk membentuk `master_data.db`.
   ```bash
   python init_db.py
   ```

3. **Menjalankan Aplikasi**
   Setelah siap, eksekusi perintah Streamlit untuk meluncurkan antarmuka web:
   ```bash
   streamlit run app.py
   ```
   Aplikasi akan terbuka secara otomatis di *browser* Anda pada alamat `http://localhost:8501`.

## 💡 Tips Penggunaan
*   Jika menggunakan data dari format *PivotTable* yang diekspor, **disarankan untuk melakukan filter MT/GT di dalam Excel** (menggunakan *slicer*) terlebih dahulu sebelum diunggah ke aplikasi untuk mengurangi beban dimensi.
*   Pada modul *Multi-Source Reconciler*, Anda bisa dengan tenang menggunakan format laporan perusahaan apa pun sebagai *template*. Aplikasi ini membaca XML secara struktural tanpa mengubah desainnya.

---
*Dibuat untuk mempercepat alur kerja harian rekonsiliasi Excel dan data analitik.*
