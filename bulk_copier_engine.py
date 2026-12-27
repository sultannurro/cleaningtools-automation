import os
import zipfile
import tempfile
import xlwings as xw

def process_single_pair(source_path, target_path, out_path, src_sheet, tgt_sheet, src_range, tgt_start_cell, app):
    """
    Worker function to process a single pair of files using xlwings.
    """
    src_wb = None
    tgt_wb = None
    try:
        # 1. Read Source
        src_wb = app.books.open(source_path, update_links=False, read_only=True)
        
        # Auto-detect sheet if empty
        actual_src_sheet = src_sheet if src_sheet else src_wb.sheets[0].name
        if actual_src_sheet not in [s.name for s in src_wb.sheets]:
            return {"status": "error", "file": os.path.basename(target_path), "msg": f"Sheet sumber '{actual_src_sheet}' tidak ditemukan."}
        
        src_ws = src_wb.sheets[actual_src_sheet]
        
        # Auto-detect range if empty
        if not src_range or src_range.strip().lower() == "auto":
            source_range_obj = src_ws.used_range
        else:
            source_range_obj = src_ws.range(src_range)
            
        # Read bulk values as 2D list
        data_to_copy = source_range_obj.options(ndim=2).value
        
        if not data_to_copy:
            return {"status": "warning", "file": os.path.basename(target_path), "msg": "Area sumber kosong."}
            
        # Get actual start cell address from the source range (e.g., "$A$1" -> "A1")
        actual_src_start_cell = source_range_obj.address.split(':')[0].replace('$', '')

        # 2. Write to Target
        tgt_wb = app.books.open(target_path, update_links=False)
        
        # Auto-detect target sheet if empty (try matching name, else first sheet)
        actual_tgt_sheet = tgt_sheet if tgt_sheet else actual_src_sheet
        if actual_tgt_sheet not in [s.name for s in tgt_wb.sheets]:
            actual_tgt_sheet = tgt_wb.sheets[0].name # fallback to first sheet
            
        tgt_ws = tgt_wb.sheets[actual_tgt_sheet]
        
        # Auto-detect target start cell if empty
        actual_tgt_start_cell = tgt_start_cell if tgt_start_cell else actual_src_start_cell
        
        # Bulk Write Array 2D
        tgt_ws.range(actual_tgt_start_cell).value = data_to_copy
                
        tgt_wb.save(out_path)
        
        return {"status": "success", "file": os.path.basename(target_path), "msg": "Berhasil."}
        
    except Exception as e:
        return {"status": "error", "file": os.path.basename(target_path), "msg": str(e)}
    finally:
        if src_wb:
            try:
                src_wb.close()
            except:
                pass
        if tgt_wb:
            try:
                tgt_wb.close()
            except:
                pass

def run_bulk_copy(tasks, progress_callback=None):
    """
    Menjalankan proses copy-paste untuk banyak file sekaligus
    menggunakan 1 instance Excel tersembunyi (Sekuensial / Sangat Stabil).
    """
    results = []
    
    # Computation Freeze (Point 2)
    with xw.App(visible=False) as app:
        app.display_alerts = False
        app.screen_updating = False
        app.calculation = 'manual'
        app.api.EnableEvents = False
        app.api.CalculateBeforeSave = False
        
        try:
            total_tasks = len(tasks)
            for idx, t in enumerate(tasks):
                if progress_callback:
                    progress_callback(idx, total_tasks, f"Memproses file {idx+1}/{total_tasks}: {os.path.basename(t['target_path'])}...")
                
                res = process_single_pair(
                    t["source_path"],
                    t["target_path"],
                    t["out_path"],
                    t["src_sheet"],
                    t["tgt_sheet"],
                    t["src_range"],
                    t["tgt_start_cell"],
                    app
                )
                results.append(res)
                
            if progress_callback:
                progress_callback(total_tasks, total_tasks, "Membuat file ZIP hasil...")
                
        finally:
            app.calculation = 'automatic'
            app.screen_updating = True
            app.api.EnableEvents = True
            app.api.CalculateBeforeSave = True
            
    return results

def create_zip_archive(output_dir, zip_filepath):
    """Zips all files in output_dir into zip_filepath."""
    with zipfile.ZipFile(zip_filepath, 'w', zipfile.ZIP_DEFLATED) as zipf:
        for root, dirs, files in os.walk(output_dir):
            for file in files:
                abs_path = os.path.join(root, file)
                rel_path = os.path.relpath(abs_path, output_dir)
                zipf.write(abs_path, arcname=rel_path)

