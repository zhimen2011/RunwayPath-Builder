"""Excel exporter for obstacle protection-area check results."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from runway_path_builder.services.obstacle_check import (
    AirportObstacleCheckResult,
    der_rejected_review_note,
)


RESULT_HEADERS = [
    "输入方式",
    "转换后纬度（WGS84）",
    "转换后经度（WGS84）",
    "检查跑道",
    "DER 跑道端",
    "航径区场景",
    "净空道距离（m）",
    "跑道真方位（度）",
    "偏置磁方位（度）",
    "有效离场真方位（度）",
    "偏置差（度）",
    "水平判定",
    "是否在保护区内",
    "水平判定原因",
    "投影点距 DER（m）",
    "距跑道中心线（m）",
    "相对侧",
    "该处允许半宽（m）",
    "DER 跑道端海拔（m）",
    "相对 DER 高差（ft，向上取整）",
    "爬升坡度（%）",
    "剖面允许海拔（m）",
    "净空余量（m）",
    "垂直判定",
    "最终判定",
    "备注",
    "最终判定原因",
]

HEADER_FILL = PatternFill(fill_type="solid", fgColor="DDEBF7")
CONTROL_TITLE_FILL = PatternFill(fill_type="solid", fgColor="FFFF00")
INTRUSION_FILL = PatternFill(fill_type="solid", fgColor="F4CCCC")
HORIZONTAL_CLEAR_FILL = PatternFill(fill_type="solid", fgColor="FFF2CC")
MANUAL_REVIEW_FILL = PatternFill(fill_type="solid", fgColor="FCE5CD")
ERROR_FILL = PatternFill(fill_type="solid", fgColor="FCE4D6")
THIN_BORDER = Border(
    left=Side(style="thin"),
    right=Side(style="thin"),
    top=Side(style="thin"),
    bottom=Side(style="thin"),
)


def export_obstacle_check_results_xlsx(
    result: AirportObstacleCheckResult,
    output_path: str | Path,
) -> Path:
    """Write a standalone obstacle check workbook without changing the source file."""
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)

    workbook = Workbook()
    control_sheet = workbook.active
    control_sheet.title = "障碍物筛选-待检查"
    summary_sheet = workbook.create_sheet("校核摘要")
    summary_sheet.title = "校核摘要"
    result_sheet = workbook.create_sheet("校核结果")
    skipped_sheet = workbook.create_sheet("未校验跑道")

    _write_control_obstacles(control_sheet, result)
    _write_summary(summary_sheet, result)
    _write_results(result_sheet, result)
    _write_skipped_runways(skipped_sheet, result)
    if result.data_warnings:
        data_sheet = workbook.create_sheet("导航数据提示")
        data_sheet.append(["序号", "原始导航数据问题"])
        for number, warning in enumerate(result.data_warnings, start=1):
            data_sheet.append([number, warning])
        _style_table(data_sheet)
    workbook.save(output)
    workbook.close()
    return output


def _write_control_obstacles(sheet, result: AirportObstacleCheckResult) -> None:
    """Write the business-facing per-runway control-obstacle sheet."""
    sheet.sheet_view.showGridLines = False
    for column, width in {"A": 13, "B": 28, "C": 13, "D": 14, "E": 28}.items():
        sheet.column_dimensions[column].width = width

    current_row = 1
    if not result.check_complete:
        sheet.merge_cells("A1:E1")
        cell = sheet.cell(1, 1, result.completeness_status + "；详见校核结果与未校验跑道。")
        cell.fill = MANUAL_REVIEW_FILL
        cell.font = Font(bold=True, color="9C0006")
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        sheet.row_dimensions[1].height = 42
        current_row = 3
    blocks = _control_blocks(result)
    for runway_id, scenario_id, uses_offset in blocks:
        block_checks = [
            check
            for check in result.checks
            if check.runway_id == runway_id
            and check.scenario_id == scenario_id
        ]
        checks = [
            check
            for check in block_checks
            if check.is_intruding or check.needs_manual_review
        ]
        notes = []
        if not result.valid_obstacle_count:
            notes.append("无有效障碍物数据，无法形成校核结论")
        if result.input_issues:
            notes.append(f"输入记录不完整：{len(result.input_issues)} 条输入错误，尚不能排除控制障碍物")
        if any(check.needs_manual_review for check in checks):
            notes.append("需人工复核，尚不能排除控制障碍物")
        if scenario_id == "__skipped__":
            notes.extend(
                f"未完成校核：{issue.message}"
                for issue in result.skipped_runways if issue.runway_id == runway_id
            )
        current_row = _write_control_block(
            sheet,
            current_row,
            runway_id,
            uses_offset,
            checks,
            _control_block_der_warning(result, runway_id, scenario_id, block_checks),
            "；".join(notes),
        )

    if not blocks:
        _write_control_block(
            sheet, current_row, "未选择跑道", False, [], "",
            result.completeness_status + "；无可用校核场景",
        )


def _control_blocks(result: AirportObstacleCheckResult) -> list[tuple[str, str, bool]]:
    blocks: list[tuple[str, str, bool]] = []
    seen: set[tuple[str, str]] = set()
    for area in result.areas:
        key = (area.runway_id, area.scenario_id)
        if key in seen:
            continue
        blocks.append((area.runway_id, area.scenario_id, area.uses_offset_bearing))
        seen.add(key)
    for check in result.checks:
        key = (check.runway_id, check.scenario_id)
        if key in seen:
            continue
        blocks.append((check.runway_id, check.scenario_id, check.uses_offset_bearing))
        seen.add(key)
    for issue in result.skipped_runways:
        key = (issue.runway_id, "__skipped__")
        if key not in seen:
            blocks.append((issue.runway_id, "__skipped__", False))
            seen.add(key)
    return blocks


def _control_block_der_warning(
    result: AirportObstacleCheckResult,
    runway_id: str,
    scenario_id: str,
    checks: list[Any],
) -> str:
    for check in checks:
        if check.der_warning_note:
            return check.der_warning_note
    for area in result.areas:
        if area.runway_id != runway_id or area.scenario_id != scenario_id:
            continue
        return der_rejected_review_note(
            str(getattr(area, "der_source", "")),
            getattr(area, "explicit_der_distance_m", None),
        )
    return ""


def _write_control_block(
    sheet,
    start_row: int,
    runway_id: str,
    uses_offset: bool,
    checks: list[Any],
    der_warning_note: str,
    incomplete_note: str = "",
) -> int:
    title = f"{runway_id}跑道"
    if uses_offset:
        title += "（偏置）"
    title += "计算出来的控制障碍物"

    sheet.merge_cells(start_row=start_row, start_column=1, end_row=start_row + 1, end_column=5)
    title_cell = sheet.cell(start_row, 1, title)
    title_cell.fill = CONTROL_TITLE_FILL
    title_cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    title_cell.border = THIN_BORDER
    for row in range(start_row, start_row + 2):
        for column in range(1, 6):
            cell = sheet.cell(row, column)
            cell.fill = CONTROL_TITLE_FILL
            cell.border = THIN_BORDER
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    header_row = start_row + 2
    for column, value in enumerate(["序号", "名称", "高", "距离", "备注"], start=1):
        cell = sheet.cell(header_row, column, value)
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = THIN_BORDER

    data_row = header_row + 1
    if not checks:
        values = [
            "", incomplete_note or "无控制障碍物", "", "", der_warning_note,
        ]
        for column, value in enumerate(values, start=1):
            cell = sheet.cell(data_row, column, value)
            cell.alignment = Alignment(
                horizontal="center",
                vertical="center",
                wrap_text=column in {2, 5},
            )
            cell.border = THIN_BORDER
        return data_row + 4

    for check in checks:
        record = check.obstacle.record
        values = [
            _control_identifier(record),
            _control_name(record),
            "" if check.height_difference_ft is None else check.height_difference_ft,
            _report_number(check.along_track_m, 0),
            "\n".join(filter(None, [
                check.review_note,
                f"需人工复核：{check.vertical_reason}" if check.needs_manual_review else "",
            ])),
        ]
        for column, value in enumerate(values, start=1):
            cell = sheet.cell(data_row, column, value)
            cell.alignment = Alignment(
                horizontal="center",
                vertical="center",
                wrap_text=column in {2, 5},
            )
            cell.border = THIN_BORDER
            if check.needs_manual_review:
                cell.fill = MANUAL_REVIEW_FILL
        data_row += 1
    if incomplete_note:
        sheet.merge_cells(start_row=data_row, start_column=1, end_row=data_row, end_column=5)
        cell = sheet.cell(data_row, 1, incomplete_note)
        cell.fill = MANUAL_REVIEW_FILL
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        sheet.row_dimensions[data_row].height = 36
        data_row += 1
    return data_row + 3


def _control_identifier(record: Any) -> Any:
    if record.identifier:
        return record.identifier
    if record.source_row is not None:
        return record.source_row
    return ""


def _control_name(record: Any) -> str:
    return record.name or record.identifier or "未命名障碍物"


def _write_summary(sheet, result: AirportObstacleCheckResult) -> None:
    arp = result.arp_reference
    parameters = result.areas[0].parameters if result.areas else None
    summary_rows = [
        ("项目", "数值"),
        ("机场 ICAO", result.airport_icao),
        ("基准点纬度输入", arp.latitude_input if arp else "不适用"),
        ("基准点经度输入", arp.longitude_input if arp else "不适用"),
        ("基准点纬度（WGS84）", _number(arp.latitude, 8) if arp else "不适用"),
        ("基准点经度（WGS84）", _number(arp.longitude, 8) if arp else "不适用"),
        ("磁差来源", result.magnetic_variation_source),
        ("磁差（度）", _number(result.magnetic_variation, 2)),
        ("使用偏置场景数", sum(area.uses_offset_bearing for area in result.areas)),
        ("使用净空道场景数", sum(area.clearway_length_m > 0.0 for area in result.areas)),
        ("爬升坡度（%）", _number(parameters.climb_gradient_percent, 3) if parameters else "不适用"),
        ("净空裕度（m）", _number(parameters.vertical_clearance_margin_m, 2) if parameters else "不适用"),
        ("有效障碍物", result.valid_obstacle_count),
        ("输入错误记录", len(result.input_issues)),
        ("参与校核的跑道", len({check.runway_id for check in result.checks})),
        ("障碍物-跑道校核记录", len(result.checks)),
        ("水平保护区内记录", result.horizontal_inside_count),
        ("最终侵入记录", result.inside_count),
        ("水平命中但未侵入剖面", result.horizontal_clear_count),
        ("需人工复核", result.manual_review_count),
        ("未校验跑道", len(result.skipped_runways)),
        ("校核完整性", result.completeness_status),
        ("导航数据提示", len(result.data_warnings)),
    ]
    if result.data_warnings:
        summary_rows.append(("导航数据说明", "原始数据问题见“导航数据提示”；计算采用本次确认的有效输入。"))
    for row in summary_rows:
        sheet.append(row)
    _style_table(sheet)


def _write_results(sheet, result: AirportObstacleCheckResult) -> None:
    source_headers = _source_headers(result)
    sheet.append([*source_headers, *RESULT_HEADERS])

    for check in result.checks:
        record = check.obstacle.record
        row = [record.source_values.get(header, "") for header in source_headers]
        row.extend(
            [
                check.obstacle.input_mode,
                _number(check.obstacle.latitude, 8),
                _number(check.obstacle.longitude, 8),
                check.runway_id,
                check.der_runway_id or "",
                check.scenario_name,
                _number(check.clearway_length_m, 2),
                _number(check.runway_bearing_deg, 3),
                _number(check.offset_magnetic_bearing_deg, 3),
                _number(check.effective_bearing_deg, 3),
                _number(check.offset_angle_deg, 3),
                check.horizontal_status,
                "在保护区内" if check.is_inside else "不在保护区内",
                check.reason,
                _number(check.along_track_m, 2),
                _number(check.cross_track_distance_m, 2),
                check.side,
                _number(check.allowed_half_width_m, 2),
                _number(check.der_elevation_m, 2),
                check.height_difference_ft if check.height_difference_ft is not None else "",
                _number(check.climb_gradient_percent, 3),
                _number(check.profile_elevation_m, 2),
                _number(check.vertical_clearance_m, 2),
                check.vertical_status,
                check.final_status,
                check.review_note,
                check.final_reason,
            ]
        )
        sheet.append(row)
        if check.is_intruding:
            _fill_row(sheet, sheet.max_row, INTRUSION_FILL)
        elif check.needs_manual_review:
            _fill_row(sheet, sheet.max_row, MANUAL_REVIEW_FILL)
        elif check.is_inside:
            _fill_row(sheet, sheet.max_row, HORIZONTAL_CLEAR_FILL)

    for issue in result.input_issues:
        row = [issue.source_values.get(header, "") for header in source_headers]
        result_values = [""] * len(RESULT_HEADERS)
        result_values[0] = "输入错误"
        result_values[RESULT_HEADERS.index("最终判定")] = "输入错误"
        result_values[RESULT_HEADERS.index("最终判定原因")] = issue.message
        row.extend(result_values)
        sheet.append(row)
        _fill_row(sheet, sheet.max_row, ERROR_FILL)

    _style_table(sheet)


def _write_skipped_runways(sheet, result: AirportObstacleCheckResult) -> None:
    sheet.append(["跑道", "未校验原因"])
    for issue in result.skipped_runways:
        sheet.append([issue.runway_id, issue.message])
    _style_table(sheet)


def _source_headers(result: AirportObstacleCheckResult) -> list[str]:
    if result.source_headers:
        return list(result.source_headers)
    return ["原始编号", "障碍物名称", "海拔高度（m）"]


def _number(value: float | None, decimals: int) -> float | str:
    if value is None:
        return ""
    return round(float(value), decimals)


def _report_number(value: float | None, decimals: int) -> float | int | str:
    if value is None:
        return ""
    rounded = round(float(value), decimals)
    if abs(rounded - int(rounded)) < 1e-9:
        return int(rounded)
    return rounded


def _style_table(sheet) -> None:
    for cell in sheet[1]:
        cell.font = Font(bold=True)
        cell.fill = HEADER_FILL
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for column_index, column_cells in enumerate(sheet.columns, start=1):
        max_width = max((len(str(cell.value or "")) for cell in column_cells), default=10)
        sheet.column_dimensions[get_column_letter(column_index)].width = min(max(max_width + 2, 12), 36)


def _fill_row(sheet, row_index: int, fill: PatternFill) -> None:
    for cell in sheet[row_index]:
        cell.fill = fill
