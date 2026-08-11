"""Excel exporter for CSV navigation database parse issues."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from runway_path_builder.parsers.csv_nav_parser import CsvNavParseIssue


HEADER_FILL = PatternFill(fill_type="solid", fgColor="DDEBF7")
THIN_BORDER = Border(
    left=Side(style="thin"),
    right=Side(style="thin"),
    top=Side(style="thin"),
    bottom=Side(style="thin"),
)


def export_csv_nav_parse_issue_summary_xlsx(
    issues: Sequence[CsvNavParseIssue],
    output_path: str | Path,
    *,
    source_path: str | Path | None = None,
    display_name: str = "",
) -> Path:
    """Write a summary workbook for CSV navigation rows that were not loaded."""
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)

    workbook = Workbook()
    summary_sheet = workbook.active
    summary_sheet.title = "摘要"
    details_sheet = workbook.create_sheet("未导入记录")

    _write_summary(summary_sheet, issues, source_path=source_path, display_name=display_name)
    _write_details(details_sheet, issues)

    workbook.save(output)
    workbook.close()
    return output


def _write_summary(
    sheet,
    issues: Sequence[CsvNavParseIssue],
    *,
    source_path: str | Path | None,
    display_name: str,
) -> None:
    sheet.sheet_view.showGridLines = False
    sheet.column_dimensions["A"].width = 20
    sheet.column_dimensions["B"].width = 80
    rows = [
        ("项目", "内容"),
        ("导航库名称", display_name or "-"),
        ("CSV 文件", str(source_path) if source_path is not None else "-"),
        ("未导入成功记录数", len(issues)),
        ("说明", "有效记录已正常加载；本报告仅列出未导入成功的 CSV 行。"),
    ]
    for row in rows:
        sheet.append(row)
    _style_table(sheet, max_row=len(rows), max_column=2)


def _write_details(sheet, issues: Sequence[CsvNavParseIssue]) -> None:
    sheet.sheet_view.showGridLines = False
    widths = {
        "A": 10,
        "B": 16,
        "C": 12,
        "D": 70,
        "E": 100,
        "F": 24,
        "G": 16,
        "H": 14,
    }
    for column, width in widths.items():
        sheet.column_dimensions[column].width = width

    sheet.append(("序号", "表", "CSV 行号", "原因", "原始行", "错误代码", "机场", "跑道"))
    for index, issue in enumerate(issues, start=1):
        sheet.append(
            (
                index,
                issue.table,
                issue.line_number,
                issue.message,
                ",".join(issue.row),
                issue.error_code,
                issue.airport_icao,
                issue.runway_id,
            )
        )
    _style_table(sheet, max_row=max(1, len(issues) + 1), max_column=8)


def _style_table(sheet, *, max_row: int, max_column: int) -> None:
    for row in sheet.iter_rows(min_row=1, max_row=max_row, max_col=max_column):
        for cell in row:
            cell.border = THIN_BORDER
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            if cell.row == 1:
                cell.font = Font(bold=True)
                cell.fill = HEADER_FILL
