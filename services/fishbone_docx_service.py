"""Generate Fishbone Analysis Word (.docx) reports matching the reference layout."""
from __future__ import annotations

from datetime import date
from io import BytesIO

import pandas as pd
from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from docx.shared import Pt, RGBColor


def _set_cell_shading(cell, fill_hex: str) -> None:
    shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    cell._tc.get_or_add_tcPr().append(shading)


def _set_table_borders(table) -> None:
    tbl_pr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        '<w:top w:val="single" w:sz="4" w:space="0" w:color="D1D5DB"/>'
        '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="D1D5DB"/>'
        '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="E5E7EB"/>'
        '<w:left w:val="none"/><w:right w:val="none"/><w:insideV w:val="none"/>'
        "</w:tblBorders>"
    )
    tbl_pr.append(borders)


def _format_cell(
    cell,
    text: str,
    bold: bool = False,
    color_rgb: tuple[int, int, int] | None = None,
    align_right: bool = False,
) -> None:
    cell.text = ""
    p = cell.paragraphs[0]
    p.paragraph_format.space_before = Pt(2)
    p.paragraph_format.space_after = Pt(2)
    if align_right:
        p.alignment = 2  # RIGHT
    run = p.add_run(str(text))
    run.font.name = "Calibri"
    run.font.size = Pt(9.5)
    run.bold = bold
    if color_rgb:
        run.font.color.rgb = RGBColor(*color_rgb)


def generate_fishbone_docx(
    fishbone_3m: pd.DataFrame,
    month_labels: list[str],
    source_name: str,
    report_period_label: str,
) -> bytes:
    """Build the Fishbone Analysis .docx report.

    Only Locations, Resolution Codes, and Service Offerings with > 0 tickets in the
    latest month are included. Priority 1 & 2 incidents are listed at the top.
    """
    doc = Document()
    latest_month_col = month_labels[-1]

    # Filter to locations that have > 0 tickets in the latest month
    loc_pivot = (
        fishbone_3m.groupby(["_Region", "_MonthLabel"], dropna=False)
        .size()
        .unstack("_MonthLabel", fill_value=0)
        .reindex(columns=month_labels, fill_value=0)
    )
    if not loc_pivot.empty:
        loc_pivot = loc_pivot.loc[loc_pivot[latest_month_col] > 0]
    loc_pivot["Tickets"] = loc_pivot[month_labels].sum(axis=1)
    loc_summary = (
        loc_pivot.reset_index()
        .rename(columns={"_Region": "Location"})
        .sort_values(["Tickets", "Location"], ascending=[False, True])
    )

    active_regions = set(loc_summary["Location"].tolist())
    filtered_3m = fishbone_3m.loc[fishbone_3m["_Region"].isin(active_regions)].copy()
    total_tickets = int(loc_summary["Tickets"].sum()) if not loc_summary.empty else 0

    # Title & Metadata Header
    h1 = doc.add_heading("Incident summary", level=1)
    h1.runs[0].font.color.rgb = RGBColor(20, 33, 61)

    meta_p = doc.add_paragraph()
    meta_run = meta_p.add_run(
        f"Source: {source_name}   |   Tickets in reporting period: {total_tickets:,}   |   Created: {date.today().strftime('%d %b %Y')}"
    )
    meta_run.font.size = Pt(9.5)
    meta_run.font.color.rgb = RGBColor(75, 85, 99)

    desc_p = doc.add_paragraph(
        f"This Fishbone analysis compares the three-month window ({', '.join(month_labels)}) ending in {report_period_label}. "
        f"Only rows (Locations, Resolution Codes, and Service Offerings) with at least 1 ticket in {latest_month_col} are included."
    )
    desc_p.runs[0].font.size = Pt(9.5)

    # ------------------------------------------------------------------
    # Top Section: Priority 1 & 2 Incidents Table (Latest Month)
    # ------------------------------------------------------------------
    latest_1m = fishbone_3m.loc[fishbone_3m["_MonthLabel"] == latest_month_col].copy()
    p12 = latest_1m.loc[
        latest_1m["Priority"].astype(str).isin(["1 - Critical", "2 - High"])
    ].sort_values(["Priority", "Created"], ascending=[True, False])

    doc.add_heading(f"Priority 1 & 2 incidents ({latest_month_col})", level=2)
    if p12.empty:
        p_none = doc.add_paragraph(f"No Priority 1 (Critical) or Priority 2 (High) incidents recorded in {latest_month_col}.")
        p_none.runs[0].font.size = Pt(9.5)
    else:
        p_headers = ["Number", "Priority", "Location", "Service Offering", "Resolution Code Type", "Short Description"]
        p_tbl = doc.add_table(rows=1, cols=len(p_headers))
        _set_table_borders(p_tbl)
        for idx, text in enumerate(p_headers):
            cell = p_tbl.rows[0].cells[idx]
            _set_cell_shading(cell, "7F1D1D")
            _format_cell(cell, text, bold=True, color_rgb=(255, 255, 255))
        for _, prow in p12.iterrows():
            cells = p_tbl.add_row().cells
            _format_cell(cells[0], str(prow.get("Number", "")), bold=True)
            _format_cell(cells[1], str(prow.get("Priority", "")))
            _format_cell(cells[2], str(prow.get("_Region", "")))
            _format_cell(cells[3], str(prow.get("_ServiceOffering", "")))
            _format_cell(cells[4], str(prow.get("_ResolutionCode", "")))
            _format_cell(cells[5], str(prow.get("Short Description", "") or prow.get("Description", ""))[:120])

    # ------------------------------------------------------------------
    # Section 1: Tickets by location (only > 0 in latest month)
    # ------------------------------------------------------------------
    doc.add_heading("Tickets by location", level=2)
    loc_headers = ["Location", "Tickets"] + month_labels
    loc_table = doc.add_table(rows=1, cols=len(loc_headers))
    _set_table_borders(loc_table)

    for idx, text in enumerate(loc_headers):
        cell = loc_table.rows[0].cells[idx]
        _set_cell_shading(cell, "1E293B")
        _format_cell(cell, text, bold=True, color_rgb=(255, 255, 255), align_right=(idx > 0))

    for _, row in loc_summary.iterrows():
        cells = loc_table.add_row().cells
        _format_cell(cells[0], row["Location"], bold=False)
        _format_cell(cells[1], int(row["Tickets"]), bold=True, align_right=True)
        for m_idx, m_label in enumerate(month_labels, start=2):
            _format_cell(cells[m_idx], int(row[m_label]), align_right=True)

    if not loc_summary.empty:
        total_cells = loc_table.add_row().cells
        for c in total_cells:
            _set_cell_shading(c, "E2E8F0")
        _format_cell(total_cells[0], "Total", bold=True)
        _format_cell(total_cells[1], int(loc_summary["Tickets"].sum()), bold=True, align_right=True)
        for m_idx, m_label in enumerate(month_labels, start=2):
            _format_cell(total_cells[m_idx], int(loc_summary[m_label].sum()), bold=True, align_right=True)

    # ------------------------------------------------------------------
    # Section 2: Per-location hierarchical tables (only > 0 in latest month)
    # ------------------------------------------------------------------
    detail_headers = ["Resolution code", "Service offering", "Tickets"] + month_labels

    for _, loc_row in loc_summary.iterrows():
        region_name = loc_row["Location"]
        region_df = filtered_3m.loc[filtered_3m["_Region"] == region_name]

        pivot = (
            region_df.groupby(["_ResolutionCode", "_ServiceOffering", "_MonthLabel"], dropna=False)
            .size()
            .unstack("_MonthLabel", fill_value=0)
            .reindex(columns=month_labels, fill_value=0)
        )
        # Keep ONLY Service Offering rows with > 0 count in the latest month
        if not pivot.empty:
            pivot = pivot.loc[pivot[latest_month_col] > 0]
        if pivot.empty:
            continue

        pivot["Tickets"] = pivot[month_labels].sum(axis=1)
        flat = pivot.reset_index()

        # Group totals only over remaining active rows (so Resolution Codes with 0 in latest month are automatically excluded)
        code_totals = (
            flat.groupby("_ResolutionCode", dropna=False)[["Tickets"] + month_labels]
            .sum()
        )
        code_totals = code_totals.loc[code_totals[latest_month_col] > 0].sort_values(
            ["Tickets", "_ResolutionCode"], ascending=[False, True]
        )
        if code_totals.empty:
            continue

        region_active_total = int(code_totals["Tickets"].sum())
        doc.add_heading(f"{region_name} – {region_active_total:,} tickets", level=2)

        tbl = doc.add_table(rows=1, cols=len(detail_headers))
        _set_table_borders(tbl)
        for idx, text in enumerate(detail_headers):
            cell = tbl.rows[0].cells[idx]
            _set_cell_shading(cell, "1E293B")
            _format_cell(cell, text, bold=True, color_rgb=(255, 255, 255), align_right=(idx >= 2))

        for res_code, code_row in code_totals.iterrows():
            grp_cells = tbl.add_row().cells
            for c in grp_cells:
                _set_cell_shading(c, "DBEAFE")
            _format_cell(grp_cells[0], res_code, bold=True, color_rgb=(30, 58, 138))
            _format_cell(grp_cells[1], "", bold=True)
            _format_cell(grp_cells[2], int(code_row["Tickets"]), bold=True, align_right=True)
            for m_idx, m_label in enumerate(month_labels, start=3):
                _format_cell(grp_cells[m_idx], int(code_row[m_label]), bold=True, align_right=True)

            svc_rows = flat.loc[flat["_ResolutionCode"] == res_code].sort_values(
                ["Tickets", "_ServiceOffering"], ascending=[False, True]
            )
            for _, s_row in svc_rows.iterrows():
                s_cells = tbl.add_row().cells
                _format_cell(s_cells[0], "")
                _format_cell(s_cells[1], s_row["_ServiceOffering"])
                _format_cell(s_cells[2], int(s_row["Tickets"]), align_right=True)
                for m_idx, m_label in enumerate(month_labels, start=3):
                    _format_cell(s_cells[m_idx], int(s_row[m_label]), align_right=True)

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()
