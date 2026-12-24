from __future__ import annotations

import csv
import io
import os
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape


STATUS_NAMES = {"present": "Present", "absent": "Absent", "not_seen": "Not yet seen"}
HEADERS = ("Person", "Status", "First seen", "Source")


def report_rows(records: list[dict]) -> list[tuple[str, ...]]:
    rows = []
    for record in records:
        seen = record["first_seen_at"]
        rows.append((
            record["full_name"], STATUS_NAMES[record["status"]],
            datetime.fromisoformat(seen).strftime("%H:%M:%S") if seen else "",
            record["source"].replace("_", " ").replace("camera", "live").title(),
        ))
    return rows


def build_export(format_name: str, session: dict, records: list[dict]) -> tuple[bytes, str]:
    rows = report_rows(records)
    counts = " | ".join(
        f"{label}: {sum(record['status'] == key for record in records)}"
        for key, label in STATUS_NAMES.items()
    )
    info = (session["title"], session["group_name"], session["session_date"], counts)
    if format_name == "csv":
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow((*HEADERS, "Group", "Session", "Date"))
        for row in rows:
            writer.writerow(
                "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value
                for value in (*row, info[1], info[0], info[2])
            )
        return output.getvalue().encode("utf-8-sig"), "text/csv; charset=utf-8"
    if format_name == "xlsx":
        return spreadsheet(info, rows), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    if format_name == "pdf":
        return pdf_report(info, rows), "application/pdf"
    raise ValueError("Choose CSV, Excel or PDF")


def spreadsheet(info: tuple[str, ...], rows: list[tuple[str, ...]]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Attendance"
    for label, value in zip(("Session", "Group", "Date", "Totals"), info):
        sheet.append((label, value))
    sheet.append(())
    sheet.append(HEADERS)
    for row in rows:
        sheet.append(row)
    for cells in sheet.iter_rows():
        for cell in cells:
            if isinstance(cell.value, str):
                cell.data_type = "s"
    for cell in sheet[6]:
        cell.font = Font(color="FFFFFF", bold=True)
        cell.fill = PatternFill("solid", fgColor="54278D")
    for column, width in zip("ABCD", (35, 20, 19, 26)):
        sheet.column_dimensions[column].width = width
    sheet.freeze_panes = "A7"
    sheet.auto_filter.ref = f"A6:D{sheet.max_row}"
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def pdf_report(info: tuple[str, ...], rows: list[tuple[str, ...]]) -> bytes:
    import reportlab
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    font_paths = (
        Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "arial.ttf",
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
        Path(reportlab.__file__).parent / "fonts" / "Vera.ttf",
    )
    font_path = next(path for path in font_paths if path.is_file())
    pdfmetrics.registerFont(TTFont("AttendanceSans", str(font_path)))
    regular = ParagraphStyle("Text", fontName="AttendanceSans", fontSize=10, leading=14)
    title = ParagraphStyle("Title", parent=regular, fontSize=18, leading=24, textColor=colors.HexColor("#42206d"))
    heading = ParagraphStyle("Header", parent=regular, textColor=colors.white)
    output = io.BytesIO()
    document = SimpleDocTemplate(output, title=f"Attendance - {info[0]}")
    content = [
        Paragraph(escape(info[0]), title),
        Paragraph(escape(f"{info[1]} | {info[2]}"), regular),
        Paragraph(escape(info[3]), regular),
        Spacer(1, 16),
    ]
    data = [[Paragraph(label, heading) for label in HEADERS]]
    data.extend([Paragraph(escape(value or "—"), regular) for value in row] for row in rows)
    table = Table(data, colWidths=(194, 88, 80, 88), repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#54278d")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5effa")]),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    document.build([*content, table])
    return output.getvalue()
