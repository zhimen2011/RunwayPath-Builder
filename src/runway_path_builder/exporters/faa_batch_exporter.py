"""FAA batch exports with an all-ASN audit trail and per-record detail identity."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from pathlib import Path
from xml.sax.saxutils import escape

from openpyxl import Workbook
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter

from runway_path_builder.exporters.nearby_obstacle_search_exporter import (
    MANUAL_FT_REVIEW_NOTE,
    MATCH_FILL,
    REVIEW_FILL,
    _build_area_folder,
    _manual_ft_obstacle_style,
    _manual_ft_summary_lines,
    _optional_round,
    _style_sheet,
)
from runway_path_builder.parsers.faa_case import faa_case_url
from runway_path_builder.services.faa_batch import FaaBatchResult


def export_faa_batch_xlsx(result: FaaBatchResult, output_path: str | Path) -> Path:
    """Write selected/all result details plus every ASN's processing status."""
    return _export_workbook(result, output_path, include_details=True)


def export_faa_batch_manifest_xlsx(result: FaaBatchResult, output_path: str | Path) -> Path:
    """Write the complete ASN manifest even without successful height checks."""
    return _export_workbook(result, output_path, include_details=False)


def _export_workbook(result, output_path, *, include_details):
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    try:
        summary = workbook.active
        summary.title = "批次摘要"
        for row in _summary_rows(result, include_details=include_details):
            _append_row(summary, row)
        _format_sheet(summary, table=False)
        _write_manifest(
            workbook.create_sheet("编号处理清单"), result, include_details=include_details
        )
        if include_details:
            _write_details(workbook.create_sheet("命中航径区"), result, reviews=False)
            _write_details(workbook.create_sheet("人工复核"), result, reviews=True)
        snapshot_sheet = workbook.create_sheet("参数与来源")
        _append_row(snapshot_sheet, ("快照字段", "冻结值"))
        for row in _snapshot_rows(result.snapshot):
            _append_row(snapshot_sheet, row)
        _format_sheet(snapshot_sheet)
        workbook.save(output)
    finally:
        workbook.close()
    return output


def _summary_rows(result, *, include_details=True):
    searches = list(result.iter_final_results()) if include_details else []
    return [
        ("项目", "数值"),
        ("原始输入", result.original_input),
        ("规范化输入", result.normalized_input),
        ("处理状态", result.summary),
        ("编号总数", len(result.items)),
        ("查询成功编号数", sum(item.record is not None for item in result.items)),
        ("查询失败编号数", sum(bool(item.query_error) for item in result.items)),
        (
            "未查询编号数",
            sum(item.record is None and not item.query_error for item in result.items),
        ),
        (
            "初筛命中编号数",
            sum(bool(item.screening and item.screening.matches) for item in result.items),
        ),
        ("导出命中航径区行数", sum(len(search.matches) for _, _, search in searches)),
        ("导出人工复核行数", sum(len(search.manual_reviews) for _, _, search in searches)),
        ("详细结果范围", _export_scope(result) if include_details else "仅全量编号清单"),
        ("查询是否取消", "是" if result.cancelled else "否"),
        ("清单范围", "始终保留本批次全部编号；查询失败、未查询均不代表区外"),
        ("未命中含义", "仅指当前导航库、保护区参数和 EOSID 检索范围内未命中"),
        ("重要提示", MANUAL_FT_REVIEW_NOTE),
    ]


def _write_manifest(sheet, result, *, include_details):
    headers = [
        "FAA ASN", "查询状态", "初筛状态", "高度状态", "查询错误", "初筛错误",
        "高度计算错误", "检索告警", "纬度（WGS84）", "经度（WGS84）",
        "FAA 官网式坐标", "FAA API 原始纬度", "FAA API 原始经度", "坐标精度",
        "FAA 状态", "结构类型", "结构说明", "FAA 申报总高（ft AMSL）",
        "FAA 确认总高（ft AMSL）", "FAA 默认总高来源", "采用总高（ft AMSL）",
        "人工覆盖高度", "初筛命中航径区数", "已计算详细行数", "本次导出详细行数",
        "详细结果范围", "实际检索导航库", "导航库 ID", "使用备用库",
        "FAA 查询时间（UTC）", "FAA 数据接口",
    ]
    _append_row(sheet, headers)
    selected_counts = {
        item.asn: len(search.matches) + len(search.manual_reviews)
        for _, item, search in result.iter_final_results()
    } if include_details else {}
    for item in result.items:
        record = item.record
        search = item.final_result or item.screening
        available_count = (
            len(item.final_result.matches) + len(item.final_result.manual_reviews)
            if item.final_result is not None else 0
        )
        _append_row(sheet, [
            item.asn, item.query_status, item.screening_status, item.height_status,
            item.query_error, item.screening_error, item.final_error, item.warnings,
            record.latitude if record else None,
            record.longitude if record else None,
            record.website_coordinate if record else "",
            record.raw_latitude if record else "",
            record.raw_longitude if record else "",
            record.lat_long_accuracy if record else "",
            record.status_code if record else "",
            record.structure_type if record else "",
            record.structure_description if record else "",
            record.overall_height_proposed_ft if record else None,
            record.overall_height_determined_ft if record else None,
            record.calculation_height_source if record else "",
            item.elevation_ft,
            "是" if item.height_overridden else "否",
            len(item.screening.matches) if item.screening else None,
            available_count, selected_counts.get(item.asn, 0),
            _export_scope(result) if include_details else "仅全量编号清单",
            " / ".join(search.searched_database_names) if search else "",
            " / ".join(search.searched_database_ids) if search else "",
            ("是" if search.fallback_used else "否") if search else "",
            record.queried_at_utc if record else "",
            record.source_url if record else faa_case_url(item.asn),
        ])
        if item.query_error or item.screening_error or item.final_error or item.warnings:
            for cell in sheet[sheet.max_row]:
                cell.fill = REVIEW_FILL
    _format_sheet(sheet)


def _write_details(sheet, result, *, reviews):
    _append_row(sheet, [
        "FAA ASN", "机场 ICAO", "跑道", "跑道末端", "航径区场景", "场景 ID",
        "障碍物纬度（WGS84）", "障碍物经度（WGS84）", "采用总高（ft AMSL）",
        "人工覆盖高度", "水平判定", "距跑道末端（m）", "距跑道末端（ft）",
        "距中心线（m）", "相对侧", "该处允许半宽（m）", "跑道末端海拔（ft）",
        "相对跑道末端高差（ft）", "爬升坡度（%）", "剖面允许海拔（ft）",
        "净空余量（ft）", "垂直判定", "最终判定", "原因", "DER 提示",
        "导航数据库", "导航库 ID", "FAA 查询时间（UTC）", "FAA 数据接口",
    ])
    for _, item, search in result.iter_final_results():
        checks = search.manual_reviews if reviews else search.matches
        for match in checks:
            check = match.check
            _append_row(sheet, [
                item.asn, match.airport_icao, check.runway_id,
                f"RWY{check.der_runway_id}" if check.der_runway_id else "",
                check.scenario_name, check.scenario_id,
                round(check.obstacle.latitude, 8), round(check.obstacle.longitude, 8),
                round(check.obstacle.elevation_ft, 2),
                "是" if item.height_overridden else "否", check.horizontal_status,
                round(check.along_track_m, 2), round(check.along_track_ft, 2),
                round(check.cross_track_distance_m, 2), check.side,
                _optional_round(check.allowed_half_width_m, 2),
                _optional_round(check.der_elevation_ft, 2),
                _optional_round(check.height_difference_ft, 2),
                round(check.climb_gradient_percent, 3),
                _optional_round(check.profile_elevation_ft, 2),
                _optional_round(check.vertical_clearance_ft, 2),
                check.vertical_status, check.final_status, check.final_reason,
                check.der_warning_note, match.source_database_name,
                match.source_database_id, item.record.queried_at_utc if item.record else "",
                item.record.source_url if item.record else faa_case_url(item.asn),
            ])
            for cell in sheet[sheet.max_row]:
                cell.fill = REVIEW_FILL if reviews else MATCH_FILL
    _format_sheet(sheet)


def _snapshot_rows(snapshot):
    """Flatten frozen data, including EOSID geometry, without Excel cell truncation."""
    if snapshot is None:
        yield ("状态", "尚未初筛，无冻结检索快照")
        return

    def flatten(value, path):
        if is_dataclass(value):
            for field in fields(value):
                yield from flatten(getattr(value, field.name), f"{path}.{field.name}".strip("."))
        elif isinstance(value, Mapping):
            for key, child in value.items():
                yield from flatten(child, f"{path}.{key}")
        elif isinstance(value, (list, tuple)):
            if not value:
                yield (path, "[]")
            for index, child in enumerate(value):
                yield from flatten(child, f"{path}[{index}]")
        else:
            yield (path, str(value) if isinstance(value, Path) else value)

    yield from flatten(snapshot, "")


def _export_scope(result):
    return "全部已计算命中及复核结果" if result.export_selection is None else "仅勾选的命中及复核结果"


def _append_row(sheet, values):
    sheet.append(values)
    # FAA/source text is data; preserve an initial "=" as literal text.
    for cell in sheet[sheet.max_row]:
        if isinstance(cell.value, str):
            cell.data_type = "s"


def _format_sheet(sheet, *, table=True):
    _style_sheet(sheet)
    if table:
        sheet.auto_filter.ref = sheet.dimensions
    for index, cells in enumerate(sheet.columns, start=1):
        width = max(
            (len(line) for cell in cells for line in str(cell.value or "").splitlines()),
            default=10,
        )
        sheet.column_dimensions[get_column_letter(index)].width = min(max(width + 2, 14), 42)
    for row in sheet.iter_rows():
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")


def export_faa_batch_kml(result: FaaBatchResult, output_path: str | Path) -> Path:
    """Write one ASN folder per exported point, without merging unrelated areas."""
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    snapshot_metadata = (
        (key, value)
        for key, value in _snapshot_rows(result.snapshot)
        if not any(part in key for part in (".points[", ".left_boundary[", ".right_boundary["))
    )
    summary = "\n".join(
        f"{key}: {value}"
        for key, value in [*_summary_rows(result)[1:], *snapshot_metadata]
    )
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<kml xmlns="http://www.opengis.net/kml/2.2">', "  <Document>",
        f"    <name>{escape('FAA ASN ' + result.normalized_input)}</name>",
        f"    <description>{escape(summary)}</description>",
    ]
    for style, color in (
        ("manualObstacleIntrusion", "ff0000ff"),
        ("manualObstacleReview", "ff008cff"),
        ("manualObstacleOutside", "ff888888"),
    ):
        lines.append(
            f'    <Style id="{style}"><IconStyle><color>{color}</color>'
            "<scale>1.1</scale></IconStyle><LabelStyle><scale>0.9</scale></LabelStyle></Style>"
        )
    for _, item, search in result.iter_final_results():
        if not search.matches and not search.manual_reviews:
            continue
        obstacle = search.obstacle
        description = [f"FAA ASN: {item.asn}", *_manual_ft_summary_lines(search)]
        description.append(f"人工覆盖高度: {'是' if item.height_overridden else '否'}")
        for match in [*search.matches, *search.manual_reviews]:
            description.append(
                f"{match.airport_icao} RWY{match.check.runway_id} {match.check.scenario_name}: "
                f"{match.check.final_status}；{match.check.final_reason}；"
                f"导航库 {match.source_database_name} [{match.source_database_id}]"
            )
        lines.extend([
            f"    <Folder><name>{escape(item.asn)}</name>",
            "      <Placemark>",
            f"        <name>{escape(item.asn)}</name>",
            f"        <description>{escape(chr(10).join(description))}</description>",
            f"        <styleUrl>#{_manual_ft_obstacle_style(search)}</styleUrl>",
            "        <Point><altitudeMode>absolute</altitudeMode>",
            f"          <coordinates>{obstacle.longitude:.8f},{obstacle.latitude:.8f},{obstacle.elevation_m:.2f}</coordinates>",
            "        </Point>",
            "      </Placemark>",
        ])
        # Each exported row owns its area. Equal runway/scenario names can refer
        # to different database versions or geometries, including within an ASN.
        for match in [*search.matches, *search.manual_reviews]:
            name = (
                f"{match.airport_icao} RWY {match.check.runway_id} "
                f"{match.check.scenario_name} [{match.source_database_name} / {match.source_database_id}]"
            )
            lines.append(_build_area_folder(match, name))
        lines.append("    </Folder>")
    lines.extend(["  </Document>", "</kml>", ""])
    output.write_text("\n".join(lines), encoding="utf-8")
    return output
