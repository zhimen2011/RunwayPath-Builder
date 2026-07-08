"""Parser for ARP-polar obstacle Excel workbooks."""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from runway_path_builder.parsers.obstacle_records import (
    ObstacleImport,
    ObstacleInputIssue,
    ObstacleRecord,
)
from runway_path_builder.utils.validation import require_existing_file


REQUIRED_FIELDS = ("identifier", "name", "bearing", "distance", "elevation")
HEADER_ALIASES = {
    "identifier": {"原始编号", "编号"},
    "name": {"障碍物名称", "名称"},
    "bearing": {"磁方位度", "磁方位", "磁方位角度"},
    "distance": {
        "相对跑道基准点距离m",
        "相对跑道基准点距离",
        "arp距离m",
        "arp距离",
    },
    "elevation": {"海拔高度m", "海拔高度", "海拔m"},
}


def parse_obstacle_excel(path: str | Path) -> ObstacleImport:
    """Read the first worksheet of an ARP-polar obstacle workbook.

    The parser locates the header row instead of assuming a fixed row number so
    a title row such as the supplied example is supported.
    """
    workbook_path = require_existing_file(path, "障碍物 Excel 文件")
    if workbook_path.suffix.lower() != ".xlsx":
        raise ValueError("障碍物文件必须是 .xlsx 格式")

    workbook = load_workbook(workbook_path, read_only=True, data_only=True)
    try:
        worksheet = workbook.worksheets[0]
        header_row, source_headers, field_headers = _find_header_row(worksheet)
        records: list[ObstacleRecord] = []
        issues: list[ObstacleInputIssue] = []

        for row_number, row in enumerate(
            worksheet.iter_rows(min_row=header_row + 1, values_only=True),
            start=header_row + 1,
        ):
            if not any(_has_value(value) for value in row):
                continue

            source_values = {
                header: row[index] if index < len(row) else None
                for index, header in enumerate(source_headers)
            }
            identifier = _as_text(source_values.get(field_headers["identifier"]))
            name = _as_text(source_values.get(field_headers["name"]))

            try:
                bearing = _required_number(
                    source_values[field_headers["bearing"]],
                    "磁方位（度）",
                )
                if not 0.0 <= bearing <= 360.0:
                    raise ValueError("磁方位（度）必须在 0 到 360 之间")

                distance = _required_number(
                    source_values[field_headers["distance"]],
                    "相对跑道基准点距离（m）",
                )
                if distance < 0.0:
                    raise ValueError("相对跑道基准点距离（m）不能小于 0")

                elevation = _required_number(
                    source_values[field_headers["elevation"]],
                    "海拔高度（m）",
                )
            except ValueError as exc:
                issues.append(
                    ObstacleInputIssue(
                        source_row=row_number,
                        source_values=source_values,
                        message=str(exc),
                        identifier=identifier,
                        name=name,
                    )
                )
                continue

            records.append(
                ObstacleRecord(
                    identifier=identifier,
                    name=name,
                    elevation_m=elevation,
                    source_row=row_number,
                    source_values=source_values,
                    magnetic_bearing_deg=bearing,
                    arp_distance_m=distance,
                )
            )
    finally:
        workbook.close()

    return ObstacleImport(
        source_headers=source_headers,
        records=records,
        issues=issues,
    )


def _find_header_row(worksheet) -> tuple[int, list[str], dict[str, str]]:
    for row_number, row in enumerate(worksheet.iter_rows(values_only=True), start=1):
        source_headers = _unique_headers(row)
        field_headers = _match_required_headers(source_headers)
        if all(field in field_headers for field in REQUIRED_FIELDS):
            return row_number, source_headers, field_headers
    raise ValueError(
        "未找到障碍物 Excel 表头；需要包含原始编号、障碍物名称、磁方位（度）、"
        "相对跑道基准点距离（m）和海拔高度（m）"
    )


def _unique_headers(row: tuple[Any, ...]) -> list[str]:
    headers: list[str] = []
    used: set[str] = set()
    for index, value in enumerate(row, start=1):
        base = _as_text(value) or f"列{index}"
        header = base
        suffix = 2
        while header in used:
            header = f"{base}_{suffix}"
            suffix += 1
        headers.append(header)
        used.add(header)
    return headers


def _match_required_headers(headers: list[str]) -> dict[str, str]:
    matched: dict[str, str] = {}
    for header in headers:
        normalized = _normalize_header(header)
        for field, aliases in HEADER_ALIASES.items():
            if normalized in aliases and field not in matched:
                matched[field] = header
    return matched


def _normalize_header(value: Any) -> str:
    return re.sub(r"[\s()（）\[\]【】_-]+", "", _as_text(value)).lower()


def _required_number(value: Any, label: str) -> float:
    if not _has_value(value):
        raise ValueError(f"{label}不能为空")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}不是有效数字: {value!r}") from exc
    if not math.isfinite(number):
        raise ValueError(f"{label}不是有效数字: {value!r}")
    return number


def _as_text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _has_value(value: Any) -> bool:
    return bool(_as_text(value))
