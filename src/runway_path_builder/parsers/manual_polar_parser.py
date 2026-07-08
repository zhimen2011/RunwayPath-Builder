"""Parse manual runway-threshold polar obstacle inputs."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass


_NUMBER = r"[-+]?\d+(?:\.\d+)?"
_DISTANCE_UNIT = r"(?:M|METER|METERS|METRE|METRES)?"
_BEARING_UNIT = r"(?:DEG|DEGS|DEGREE|DEGREES)?"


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
        numbers = re.findall(_NUMBER, line)
        if len(numbers) != 1:
            raise ValueError(f"{label}第 {line_number} 行请只输入一个数字")
        try:
            rows.append((line_number, float(numbers[0])))
        except ValueError as exc:
            raise ValueError(f"{label}第 {line_number} 行不是有效数字") from exc
    return rows


def _parse_keyword_pairs(line: str, line_number: int) -> list[ManualRunwayPolarInput]:
    entries: list[tuple[tuple[int, int], ManualRunwayPolarInput]] = []
    occupied: list[tuple[int, int]] = []

    patterns = (
        re.compile(
            rf"\bDIST(?:ANCE)?\.?\s*(?P<distance>{_NUMBER})\s*{_DISTANCE_UNIT}\b"
            rf".{{0,80}}?\bMAG(?:NETIC)?\.?\s*(?:BRG|BEARING)?\.?\s*"
            rf"(?P<bearing>{_NUMBER})\s*{_BEARING_UNIT}\b",
            re.IGNORECASE,
        ),
        re.compile(
            rf"\bMAG(?:NETIC)?\.?\s*(?:BRG|BEARING)?\.?\s*(?P<bearing>{_NUMBER})\s*"
            rf"{_BEARING_UNIT}\b.{{0,80}}?\bDIST(?:ANCE)?\.?\s*"
            rf"(?P<distance>{_NUMBER})\s*{_DISTANCE_UNIT}\b",
            re.IGNORECASE,
        ),
    )
    for pattern in patterns:
        for match in pattern.finditer(line):
            span = match.span()
            if any(_spans_overlap(span, existing) for existing in occupied):
                continue
            entries.append(
                (
                    span,
                    _make_entry(
                        match.group("bearing"),
                        match.group("distance"),
                        line_number,
                        line,
                    ),
                )
            )
            occupied.append(span)
    entries.sort(key=lambda item: item[0][0])
    return [entry for _, entry in entries]


def _parse_simple_pair(line: str, line_number: int) -> ManualRunwayPolarInput:
    normalized = re.sub(r"[,;/]+", " ", line)
    numbers = re.findall(_NUMBER, normalized)
    if len(numbers) != 2:
        raise ValueError(
            f"第 {line_number} 行未识别出一组磁方位和距离，请使用“92 527”或“DIST 527M, MAG BRG 92 DEG”"
        )
    return _make_entry(numbers[0], numbers[1], line_number, line)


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


def _spans_overlap(left: tuple[int, int], right: tuple[int, int]) -> bool:
    return left[0] < right[1] and right[0] < left[1]
