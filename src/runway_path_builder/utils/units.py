"""Unit conversions shared by navigation parsers and reports."""

from __future__ import annotations


FEET_TO_METERS = 0.3048
METERS_TO_FEET = 1.0 / FEET_TO_METERS


def feet_to_meters(value: float | None) -> float | None:
    """Convert an optional value in international feet to meters."""
    if value is None:
        return None
    return float(value) * FEET_TO_METERS


def meters_to_feet(value: float | None) -> float | None:
    """Convert an optional value in meters to international feet."""
    if value is None:
        return None
    return float(value) * METERS_TO_FEET
