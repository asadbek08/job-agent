"""Dual spreadsheet tracker: local styled Excel workbook + live Google Sheets sync."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from src.config import AppConfig
from src.db import JobDatabase
from src.google_auth import load_google_credentials

STAGE_LABELS: dict[str, str] = {
    "offer": "Offer",
    "interview": "Interview Invitation",
    "assessment": "Assessment / Test",
    "received": "Application Received",
    "applied": "Applied (Waiting)",
    "rejected": "Rejected",
    "ignored": "Ignored (14d+)",
    "external_ready": "External ATS Ready",
    "needs_review": "Needs Review",
    "dry_run_ready": "Dry Run Ready",
    "skipped": "Skipped",
    "failed": "Failed",
}

EMAIL_CLASS_LABELS: dict[str, str] = {
    "offer": "Offer",
    "interview": "Interview Invitation",
    "assessment": "Assessment / Test",
    "rejected": "Rejected",
    "application_received": "Application Received",
    "other_job_update": "Recruiter Update",
}

# Hex colors (fill, font)
STAGE_HEX_COLORS: dict[str, tuple[str, str]] = {
    "offer": ("D1FAE5", "065F46"),
    "interview": ("DCFCE7", "166534"),
    "assessment": ("CCFBF1", "115E59"),
    "received": ("DBEAFE", "1E40AF"),
    "applied": ("E0E7FF", "3730A3"),
    "rejected": ("FEE2E2", "991B1B"),
    "ignored": ("E5E7EB", "374151"),
    "external_ready": ("FEF3C7", "92400E"),
    "needs_review": ("FFEDD5", "9A3412"),
    "dry_run_ready": ("EDE9FE", "5B21B6"),
    "skipped": ("F3F4F6", "6B7280"),
    "failed": ("FECACA", "7F1D1D"),
}

EMAIL_CLASS_HEX_COLORS: dict[str, tuple[str, str]] = {
    "Offer": ("D1FAE5", "065F46"),
    "Interview Invitation": ("DCFCE7", "166534"),
    "Assessment / Test": ("CCFBF1", "115E59"),
    "Rejected": ("FEE2E2", "991B1B"),
    "Application Received": ("DBEAFE", "1E40AF"),
    "Recruiter Update": ("FEF3C7", "92400E"),
}

APP_HEADERS = [
    "Date",
    "Stage",
    "Fit Score",
    "Company",
    "Role",
    "Location",
    "Work Mode",
    "Salary",
    "Channel",
    "CV Used",
    "Job Summary",
    "Fit Analysis",
    "Matched Skills",
    "Missing Skills",
    "Days Waiting",
    "Last Email Date",
    "Last Email From",
    "Last Email Update",
    "LinkedIn URL",
    "External URL",
    "Job ID",
]

APP_PIXEL_WIDTHS = [
    105,  # Date
    165,  # Stage
    85,   # Fit Score
    185,  # Company
    240,  # Role
    170,  # Location
    105,  # Work Mode
    125,  # Salary
    115,  # Channel
    90,   # CV Used
    360,  # Job Summary
    340,  # Fit Analysis
    220,  # Matched Skills
    200,  # Missing Skills
    100,  # Days Waiting
    140,  # Last Email Date
    200,  # Last Email From
    340,  # Last Email Update
    95,   # LinkedIn URL
    115,  # External URL
    135,  # Job ID
]

EMAIL_HEADERS = [
    "Received At",
    "Outcome",
    "Confidence",
    "Company",
    "Matched Role",
    "From",
    "Subject",
    "AI Summary",
    "Job ID",
]

EMAIL_PIXEL_WIDTHS = [
    155,  # Received At
    165,  # Outcome
    95,   # Confidence
    165,  # Company
    225,  # Matched Role
    240,  # From
    300,  # Subject
    430,  # AI Summary
    150,  # Job ID
]

# Executive 13-column Dashboard grid (A:M, total 1244px — fits cleanly in viewport)
# Card 1 (B:C)=285px | D=18 | Card 2 (E:F)=285px | G=20 | Card 3 (H:I)=285px | J=18 | Card 4 (K:L)=285px
DASH_PIXEL_WIDTHS = [
    24,   # A: Left margin
    210,  # B: Card 1L / Stage / Action Company
    75,   # C: Card 1R / Count / Fit
    18,   # D: Gutter / Role merge start
    180,  # E: Card 2L / Sparkline / Role merge end
    105,  # F: Card 2R / Share % / Stage badge
    20,   # G: Center gutter
    180,  # H: Card 3L / Email Company
    105,  # I: Card 3R / Email Date
    18,   # J: Gutter / Email Summary merge start
    165,  # K: Card 4L / Email Summary merge end
    120,  # L: Card 4R / Email Outcome badge
    24,   # M: Right margin
]

DASH_NUM_COLS = len(DASH_PIXEL_WIDTHS)  # 13 (A..M)
DASH_NUM_ROWS = 30                      # Rows 1..30


def _parse_skills(raw_json: str | None) -> str:
    if not raw_json:
        return ""
    try:
        items = json.loads(raw_json)
        if isinstance(items, list):
            return ", ".join(str(x) for x in items[:12])
    except Exception:
        pass
    return ""


def _days_since(iso_ts: str | None) -> int | str:
    if not iso_ts:
        return ""
    try:
        dt = datetime.fromisoformat(iso_ts[:19])
        return max(0, (datetime.now() - dt).days)
    except Exception:
        return ""


def _pick_priority_apps(apps: list[dict[str, Any]], limit: int = 7) -> list[dict[str, Any]]:
    """Select top actionable and active applications for the Dashboard Priority Queue."""
    priority_rank = {
        "offer": 0,
        "interview": 1,
        "assessment": 2,
        "external_ready": 3,
        "needs_review": 4,
        "received": 5,
        "applied": 6,
    }
    candidates = [
        a for a in apps
        if (a.get("pipeline_stage") or a.get("status") or "") in priority_rank
    ]
    candidates.sort(
        key=lambda a: (
            priority_rank.get(a.get("pipeline_stage") or a.get("status") or "", 99),
            -int(a.get("fit_score") or 0),
        )
    )
    return candidates[:limit]


def _pick_recent_emails(events: list[dict[str, Any]], limit: int = 7) -> list[dict[str, Any]]:
    relevant = [e for e in events if e.get("classification") != "unrelated"]
    return relevant[:limit]


def _build_dashboard_grid(
    summary: dict[str, Any],
    generated_at: str,
    apps: list[dict[str, Any]],
    events: list[dict[str, Any]],
    *,
    for_google_sheets: bool = False,
    candidate_name: str = "",
) -> list[list[Any]]:
    """Build a 30x13 executive BI dashboard grid with KPI cards, funnel, sparklines, and live queues."""
    grid: list[list[Any]] = [["" for _ in range(DASH_NUM_COLS)] for _ in range(DASH_NUM_ROWS)]

    # Rows 2–3 (idx 1–2): Dark Navy Executive Hero Banner (B2:L3)
    grid[1][1] = "AI JOB APPLICATION TRACKER"
    grid[1][8] = "●  LIVE LINKEDIN + GMAIL PIPELINE"
    subtitle_owner = f"{candidate_name}  •  " if candidate_name else ""
    grid[2][1] = f"{subtitle_owner}Autonomous Applications, Fit Analysis & Recruiter Tracking"
    grid[2][8] = f"Last synced: {generated_at}"

    # Rows 5–7 (idx 4–6): 4 Executive KPI Cards (B:C, E:F, H:I, K:L)
    positive_total = (
        int(summary.get("invitations_or_interviews", 0))
        + int(summary.get("assessments", 0))
        + int(summary.get("offers", 0))
    )
    action_needed = int(summary.get("external_ready", 0)) + int(summary.get("needs_review", 0))

    # Card 1: Total Applied
    grid[4][1] = "TOTAL APPLIED"
    grid[5][1] = int(summary.get("total_applied", 0))
    grid[6][1] = f"{summary.get('total_evaluated', 0)} roles evaluated  •  {summary.get('skipped', 0)} skipped"

    # Card 2: Waiting for Reply
    grid[4][4] = "ACTIVE / WAITING"
    grid[5][4] = int(summary.get("waiting_response", 0))
    grid[6][4] = f"{summary.get('matched_emails', 0)} recruiter emails matched"

    # Card 3: Interviews & Offers
    grid[4][7] = "INTERVIEWS & OFFERS"
    grid[5][7] = positive_total
    grid[6][7] = f"Response rate: {summary.get('response_rate_pct', 0)}%  •  {summary.get('interview_rate_pct', 0)}% positive"

    # Card 4: Action Needed
    grid[4][10] = "ACTION REQUIRED"
    grid[5][10] = action_needed
    grid[6][10] = f"{summary.get('external_ready', 0)} External ATS  •  {summary.get('needs_review', 0)} needs review"

    # Rows 9–19 (idx 8–18): Left Panel — Pipeline Breakdown Table (B9:F19)
    # (Right Panel H9:L19 hosts the pixel-aligned embedded Donut Chart)
    grid[8][1] = "PIPELINE BREAKDOWN"
    grid[9][1] = "STAGE"
    grid[9][2] = "COUNT"
    grid[9][4] = "DISTRIBUTION"
    grid[9][5] = "SHARE"

    funnel_items = [
        ("Waiting for Reply", int(summary.get("waiting_response", 0)), "#2563EB"),
        ("Invitations / Interviews", int(summary.get("invitations_or_interviews", 0)), "#10B981"),
        ("Assessments / Tests", int(summary.get("assessments", 0)), "#06B6D4"),
        ("Offers", int(summary.get("offers", 0)), "#059669"),
        ("Rejected", int(summary.get("rejected", 0)), "#EF4444"),
        ("Ignored (14d+ No Reply)", int(summary.get("ignored", 0)), "#64748B"),
        ("External ATS Ready", int(summary.get("external_ready", 0)), "#F59E0B"),
        ("Needs Review", int(summary.get("needs_review", 0)), "#F97316"),
    ]
    funnel_total = sum(v for _, v, _ in funnel_items) or 1

    for offset, (label, count, color_hex) in enumerate(funnel_items):
        r = 10 + offset  # Rows 11..18 (1-indexed)
        row_num = r + 1
        grid[r][1] = label
        grid[r][2] = count
        if for_google_sheets:
            grid[r][4] = (
                f'=IF(C{row_num}>0, '
                f'SPARKLINE(C{row_num}, {{"charttype","bar";"max",MAX($C$11:$C$18);"color1","{color_hex}"}}), "")'
            )
            grid[r][5] = f'=IF(SUM($C$11:$C$18)>0, C{row_num}/SUM($C$11:$C$18), 0)'
        else:
            pct = round((count / funnel_total) * 100, 1)
            blocks = int(round((count / max(1, max(v for _, v, _ in funnel_items))) * 10))
            grid[r][4] = ("█" * blocks) if count > 0 else "—"
            grid[r][5] = f"{pct:.1f}%"

    # Row 19 (idx 18): Total Footer Row
    grid[18][1] = "Total Active Pipeline"
    grid[18][2] = "=SUM(C11:C18)" if for_google_sheets else sum(v for _, v, _ in funnel_items)
    grid[18][4] = f"{summary.get('skipped', 0)} low-fit filtered out"
    grid[18][5] = "100.0%"

    # Rows 21–29 (idx 20–28): Bottom Two Executive Panels
    # Left Bottom Card (B21:F29): Priority & Active Applications
    grid[20][1] = "PRIORITY & ACTIVE APPLICATIONS"
    grid[21][1] = "COMPANY"
    grid[21][2] = "FIT"
    grid[21][3] = "ROLE"
    grid[21][5] = "STAGE"

    priority_apps = _pick_priority_apps(apps, limit=7)
    for idx, app in enumerate(priority_apps):
        r = 22 + idx  # Rows 23..29
        company = app.get("company") or ""
        url = app.get("external_apply_url") or app.get("url") or ""
        stage_key = app.get("pipeline_stage") or app.get("status") or ""
        stage_label = STAGE_LABELS.get(stage_key, stage_key)
        if for_google_sheets and url:
            safe_co = company.replace('"', "'")
            grid[r][1] = f'=HYPERLINK("{url}", "{safe_co}")'
        else:
            grid[r][1] = company
        grid[r][2] = int(app.get("fit_score") or 0)
        grid[r][3] = (app.get("title") or "")[:55]
        grid[r][5] = stage_label

    # Right Bottom Card (H21:L29): Recent Recruiter Emails
    grid[20][7] = "RECENT RECRUITER EMAILS"
    grid[21][7] = "COMPANY"
    grid[21][8] = "DATE"
    grid[21][9] = "UPDATE SUMMARY"
    grid[21][11] = "OUTCOME"

    recent_emails = _pick_recent_emails(events, limit=7)
    for idx, ev in enumerate(recent_emails):
        r = 22 + idx  # Rows 23..29
        cls_raw = ev.get("classification", "")
        cls_label = EMAIL_CLASS_LABELS.get(cls_raw, cls_raw)
        summary_text = ev.get("ai_summary") or ev.get("subject") or ""
        if len(summary_text) > 72:
            summary_text = summary_text[:69].rstrip() + "..."
        grid[r][7] = ev.get("matched_company") or ev.get("job_company") or "Unknown"
        grid[r][8] = (ev.get("received_at") or "")[:10]
        grid[r][9] = summary_text
        grid[r][11] = cls_label

    return grid


def _build_application_rows(apps: list[dict[str, Any]], for_google_sheets: bool = False) -> list[list[Any]]:
    rows: list[list[Any]] = []
    for a in apps:
        stage_key = a.get("pipeline_stage") or a.get("status") or "skipped"
        stage_label = STAGE_LABELS.get(stage_key, stage_key)
        channel = (
            "Gmail Import"
            if str(a.get("job_id", "")).startswith("gmail_")
            else ("Easy Apply" if a.get("is_easy_apply") else "External ATS")
        )
        cv_mode = a.get("cv_mode") or (
            "default" if any(k in (a.get("pdf_path") or "") for k in ("base_cv.pdf", "Dec2026.pdf")) else ("tailored" if a.get("pdf_path") else "")
        )
        days_wait = (
            _days_since(a.get("last_email_at") or a.get("applied_at") or a.get("created_at"))
            if stage_key in ("applied", "received", "ignored")
            else ""
        )
        linkedin_url = a.get("url") or ""
        ext_url = a.get("external_apply_url") or ""
        if for_google_sheets:
            linkedin_cell = f'=HYPERLINK("{linkedin_url}", "LinkedIn")' if linkedin_url else ""
            ext_cell = f'=HYPERLINK("{ext_url}", "Company Portal")' if ext_url else ""
        else:
            linkedin_cell = linkedin_url
            ext_cell = ext_url

        rows.append([
            a.get("created_date", ""),
            stage_label,
            int(a.get("fit_score") or 0),
            a.get("company", ""),
            a.get("title", ""),
            a.get("location", ""),
            a.get("work_mode") or "Unspecified",
            a.get("salary_info") or "Not listed",
            channel,
            cv_mode,
            a.get("job_summary") or a.get("reason") or "",
            a.get("reason") or "",
            _parse_skills(a.get("matched_skills_json")),
            _parse_skills(a.get("missing_skills_json")),
            days_wait,
            (a.get("last_email_at") or "").replace("T", " ")[:16],
            a.get("last_email_from") or "",
            a.get("last_email_summary") or "",
            linkedin_cell,
            ext_cell,
            a.get("job_id", ""),
        ])
    return rows


def _build_email_rows(events: list[dict[str, Any]]) -> list[list[Any]]:
    rows: list[list[Any]] = []
    for e in events:
        cls_raw = e.get("classification", "")
        if cls_raw == "unrelated":
            continue
        cls_label = EMAIL_CLASS_LABELS.get(cls_raw, cls_raw)
        rows.append([
            (e.get("received_at") or "").replace("T", " ")[:16],
            cls_label,
            f"{int(round(float(e.get('confidence') or 0.0) * 100))}%",
            e.get("matched_company") or e.get("job_company") or "",
            e.get("job_title") or "",
            e.get("sender") or "",
            e.get("subject") or "",
            e.get("ai_summary") or "",
            e.get("matched_job_id") or "",
        ])
    return rows


def export_excel_tracker(db: JobDatabase, xlsx_path: Path, *, candidate_name: str = "") -> Path:
    """Export SQLite applications + email events to a polished multi-tab Excel workbook."""
    xlsx_path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()

    header_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
    canvas_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
    white_fill = PatternFill(start_color="FFFFFF", end_color="FFFFFF", fill_type="solid")
    soft_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
    zebra_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")

    header_font = Font(name="Calibri", color="FFFFFF", bold=True, size=10)
    bold_font = Font(name="Calibri", bold=True, size=10, color="0F172A")
    body_font = Font(name="Calibri", size=10, color="0F172A")
    muted_font = Font(name="Calibri", size=9, color="64748B")
    subhdr_font = Font(name="Calibri", size=9, bold=True, color="475569")

    thin_side = Side(style="thin", color="CBD5E1")
    grid_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    summary = db.get_pipeline_summary()
    apps = db.list_all_applications(include_skipped=True)
    events = db.list_email_events()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

    # 1) Dashboard Tab
    ws_dash = wb.active
    ws_dash.title = "Dashboard"
    ws_dash.views.sheetView[0].showGridLines = False
    dash_grid = _build_dashboard_grid(summary, now_str, apps, events, for_google_sheets=False, candidate_name=candidate_name)

    for r_idx, row in enumerate(dash_grid, start=1):
        ws_dash.append(row)
        for c_idx in range(1, DASH_NUM_COLS + 1):
            ws_dash.cell(r_idx, c_idx).fill = canvas_fill
            ws_dash.cell(r_idx, c_idx).font = body_font

    # Hero Banner B2:L3
    ws_dash.merge_cells("B2:H2")
    ws_dash.merge_cells("I2:L2")
    ws_dash.merge_cells("B3:H3")
    ws_dash.merge_cells("I3:L3")
    for r in (2, 3):
        for c in range(2, 13):
            ws_dash.cell(r, c).fill = header_fill
    ws_dash["B2"].font = Font(name="Calibri", color="FFFFFF", bold=True, size=15)
    ws_dash["I2"].font = Font(name="Calibri", color="38BDF8", bold=True, size=9)
    ws_dash["I2"].alignment = Alignment(horizontal="right", vertical="center")
    ws_dash["B3"].font = Font(name="Calibri", color="CBD5E1", size=10)
    ws_dash["I3"].font = Font(name="Calibri", color="94A3B8", size=9)
    ws_dash["I3"].alignment = Alignment(horizontal="right", vertical="center")

    # 4 KPI Cards (B5:C7, E5:F7, H5:I7, K5:L7)
    kpi_cards = [
        (2, 3, "0F172A"),
        (5, 6, "1D4ED8"),
        (8, 9, "059669"),
        (11, 12, "D97706"),
    ]
    for c1, c2, accent_hex in kpi_cards:
        accent_top = Side(style="thick", color=accent_hex)
        for r in (5, 6, 7):
            ws_dash.merge_cells(start_row=r, start_column=c1, end_row=r, end_column=c2)
            for c in (c1, c2):
                cell = ws_dash.cell(r, c)
                cell.fill = white_fill
                cell.border = Border(
                    top=accent_top if r == 5 else None,
                    bottom=thin_side if r == 7 else None,
                    left=thin_side if c == c1 else None,
                    right=thin_side if c == c2 else None,
                )
        ws_dash.cell(5, c1).font = Font(name="Calibri", size=9, bold=True, color="64748B")
        ws_dash.cell(6, c1).font = Font(name="Calibri", size=22, bold=True, color=accent_hex)
        ws_dash.cell(7, c1).font = muted_font

    # Pipeline Breakdown Card B9:F19
    ws_dash.merge_cells("B9:F9")
    for r in range(9, 20):
        for c in range(2, 7):
            cell = ws_dash.cell(r, c)
            cell.fill = soft_fill if r in (10, 19) else white_fill
            cell.border = Border(bottom=thin_side)
    ws_dash["B9"].font = Font(name="Calibri", size=11, bold=True, color="0F172A")
    for c in (2, 3, 5, 6):
        ws_dash.cell(10, c).font = subhdr_font
    for r in range(11, 20):
        ws_dash.cell(r, 2).font = bold_font if r == 19 else body_font
        ws_dash.cell(r, 3).font = bold_font
        ws_dash.cell(r, 3).alignment = Alignment(horizontal="center", vertical="center")
        ws_dash.cell(r, 6).alignment = Alignment(horizontal="right", vertical="center")

    # Bottom Panels B21:F29 & H21:L29
    ws_dash.merge_cells("B21:F21")
    ws_dash.merge_cells("H21:L21")
    for r in range(21, 30):
        ws_dash.merge_cells(start_row=r, start_column=4, end_row=r, end_column=5) if r >= 22 else None
        ws_dash.merge_cells(start_row=r, start_column=10, end_row=r, end_column=11) if r >= 22 else None
        for c in list(range(2, 7)) + list(range(8, 13)):
            cell = ws_dash.cell(r, c)
            cell.fill = soft_fill if r == 22 else white_fill
            cell.border = Border(bottom=thin_side)
            cell.alignment = Alignment(wrap_text=True, vertical="center")
    ws_dash["B21"].font = Font(name="Calibri", size=11, bold=True, color="0F172A")
    ws_dash["H21"].font = Font(name="Calibri", size=11, bold=True, color="0F172A")
    for c in (2, 3, 4, 6, 8, 9, 10, 12):
        ws_dash.cell(22, c).font = subhdr_font

    for idx, px in enumerate(DASH_PIXEL_WIDTHS, start=1):
        ws_dash.column_dimensions[get_column_letter(idx)].width = max(3, round(px / 7.5))

    # 2) Applications Tab
    ws_apps = wb.create_sheet("Applications")
    ws_apps.append(APP_HEADERS)
    ws_apps.row_dimensions[1].height = 28
    for c_idx in range(1, len(APP_HEADERS) + 1):
        cell = ws_apps.cell(1, c_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")

    app_rows = _build_application_rows(apps, for_google_sheets=False)
    for r_offset, (raw_app, row_vals) in enumerate(zip(apps, app_rows), start=2):
        ws_apps.append(row_vals)
        is_even = r_offset % 2 == 0
        for c_idx in range(1, len(APP_HEADERS) + 1):
            c = ws_apps.cell(r_offset, c_idx)
            c.font = body_font
            c.border = grid_border
            if is_even:
                c.fill = zebra_fill
            c.alignment = Alignment(wrap_text=True, vertical="center")

        stage_key = raw_app.get("pipeline_stage") or raw_app.get("status") or "skipped"
        fill_hex, font_hex = STAGE_HEX_COLORS.get(stage_key, ("FFFFFF", "111827"))
        stage_cell = ws_apps.cell(r_offset, 2)
        stage_cell.fill = PatternFill(start_color=fill_hex, end_color=fill_hex, fill_type="solid")
        stage_cell.font = Font(name="Calibri", color=font_hex, bold=True, size=10)
        stage_cell.alignment = Alignment(horizontal="center", vertical="center")

        for center_col in (1, 3, 7, 9, 10, 15):
            ws_apps.cell(r_offset, center_col).alignment = Alignment(horizontal="center", vertical="center")

        for url_col, label in ((19, "LinkedIn"), (20, "Portal")):
            u = ws_apps.cell(r_offset, url_col).value
            if isinstance(u, str) and u.startswith("http"):
                cell = ws_apps.cell(r_offset, url_col)
                cell.hyperlink = u
                cell.value = label
                cell.font = Font(name="Calibri", color="2563EB", underline="single", size=10)
                cell.alignment = Alignment(horizontal="center", vertical="center")

    ws_apps.freeze_panes = "A2"
    ws_apps.auto_filter.ref = f"A1:{get_column_letter(len(APP_HEADERS))}{max(1, len(app_rows) + 1)}"
    for idx, px in enumerate(APP_PIXEL_WIDTHS, start=1):
        ws_apps.column_dimensions[get_column_letter(idx)].width = max(11, round(px / 7.5))

    # 3) Email Log Tab
    ws_mail = wb.create_sheet("Email Log")
    ws_mail.append(EMAIL_HEADERS)
    ws_mail.row_dimensions[1].height = 28
    for c_idx in range(1, len(EMAIL_HEADERS) + 1):
        cell = ws_mail.cell(1, c_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")

    email_rows = _build_email_rows(events)
    for r_offset, row_vals in enumerate(email_rows, start=2):
        ws_mail.append(row_vals)
        is_even = r_offset % 2 == 0
        for c_idx in range(1, len(EMAIL_HEADERS) + 1):
            c = ws_mail.cell(r_offset, c_idx)
            c.font = body_font
            c.border = grid_border
            if is_even:
                c.fill = zebra_fill
            c.alignment = Alignment(wrap_text=True, vertical="center")
        bg, fg = EMAIL_CLASS_HEX_COLORS.get(str(row_vals[1]), ("F3F4F6", "374151"))
        oc = ws_mail.cell(r_offset, 2)
        oc.fill = PatternFill(start_color=bg, end_color=bg, fill_type="solid")
        oc.font = Font(name="Calibri", color=fg, bold=True, size=10)
        oc.alignment = Alignment(horizontal="center", vertical="center")
        ws_mail.cell(r_offset, 3).alignment = Alignment(horizontal="center", vertical="center")

    ws_mail.freeze_panes = "A2"
    ws_mail.auto_filter.ref = f"A1:{get_column_letter(len(EMAIL_HEADERS))}{max(1, len(email_rows) + 1)}"
    for idx, px in enumerate(EMAIL_PIXEL_WIDTHS, start=1):
        ws_mail.column_dimensions[get_column_letter(idx)].width = max(11, round(px / 7.5))

    wb.save(xlsx_path)
    return xlsx_path


def _hex_to_rgb01(hex_str: str) -> dict[str, float]:
    h = hex_str.lstrip("#")
    return {
        "red": int(h[0:2], 16) / 255.0,
        "green": int(h[2:4], 16) / 255.0,
        "blue": int(h[4:6], 16) / 255.0,
    }


def _color_style(hex_str: str) -> dict[str, Any]:
    return {"rgbColor": _hex_to_rgb01(hex_str)}


def sync_google_sheet(cfg: AppConfig, db: JobDatabase) -> str | None:
    """Create (if needed), push data, and apply executive formatting across all 3 Google Sheet tabs."""
    creds = load_google_credentials(cfg.google_token_path, cfg.google_credentials_path, interactive=False)
    if not creds:
        return None

    from googleapiclient.discovery import build

    service = build("sheets", "v4", credentials=creds, cache_discovery=False)
    sheet_id = (cfg.google_sheet_id or os.getenv("GOOGLE_SHEET_ID", "")).strip()

    if not sheet_id:
        created = service.spreadsheets().create(
            body={
                "properties": {"title": cfg.search.get("tracking", {}).get("spreadsheet_title") or "AI Job Application Tracker"},
                "sheets": [
                    {"properties": {"title": "Dashboard"}},
                    {"properties": {"title": "Applications"}},
                    {"properties": {"title": "Email Log"}},
                ],
            }
        ).execute()
        sheet_id = created["spreadsheetId"]
        env_path = cfg.root_dir / ".env"
        if env_path.exists():
            content = env_path.read_text(encoding="utf-8")
            if "GOOGLE_SHEET_ID=" in content:
                lines = [
                    f"GOOGLE_SHEET_ID={sheet_id}" if ln.startswith("GOOGLE_SHEET_ID=") else ln
                    for ln in content.splitlines()
                ]
                env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            else:
                env_path.write_text(content.rstrip() + f"\nGOOGLE_SHEET_ID={sheet_id}\n", encoding="utf-8")
        cfg.google_sheet_id = sheet_id

    meta = service.spreadsheets().get(spreadsheetId=sheet_id).execute()
    existing_titles = {s["properties"]["title"] for s in meta.get("sheets", [])}
    add_reqs = [
        {"addSheet": {"properties": {"title": t}}}
        for t in ("Dashboard", "Applications", "Email Log")
        if t not in existing_titles
    ]
    if add_reqs:
        service.spreadsheets().batchUpdate(spreadsheetId=sheet_id, body={"requests": add_reqs}).execute()
        meta = service.spreadsheets().get(spreadsheetId=sheet_id).execute()

    summary = db.get_pipeline_summary()
    apps = db.list_all_applications(include_skipped=True)
    events = db.list_email_events()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

    candidate_name = str(cfg.profile.get("identity", {}).get("full_name", "")).strip()
    dash_vals = _build_dashboard_grid(summary, now_str, apps, events, for_google_sheets=True, candidate_name=candidate_name)
    app_vals = [APP_HEADERS] + _build_application_rows(apps, for_google_sheets=True)
    mail_vals = [EMAIL_HEADERS] + _build_email_rows(events)

    # First ensure Dashboard has at least DASH_NUM_COLS x DASH_NUM_ROWS and unmerge old Dashboard cells before clearing/writing
    sheets_by_title = {s["properties"]["title"]: s for s in meta.get("sheets", [])}
    dash_s = sheets_by_title.get("Dashboard")
    if dash_s:
        dsid = dash_s["properties"]["sheetId"]
        pre_reqs: list[dict[str, Any]] = [
            {
                "updateSheetProperties": {
                    "properties": {
                        "sheetId": dsid,
                        "gridProperties": {"columnCount": DASH_NUM_COLS, "rowCount": DASH_NUM_ROWS, "hideGridlines": True, "frozenRowCount": 0},
                    },
                    "fields": "gridProperties(columnCount,rowCount,hideGridlines,frozenRowCount)",
                }
            },
            {
                "unmergeCells": {
                    "range": {"sheetId": dsid, "startRowIndex": 0, "endRowIndex": DASH_NUM_ROWS, "startColumnIndex": 0, "endColumnIndex": DASH_NUM_COLS}
                }
            },
        ]
        service.spreadsheets().batchUpdate(spreadsheetId=sheet_id, body={"requests": pre_reqs}).execute()

    # Clear existing ranges cleanly before writing fresh rows
    service.spreadsheets().values().batchClear(
        spreadsheetId=sheet_id,
        body={"ranges": ["Dashboard!A1:M35", "Applications!A1:Z500", "Email Log!A1:Z500"]},
    ).execute()

    service.spreadsheets().values().batchUpdate(
        spreadsheetId=sheet_id,
        body={
            "valueInputOption": "USER_ENTERED",
            "data": [
                {"range": "Dashboard!A1", "values": dash_vals},
                {"range": "Applications!A1", "values": app_vals},
                {"range": "Email Log!A1", "values": mail_vals},
            ],
        },
    ).execute()

    meta = service.spreadsheets().get(spreadsheetId=sheet_id).execute()
    _apply_google_sheet_formatting(
        service,
        meta,
        app_row_count=len(app_vals),
        email_row_count=len(mail_vals),
    )

    return f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit"


def _apply_google_sheet_formatting(
    service: Any,
    spreadsheet_meta: dict[str, Any],
    *,
    app_row_count: int,
    email_row_count: int,
) -> None:
    """Apply cohesive, idempotent executive BI formatting across Dashboard, Applications, and Email Log."""
    sheet_id = spreadsheet_meta["spreadsheetId"]
    sheets_by_title = {s["properties"]["title"]: s for s in spreadsheet_meta["sheets"]}

    navy = _hex_to_rgb01("0F172A")
    slate_sub = _hex_to_rgb01("475569")
    slate_muted = _hex_to_rgb01("64748B")
    slate_300 = _hex_to_rgb01("CBD5E1")
    slate_400 = _hex_to_rgb01("94A3B8")
    sky_accent = _hex_to_rgb01("38BDF8")
    white = _hex_to_rgb01("FFFFFF")
    canvas_bg = _hex_to_rgb01("F1F5F9")
    soft_bg = _hex_to_rgb01("F8FAFC")
    border_rgb = _hex_to_rgb01("CBD5E1")
    subtle_border_rgb = _hex_to_rgb01("E2E8F0")
    dark_text = _hex_to_rgb01("0F172A")

    thin_border = {"style": "SOLID", "width": 1, "color": border_rgb}
    subtle_border = {"style": "SOLID", "width": 1, "color": subtle_border_rgb}
    no_border = {"style": "NONE"}

    requests: list[dict[str, Any]] = []

    # 0) Set cohesive corporate theme palette so embedded charts use semantic colors instead of default primary hues
    requests.append({
        "updateSpreadsheetProperties": {
            "properties": {
                "spreadsheetTheme": {
                    "primaryFontFamily": "Inter",
                    "themeColors": [
                        {"colorType": "TEXT", "color": _color_style("0F172A")},
                        {"colorType": "BACKGROUND", "color": _color_style("FFFFFF")},
                        {"colorType": "ACCENT1", "color": _color_style("2563EB")},  # Royal Blue (Waiting)
                        {"colorType": "ACCENT2", "color": _color_style("EF4444")},  # Coral Red (Rejected)
                        {"colorType": "ACCENT3", "color": _color_style("64748B")},  # Slate (Ignored)
                        {"colorType": "ACCENT4", "color": _color_style("F59E0B")},  # Amber (External Ready)
                        {"colorType": "ACCENT5", "color": _color_style("F97316")},  # Orange (Needs Review)
                        {"colorType": "ACCENT6", "color": _color_style("10B981")},  # Emerald (Interviews/Offers)
                        {"colorType": "LINK", "color": _color_style("2563EB")},
                    ],
                }
            },
            "fields": "spreadsheetTheme",
        }
    })

    # Clean up any existing conditional formatting rules, banded ranges, and embedded charts (idempotent)
    for tab_name in ("Dashboard", "Applications", "Email Log"):
        s = sheets_by_title.get(tab_name)
        if not s:
            continue
        sid = s["properties"]["sheetId"]
        for _ in range(len(s.get("conditionalFormats", []))):
            requests.append({"deleteConditionalFormatRule": {"sheetId": sid, "index": 0}})
        for band in s.get("bandedRanges", []):
            requests.append({"deleteBanding": {"bandedRangeId": band["bandedRangeId"]}})
        for ch in s.get("charts", []):
            requests.append({"deleteEmbeddedObject": {"objectId": ch["chartId"]}})

    stage_badge_rules = {STAGE_LABELS[k]: STAGE_HEX_COLORS[k] for k in STAGE_LABELS if k in STAGE_HEX_COLORS}

    # Helper to format structured data table tabs (Applications / Email Log)
    def _style_table_tab(
        tab_name: str,
        col_widths: list[int],
        row_count: int,
        center_cols: list[int],
        badge_rules: dict[str, tuple[str, str]],
        badge_col_idx: int = 1,
    ) -> None:
        s = sheets_by_title.get(tab_name)
        if not s:
            return
        sid = s["properties"]["sheetId"]
        num_cols = len(col_widths)
        grid_rows = max(row_count + 20, 40)

        requests.append({
            "updateSheetProperties": {
                "properties": {
                    "sheetId": sid,
                    "gridProperties": {
                        "frozenRowCount": 1,
                        "columnCount": num_cols,
                        "rowCount": grid_rows,
                        "hideGridlines": False,
                    },
                },
                "fields": "gridProperties(frozenRowCount,columnCount,rowCount,hideGridlines)",
            }
        })

        requests.append({
            "repeatCell": {
                "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": grid_rows, "startColumnIndex": 0, "endColumnIndex": num_cols},
                "cell": {
                    "userEnteredFormat": {
                        "backgroundColor": white,
                        "textFormat": {"fontFamily": "Inter", "fontSize": 10, "bold": False, "foregroundColor": dark_text},
                        "verticalAlignment": "MIDDLE",
                        "horizontalAlignment": "LEFT",
                        "wrapStrategy": "WRAP",
                        "padding": {"top": 6, "bottom": 6, "left": 8, "right": 8},
                    }
                },
                "fields": "userEnteredFormat(backgroundColor,textFormat,verticalAlignment,horizontalAlignment,wrapStrategy,padding)",
            }
        })

        requests.append({
            "repeatCell": {
                "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 0, "endColumnIndex": num_cols},
                "cell": {
                    "userEnteredFormat": {
                        "backgroundColor": navy,
                        "textFormat": {"fontFamily": "Inter", "fontSize": 10, "bold": True, "foregroundColor": white},
                        "horizontalAlignment": "CENTER",
                        "verticalAlignment": "MIDDLE",
                        "wrapStrategy": "WRAP",
                    }
                },
                "fields": "userEnteredFormat(backgroundColor,textFormat,horizontalAlignment,verticalAlignment,wrapStrategy)",
            }
        })

        requests.append({
            "updateDimensionProperties": {
                "range": {"sheetId": sid, "dimension": "ROWS", "startIndex": 0, "endIndex": 1},
                "properties": {"pixelSize": 38},
                "fields": "pixelSize",
            }
        })

        for idx, px in enumerate(col_widths):
            requests.append({
                "updateDimensionProperties": {
                    "range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": idx, "endIndex": idx + 1},
                    "properties": {"pixelSize": px},
                    "fields": "pixelSize",
                }
            })

        if row_count > 1:
            requests.append({
                "autoResizeDimensions": {
                    "dimensions": {"sheetId": sid, "dimension": "ROWS", "startIndex": 1, "endIndex": row_count}
                }
            })
            requests.append({
                "addBanding": {
                    "bandedRange": {
                        "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": row_count, "startColumnIndex": 0, "endColumnIndex": num_cols},
                        "rowProperties": {
                            "headerColor": navy,
                            "firstBandColor": white,
                            "secondBandColor": soft_bg,
                        },
                    }
                }
            })
            requests.append({
                "updateBorders": {
                    "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": row_count, "startColumnIndex": 0, "endColumnIndex": num_cols},
                    "top": thin_border,
                    "bottom": thin_border,
                    "left": thin_border,
                    "right": thin_border,
                    "innerHorizontal": thin_border,
                    "innerVertical": thin_border,
                }
            })
            for col_i in center_cols:
                requests.append({
                    "repeatCell": {
                        "range": {"sheetId": sid, "startRowIndex": 1, "endRowIndex": row_count, "startColumnIndex": col_i, "endColumnIndex": col_i + 1},
                        "cell": {"userEnteredFormat": {"horizontalAlignment": "CENTER"}},
                        "fields": "userEnteredFormat.horizontalAlignment",
                    }
                })

        requests.append({
            "setBasicFilter": {
                "filter": {
                    "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": max(row_count, 2), "startColumnIndex": 0, "endColumnIndex": num_cols}
                }
            }
        })

        for label, (bg_hex, fg_hex) in badge_rules.items():
            requests.append({
                "addConditionalFormatRule": {
                    "rule": {
                        "ranges": [{"sheetId": sid, "startRowIndex": 1, "endRowIndex": grid_rows, "startColumnIndex": badge_col_idx, "endColumnIndex": badge_col_idx + 1}],
                        "booleanRule": {
                            "condition": {"type": "TEXT_EQ", "values": [{"userEnteredValue": label}]},
                            "format": {
                                "backgroundColor": _hex_to_rgb01(bg_hex),
                                "textFormat": {"foregroundColor": _hex_to_rgb01(fg_hex), "bold": True},
                            },
                        },
                    },
                    "index": 0,
                }
            })

    # 1) Style Applications tab
    _style_table_tab(
        "Applications",
        APP_PIXEL_WIDTHS,
        app_row_count,
        center_cols=[0, 1, 2, 6, 8, 9, 14, 18, 19],
        badge_rules=stage_badge_rules,
        badge_col_idx=1,
    )
    apps_s = sheets_by_title.get("Applications")
    if apps_s:
        apps_sid = apps_s["properties"]["sheetId"]
        requests.extend([
            {
                "addConditionalFormatRule": {
                    "rule": {
                        "ranges": [{"sheetId": apps_sid, "startRowIndex": 1, "endRowIndex": max(app_row_count + 20, 40), "startColumnIndex": 2, "endColumnIndex": 3}],
                        "booleanRule": {
                            "condition": {"type": "NUMBER_GREATER_THAN_EQ", "values": [{"userEnteredValue": "80"}]},
                            "format": {"backgroundColor": _hex_to_rgb01("DCFCE7"), "textFormat": {"foregroundColor": _hex_to_rgb01("166534"), "bold": True}},
                        },
                    },
                    "index": 0,
                }
            },
            {
                "addConditionalFormatRule": {
                    "rule": {
                        "ranges": [{"sheetId": apps_sid, "startRowIndex": 1, "endRowIndex": max(app_row_count + 20, 40), "startColumnIndex": 2, "endColumnIndex": 3}],
                        "booleanRule": {
                            "condition": {"type": "NUMBER_BETWEEN", "values": [{"userEnteredValue": "75"}, {"userEnteredValue": "79"}]},
                            "format": {"backgroundColor": _hex_to_rgb01("DBEAFE"), "textFormat": {"foregroundColor": _hex_to_rgb01("1E40AF"), "bold": True}},
                        },
                    },
                    "index": 1,
                }
            },
        ])

    # 2) Style Email Log tab
    _style_table_tab(
        "Email Log",
        EMAIL_PIXEL_WIDTHS,
        email_row_count,
        center_cols=[0, 1, 2],
        badge_rules=EMAIL_CLASS_HEX_COLORS,
        badge_col_idx=1,
    )

    # 3) Style Executive BI Dashboard Tab (white cards on slate canvas + KPI scorecards + sparklines + donut chart)
    dash_s = sheets_by_title.get("Dashboard")
    if dash_s:
        dsid = dash_s["properties"]["sheetId"]

        def _rng(r1: int, r2: int, c1: int, c2: int) -> dict[str, int]:
            return {"sheetId": dsid, "startRowIndex": r1, "endRowIndex": r2, "startColumnIndex": c1, "endColumnIndex": c2}

        def _merge(r1: int, r2: int, c1: int, c2: int) -> dict[str, Any]:
            return {"mergeCells": {"range": _rng(r1, r2, c1, c2), "mergeType": "MERGE_ALL"}}

        # Base soft-slate canvas across entire sheet (clears stale borders & formatting)
        requests.extend([
            {
                "repeatCell": {
                    "range": _rng(0, DASH_NUM_ROWS, 0, DASH_NUM_COLS),
                    "cell": {
                        "userEnteredFormat": {
                            "backgroundColor": canvas_bg,
                            "textFormat": {"fontFamily": "Inter", "fontSize": 10, "bold": False, "foregroundColor": dark_text},
                            "verticalAlignment": "MIDDLE",
                            "horizontalAlignment": "LEFT",
                            "wrapStrategy": "WRAP",
                            "padding": {"top": 4, "bottom": 4, "left": 10, "right": 10},
                        }
                    },
                    "fields": "userEnteredFormat(backgroundColor,textFormat,verticalAlignment,horizontalAlignment,wrapStrategy,padding)",
                }
            },
            {
                "updateBorders": {
                    "range": _rng(0, DASH_NUM_ROWS, 0, DASH_NUM_COLS),
                    "top": no_border, "bottom": no_border, "left": no_border, "right": no_border,
                    "innerHorizontal": no_border, "innerVertical": no_border,
                }
            },
        ])

        # --- HERO BANNER (Rows 2–3, idx 1–2, Cols B..L idx 1..12) ---
        requests.extend([
            _merge(1, 2, 1, 8),   # B2:H2 Title
            _merge(1, 2, 8, 12),  # I2:L2 Live status pill
            _merge(2, 3, 1, 8),   # B3:H3 Subtitle
            _merge(2, 3, 8, 12),  # I3:L3 Last synced
            {
                "repeatCell": {
                    "range": _rng(1, 3, 1, 12),
                    "cell": {"userEnteredFormat": {"backgroundColor": navy, "padding": {"top": 4, "bottom": 4, "left": 18, "right": 18}}},
                    "fields": "userEnteredFormat(backgroundColor,padding)",
                }
            },
            {
                "repeatCell": {
                    "range": _rng(1, 2, 1, 8),
                    "cell": {
                        "userEnteredFormat": {
                            "textFormat": {"fontFamily": "Inter", "fontSize": 15, "bold": True, "foregroundColor": white},
                            "verticalAlignment": "BOTTOM",
                        }
                    },
                    "fields": "userEnteredFormat(textFormat,verticalAlignment)",
                }
            },
            {
                "repeatCell": {
                    "range": _rng(1, 2, 8, 12),
                    "cell": {
                        "userEnteredFormat": {
                            "textFormat": {"fontFamily": "Inter", "fontSize": 9, "bold": True, "foregroundColor": sky_accent},
                            "horizontalAlignment": "RIGHT",
                            "verticalAlignment": "BOTTOM",
                        }
                    },
                    "fields": "userEnteredFormat(textFormat,horizontalAlignment,verticalAlignment)",
                }
            },
            {
                "repeatCell": {
                    "range": _rng(2, 3, 1, 8),
                    "cell": {
                        "userEnteredFormat": {
                            "textFormat": {"fontFamily": "Inter", "fontSize": 9, "bold": False, "foregroundColor": slate_300},
                            "verticalAlignment": "TOP",
                        }
                    },
                    "fields": "userEnteredFormat(textFormat,verticalAlignment)",
                }
            },
            {
                "repeatCell": {
                    "range": _rng(2, 3, 8, 12),
                    "cell": {
                        "userEnteredFormat": {
                            "textFormat": {"fontFamily": "Inter", "fontSize": 9, "italic": False, "foregroundColor": slate_400},
                            "horizontalAlignment": "RIGHT",
                            "verticalAlignment": "TOP",
                        }
                    },
                    "fields": "userEnteredFormat(textFormat,horizontalAlignment,verticalAlignment)",
                }
            },
            {
                "updateBorders": {
                    "range": _rng(1, 3, 1, 12),
                    "bottom": {"style": "SOLID_THICK", "color": _hex_to_rgb01("2563EB")},
                }
            },
        ])

        # --- 4 EXECUTIVE KPI CARDS (Rows 5–7, idx 4–6) ---
        kpi_defs = [
            (1, 3, "0F172A"),   # B5:C7 Navy
            (4, 6, "2563EB"),   # E5:F7 Royal Blue
            (7, 9, "059669"),   # H5:I7 Emerald
            (10, 12, "D97706"), # K5:L7 Amber
        ]
        for c1, c2, accent_hex in kpi_defs:
            accent_rgb = _hex_to_rgb01(accent_hex)
            requests.extend([
                _merge(4, 5, c1, c2),
                _merge(5, 6, c1, c2),
                _merge(6, 7, c1, c2),
                {
                    "repeatCell": {
                        "range": _rng(4, 7, c1, c2),
                        "cell": {
                            "userEnteredFormat": {
                                "backgroundColor": white,
                                "padding": {"top": 4, "bottom": 4, "left": 16, "right": 14},
                            }
                        },
                        "fields": "userEnteredFormat(backgroundColor,padding)",
                    }
                },
                {
                    "repeatCell": {
                        "range": _rng(4, 5, c1, c2),
                        "cell": {
                            "userEnteredFormat": {
                                "textFormat": {"fontFamily": "Inter", "fontSize": 8, "bold": True, "foregroundColor": slate_muted},
                                "verticalAlignment": "BOTTOM",
                            }
                        },
                        "fields": "userEnteredFormat(textFormat,verticalAlignment)",
                    }
                },
                {
                    "repeatCell": {
                        "range": _rng(5, 6, c1, c2),
                        "cell": {
                            "userEnteredFormat": {
                                "textFormat": {"fontFamily": "Inter", "fontSize": 24, "bold": True, "foregroundColor": accent_rgb},
                                "verticalAlignment": "MIDDLE",
                            }
                        },
                        "fields": "userEnteredFormat(textFormat,verticalAlignment)",
                    }
                },
                {
                    "repeatCell": {
                        "range": _rng(6, 7, c1, c2),
                        "cell": {
                            "userEnteredFormat": {
                                "textFormat": {"fontFamily": "Inter", "fontSize": 8, "bold": False, "foregroundColor": slate_muted},
                                "verticalAlignment": "TOP",
                            }
                        },
                        "fields": "userEnteredFormat(textFormat,verticalAlignment)",
                    }
                },
                {
                    "updateBorders": {
                        "range": _rng(4, 7, c1, c2),
                        "top": {"style": "SOLID_THICK", "color": accent_rgb},
                        "bottom": thin_border,
                        "left": thin_border,
                        "right": thin_border,
                    }
                },
            ])

        # --- LEFT MIDDLE CARD: PIPELINE BREAKDOWN (Rows 9–19, idx 8–18, Cols B..F idx 1..6) ---
        requests.extend([
            _merge(8, 9, 1, 6),  # B9:F9 Card title
            # Card background
            {
                "repeatCell": {
                    "range": _rng(8, 19, 1, 6),
                    "cell": {"userEnteredFormat": {"backgroundColor": white}},
                    "fields": "userEnteredFormat.backgroundColor",
                }
            },
            # Card title row B9:F9
            {
                "repeatCell": {
                    "range": _rng(8, 9, 1, 6),
                    "cell": {
                        "userEnteredFormat": {
                            "textFormat": {"fontFamily": "Inter", "fontSize": 10, "bold": True, "foregroundColor": navy},
                            "padding": {"top": 6, "bottom": 6, "left": 16, "right": 14},
                        }
                    },
                    "fields": "userEnteredFormat(textFormat,padding)",
                }
            },
            # Table subheader row B10:F10
            {
                "repeatCell": {
                    "range": _rng(9, 10, 1, 6),
                    "cell": {
                        "userEnteredFormat": {
                            "backgroundColor": soft_bg,
                            "textFormat": {"fontFamily": "Inter", "fontSize": 8, "bold": True, "foregroundColor": slate_sub},
                        }
                    },
                    "fields": "userEnteredFormat(backgroundColor,textFormat)",
                }
            },
            # Stage labels B11:B18
            {
                "repeatCell": {
                    "range": _rng(10, 18, 1, 2),
                    "cell": {
                        "userEnteredFormat": {
                            "textFormat": {"fontFamily": "Inter", "fontSize": 9, "bold": True, "foregroundColor": dark_text},
                            "padding": {"top": 4, "bottom": 4, "left": 16, "right": 8},
                        }
                    },
                    "fields": "userEnteredFormat(textFormat,padding)",
                }
            },
            # Count column C10:C19 centered & bold
            {
                "repeatCell": {
                    "range": _rng(9, 19, 2, 3),
                    "cell": {
                        "userEnteredFormat": {
                            "horizontalAlignment": "CENTER",
                            "textFormat": {"fontFamily": "Inter", "fontSize": 10, "bold": True, "foregroundColor": navy},
                        }
                    },
                    "fields": "userEnteredFormat(horizontalAlignment,textFormat)",
                }
            },
            # Subheader Count font override back to 8pt muted
            {
                "repeatCell": {
                    "range": _rng(9, 10, 2, 3),
                    "cell": {"userEnteredFormat": {"textFormat": {"fontFamily": "Inter", "fontSize": 8, "bold": True, "foregroundColor": slate_sub}}},
                    "fields": "userEnteredFormat.textFormat",
                }
            },
            # Share % column F10:F19 right-aligned + percentage number format on F11:F18
            {
                "repeatCell": {
                    "range": _rng(9, 19, 5, 6),
                    "cell": {
                        "userEnteredFormat": {
                            "horizontalAlignment": "RIGHT",
                            "padding": {"top": 4, "bottom": 4, "left": 8, "right": 16},
                        }
                    },
                    "fields": "userEnteredFormat(horizontalAlignment,padding)",
                }
            },
            {
                "repeatCell": {
                    "range": _rng(10, 18, 5, 6),
                    "cell": {
                        "userEnteredFormat": {
                            "numberFormat": {"type": "PERCENT", "pattern": "0.0%"},
                            "textFormat": {"fontFamily": "Inter", "fontSize": 9, "bold": False, "foregroundColor": slate_sub},
                        }
                    },
                    "fields": "userEnteredFormat(numberFormat,textFormat)",
                }
            },
            # Total footer row B19:F19
            {
                "repeatCell": {
                    "range": _rng(18, 19, 1, 6),
                    "cell": {
                        "userEnteredFormat": {
                            "backgroundColor": soft_bg,
                            "textFormat": {"fontFamily": "Inter", "fontSize": 9, "bold": True, "foregroundColor": navy},
                        }
                    },
                    "fields": "userEnteredFormat(backgroundColor,textFormat)",
                }
            },
            {
                "repeatCell": {
                    "range": _rng(18, 19, 4, 5),
                    "cell": {
                        "userEnteredFormat": {
                            "textFormat": {"fontFamily": "Inter", "fontSize": 8, "italic": True, "foregroundColor": slate_muted},
                        }
                    },
                    "fields": "userEnteredFormat.textFormat",
                }
            },
            # Crisp card border + light horizontal dividers only (no heavy vertical bars)
            {
                "updateBorders": {
                    "range": _rng(8, 19, 1, 6),
                    "top": thin_border,
                    "bottom": thin_border,
                    "left": thin_border,
                    "right": thin_border,
                    "innerHorizontal": subtle_border,
                }
            },
            # Subtle white backdrop under Right Chart Card H9:L19 so edges match seamlessly
            {
                "repeatCell": {
                    "range": _rng(8, 19, 7, 12),
                    "cell": {"userEnteredFormat": {"backgroundColor": white}},
                    "fields": "userEnteredFormat.backgroundColor",
                }
            },
            {
                "updateBorders": {
                    "range": _rng(8, 19, 7, 12),
                    "top": thin_border,
                    "bottom": thin_border,
                    "left": thin_border,
                    "right": thin_border,
                }
            },
        ])

        # --- BOTTOM TWO EXECUTIVE CARDS (Rows 21–29, idx 20–28) ---
        # Left: Priority & Active Applications (B21:F29), Right: Recent Recruiter Emails (H21:L29)
        requests.extend([
            _merge(20, 21, 1, 6),  # B21:F21 title
            _merge(20, 21, 7, 12), # H21:L21 title
        ])
        for r in range(21, 29):  # Rows 22..29
            requests.append(_merge(r, r + 1, 3, 5))   # D:E merged for Role
            requests.append(_merge(r, r + 1, 9, 11))  # J:K merged for Email Update Summary

        for (c1, c2) in ((1, 6), (7, 12)):
            requests.extend([
                {
                    "repeatCell": {
                        "range": _rng(20, 29, c1, c2),
                        "cell": {
                            "userEnteredFormat": {
                                "backgroundColor": white,
                                "textFormat": {"fontFamily": "Inter", "fontSize": 9, "foregroundColor": dark_text},
                                "wrapStrategy": "WRAP",
                            }
                        },
                        "fields": "userEnteredFormat(backgroundColor,textFormat,wrapStrategy)",
                    }
                },
                # Card title
                {
                    "repeatCell": {
                        "range": _rng(20, 21, c1, c2),
                        "cell": {
                            "userEnteredFormat": {
                                "textFormat": {"fontFamily": "Inter", "fontSize": 10, "bold": True, "foregroundColor": navy},
                                "padding": {"top": 6, "bottom": 6, "left": 16, "right": 14},
                            }
                        },
                        "fields": "userEnteredFormat(textFormat,padding)",
                    }
                },
                # Column subheader row
                {
                    "repeatCell": {
                        "range": _rng(21, 22, c1, c2),
                        "cell": {
                            "userEnteredFormat": {
                                "backgroundColor": soft_bg,
                                "textFormat": {"fontFamily": "Inter", "fontSize": 8, "bold": True, "foregroundColor": slate_sub},
                            }
                        },
                        "fields": "userEnteredFormat(backgroundColor,textFormat)",
                    }
                },
                # Card borders + clean horizontal row separators
                {
                    "updateBorders": {
                        "range": _rng(20, 29, c1, c2),
                        "top": thin_border,
                        "bottom": thin_border,
                        "left": thin_border,
                        "right": thin_border,
                        "innerHorizontal": subtle_border,
                    }
                },
            ])

        # Specific alignments for Bottom Cards
        requests.extend([
            # Left card: Company bold, Fit centered, Stage centered
            {
                "repeatCell": {
                    "range": _rng(22, 29, 1, 2),
                    "cell": {"userEnteredFormat": {"textFormat": {"fontFamily": "Inter", "fontSize": 9, "bold": True, "foregroundColor": navy}, "padding": {"top": 4, "bottom": 4, "left": 16, "right": 8}}},
                    "fields": "userEnteredFormat(textFormat,padding)",
                }
            },
            {
                "repeatCell": {
                    "range": _rng(21, 29, 2, 3),
                    "cell": {"userEnteredFormat": {"horizontalAlignment": "CENTER"}},
                    "fields": "userEnteredFormat.horizontalAlignment",
                }
            },
            {
                "repeatCell": {
                    "range": _rng(21, 29, 5, 6),
                    "cell": {"userEnteredFormat": {"horizontalAlignment": "CENTER"}},
                    "fields": "userEnteredFormat.horizontalAlignment",
                }
            },
            {
                "repeatCell": {
                    "range": _rng(22, 29, 5, 6),
                    "cell": {"userEnteredFormat": {"textFormat": {"fontFamily": "Inter", "fontSize": 8}}},
                    "fields": "userEnteredFormat.textFormat",
                }
            },
            # Right card: Company bold, Date centered muted, Outcome centered
            {
                "repeatCell": {
                    "range": _rng(22, 29, 7, 8),
                    "cell": {"userEnteredFormat": {"textFormat": {"fontFamily": "Inter", "fontSize": 9, "bold": True, "foregroundColor": navy}, "padding": {"top": 4, "bottom": 4, "left": 16, "right": 8}}},
                    "fields": "userEnteredFormat(textFormat,padding)",
                }
            },
            {
                "repeatCell": {
                    "range": _rng(21, 29, 8, 9),
                    "cell": {"userEnteredFormat": {"horizontalAlignment": "CENTER"}},
                    "fields": "userEnteredFormat.horizontalAlignment",
                }
            },
            {
                "repeatCell": {
                    "range": _rng(22, 29, 8, 9),
                    "cell": {"userEnteredFormat": {"textFormat": {"fontFamily": "Inter", "fontSize": 9, "foregroundColor": slate_muted}}},
                    "fields": "userEnteredFormat.textFormat",
                }
            },
            {
                "repeatCell": {
                    "range": _rng(21, 29, 11, 12),
                    "cell": {"userEnteredFormat": {"horizontalAlignment": "CENTER"}},
                    "fields": "userEnteredFormat.horizontalAlignment",
                }
            },
            {
                "repeatCell": {
                    "range": _rng(22, 29, 11, 12),
                    "cell": {"userEnteredFormat": {"textFormat": {"fontFamily": "Inter", "fontSize": 8}}},
                    "fields": "userEnteredFormat.textFormat",
                }
            },
        ])

        # Conditional color pills on Dashboard bottom cards (Stage F23:F29, Fit C23:C29, Email Outcome L23:L29)
        for label, (bg_hex, fg_hex) in stage_badge_rules.items():
            requests.append({
                "addConditionalFormatRule": {
                    "rule": {
                        "ranges": [_rng(22, 29, 5, 6)],
                        "booleanRule": {
                            "condition": {"type": "TEXT_EQ", "values": [{"userEnteredValue": label}]},
                            "format": {
                                "backgroundColor": _hex_to_rgb01(bg_hex),
                                "textFormat": {"foregroundColor": _hex_to_rgb01(fg_hex), "bold": True},
                            },
                        },
                    },
                    "index": 0,
                }
            })
        for label, (bg_hex, fg_hex) in EMAIL_CLASS_HEX_COLORS.items():
            requests.append({
                "addConditionalFormatRule": {
                    "rule": {
                        "ranges": [_rng(22, 29, 11, 12)],
                        "booleanRule": {
                            "condition": {"type": "TEXT_EQ", "values": [{"userEnteredValue": label}]},
                            "format": {
                                "backgroundColor": _hex_to_rgb01(bg_hex),
                                "textFormat": {"foregroundColor": _hex_to_rgb01(fg_hex), "bold": True},
                            },
                        },
                    },
                    "index": 0,
                }
            })
        requests.extend([
            {
                "addConditionalFormatRule": {
                    "rule": {
                        "ranges": [_rng(22, 29, 2, 3)],
                        "booleanRule": {
                            "condition": {"type": "NUMBER_GREATER_THAN_EQ", "values": [{"userEnteredValue": "80"}]},
                            "format": {"backgroundColor": _hex_to_rgb01("DCFCE7"), "textFormat": {"foregroundColor": _hex_to_rgb01("166534"), "bold": True}},
                        },
                    },
                    "index": 0,
                }
            },
            {
                "addConditionalFormatRule": {
                    "rule": {
                        "ranges": [_rng(22, 29, 2, 3)],
                        "booleanRule": {
                            "condition": {"type": "NUMBER_BETWEEN", "values": [{"userEnteredValue": "75"}, {"userEnteredValue": "79"}]},
                            "format": {"backgroundColor": _hex_to_rgb01("DBEAFE"), "textFormat": {"foregroundColor": _hex_to_rgb01("1E40AF"), "bold": True}},
                        },
                    },
                    "index": 1,
                }
            },
        ])

        # Exact column pixel widths for Dashboard A..M
        for idx, px in enumerate(DASH_PIXEL_WIDTHS):
            requests.append({
                "updateDimensionProperties": {
                    "range": {"sheetId": dsid, "dimension": "COLUMNS", "startIndex": idx, "endIndex": idx + 1},
                    "properties": {"pixelSize": px},
                    "fields": "pixelSize",
                }
            })

        # Exact row pixel heights (total Left Card Rows 9..19 = 36+30+8*31+34 = 348px)
        dash_row_heights = {
            0: 18,   # Row 1: Top margin
            1: 38,   # Row 2: Hero title
            2: 26,   # Row 3: Hero subtitle
            3: 18,   # Row 4: Spacer
            4: 26,   # Row 5: KPI labels
            5: 46,   # Row 6: KPI numbers
            6: 26,   # Row 7: KPI sub-captions
            7: 18,   # Row 8: Spacer
            8: 36,   # Row 9: Middle section header
            9: 30,   # Row 10: Funnel column subheaders
            **{r: 31 for r in range(10, 18)},  # Rows 11..18: Funnel stages
            18: 34,  # Row 19: Funnel total footer
            19: 18,  # Row 20: Spacer
            20: 36,  # Row 21: Bottom cards header
            21: 28,  # Row 22: Bottom cards subheaders
            **{r: 38 for r in range(22, 29)},  # Rows 23..29: Bottom data rows
            29: 22,  # Row 30: Bottom margin
        }
        for r_idx, px in dash_row_heights.items():
            requests.append({
                "updateDimensionProperties": {
                    "range": {"sheetId": dsid, "dimension": "ROWS", "startIndex": r_idx, "endIndex": r_idx + 1},
                    "properties": {"pixelSize": px},
                    "fields": "pixelSize",
                }
            })

        # Embedded Executive Donut Chart aligned pixel-for-pixel to Right Middle Card H9:L19 (588 x 348px)
        requests.append({
            "addChart": {
                "chart": {
                    "spec": {
                        "title": "APPLICATION OUTCOMES BREAKDOWN",
                        "titleTextFormat": {
                            "fontFamily": "Inter",
                            "fontSize": 10,
                            "bold": True,
                            "foregroundColor": navy,
                        },
                        "fontName": "Inter",
                        "backgroundColor": white,
                        "pieChart": {
                            "legendPosition": "RIGHT_LEGEND",
                            "pieHole": 0.58,
                            "domain": {
                                "sourceRange": {
                                    "sources": [_rng(10, 18, 1, 2)]  # B11:B18
                                }
                            },
                            "series": {
                                "sourceRange": {
                                    "sources": [_rng(10, 18, 2, 3)]  # C11:C18
                                }
                            },
                        },
                    },
                    "border": {"color": border_rgb},
                    "position": {
                        "overlayPosition": {
                            "anchorCell": {"sheetId": dsid, "rowIndex": 8, "columnIndex": 7},  # H9
                            "offsetXPixels": 0,
                            "offsetYPixels": 0,
                            "widthPixels": 588,
                            "heightPixels": 348,
                        }
                    },
                }
            }
        })

    service.spreadsheets().batchUpdate(spreadsheetId=sheet_id, body={"requests": requests}).execute()


def sync_all_spreadsheets(cfg: AppConfig, db: JobDatabase) -> dict[str, str | None]:
    """Always update local Excel workbook, and also sync Google Sheets if authorized."""
    cand_name = str(cfg.profile.get("identity", {}).get("full_name", "")).strip()
    xlsx = export_excel_tracker(db, cfg.tracker_xlsx_path, candidate_name=cand_name)
    google_url: str | None = None
    google_err: str | None = None
    try:
        google_url = sync_google_sheet(cfg, db)
    except Exception as exc:
        google_err = str(exc)
    return {
        "excel_path": str(xlsx),
        "google_sheet_url": google_url,
        "google_error": google_err,
    }
