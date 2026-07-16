"""In-browser document preview for contract files (BidWorkspace doc links).

Converts DOCX/XLSX to clean HTML for an inline preview instead of a forced
download; PDFs are served inline by the caller (media_type + Content-Disposition
change only, no conversion needed here). Everything else stays a plain download
— this module only ever gets called for docx/xlsx.

DOCX -> HTML via `mammoth` (keeps real structure — headings, lists, tables —
much cleaner than a text dump). XLSX -> HTML via `openpyxl`, first sheet only,
capped at ~200 rows so a huge workbook can't hang the browser tab.
"""
from __future__ import annotations

import html
from pathlib import Path

MAX_XLSX_ROWS = 200

# Minimal dark-friendly wrapper so a preview tab isn't a jarring white flash
# next to the rest of the (dark) app chrome. Self-contained inline <style> —
# this is returned as a standalone HTMLResponse, not mounted in the SPA.
_HTML_SHELL = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>{title}</title>
<style>
  body {{ background:#18181b; color:#e4e4e7; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
         line-height:1.55; max-width:900px; margin:0 auto; padding:24px 20px 60px; }}
  h1,h2,h3,h4 {{ color:#fafafa; }}
  a {{ color:#22d3ee; }}
  table {{ border-collapse:collapse; width:100%; margin:12px 0; font-size:13px; }}
  th,td {{ border:1px solid #3f3f46; padding:4px 8px; text-align:left; }}
  th {{ background:#27272a; color:#d4d4d8; }}
  tr:nth-child(even) td {{ background:#202023; }}
  .preview-note {{ color:#a1a1aa; font-size:12px; margin-bottom:16px; border-bottom:1px solid #3f3f46; padding-bottom:10px; }}
</style>
</head>
<body>
<div class="preview-note">{note}</div>
{body}
</body>
</html>"""


def docx_to_html(path: Path, title: str) -> str:
    """Convert a .docx to a standalone dark-themed HTML page via mammoth."""
    import mammoth
    with open(path, "rb") as f:
        result = mammoth.convert_to_html(f)
    note = "Preview — formatting simplified. Use the download link for the original file."
    if result.messages:
        note += f" ({len(result.messages)} conversion note(s))"
    return _HTML_SHELL.format(title=html.escape(title), note=html.escape(note), body=result.value)


def xlsx_to_html(path: Path, title: str) -> str:
    """Convert the first sheet of an .xlsx to an HTML table via openpyxl.
    Capped at MAX_XLSX_ROWS rows; notes truncation when the sheet is larger."""
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    sheet = wb.worksheets[0]
    rows_out: list[str] = []
    truncated = False
    for i, row in enumerate(sheet.iter_rows(values_only=True)):
        if i >= MAX_XLSX_ROWS:
            truncated = True
            break
        cells = "".join(f"<td>{html.escape('' if v is None else str(v))}</td>" for v in row)
        rows_out.append(f"<tr>{cells}</tr>")
    wb.close()
    table = f"<table><tbody>{''.join(rows_out)}</tbody></table>" if rows_out else "<p>(empty sheet)</p>"
    note = f"Preview of sheet “{sheet.title}”"
    if truncated:
        note += f" — truncated to the first {MAX_XLSX_ROWS} rows. Use the download link for the full file."
    return _HTML_SHELL.format(title=html.escape(title), note=html.escape(note), body=table)
