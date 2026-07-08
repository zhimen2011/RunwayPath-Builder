"""Validation helpers shared by parser and service modules."""

from __future__ import annotations

import re
from pathlib import Path


def normalize_airport_icao(icao: str) -> str:
    """Return a normalized ICAO code."""
    value = str(icao).strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{4}", value):
        raise ValueError(f"机场 ICAO 格式不正确: {icao!r}")
    return value


def normalize_runway_id(runway_id: str) -> str:
    """Normalize runway IDs such as RW15, 15, 015, 16l into 15 or 16L."""
    value = str(runway_id).strip().upper()
    if value.startswith("RW"):
        value = value[2:]

    match = re.fullmatch(r"0*(\d{1,2})([LRC]?)", value)
    if not match:
        raise ValueError(f"跑道号格式不正确: {runway_id!r}")

    number = int(match.group(1))
    if not 1 <= number <= 36:
        raise ValueError(f"跑道号超出范围: {runway_id!r}")

    return f"{number:02d}{match.group(2)}" if match.group(2) else str(number)


def opposite_runway_id(runway_id: str) -> str:
    """Return the reciprocal runway ID, such as 15 -> 33 and 16L -> 34R."""
    normalized = normalize_runway_id(runway_id)
    match = re.fullmatch(r"(\d{1,2})([LRC]?)", normalized)
    if not match:
        raise ValueError(f"跑道号格式不正确: {runway_id!r}")

    number = int(match.group(1))
    opposite_number = ((number + 18 - 1) % 36) + 1
    opposite_suffix = {"L": "R", "R": "L", "C": "C", "": ""}[match.group(2)]
    return f"{opposite_number:02d}{opposite_suffix}" if opposite_suffix else str(opposite_number)


def require_existing_file(path: str | Path, label: str) -> Path:
    """Validate that a path points to an existing file."""
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"{label} 不存在: {file_path}")
    if not file_path.is_file():
        raise ValueError(f"{label} 不是文件: {file_path}")
    return file_path


def require_positive(value: float, label: str) -> float:
    """Validate a positive numeric value."""
    number = float(value)
    if number <= 0:
        raise ValueError(f"{label} 必须大于 0，当前值: {value}")
    return number


def require_non_negative(value: float, label: str) -> float:
    """Validate a non-negative numeric value."""
    number = float(value)
    if number < 0:
        raise ValueError(f"{label} 不能小于 0，当前值: {value}")
    return number
