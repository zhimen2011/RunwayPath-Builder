"""Vertical clearance-profile calculations for departure obstacle checks."""

from __future__ import annotations

import math
from dataclasses import dataclass

from runway_path_builder.services.runway_path_area import PathAreaParameters
from runway_path_builder.utils.validation import require_non_negative


VERTICAL_TOLERANCE_M = 0.001


@dataclass(frozen=True)
class VerticalProfileAssessment:
    """The result of comparing one obstacle top against a departure profile."""

    profile_elevation_m: float
    clearance_m: float
    is_penetrating: bool
    reason: str


def assess_vertical_profile(
    der_elevation_m: float,
    obstacle_elevation_m: float,
    along_track_m: float,
    parameters: PathAreaParameters,
) -> VerticalProfileAssessment:
    """Compare an obstacle top with the profile rising from DER.

    The profile elevation is ``DER elevation + along-track distance * gradient``.
    A positive clearance means the obstacle is below the profile.  The configured
    vertical margin is the minimum required clearance; equality is treated as
    penetrating so an obstacle at exactly the configured gradient is counted.
    """
    params = parameters.validate()
    der_elevation = _finite_number(der_elevation_m, "DER 跑道端海拔")
    obstacle_elevation = _finite_number(obstacle_elevation_m, "障碍物海拔高度")
    distance_m = require_non_negative(along_track_m, "沿中心线距离")

    profile_elevation_m = der_elevation + distance_m * (params.climb_gradient_percent / 100.0)
    clearance_m = profile_elevation_m - obstacle_elevation
    is_penetrating = clearance_m <= params.vertical_clearance_margin_m + VERTICAL_TOLERANCE_M

    if is_penetrating:
        shortfall_m = params.vertical_clearance_margin_m - clearance_m
        reason = (
            f"达到或高于 {params.climb_gradient_percent:.3f}% 剖面，"
            f"净空不足 {shortfall_m:.2f} m"
        )
    else:
        reason = (
            f"满足 {params.climb_gradient_percent:.3f}% 剖面，"
            f"净空余量 {clearance_m:.2f} m"
        )

    return VerticalProfileAssessment(
        profile_elevation_m=profile_elevation_m,
        clearance_m=clearance_m,
        is_penetrating=is_penetrating,
        reason=reason,
    )


def _finite_number(value: float, label: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label}不是有效数字")
    return number
