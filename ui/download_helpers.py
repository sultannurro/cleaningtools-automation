"""
ui/download_helpers.py — Excel download button helpers.

Provides standardized download buttons for DataFrames as formatted Excel files:
  - Single-sheet download with Table formatting
  - Multi-sheet download
  - Template-preserving download (writes into a copy of the original workbook)
"""

import io
import re
import zipfile
import pandas as pd
import streamlit as st
import xml.etree.ElementTree as ET
from openpyxl.utils import get_column_letter as col_letter

ET.register_namespace('', 'http://schemas.openxmlformats.org/spreadsheetml/2006/main')
ET.register_namespace('r', 'http://schemas.openxmlformats.org/officeDocument/2006/relationships')
ET.register_namespace('mc', 'http://schemas.openxmlformats.org/markup-compatibility/2006')
ET.register_namespace('x14ac', 'http://schemas.microsoft.com/office/spreadsheetml/2009/9/ac')
ET.register_namespace('xr', 'http://schemas.microsoft.com/office/spreadsheetml/2014/revision')
ET.register_namespace('xr2', 'http://schemas.microsoft.com/office/spreadsheetml/2015/02/main')
ET.register_namespace('xr3', 'http://schemas.microsoft.com/office/spreadsheetml/2016/revision3')
NS = {'main': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}



def download_excel_button(df: pd.DataFrame, filename: str,
                          label: str = "⬇️ Download Standardized Excel"):
    """Render a download button for a DataFrame as Excel formatted as a Table."""
    from openpyxl.worksheet.table import Table, TableStyleInfo
    from openpyxl.utils import get_column_letter

    # Ensure all column names are strings and unique
    df_out = df.copy()
    df_out.columns = df_out.columns.astype(str)
    cols = pd.Series(df_out.columns)
    for dup in cols[cols.duplicated()].unique():
        cols[cols[cols == dup].index.values.tolist()] = [f"{dup}_{i}" if i != 0 else dup for i in range(sum(cols == dup))]
    df_out.columns = cols

    excel_buffer = io.BytesIO()
    with pd.ExcelWriter(excel_buffer, engine="openpyxl") as writer:
        df_out.to_excel(writer, index=False, sheet_name="Data")

        worksheet = writer.sheets["Data"]
        max_row = max(df_out.shape[0] + 1, 2)
        max_col = max(df_out.shape[1], 1)
        ref = f"A1:{get_column_letter(max_col)}{max_row}"

        tab = Table(displayName="DataTable", ref=ref)
        style = TableStyleInfo(name="TableStyleMedium9", showRowStripes=True)
        tab.tableStyleInfo = style
        worksheet.add_table(tab)

        for i, col in enumerate(df_out.columns):
            max_len = max((df_out[col].astype(str).map(len).max() if not df_out.empty else 0), len(col)) + 2
            worksheet.column_dimensions[get_column_letter(i+1)].width = min(max_len, 40)

    excel_bytes = excel_buffer.getvalue()
    st.download_button(
        label=label,
        data=excel_bytes,
        file_name=filename,
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def build_template_excel_bytes(original_bytes, dict_df_result, dict_new_cols,
                               dict_header_rows, dict_overwrite_cols=None):
    """Pure Python (no Streamlit calls). Injects reconciliation data into a copy
    of the original Excel workbook without re-parsing all formulas (uses zipfile +
    targeted XML edits for speed). Returns (bytes, error_str)."""
    import zipfile
    import re

    # --- helper: convert column number to Excel letter ---
    def col_letter(n):
        result = ""
        while n > 0:
            n, rem = divmod(n - 1, 26)
            result = chr(65 + rem) + result
        return result

    # --- helper: convert Excel cell ref "B3" → (row, col) int tuple ---
    _cell_pat = re.compile(r"([A-Z]+)(\d+)")
    def cell_ref_to_rc(ref):
        m = _cell_pat.match(ref.upper())
        if not m:
            return None, None
        col = sum((ord(c) - 64) * 26**i for i, c in enumerate(reversed(m.group(1))))
        return int(m.group(2)), col

    # --- helper: build a minimal <row> XML fragment for new data cells ---
    def _escape(v):
        if v is None:
            return ""
        s = str(v)
        return (s.replace("&", "&amp;").replace("<", "&lt;")
                  .replace(">", "&gt;").replace('"', "&quot;"))

    def build_cell_xml(row_idx, col_idx, value):
        ref = f"{col_letter(col_idx)}{row_idx}"
        if value is None:
            return ""  # skip empty cells entirely
        # Try number (no t= attribute needed for numbers in OOXML)
        try:
            fval = float(value)
            if fval == int(fval) and not isinstance(value, float):
                return f'<c r="{ref}"><v>{int(fval)}</v></c>'
            return f'<c r="{ref}"><v>{fval}</v></c>'
        except (TypeError, ValueError):
            return f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{_escape(str(value))}</t></is></c>'

    try:
        in_buf = io.BytesIO(original_bytes)
        out_buf = io.BytesIO()

        with zipfile.ZipFile(in_buf, "r") as zin, \
             zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:

            # Load shared strings if available
            shared_strings = []
            if "xl/sharedStrings.xml" in zin.namelist():
                import xml.etree.ElementTree as ET
                sst_xml = zin.read("xl/sharedStrings.xml")
                root = ET.fromstring(sst_xml)
                ns = {'ns': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
                for si in root.findall('ns:si', ns):
                    text = "".join(node.text for node in si.iter(f"{{{ns['ns']}}}t") if node.text)
                    shared_strings.append(text)

            # Build a map: sheet name → xl/worksheets/sheetN.xml path
            # Read workbook.xml to get sheet→rId map, then rels to get targets
            wb_xml = zin.read("xl/workbook.xml").decode("utf-8")
            rels_xml = zin.read("xl/_rels/workbook.xml.rels").decode("utf-8")

            sheet_name_to_path = {}
            # Parse sheet names and rIds from workbook.xml
            # Use a flexible regex that captures name and r:id regardless of order
            for m in re.finditer(r'<sheet\b([^>]*)>', wb_xml):
                attrs = m.group(1)
                name_m = re.search(r'name="([^"]*)"', attrs)
                rid_m = re.search(r'r:id="([^"]*)"', attrs)
                if not name_m or not rid_m:
                    continue
                sname, rid = name_m.group(1), rid_m.group(1)

                # Find Target in rels, regardless of attribute order
                rm = re.search(
                    rf'<Relationship\b[^>]*Id="{re.escape(rid)}"[^>]*>|'
                    rf'<Relationship\b[^>]*Id="{re.escape(rid)}"[^>]*/?>',
                    rels_xml
                )
                if not rm:
                    continue
                rel_tag = rm.group(0)
                tgt_m = re.search(r'Target="([^"]*)"', rel_tag)
                if not tgt_m:
                    continue
                target = tgt_m.group(1).lstrip("/")  # strip leading /
                # Normalise: if path is relative from xl/, prefix it
                if not target.startswith("xl/"):
                    target = "xl/" + target
                sheet_name_to_path[sname] = target

            for item in zin.infolist():
                if item.filename == "xl/calcChain.xml":
                    continue

                raw = zin.read(item.filename)

                if item.filename == "[Content_Types].xml":
                    xml_str = raw.decode("utf-8")
                    xml_str = re.sub(r'<Override[^>]*calcChain\.xml[^>]*>', '', xml_str)
                    zout.writestr(item, xml_str.encode("utf-8"))
                    continue

                if item.filename == "xl/_rels/workbook.xml.rels":
                    xml_str = raw.decode("utf-8")
                    xml_str = re.sub(r'<Relationship[^>]*calcChain\.xml[^>]*>', '', xml_str)
                    zout.writestr(item, xml_str.encode("utf-8"))
                    continue

                if item.filename == "xl/workbook.xml":
                    # Force Excel to recalculate all formulas upon opening
                    xml_str = raw.decode("utf-8")
                    if "<calcPr" in xml_str:
                        if "fullCalcOnLoad" not in xml_str:
                            xml_str = re.sub(r'<calcPr\b', r'<calcPr fullCalcOnLoad="1"', xml_str, count=1)
                    else:
                        xml_str = xml_str.replace("</workbook>", '<calcPr fullCalcOnLoad="1"/></workbook>')
                    zout.writestr(item, xml_str.encode("utf-8"))
                    continue

                # Check if this file is one of the sheets we need to modify
                matched_sheet = None
                for sname, spath in sheet_name_to_path.items():
                    if item.filename == spath and sname in dict_df_result:
                        matched_sheet = sname
                        break

                if matched_sheet is None:
                    zout.writestr(item, raw)
                    continue

                # --- Modify this sheet using ElementTree ---
                df_result = dict_df_result[matched_sheet]
                header_row = dict_header_rows[matched_sheet]
                new_cols = dict_new_cols.get(matched_sheet, [])
                overwrite = dict_overwrite_cols.get(matched_sheet, {}) if dict_overwrite_cols else {}

                root = ET.fromstring(raw)
                
                # Build overwrite_map: src_col_name → excel_col_idx
                overwrite_map = {}
                header_row_el = root.find(f'.//main:row[@r="{header_row}"]', NS)
                
                if header_row_el is not None and overwrite:
                    header_vals = {}
                    for c_el in header_row_el.findall('main:c', NS):
                        ref = c_el.get('r')
                        if not ref: continue
                        col_str_match = re.match(r'([A-Z]+)', ref)
                        if not col_str_match: continue
                        
                        col_str = col_str_match.group(1)
                        col_idx = sum((ord(c) - 64) * 26**i for i, c in enumerate(reversed(col_str)))
                        
                        val = ""
                        v_el = c_el.find('main:v', NS)
                        t_el = c_el.find('.//main:t', NS)
                        if v_el is not None and v_el.text:
                            raw_val = v_el.text
                            # Resolve shared string if t="s"
                            if c_el.get('t') == 's' and raw_val.isdigit():
                                idx = int(raw_val)
                                val = shared_strings[idx] if idx < len(shared_strings) else raw_val
                            else:
                                val = raw_val
                        elif t_el is not None and t_el.text:
                            val = t_el.text
                            
                        if val is not None and str(val).strip():
                            header_vals[str(val).strip().lower()] = col_idx
                            
                    for src_col, tgt_col in overwrite.items():
                        tgt_clean = str(tgt_col).strip().lower()
                        if tgt_clean in header_vals:
                            overwrite_map[src_col] = header_vals[tgt_clean]

                # Find max column in header row for appending new cols
                max_col = 0
                if header_row_el is not None:
                    for c_el in header_row_el.findall('main:c', NS):
                        ref = c_el.get('r')
                        if ref:
                            col_str_match = re.match(r'([A-Z]+)', ref)
                            if col_str_match:
                                col_idx = sum((ord(c) - 64) * 26**i for i, c in enumerate(reversed(col_str_match.group(1))))
                                max_col = max(max_col, col_idx)

                # Inject new column headers into header row
                if new_cols and max_col > 0 and header_row_el is not None:
                    # Remove spans from header row
                    if 'spans' in header_row_el.attrib:
                        del header_row_el.attrib['spans']
                        
                    for i, col_name in enumerate(new_cols):
                        new_col_idx = max_col + i + 1
                        new_ref = f"{col_letter(new_col_idx)}{header_row}"
                        new_c = ET.Element('{http://schemas.openxmlformats.org/spreadsheetml/2006/main}c', {'r': new_ref, 't': 'inlineStr'})
                        new_is = ET.SubElement(new_c, '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}is')
                        new_t = ET.SubElement(new_is, '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t')
                        new_t.set('xml:space', 'preserve')
                        new_t.text = str(col_name)
                        header_row_el.append(new_c)

                sheet_data = root.find('main:sheetData', NS)
                
                if sheet_data is not None:
                    for r_idx, row_data in df_result.iterrows():
                        excel_row = header_row + 1 + int(r_idx)
                        
                        updates = {}
                        for src_col, tgt_col_idx in overwrite_map.items():
                            if src_col in row_data:
                                val = row_data[src_col]
                                if pd.isna(val):
                                    val = None
                                updates[tgt_col_idx] = val

                        for c_idx, col_name in enumerate(new_cols):
                            val = row_data.get(col_name)
                            if val is not None and pd.isna(val):
                                val = None
                            updates[max_col + c_idx + 1] = val

                        if not updates:
                            continue

                        # Find the row
                        row_el = sheet_data.find(f'main:row[@r="{excel_row}"]', NS)
                        if row_el is None:
                            row_el = ET.Element('{http://schemas.openxmlformats.org/spreadsheetml/2006/main}row', {'r': str(excel_row)})
                            
                            # Insert sorted by r attribute
                            insert_pos = len(sheet_data)
                            for i, child in enumerate(sheet_data):
                                r_attr = child.get('r')
                                if r_attr and int(r_attr) > excel_row:
                                    insert_pos = i
                                    break
                            sheet_data.insert(insert_pos, row_el)
                        
                        if 'spans' in row_el.attrib:
                            del row_el.attrib['spans']
                            
                        # apply updates
                        for col_idx, val in updates.items():
                            if val is None:
                                continue
                                
                            ref = f"{col_letter(col_idx)}{excel_row}"
                            c_el = row_el.find(f'main:c[@r="{ref}"]', NS)
                            
                            if c_el is None:
                                c_el = ET.Element('{http://schemas.openxmlformats.org/spreadsheetml/2006/main}c', {'r': ref})
                                insert_pos = len(row_el)
                                for i, child in enumerate(row_el):
                                    if child.tag == '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}c':
                                        r_attr = child.get('r')
                                        if r_attr:
                                            child_col = re.match(r'([A-Z]+)', r_attr).group(1)
                                            if sum((ord(c) - 64) * 26**j for j, c in enumerate(reversed(child_col))) > col_idx:
                                                insert_pos = i
                                                break
                                row_el.insert(insert_pos, c_el)
                                
                            # Clean old text values
                            for child in list(c_el):
                                if child.tag in ('{http://schemas.openxmlformats.org/spreadsheetml/2006/main}v', 
                                                 '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}is',
                                                 '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t'):
                                    c_el.remove(child)
                                    
                            if 't' in c_el.attrib:
                                del c_el.attrib['t']
                                
                            try:
                                fval = float(val)
                                if fval == int(fval) and not isinstance(val, float):
                                    fval = int(fval)
                                v_el = ET.SubElement(c_el, '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}v')
                                v_el.text = str(fval)
                            except (TypeError, ValueError):
                                c_el.set('t', 'inlineStr')
                                is_el = ET.SubElement(c_el, '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}is')
                                t_el = ET.SubElement(is_el, '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t')
                                t_el.set('xml:space', 'preserve')
                                t_el.text = str(val)

                # Convert DOM back to string bytes
                out_bytes = ET.tostring(root, encoding="utf-8")
                
                # Restore original XML declaration and root tag exactly to prevent namespace strict parsing errors
                m_root = re.match(br'(<\?xml.*?\?>\s*<[a-zA-Z0-9:]*worksheet[^>]*>)', raw, re.DOTALL | re.IGNORECASE)
                m_gen = re.match(br'(<[a-zA-Z0-9:]*worksheet[^>]*>)', out_bytes)
                if m_root and m_gen:
                    sheet_xml_bytes = m_root.group(1) + out_bytes[m_gen.end():]
                else:
                    sheet_xml_bytes = b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n' + out_bytes
                    
                zout.writestr(item, sheet_xml_bytes)

        return out_buf.getvalue(), None

    except Exception as e:
        import traceback
        return None, f"{e}\n{traceback.format_exc()}"




def download_excel_template_button(original_bytes, dict_df_result, dict_new_cols,
                                   dict_header_rows, filename,
                                   label="⬇️ Download (Pertahankan Template)",
                                   dict_overwrite_cols=None):
    """Streamlit wrapper: builds Excel bytes then renders download button."""
    excel_bytes, err = build_template_excel_bytes(
        original_bytes, dict_df_result, dict_new_cols,
        dict_header_rows, dict_overwrite_cols
    )

    if err or excel_bytes is None:
        st.warning(
            f"⚠️ Gagal memproses template ({err}). "
            "Menggunakan format Excel standar tanpa template."
        )
        if len(dict_df_result) == 1:
            sheet = list(dict_df_result.keys())[0]
            download_excel_button(dict_df_result[sheet], filename, label=label)
        else:
            download_multi_sheet_excel_button(dict_df_result, filename, label=label)
        return

    st.download_button(
        label=label,
        data=excel_bytes,
        file_name=filename,
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def download_multi_sheet_excel_button(dict_df: dict, filename: str,
                                      label: str = "⬇️ Download Excel (Multi-Sheet)"):
    """Render a download button for a dictionary of DataFrames as a multi-sheet Excel file."""
    excel_buffer = io.BytesIO()
    with pd.ExcelWriter(excel_buffer, engine="openpyxl") as writer:
        for sheet_name, df in dict_df.items():
            df_out = df.copy()
            df_out.columns = df_out.columns.astype(str)
            cols = pd.Series(df_out.columns)
            for dup in cols[cols.duplicated()].unique():
                cols[cols[cols == dup].index.values.tolist()] = [f"{dup}_{i}" if i != 0 else dup for i in range(sum(cols == dup))]
            df_out.columns = cols

            safe_sheet = str(sheet_name)[:31]
            df_out.to_excel(writer, index=False, sheet_name=safe_sheet)

            worksheet = writer.sheets[safe_sheet]
            max_row = max(df_out.shape[0] + 1, 2)
            max_col = max(df_out.shape[1], 1)
            ref = f"A1:{get_column_letter(max_col)}{max_row}"

            safe_table_name = "".join(e for e in safe_sheet if e.isalnum())
            tab = Table(displayName=f"Table_{safe_table_name}", ref=ref)
            style = TableStyleInfo(name="TableStyleMedium9", showRowStripes=True)
            tab.tableStyleInfo = style
            worksheet.add_table(tab)

            for i, col in enumerate(df_out.columns):
                max_len = max((df_out[col].astype(str).map(len).max() if not df_out.empty else 0), len(col)) + 2
                worksheet.column_dimensions[get_column_letter(i+1)].width = min(max_len, 40)

    excel_bytes = excel_buffer.getvalue()
    st.download_button(
        label=label,
        data=excel_bytes,
        file_name=filename,
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
