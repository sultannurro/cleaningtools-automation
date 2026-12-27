"""
msr_engine.py — Multi-Source Reconciler (MSR) Engine.

Generic engine to merge N heterogeneous sources into ONE target template,
writing values directly into a COPY of the target workbook so all of the
target's original formatting / cosmetics are preserved (openpyxl).

Two per-source extraction modes:
  - "direct" : take the value straight from a source column (0-indexed pos)
  - "pivot"  : locate the value column by matching a Year-header row AND a
               Month-header row (the "complex pivot" behaviour)

Account/branch keys on every side are standardized to account_id / branch_id.
"""

import re
import numpy as np

import pandas as pd

from matching.account_matcher import map_account_to_id


# ---------------------------------------------------------------------------
# BRANCH MAPPING (kept here because MSR is the primary consumer)
# ---------------------------------------------------------------------------

def map_branch_to_id(raw_series: pd.Series) -> pd.Series:
    """Map raw branch strings to branch_id using alias + master + fuzzy fallback."""
    from db import load_table

    branch_alias_df = load_table("branch_alias_lookup")
    branch_alias_map = dict(zip(
        branch_alias_df["raw_branchName"].astype(str).str.strip().str.lower(),
        branch_alias_df["branch_id"],
    ))

    master_branch_df = load_table("master_branch_standard")
    master_branch_map = dict(zip(
        master_branch_df["standard_branch"].astype(str).str.strip().str.lower(),
        master_branch_df["branch_id"],
    ))

    raw_lower = raw_series.astype(str).str.strip().str.lower()
    
    # Strip the word "total" from the end so subtotal rows like "East Total" can map correctly
    raw_lower = raw_lower.apply(lambda x: re.sub(r'\s+total$', '', x) if pd.notna(x) else x)

    # 1. Try mapping the full raw lowercased value
    mapped = raw_lower.map(branch_alias_map).fillna(raw_lower.map(master_branch_map))

    # 2. Try mapping after stripping leading digits (e.g. "05 Surabaya" -> "surabaya")
    no_digits = raw_lower.apply(lambda x: re.sub(r'^\d+\s+', '', x) if pd.notna(x) else x)
    mapped = mapped.fillna(no_digits.map(branch_alias_map)).fillna(no_digits.map(master_branch_map))

    # 3. Fuzzy match fallback for remaining NaN values
    nan_mask = mapped.isna() & raw_series.notna() & (raw_series.astype(str).str.strip() != "")
    if nan_mask.any():
        from difflib import SequenceMatcher
        candidates = {}
        for k, v in master_branch_map.items():
            candidates[k] = v
        for k, v in branch_alias_map.items():
            k_clean = re.sub(r'^\d+\s+', '', k)
            if k_clean and k_clean not in candidates:
                candidates[k_clean] = v

        def _fuzzy_branch(val):
            if pd.isna(val) or str(val).strip() == "":
                return None
            val_clean = re.sub(r'^\d+\s+', '', str(val).strip().lower())
            if not val_clean:
                return None
            best_id = None
            best_score = 0.0
            for cand_name, bid in candidates.items():
                score = SequenceMatcher(None, val_clean, cand_name).ratio()
                if score > best_score:
                    best_score = score
                    best_id = bid
            if best_score >= 0.75:
                return best_id
            return np.nan

        fuzzy_mapped = raw_lower[nan_mask].apply(_fuzzy_branch)
        mapped.loc[nan_mask] = fuzzy_mapped

    return mapped


# ---------------------------------------------------------------------------
# MSR HELPERS
# ---------------------------------------------------------------------------

def _msr_norm_key(account_id, branch_id):
    """Return a hashable (int, int) key, or None if either part is missing."""
    try:
        if pd.isna(account_id) or pd.isna(branch_id):
            return None
        return (int(account_id), int(round(float(branch_id))))
    except (TypeError, ValueError):
        return None


def msr_resolve_pivot_col(grid, year_row, month_row, year_val, month_val):
    """0-indexed column in a header=None grid whose Year-row == year_val AND
    Month-row == month_val. Year cells are forward-filled (merged groups)."""
    try:
        years = grid.iloc[int(year_row) - 1].ffill().astype(str).str.strip()
        months = grid.iloc[int(month_row) - 1].astype(str).str.strip()
    except (IndexError, ValueError):
        return None
    mask = (years == str(year_val).strip()) & (months == str(month_val).strip())
    if mask.any():
        return int(mask.values.argmax())
    return None


def msr_list_pivot_axis(grid, row_1indexed, ffill=False):
    """Distinct, cleaned labels on a header row (to populate dropdowns)."""
    try:
        s = grid.iloc[int(row_1indexed) - 1]
    except (IndexError, ValueError):
        return []
    if ffill:
        s = s.ffill()
    s = s.astype(str).str.strip()
    out = []
    for v in s:
        if v and v.lower() != "nan" and v not in out:
            out.append(v)
    return out


def msr_extract_source(file, cfg):
    """Aggregate ONE source to (account_id, branch_id) level.

    cfg keys:
      sheet, mode ("direct"|"pivot")
      data_start_row (1-indexed), branch_col_idx, account_col_idx (0-indexed)
      channel_col_idx (default -1), channel_val (optional, case-insensitive ==)
      use_fuzzy (bool, default False)
      values: list of dicts, each with "name" plus:
         direct -> "col_idx" (0-indexed source column)
         pivot  -> "year", "month" (matched against year_row / month_row)
      year_row, month_row (1-indexed) required for pivot mode

    Returns (lookups, value_names):
      lookups = { value_name: { (account_id, branch_id): float } }
    """
    grid = pd.read_excel(file, sheet_name=cfg["sheet"], header=None)
    start = int(cfg["data_start_row"]) - 1
    data = grid.iloc[start:].copy()

    b = int(cfg["branch_col_idx"])
    a = int(cfg["account_col_idx"])
    data[b] = data[b].ffill()
    keep = data[[a, b]].copy()
    keep.columns = ["_acct", "_branch"]

    value_names = []
    for v in cfg["values"]:
        name = v["name"]
        value_names.append(name)
        if cfg["mode"] == "pivot":
            ci = msr_resolve_pivot_col(
                grid, cfg["year_row"], cfg["month_row"], v["year"], v["month"]
            )
        else:
            ci = int(v["col_idx"])
        if ci is None:
            keep[name] = pd.NA
        else:
            keep[name] = pd.to_numeric(data[ci], errors="coerce")

    ch_idx = int(cfg.get("channel_col_idx", -1))
    if ch_idx >= 0 and cfg.get("channel_val"):
        ch = data[ch_idx].astype(str).str.strip().str.upper()
        keep = keep[ch == str(cfg["channel_val"]).strip().upper()]

    keep = keep.dropna(subset=["_acct"])
    keep = keep[keep["_acct"].astype(str).str.strip() != ""]

    keep["branch_id"] = map_branch_to_id(keep["_branch"])
    keep["account_id"] = map_account_to_id(
        keep["_acct"], use_fuzzy=bool(cfg.get("use_fuzzy", False))
    )
    # --- Extract branch subtotals BEFORE dropping non-mapped rows ---
    branch_totals = {}  # { branch_id: { value_name: float } }
    _br_raw = keep["_branch"].astype(str).str.strip().str.lower()
    _acct_raw = keep["_acct"].astype(str).str.strip().str.lower()
    _total_mask = _br_raw.str.contains("total", na=False) | _acct_raw.str.contains("total", na=False)
    if _total_mask.any():
        total_rows = keep[_total_mask].copy()
        total_rows["branch_id"] = map_branch_to_id(total_rows["_branch"])
        total_rows = total_rows.dropna(subset=["branch_id"])
        for _, trow in total_rows.iterrows():
            bid = int(round(float(trow["branch_id"])))
            if bid not in branch_totals:
                branch_totals[bid] = {}
            for name in value_names:
                val = trow[name]
                if pd.notna(val):
                    branch_totals[bid][name] = float(val)

    keep = keep[~_total_mask]  # remove subtotal rows from actual data
    keep = keep.dropna(subset=["account_id"])

    for name in value_names:
        keep[name] = pd.to_numeric(keep[name], errors="coerce")

    if keep.empty:
        return {name: {} for name in value_names}, value_names, set(), branch_totals

    agg = keep.groupby(["account_id", "branch_id"], as_index=False)[value_names].sum(min_count=1)

    lookups = {name: {} for name in value_names}
    present_keys = set()
    for _, row in agg.iterrows():
        key = _msr_norm_key(row["account_id"], row["branch_id"])
        if key is None:
            continue
        present_keys.add(key)
        for name in value_names:
            val = row[name]
            if pd.notna(val):
                lookups[name][key] = float(val)
    return lookups, value_names, present_keys, branch_totals


def msr_map_target_rows(ws, header_row, data_start_row, cabang_col, account_col):
    """Scan a worksheet data region; return list of dicts with the excel row,
    forward-filled branch, raw account, and standardized (account_id, branch_id)
    key (batch-mapped for speed)."""
    rows = []
    last_branch = None
    for r in range(int(data_start_row), ws.max_row + 1):
        braw = ws.cell(row=r, column=int(cabang_col)).value
        if braw not in (None, "") and str(braw).strip() != "":
            last_branch = braw
        aval = ws.cell(row=r, column=int(account_col)).value
        if aval in (None, "") or str(aval).strip() == "":
            continue
        rows.append({"row": r, "branch_raw": last_branch, "acct_raw": aval})
    if not rows:
        return rows
    branch_ser = map_branch_to_id(pd.Series([x["branch_raw"] for x in rows]))
    acct_ser = map_account_to_id(pd.Series([x["acct_raw"] for x in rows]))
    for i, x in enumerate(rows):
        bid = branch_ser.iloc[i]
        aid = acct_ser.iloc[i]
        x["key"] = _msr_norm_key(aid, bid)
        x["branch_id"] = int(round(float(bid))) if pd.notna(bid) else None
        x["account_id"] = int(aid) if pd.notna(aid) else None
    return rows


def msr_preview_results(target_path, sheets_cfg, sources,
                        na_marker="N/A", skip_aggregate=True, calc_others=False):
    """Build a preview DataFrame for each target sheet WITHOUT writing to Excel.

    Returns list of dicts per sheet:
      { sheet, preview_df, mapping_df, stats, others_debug }
    """
    import openpyxl
    agg_pat = re.compile(r"^(grand\s*total|sub\s*total|subtotal|total)\b", re.I)
    others_pat = re.compile(r"others", re.I)

    wb = openpyxl.load_workbook(target_path, data_only=True)
    results = []
    for scfg in sheets_cfg:
        ws = wb[scfg["sheet"]]
        rows = msr_map_target_rows(
            ws, scfg["header_row"], scfg["data_start_row"],
            scfg["cabang_col"], scfg["account_col"],
        )

        preview_records = []
        mapping_records = []
        unmatched_accounts = []  # raw account names that could not be mapped
        matched = unmatched = skipped = 0
        others_debug = []

        # Collect all value_names from fills
        fill_value_names = []
        for f in scfg["fills"]:
            fill_value_names.append(f["value_name"])

        # --- Others: collect mapped sums per branch per value ---
        branch_mapped_sums = {}  # { branch_id: { value_name: float } }

        for x in rows:
            acct_txt = str(x["acct_raw"]).strip()
            is_subtotal = skip_aggregate and agg_pat.match(acct_txt)
            is_others = others_pat.search(acct_txt)

            if is_subtotal and not is_others:
                skipped += 1
                continue

            key = x["key"]
            rec = {
                "Cabang": str(x["branch_raw"] or ""),
                "Account": acct_txt,
                "Branch ID": x.get("branch_id"),
                "Account ID": x.get("account_id"),
            }

            if is_others:
                # placeholder — will be filled after loop if calc_others
                for f in scfg["fills"]:
                    rec[f["value_name"]] = None
                rec["Status"] = "Others (Hitung Selisih)"
                preview_records.append(rec)
                continue

            row_has_data = False
            for f in scfg["fills"]:
                lookups, _vn, present, _bt = sources[f["source_id"]]
                if key is None or key not in present:
                    rec[f["value_name"]] = na_marker
                else:
                    val = lookups.get(f["value_name"], {}).get(key)
                    rec[f["value_name"]] = val
                    if val is not None:
                        row_has_data = True
                        # Accumulate for Others
                        bid = x.get("branch_id")
                        if bid is not None:
                            if bid not in branch_mapped_sums:
                                branch_mapped_sums[bid] = {}
                            branch_mapped_sums[bid][f["value_name"]] = (
                                branch_mapped_sums[bid].get(f["value_name"], 0) + val
                            )

            rec["Status"] = "✅ Cocok" if row_has_data else "❌ Tidak Cocok"
            if row_has_data:
                matched += 1
            else:
                unmatched += 1
            preview_records.append(rec)

            # mapping record
            mapping_records.append({
                "Target Account": acct_txt,
                "Cabang": str(x["branch_raw"] or ""),
                "Mapped SAP ID": str(x.get("account_id") or ""),
            })
            # Track unmatched for standardization
            if not row_has_data and x.get("account_id") is None:
                unmatched_accounts.append(acct_txt)

        # --- Calculate Others ---
        if calc_others:
            for rec in preview_records:
                if rec.get("Status") == "Others (Hitung Selisih)":
                    bid = rec.get("Branch ID")
                    for f in scfg["fills"]:
                        vname = f["value_name"]
                        _lookups, _vn, _present, branch_totals = sources[f["source_id"]]
                        pivot_total = branch_totals.get(bid, {}).get(vname, 0)
                        mapped_sum = branch_mapped_sums.get(bid, {}).get(vname, 0)
                        others_val = pivot_total - mapped_sum
                        rec[vname] = others_val
                        if pivot_total != 0:
                            others_debug.append({
                                "Branch ID": bid,
                                "Value": vname,
                                "Pivot Total": pivot_total,
                                "Mapped Sum": mapped_sum,
                                "Others": others_val,
                            })
                    rec["Status"] = "🔢 Others (Terhitung)"

        preview_df = pd.DataFrame(preview_records) if preview_records else pd.DataFrame()
        mapping_df = pd.DataFrame(mapping_records) if mapping_records else pd.DataFrame()

        results.append({
            "sheet": scfg["sheet"],
            "preview_df": preview_df,
            "mapping_df": mapping_df,
            "stats": {
                "data_rows": matched + unmatched,
                "matched": matched,
                "unmatched": unmatched,
                "skipped": skipped,
            },
            "others_debug": others_debug,
            "unmatched_accounts": list(set(unmatched_accounts)),
        })
    wb.close()
    return results


def msr_fill_template(target_path, out_path, sheets_cfg, sources,
                      na_marker="N/A", empty_marker="-", skip_aggregate=True,
                      calc_others=False):
    """Write extracted values into a COPY of the target workbook (formatting kept).

    sheets_cfg: list of dicts:
       sheet, header_row, data_start_row,
       cabang_col, account_col                 (excel 1-indexed columns)
       fills: list of { target_col (1-indexed), source_id, value_name,
                        skip_nonempty (bool, optional) }
    sources: { source_id: (lookups, value_names, present_keys) } from msr_extract_source

    Cell outcome per (row, fill):
      - number      -> value written
      - na_marker   -> akun TIDAK ketemu (tak terstandardisasi / tak ada di sumber)
      - empty_marker-> akun ketemu tapi nilainya memang KOSONG di sumber
    Set na_marker/empty_marker to "" to leave those cells blank instead of tagging.
    skip_aggregate: lewati baris TOTAL/OTHERS/subtotal (jangan ditulis apa pun).

    Returns per-sheet stats list.
    """
    import openpyxl
    import re as _re
    agg_pat = _re.compile(r"^(grand\s*total|sub\s*total|subtotal|total|others)\b", _re.I)

    def _uniq(seq):
        seen, out = set(), []
        for s in seq:
            if s not in seen:
                seen.add(s)
                out.append(s)
        return out

    wb = openpyxl.load_workbook(target_path)
    stats = []
    others_pat = _re.compile(r"others", _re.I)
    for scfg in sheets_cfg:
        ws = wb[scfg["sheet"]]
        rows = msr_map_target_rows(
            ws, scfg["header_row"], scfg["data_start_row"],
            scfg["cabang_col"], scfg["account_col"],
        )
        cells_written = cells_na = cells_empty = 0
        rows_filled = set()
        aggregate_skipped = real_rows = 0
        na_accounts, empty_accounts = [], []
        branch_mapped_sums = {}  # { branch_id: { value_name: float } }
        for x in rows:
            acct_txt = str(x["acct_raw"]).strip()
            is_subtotal = skip_aggregate and agg_pat.match(acct_txt)
            is_others = others_pat.search(acct_txt)
            if is_subtotal and not is_others:
                aggregate_skipped += 1
                continue
            real_rows += 1
            key = x["key"]
            row_number = row_na = row_empty = False

            # --- Others row: use preview data if available ---
            if is_others and calc_others:
                bid = x.get("branch_id")
                for f in scfg["fills"]:
                    _lookups, _vn, _present, branch_totals = sources[f["source_id"]]
                    pivot_total = branch_totals.get(bid, {}).get(f["value_name"], 0)
                    mapped_sum = branch_mapped_sums.get(bid, {}).get(f["value_name"], 0)
                    others_val = pivot_total - mapped_sum
                    cell = ws.cell(row=x["row"], column=int(f["target_col"]))
                    cell.value = others_val
                    cells_written += 1
                continue

            for f in scfg["fills"]:
                lookups, _vn, present, _bt = sources[f["source_id"]]
                cell = ws.cell(row=x["row"], column=int(f["target_col"]))
                if f.get("skip_nonempty") and cell.value not in (None, ""):
                    continue
                if key is None or key not in present:
                    if na_marker != "":
                        cell.value = na_marker
                    cells_na += 1
                    row_na = True
                    continue
                val = lookups.get(f["value_name"], {}).get(key)
                if val is None:
                    if empty_marker != "":
                        cell.value = empty_marker
                    cells_empty += 1
                    row_empty = True
                else:
                    cell.value = val
                    cells_written += 1
                    row_number = True
                    # Track for Others
                    bid = x.get("branch_id")
                    if bid is not None and val is not None:
                        if bid not in branch_mapped_sums:
                            branch_mapped_sums[bid] = {}
                        branch_mapped_sums[bid][f["value_name"]] = (
                            branch_mapped_sums[bid].get(f["value_name"], 0) + val
                        )
            if row_number:
                rows_filled.add(x["row"])
            elif row_na:
                na_accounts.append(acct_txt)
            elif row_empty:
                empty_accounts.append(acct_txt)
        na_accounts, empty_accounts = _uniq(na_accounts), _uniq(empty_accounts)
        stats.append({
            "sheet": scfg["sheet"],
            "data_rows": real_rows,
            "aggregate_skipped": aggregate_skipped,
            "rows_filled": len(rows_filled),
            "cells_written": cells_written,
            "cells_na": cells_na,
            "cells_empty": cells_empty,
            "na_count": len(na_accounts),
            "na_samples": na_accounts[:40],
            "empty_count": len(empty_accounts),
            "empty_samples": empty_accounts[:40],
        })
    wb.save(out_path)
    return stats
