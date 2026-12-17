#!/usr/bin/env python3
"""
scc_csv_to_excel_cleaner.py
===========================
High-Speed Multi-Threaded GCP SCC Raw CSV -> Clean Excel (.xlsx) Converter
Strictly READ-ONLY | macOS Native Multi-File Picker | All Finding Categories

Features:
  1. Multi-File Selection (macOS Finder):
     Opens native macOS file explorer allowing you to select one or MORE raw SCC CSV files
     in one go (hold Command to select multiple files). Also supports --csv CLI arguments.
  2. Supports ALL SCC Finding Categories:
     Works for OS_VULNERABILITY, SOFTWARE_VULNERABILITY, PUBLIC_IP_ADDRESS, IAM,
     FIREWALL, THREAT, MISCONFIGURATION, and any custom/future SCC category.
  3. Keep Required Columns + Remove Empty Columns:
     - Retains essential Security Review columns (normalized with 'Project Name' first).
     - Automatically detects and removes any column that is 100% empty across all rows.
     - Optional: pass --columns-file <file> to use your own custom column list, or
       --keep-all-columns to retain all non-empty columns from the raw CSV.
  4. Multi-Threaded Processing & Real-Time Progress:
     Parses, normalizes, and groups multiple CSVs in parallel using ThreadPoolExecutor
     with live terminal progress updates.
  5. Multi-Sheet Excel Output:
     - Executive_Summary: Breakdown by Project, Finding Category, and Severity.
     - All_Findings: Cleaned master table across all selected CSV files.
     - <Project Name> tabs: Separate formatted sheet per GCP Project.
     Uses openpyxl for rich styling (blue #0000FF headers, white bold text, borders,
     wrapped text, auto-fitted column widths) with a zero-dependency stdlib .xlsx fallback.
"""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
from datetime import datetime
import os
import platform
import re
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple
import xml.sax.saxutils as saxutils
import zipfile

try:
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    HAS_OPENPYXL = True
except ImportError:
    HAS_OPENPYXL = False

# Increase CSV field size limit for large SCC JSON/description payloads
csv.field_size_limit(min(sys.maxsize, 50 * 1024 * 1024))

# ---------------------------------------------------------------------------
# Default Required SCC Columns (in preferred display order)
# Matches standard SCC Security Review & Apps Script column-reference layout.
# Any column from this list that is completely empty in the dataset is dropped.
# ---------------------------------------------------------------------------
DEFAULT_REQUIRED_COLUMNS = [
    "resource.gcp_metadata.project_display_name",
    "resource.gcp_metadata.project",
    "resource.display_name",
    "resource.name",
    "resource.location",
    "resource.type",
    "finding.state",
    "finding.category",
    "finding.finding_class",
    "finding.severity",
    "finding.mute",
    "finding.event_time",
    "finding.create_time",
    "finding.original_provider_id",
    "finding.description",
    "finding.next_steps",
    "finding.external_uri",
    "finding.vulnerability.cve.id",
    "finding.vulnerability.cve.cvssv3.base_score",
    "finding.vulnerability.offending_package.package_name",
    "finding.vulnerability.offending_package.package_version",
    "finding.vulnerability.fixed_package.package_name",
    "finding.vulnerability.fixed_package.package_version",
    "finding.indicator.ip_addresses",
    "finding.indicator.domains",
    "finding.iam_bindings",
    "finding.name",
]

# Thread-safe console logging
_print_lock = threading.Lock()


def log(msg: str, level: str = "INFO") -> None:
    ts = datetime.now().strftime("%H:%M:%S")
    with _print_lock:
        print(f"[{ts}] [{level}] {msg}", flush=True)


# ---------------------------------------------------------------------------
# macOS / Cross-Platform Multi-File Explorer Picker
# ---------------------------------------------------------------------------
def pick_csv_files_gui() -> List[str]:
    """
    Opens a native file explorer dialog allowing multiple CSV file selections.
    On macOS, uses native Finder via osascript (reliable across all Python builds).
    Falls back to tkinter if available on other OSes.
    """
    if platform.system() == "Darwin":
        applescript = (
            'set chosenFiles to choose file with prompt '
            '"Select one or more SCC Raw CSV files (Hold Command to select multiple):" '
            'of type {"public.comma-separated-values-text", "csv"} '
            'with multiple selections allowed\n'
            'set outPaths to ""\n'
            'repeat with f in chosenFiles\n'
            '    set outPaths to outPaths & POSIX path of f & linefeed\n'
            'end repeat\n'
            'return outPaths'
        )
        try:
            proc = subprocess.run(
                ["osascript", "-e", applescript],
                capture_output=True,
                text=True,
                check=False
            )
            if proc.returncode != 0:
                return []
            paths = [p.strip() for p in proc.stdout.splitlines() if p.strip()]
            return [p for p in paths if os.path.isfile(p)]
        except Exception as e:
            log(f"macOS Finder dialog failed ({e}), trying tkinter fallback...", "WARN")

    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        paths = filedialog.askopenfilenames(
            title="Select one or more SCC Raw CSV files",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")]
        )
        root.destroy()
        return [p for p in paths if os.path.isfile(p)]
    except Exception as e:
        log(f"GUI file picker unavailable: {e}", "WARN")
        return []


# ---------------------------------------------------------------------------
# CSV Reading & Normalization (Multi-Threaded)
# ---------------------------------------------------------------------------
def _extract_project_name(row: Dict[str, str], col_lookup: Dict[str, str]) -> str:
    """Resolve clean Project Name from SCC metadata columns."""
    for candidate in (
        "project name",
        "resource.gcp_metadata.project_display_name",
        "project_id",
        "project id",
    ):
        orig = col_lookup.get(candidate)
        if orig:
            val = (row.get(orig) or "").strip()
            if val:
                return val

    proj_col = col_lookup.get("resource.gcp_metadata.project")
    if proj_col:
        raw = (row.get(proj_col) or "").strip()
        m = re.search(r"projects/([^/,\s]+)", raw)
        if m:
            return m.group(1)
        if raw:
            return raw

    res_col = col_lookup.get("resource.name")
    if res_col:
        raw = (row.get(res_col) or "").strip()
        m = re.search(r"projects/([^/,\s]+)", raw)
        if m:
            return m.group(1)

    return "Unknown_Project"


def read_and_normalize_csv(
    csv_path: str,
    idx: int,
    total: int
) -> Tuple[List[str], List[Dict[str, str]]]:
    """Read a single raw SCC CSV file and normalize rows."""
    t0 = time.time()
    fname = os.path.basename(csv_path)
    log(f"[{idx}/{total}] Reading '{fname}'...")

    rows: List[Dict[str, str]] = []
    headers: List[str] = []

    with open(csv_path, "r", encoding="utf-8-sig", errors="replace", newline="") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            log(f"[{idx}/{total}] '{fname}' has no headers. Skipping.", "WARN")
            return [], []

        headers = [h.strip() for h in reader.fieldnames if h is not None]
        col_lookup = {h.lower(): h for h in headers}

        for raw_row in reader:
            cleaned = {}
            for h in headers:
                val = raw_row.get(h)
                cleaned[h] = val.strip() if isinstance(val, str) else ("" if val is None else str(val).strip())

            # Inject normalized 'Project Name'
            cleaned["Project Name"] = _extract_project_name(cleaned, col_lookup)
            cleaned["_Source_File"] = fname
            rows.append(cleaned)

    elapsed = time.time() - t0
    log(f"[{idx}/{total}] Loaded '{fname}': {len(rows):,} rows x {len(headers)} cols in {elapsed:.2f}s")
    return headers, rows


# ---------------------------------------------------------------------------
# Column Selection & Empty-Column Removal
# ---------------------------------------------------------------------------
def load_custom_columns(columns_file: str) -> List[str]:
    """Load required column headers from a TXT or CSV file (row 1 or one per line)."""
    with open(columns_file, "r", encoding="utf-8-sig") as f:
        lines = [line.strip() for line in f if line.strip()]
    if not lines:
        return []
    # If first line has commas, treat as CSV header row
    if "," in lines[0] and len(lines) <= 2:
        return [c.strip() for c in lines[0].split(",") if c.strip()]
    return lines


def select_and_clean_columns(
    all_headers: List[str],
    rows: List[Dict[str, str]],
    required_cols: Optional[List[str]],
    keep_all_columns: bool,
    workers: int
) -> Tuple[List[str], List[Dict[str, str]], List[str]]:
    """
    1. Filters columns to required_cols (unless keep_all_columns=True).
    2. Scans every kept column in parallel and removes any column that is 100% empty.
    Returns: (final_columns, cleaned_rows, dropped_empty_columns)
    """
    # Map lowercase -> actual header name (preserving order)
    actual_by_lower: Dict[str, str] = {}
    for h in all_headers:
        kl = h.lower()
        if kl not in actual_by_lower:
            actual_by_lower[kl] = h

    candidate_cols: List[str] = ["Project Name"]
    seen_lower: Set[str] = {"project name"}

    if keep_all_columns or not required_cols:
        for h in all_headers:
            kl = h.lower()
            if kl not in seen_lower and kl != "resource.gcp_metadata.project_display_name":
                seen_lower.add(kl)
                candidate_cols.append(h)
    else:
        for req in required_cols:
            kl = req.lower().strip()
            if not kl or kl == "resource.gcp_metadata.project_display_name":
                continue
            if kl in actual_by_lower and kl not in seen_lower:
                seen_lower.add(kl)
                candidate_cols.append(actual_by_lower[kl])

    if len(rows) > 0 and "_Source_File" in rows[0]:
        candidate_cols.append("_Source_File")

    log(f"Scanning {len(candidate_cols)} candidate columns across {len(rows):,} rows to drop empty columns...")

    def check_col_non_empty(col_name: str) -> Tuple[str, bool]:
        for r in rows:
            if r.get(col_name, "") != "":
                return col_name, True
        return col_name, False

    non_empty_set: Set[str] = set()
    with ThreadPoolExecutor(max_workers=min(workers, max(1, len(candidate_cols)))) as ex:
        for col_name, has_val in ex.map(check_col_non_empty, candidate_cols):
            if has_val:
                non_empty_set.add(col_name)

    final_cols = [c for c in candidate_cols if c in non_empty_set]
    dropped_cols = [c for c in candidate_cols if c not in non_empty_set]

    if dropped_cols:
        log(f"Removed {len(dropped_cols)} completely empty column(s): {', '.join(dropped_cols)}")
    else:
        log("No completely empty columns found among selected headers.")

    return final_cols, rows, dropped_cols


# ---------------------------------------------------------------------------
# Sheet Name Sanitizer (Excel limit: 31 chars, no : \ / ? * [ ])
# ---------------------------------------------------------------------------
def sanitize_sheet_name(raw_name: str, used_names: Set[str]) -> str:
    clean = re.sub(r'[:\\/?*\[\]]', "_", str(raw_name).strip())
    clean = clean[:31].strip() or "Unknown"
    candidate = clean
    idx = 2
    while candidate.lower() in used_names:
        suffix = f"_{idx}"
        candidate = clean[: 31 - len(suffix)] + suffix
        idx += 1
    used_names.add(candidate.lower())
    return candidate


# ---------------------------------------------------------------------------
# Excel Writers (openpyxl rich styling + zero-dep stdlib .xlsx fallback)
# ---------------------------------------------------------------------------
def write_xlsx_openpyxl(
    output_path: str,
    summary_rows: List[List[Any]],
    final_cols: List[str],
    all_rows: List[Dict[str, str]],
    project_groups: List[Tuple[str, List[Dict[str, str]]]],
) -> None:
    """Write richly formatted multi-sheet Excel workbook using openpyxl."""
    wb = openpyxl.Workbook(write_only=False)
    # Remove default sheet
    wb.remove(wb.active)

    header_fill = PatternFill(start_color="0000FF", end_color="0000FF", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    body_font = Font(name="Calibri", size=10, color="111111")
    thin_side = Side(style="thin", color="CCCCCC")
    border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    align_header = Alignment(horizontal="center", vertical="center", wrap_text=True)
    align_body = Alignment(horizontal="left", vertical="top", wrap_text=True)

    # Fixed / max column width caps for readability
    width_caps = {
        "Project Name": 28,
        "finding.description": 55,
        "finding.next_steps": 50,
        "finding.name": 42,
        "resource.name": 45,
        "resource.display_name": 32,
        "finding.category": 30,
    }

    def populate_sheet(ws, headers: List[str], data_rows: List[List[Any]]) -> None:
        ws.append(headers)
        for r in data_rows:
            ws.append(r)

        ws.freeze_panes = "A2"
        ws.row_dimensions[1].height = 30

        # Style header row
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = align_header
            cell.border = border

        # Style body & compute column widths
        col_widths = [max(len(str(h)) + 4, 14) for h in headers]
        for row_idx in range(2, len(data_rows) + 2):
            for col_idx in range(1, len(headers) + 1):
                cell = ws.cell(row=row_idx, column=col_idx)
                cell.font = body_font
                cell.alignment = align_body
                cell.border = border
                val_len = len(str(cell.value or ""))
                if val_len + 3 > col_widths[col_idx - 1]:
                    col_widths[col_idx - 1] = val_len + 3

        for col_idx, h in enumerate(headers, start=1):
            cap = width_caps.get(h, 40)
            ws.column_dimensions[get_column_letter(col_idx)].width = min(col_widths[col_idx - 1], cap)

        if data_rows:
            ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{len(data_rows) + 1}"

    used_names: Set[str] = set()

    # 1. Executive Summary
    log("Writing sheet: Executive_Summary...")
    ws_sum = wb.create_sheet(title=sanitize_sheet_name("Executive_Summary", used_names))
    populate_sheet(
        ws_sum,
        ["Project Name", "Finding Category", "Severity", "Finding Count"],
        summary_rows,
    )

    # 2. All Findings
    log(f"Writing sheet: All_Findings ({len(all_rows):,} rows)...")
    ws_all = wb.create_sheet(title=sanitize_sheet_name("All_Findings", used_names))
    all_matrix = [[r.get(c, "") for c in final_cols] for r in all_rows]
    populate_sheet(ws_all, final_cols, all_matrix)

    # 3. Project-wise sheets
    total_proj = len(project_groups)
    for i, (proj_name, proj_rows) in enumerate(project_groups, start=1):
        sheet_title = sanitize_sheet_name(proj_name, used_names)
        ws_proj = wb.create_sheet(title=sheet_title)
        proj_matrix = [[r.get(c, "") for c in final_cols] for r in proj_rows]
        populate_sheet(ws_proj, final_cols, proj_matrix)
        if i % 10 == 0 or i == total_proj:
            log(f"Formatted project sheets: {i}/{total_proj}")

    log("Saving Excel workbook to disk...")
    wb.save(output_path)


def _col_letter_stdlib(n: int) -> str:
    res = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        res = chr(65 + rem) + res
    return res


def _build_sheet_xml(headers: List[str], rows: List[List[Any]]) -> bytes:
    lines = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
        '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>',
        "<sheetData>",
    ]
    all_data = [headers] + rows
    for r_idx, row in enumerate(all_data, start=1):
        lines.append(f'<row r="{r_idx}">')
        style_attr = ' s="1"' if r_idx == 1 else ""
        for c_idx, val in enumerate(row, start=1):
            ref = f"{_col_letter_stdlib(c_idx)}{r_idx}"
            text = "" if val is None else str(val)
            # Strip illegal XML 1.0 control chars
            text = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F]", "", text)
            if isinstance(val, (int, float)) and r_idx > 1:
                lines.append(f'<c r="{ref}"><v>{text}</v></c>')
            else:
                escaped = saxutils.escape(text)
                lines.append(f'<c r="{ref}" t="inlineStr"{style_attr}><is><t xml:space="preserve">{escaped}</t></is></c>')
        lines.append("</row>")
    lines.append("</sheetData></worksheet>")
    return "".join(lines).encode("utf-8")


def write_xlsx_stdlib(
    output_path: str,
    summary_rows: List[List[Any]],
    final_cols: List[str],
    all_rows: List[Dict[str, str]],
    project_groups: List[Tuple[str, List[Dict[str, str]]]],
) -> None:
    """Zero-dependency pure-Python .xlsx writer fallback when openpyxl is not installed."""
    used_names: Set[str] = set()
    sheets: List[Tuple[str, List[str], List[List[Any]]]] = [
        (
            sanitize_sheet_name("Executive_Summary", used_names),
            ["Project Name", "Finding Category", "Severity", "Finding Count"],
            summary_rows,
        ),
        (
            sanitize_sheet_name("All_Findings", used_names),
            final_cols,
            [[r.get(c, "") for c in final_cols] for r in all_rows],
        ),
    ]
    for proj_name, proj_rows in project_groups:
        sheets.append((
            sanitize_sheet_name(proj_name, used_names),
            final_cols,
            [[r.get(c, "") for c in final_cols] for r in proj_rows],
        ))

    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2">'
        '<font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font>'
        '</fonts>'
        '<fills count="3">'
        '<fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FF0000FF"/></patternFill></fill>'
        '</fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="2">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>'
        '</cellXfs>'
        '</styleSheet>'
    ).encode("utf-8")

    content_types_parts = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
        '<Default Extension="xml" ContentType="application/xml"/>',
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
    ]
    workbook_sheets_xml = []
    workbook_rels_xml = []

    for i, (title, _, _) in enumerate(sheets, start=1):
        content_types_parts.append(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        )
        workbook_sheets_xml.append(
            f'<sheet name="{saxutils.escape(title)}" sheetId="{i}" r:id="rId{i}"/>'
        )
        workbook_rels_xml.append(
            f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
        )

    content_types_parts.append("</Types>")
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets>{"".join(workbook_sheets_xml)}</sheets></workbook>'
    ).encode("utf-8")

    wb_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'{"".join(workbook_rels_xml)}'
        f'<Relationship Id="rId{len(sheets) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        '</Relationships>'
    ).encode("utf-8")

    root_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    ).encode("utf-8")

    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "".join(content_types_parts).encode("utf-8"))
        zf.writestr("_rels/.rels", root_rels_xml)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels_xml)
        zf.writestr("xl/styles.xml", styles_xml)
        for i, (title, hdrs, data_rows) in enumerate(sheets, start=1):
            log(f"Writing sheet {i}/{len(sheets)}: {title} ({len(data_rows):,} rows)...")
            zf.writestr(f"xl/worksheets/sheet{i}.xml", _build_sheet_xml(hdrs, data_rows))


# ---------------------------------------------------------------------------
# Main Pipeline
# ---------------------------------------------------------------------------
def main() -> None:
    parser = argparse.ArgumentParser(
        description="High-Speed Multi-Threaded SCC Raw CSV -> Clean Excel (.xlsx) Converter (All Categories)."
    )
    parser.add_argument(
        "--csv",
        nargs="+",
        help="One or more raw SCC CSV file paths (skips GUI file picker if provided)."
    )
    parser.add_argument(
        "-o", "--output",
        default="",
        help="Output .xlsx file path (default: saved next to first selected CSV with timestamp)."
    )
    parser.add_argument(
        "--columns-file",
        default="",
        help="Optional path to TXT/CSV file listing custom required column headers."
    )
    parser.add_argument(
        "--keep-all-columns",
        action="store_true",
        help="Keep all non-empty columns from the raw CSV instead of filtering to required SCC columns."
    )
    parser.add_argument(
        "-w", "--workers",
        type=int,
        default=8,
        help="Parallel worker threads (default: 8)."
    )
    args = parser.parse_args()

    print("=" * 80)
    print("   GCP SCC RAW CSV -> CLEAN EXCEL (.xlsx) CONVERTER (ALL CATEGORIES)   ")
    print("   Strictly Read-Only | Multi-Threaded | Auto Empty-Column Cleanup       ")
    print("=" * 80)

    # 1. Select CSV files
    csv_files: List[str] = []
    if args.csv:
        for p in args.csv:
            if os.path.isfile(p):
                csv_files.append(os.path.abspath(p))
            else:
                log(f"File not found: {p}", "WARN")
    else:
        log("Opening file explorer — please select one or more SCC CSV files...")
        csv_files = [os.path.abspath(p) for p in pick_csv_files_gui()]

    if not csv_files:
        print("\n[!] No CSV files selected. Exiting.")
        sys.exit(0)

    print(f"\nSelected {len(csv_files)} CSV file(s):")
    for i, f in enumerate(csv_files, start=1):
        print(f"  {i}. {f}")
    print("")

    t_start = time.time()

    # 2. Multi-threaded CSV loading
    all_headers: List[str] = []
    seen_hdrs: Set[str] = set()
    all_rows: List[Dict[str, str]] = []

    with ThreadPoolExecutor(max_workers=min(args.workers, len(csv_files))) as ex:
        futures = {
            ex.submit(read_and_normalize_csv, path, i + 1, len(csv_files)): path
            for i, path in enumerate(csv_files)
        }
        for fut in as_completed(futures):
            hdrs, rows = fut.result()
            for h in hdrs:
                if h not in seen_hdrs:
                    seen_hdrs.add(h)
                    all_headers.append(h)
            all_rows.extend(rows)

    if not all_rows:
        log("Selected CSV file(s) contain 0 data rows. Exiting.", "WARN")
        sys.exit(0)

    # 3. Load required columns & clean empty columns
    required_cols = DEFAULT_REQUIRED_COLUMNS
    if args.columns_file:
        if not os.path.isfile(args.columns_file):
            sys.stderr.write(f"Error: columns file not found: {args.columns_file}\n")
            sys.exit(1)
        required_cols = load_custom_columns(args.columns_file)
        log(f"Loaded {len(required_cols)} custom required columns from {args.columns_file}")

    final_cols, all_rows, _ = select_and_clean_columns(
        all_headers, all_rows, required_cols, args.keep_all_columns, args.workers
    )

    # 4. Group by Project Name & build Executive Summary counts
    log("Grouping findings by Project Name and Computing Category/Severity Summary...")
    by_project: Dict[str, List[Dict[str, str]]] = defaultdict(list)
    summary_counter: Counter = Counter()

    for r in all_rows:
        proj = r.get("Project Name", "Unknown_Project")
        by_project[proj].append(r)
        cat = r.get("finding.category") or "UNCATEGORIZED"
        sev = (r.get("finding.severity") or "UNSPECIFIED").upper()
        summary_counter[(proj, cat, sev)] += 1

    # Sort projects alphabetically; sort summary rows by Project, Count desc
    project_groups = sorted(by_project.items(), key=lambda x: x[0].lower())
    summary_rows: List[List[Any]] = [
        [proj, cat, sev, count]
        for (proj, cat, sev), count in sorted(
            summary_counter.items(), key=lambda kv: (kv[0][0].lower(), -kv[1], kv[0][1])
        )
    ]

    # 5. Determine output path (next to first selected CSV by default)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if args.output:
        output_path = os.path.abspath(args.output)
    else:
        out_dir = os.path.dirname(csv_files[0])
        output_path = os.path.join(out_dir, f"SCC_Cleaned_Findings_Report_{timestamp}.xlsx")

    # 6. Write Excel workbook
    if HAS_OPENPYXL:
        log("Building styled Excel workbook via openpyxl...")
        write_xlsx_openpyxl(output_path, summary_rows, final_cols, all_rows, project_groups)
    else:
        log("openpyxl not installed — using built-in zero-dependency .xlsx engine...", "INFO")
        write_xlsx_stdlib(output_path, summary_rows, final_cols, all_rows, project_groups)

    elapsed = time.time() - t_start

    print("\n" + "=" * 80)
    print("   SCC CLEANUP & EXCEL GENERATION COMPLETE")
    print("=" * 80)
    print(f"   CSV Files Processed  : {len(csv_files)}")
    print(f"   Total Findings Rows  : {len(all_rows):,}")
    print(f"   Final Kept Columns   : {len(final_cols)}")
    print(f"   Project Tabs Created : {len(project_groups)}")
    print(f"   Total Time Taken     : {elapsed:.2f} seconds")
    print(f"   Final Excel File     : {output_path}")
    print("=" * 80 + "\n")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n[!] Cancelled by user.")
        sys.exit(0)
