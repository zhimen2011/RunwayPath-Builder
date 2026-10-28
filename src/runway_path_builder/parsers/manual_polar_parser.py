"""Parse manual runway-threshold polar obstacle inputs."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass


_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)"
_DISTANCE_UNIT = r"(?:METERS?|METRES?|M|米)?"
_BEARING_UNIT = r"(?:DEGREES?|DEGS?|°|度)?"
_DISTANCE_LABEL = r"DIST(?:ANCE)?\.?\s*"
_BEARING_LABEL = r"MAG(?:NETIC)?\.?\s*(?:(?:BRG|BEARING)\.?\s*)?"
_FIELD_SEPARATOR = r"\s*(?:[,;/]\s*)?"
_RUNWAY_TAIL = re.compile(
    r"\s+FROM\s+RWY\s+(?:0?[1-9]|[12]\d|3[0-6])[LRC]?\s+THR\.?\s*$",
    re.IGNORECASE,
)
_UNSUPPORTED_DISTANCE_UNIT = re.compile(
    r"(?<![A-Z])(?:KM|NM|FT|KILOMET(?:ER|RE)S?|NAUTICAL\s+MILES?|FEET|FOOT)(?![A-Z])",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ManualRunwayPolarInput:
    """One obstacle location expressed from a runway threshold."""

    magnetic_bearing_deg: float
    distance_m: float
    source_line: int
    source_text: str


def parse_manual_runway_polar_entries(text: str) -> list[ManualRunwayPolarInput]:
    """Parse one or more magnetic-bearing/distance entries from free text."""
    entries: list[ManualRunwayPolarInput] = []
    for line_number, raw_line in enumerate(str(text or "").splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        line_entries = _parse_keyword_pairs(line, line_number)
        if not line_entries:
            line_entries = [_parse_simple_pair(line, line_number)]
        entries.extend(line_entries)

    if not entries:
        raise ValueError("请至少输入一组磁方位和距离")
    return entries


def parse_manual_runway_polar_columns(
    bearing_text: str,
    distance_text: str,
) -> list[ManualRunwayPolarInput]:
    """Parse paired magnetic-bearing and distance columns.

    The GUI stores one point per non-empty row in each column. Row 1 in the
    bearing box is paired with row 1 in the distance box, and so on.
    """
    bearings = _parse_number_column(bearing_text, "磁方位")
    distances = _parse_number_column(distance_text, "距离")
    if not bearings and not distances:
        raise ValueError("请至少输入一组磁方位和距离")
    if not bearings:
        raise ValueError("请至少输入一个磁方位")
    if not distances:
        raise ValueError("请至少输入一个距离")
    if len(bearings) != len(distances):
        raise ValueError(
            f"磁方位和距离行数不一致：磁方位 {len(bearings)} 行，距离 {len(distances)} 行"
        )

    entries: list[ManualRunwayPolarInput] = []
    for row_index, ((bearing_line, bearing), (distance_line, distance)) in enumerate(
        zip(bearings, distances),
        start=1,
    ):
        source_line = bearing_line if bearing_line == distance_line else row_index
        source_text = f"MAG BRG {bearing:g} DEG, DIST {distance:g}M"
        entries.append(_make_entry(str(bearing), str(distance), source_line, source_text))
    return entries


def _parse_number_column(text: str, label: str) -> list[tuple[int, float]]:
    rows: list[tuple[int, float]] = []
    for line_number, raw_line in enumerate(str(text or "").splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        _reject_unsupported_units(line, line_number)
        unit = _BEARING_UNIT if label == "磁方位" else _DISTANCE_UNIT
        match = re.fullmatch(rf"(?P<number>{_NUMBER})\s*{unit}", line, re.IGNORECASE)
        if match is None:
            raise ValueError(f"{label}第 {line_number} 行格式无效，请输入完整数字及对应的度或米单位")
        number = float(match.group("number"))
        if label == "磁方位":
            if not math.isfinite(number) or not 0.0 <= number <= 360.0:
                raise ValueError(f"磁方位第 {line_number} 行必须在 0 到 360 度之间")
        elif not math.isfinite(number) or number < 0.0:
            raise ValueError(f"距离第 {line_number} 行必须是大于或等于 0 的有效数字")
        rows.append((line_number, number))
    return rows


def _parse_keyword_pairs(line: str, line_number: int) -> list[ManualRunwayPolarInput]:
    if not re.search(r"\b(?:DIST(?:ANCE)?|MAG(?:NETIC)?)\b", line, re.IGNORECASE):
        return []
    _reject_unsupported_units(line, line_number)
    distance = rf"{_DISTANCE_LABEL}(?P<distance>{_NUMBER})\s*{_DISTANCE_UNIT}"
    bearing = rf"{_BEARING_LABEL}(?P<bearing>{_NUMBER})\s*{_BEARING_UNIT}"
    patterns = (
        rf"{distance}{_FIELD_SEPARATOR}{bearing}",
        rf"{bearing}{_FIELD_SEPARATOR}{distance}",
    )
    content = _RUNWAY_TAIL.sub("", line)
    entries: list[ManualRunwayPolarInput] = []
    for pair in re.split(r"\s+\bAND\b\s+", content, flags=re.IGNORECASE):
        match = next(
            (match for pattern in patterns
             if (match := re.fullmatch(pattern, pair.strip(), re.IGNORECASE)) is not None),
            None,
        )
        if match is None:
            raise ValueError(
                f"第 {line_number} 行通告磁方位/距离格式不完整或含有无法识别的内容，整行未导入"
            )
        entries.append(_make_entry(
            match.group("bearing"), match.group("distance"), line_number, line,
        ))
    return entries


def _parse_simple_pair(line: str, line_number: int) -> ManualRunwayPolarInput:
    _reject_unsupported_units(line, line_number)
    match = re.fullmatch(
        rf"(?P<bearing>{_NUMBER})\s*{_BEARING_UNIT}"
        rf"(?:\s*[,;/]\s*|\s+)"
        rf"(?P<distance>{_NUMBER})\s*{_DISTANCE_UNIT}",
        line, re.IGNORECASE,
    )
    if match is None:
        raise ValueError(
            f"第 {line_number} 行未识别出一组磁方位和距离，请使用“92 527”或“DIST 527M, MAG BRG 92 DEG”"
        )
    return _make_entry(match.group("bearing"), match.group("distance"), line_number, line)


def _make_entry(
    bearing_text: str,
    distance_text: str,
    line_number: int,
    source_text: str,
) -> ManualRunwayPolarInput:
    try:
        magnetic_bearing = float(bearing_text)
        distance_m = float(distance_text)
    except ValueError as exc:
        raise ValueError(f"第 {line_number} 行磁方位或距离不是有效数字") from exc

    if not math.isfinite(magnetic_bearing) or not 0.0 <= magnetic_bearing <= 360.0:
        raise ValueError(f"第 {line_number} 行磁方位必须在 0 到 360 度之间")
    if not math.isfinite(distance_m) or distance_m < 0.0:
        raise ValueError(f"第 {line_number} 行距离必须是大于或等于 0 的有效数字")

    return ManualRunwayPolarInput(
        magnetic_bearing_deg=magnetic_bearing % 360.0,
        distance_m=distance_m,
        source_line=line_number,
        source_text=source_text,
    )


def _reject_unsupported_units(line: str, line_number: int) -> None:
    if _UNSUPPORTED_DISTANCE_UNIT.search(line):
        raise ValueError(f"第 {line_number} 行距离只支持米（M），请先将 KM/NM/FT 等单位换算为米")
