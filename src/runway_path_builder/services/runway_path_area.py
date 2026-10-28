"""Build straight runway takeoff path areas from runway threshold data."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Sequence

from runway_path_builder.parsers.nav_records import (
    DerCandidateRecord,
    DepartureRunwayContext,
    RunwayRecord,
)
from runway_path_builder.services.geometry import (
    GeoPoint,
    bearing_deg as geographic_bearing,
    destination_point,
    haversine_m,
    normalize_bearing,
    offset_point,
    track_bearing_at,
    validate_lat_lon,
)
from runway_path_builder.utils.validation import (
    normalize_runway_id,
    require_non_negative,
    require_positive,
)


EXPLICIT_DER_MATCH_TOLERANCE_M = 5.0
KML_MAX_DEVIATION_M = 0.1
DER_SOURCE_OPPOSITE_THRESHOLD = "opposite_threshold"
DER_SOURCE_DISPLACEMENT_CALCULATED = "displacement_calculated"
DER_SOURCE_EXPLICIT_WITHIN_TOLERANCE = "explicit_der_within_5m"
DER_SOURCE_EXPLICIT_REJECTED = "explicit_der_rejected_over_5m"
DER_SOURCE_RUNWAY_THRESHOLD = "runway_threshold"


@dataclass(frozen=True)
class PathAreaParameters:
    """Numeric parameters that define a straight takeoff protection area."""

    length_m: float = 100_000.0
    initial_half_width_m: float = 90.0
    splay_ratio: float = 0.125
    max_half_width_m: float = 900.0
    step_m: float = 250.0
    climb_gradient_percent: float = 1.2
    vertical_clearance_margin_m: float = 0.0

    def validate(self) -> "PathAreaParameters":
        """Return a validated copy of the parameter set."""
        length_m = require_positive(self.length_m, "航径区长度")
        initial_half_width_m = require_non_negative(self.initial_half_width_m, "初始半宽")
        splay_ratio = require_non_negative(self.splay_ratio, "扩张率")
        max_half_width_m = require_non_negative(self.max_half_width_m, "最大半宽")
        step_m = require_positive(self.step_m, "中心线采样间距")
        climb_gradient_percent = require_non_negative(self.climb_gradient_percent, "爬升坡度")
        vertical_clearance_margin_m = require_non_negative(
            self.vertical_clearance_margin_m,
            "净空裕度",
        )
        if not all(math.isfinite(value) for value in (
            length_m, initial_half_width_m, splay_ratio, max_half_width_m,
            step_m, climb_gradient_percent, vertical_clearance_margin_m,
        )):
            raise ValueError("航径区参数必须是有限的有效数字")

        if max_half_width_m < initial_half_width_m:
            raise ValueError("最大半宽不能小于初始半宽")

        return PathAreaParameters(
            length_m=length_m,
            initial_half_width_m=initial_half_width_m,
            splay_ratio=splay_ratio,
            max_half_width_m=max_half_width_m,
            step_m=step_m,
            climb_gradient_percent=climb_gradient_percent,
            vertical_clearance_margin_m=vertical_clearance_margin_m,
        )


@dataclass(frozen=True)
class BoundaryPoint(GeoPoint):
    """Boundary point with generated area metadata."""

    width_m: float = 0.0


@dataclass(frozen=True)
class DepartureBearing:
    """Bearing metadata used to build a departure protection area."""

    runway_true_bearing_deg: float
    effective_true_bearing_deg: float
    offset_magnetic_bearing_deg: float | None = None
    magnetic_variation_deg: float | None = None
    offset_angle_deg: float | None = None

    @property
    def is_offset(self) -> bool:
        """Return whether this departure uses a manual offset bearing."""
        return self.offset_magnetic_bearing_deg is not None


@dataclass(frozen=True)
class DerResolution:
    """Resolved DER point and source diagnostics."""

    runway: RunwayRecord
    source: str
    explicit_der_identifier: str | None = None
    explicit_der_distance_m: float | None = None


@dataclass(frozen=True)
class RunwayPathArea:
    """Generated runway path area geometry."""

    airport_icao: str
    runway_id: str
    runway_start: GeoPoint
    bearing_deg: float
    parameters: PathAreaParameters
    centerline: list[GeoPoint]
    left_boundary: list[BoundaryPoint]
    right_boundary: list[BoundaryPoint]
    polygon: list[GeoPoint]
    der_runway_id: str | None = None
    der_start: GeoPoint | None = None
    clearway_length_m: float = 0.0
    scenario_id: str = "original"
    scenario_name: str = "原始"
    runway_true_bearing_deg: float | None = None
    offset_magnetic_bearing_deg: float | None = None
    magnetic_variation_deg: float | None = None
    offset_angle_deg: float | None = None
    der_source: str = DER_SOURCE_RUNWAY_THRESHOLD
    explicit_der_identifier: str | None = None
    explicit_der_distance_m: float | None = None

    @property
    def effective_true_bearing_deg(self) -> float:
        """Return the true bearing used by the generated geometry."""
        return self.bearing_deg

    @property
    def uses_offset_bearing(self) -> bool:
        """Return whether this area was generated from a manual offset bearing."""
        return self.offset_magnetic_bearing_deg is not None


def build_runway_path_area(
    runway: RunwayRecord,
    parameters: PathAreaParameters | None = None,
    der_runway: RunwayRecord | None = None,
    offset_magnetic_bearing_deg: float | None = None,
    magnetic_variation_deg: float | None = None,
    clearway_length_m: float = 0.0,
    scenario_id: str | None = None,
    scenario_name: str | None = None,
    explicit_der_candidates: Sequence[DerCandidateRecord] | None = None,
) -> RunwayPathArea:
    """Build a straight takeoff path area.

    The runway argument defines the departure direction. When der_runway is
    provided, its threshold coordinate is used as the departure end of runway.
    """
    params = (parameters or PathAreaParameters()).validate()
    departure_bearing = resolve_departure_bearing(
        runway.bearing,
        offset_magnetic_bearing_deg=offset_magnetic_bearing_deg,
        magnetic_variation_deg=magnetic_variation_deg,
    )
    der_resolution = (
        resolve_der_runway_for_departure(
            runway,
            der_runway,
            runway_true_bearing_deg=departure_bearing.runway_true_bearing_deg,
            explicit_der_candidates=explicit_der_candidates,
        )
        if der_runway is not None
        else DerResolution(runway=runway, source=DER_SOURCE_RUNWAY_THRESHOLD)
    )
    start_runway = der_resolution.runway
    validate_lat_lon(start_runway.latitude, start_runway.longitude)
    bearing = departure_bearing.effective_true_bearing_deg
    clearway_length = validate_clearway_length(clearway_length_m)
    der_start = GeoPoint(lat=start_runway.latitude, lon=start_runway.longitude, distance_m=0.0)
    runway_start = _protection_start_after_clearway(der_start, bearing, clearway_length)

    centerline, left_boundary, right_boundary = _build_area_boundaries(
        runway_start, bearing, params,
    )

    polygon = [*left_boundary, *reversed(right_boundary), left_boundary[0]]

    return RunwayPathArea(
        airport_icao=runway.airport_icao,
        runway_id=runway.runway_id,
        runway_start=runway_start,
        bearing_deg=bearing,
        parameters=params,
        centerline=centerline,
        left_boundary=left_boundary,
        right_boundary=right_boundary,
        polygon=polygon,
        der_runway_id=start_runway.runway_id,
        der_start=der_start,
        clearway_length_m=clearway_length,
        scenario_id=scenario_id or ("offset" if departure_bearing.is_offset else "original"),
        scenario_name=scenario_name or ("偏置" if departure_bearing.is_offset else "原始"),
        runway_true_bearing_deg=departure_bearing.runway_true_bearing_deg,
        offset_magnetic_bearing_deg=departure_bearing.offset_magnetic_bearing_deg,
        magnetic_variation_deg=departure_bearing.magnetic_variation_deg,
        offset_angle_deg=departure_bearing.offset_angle_deg,
        der_source=der_resolution.source,
        explicit_der_identifier=der_resolution.explicit_der_identifier,
        explicit_der_distance_m=der_resolution.explicit_der_distance_m,
    )


def build_departure_path_area(
    context: DepartureRunwayContext,
    parameters: PathAreaParameters | None = None,
    offset_magnetic_bearing_deg: float | None = None,
    magnetic_variation_deg: float | None = None,
    clearway_length_m: float = 0.0,
    scenario_id: str | None = None,
    scenario_name: str | None = None,
) -> RunwayPathArea:
    """Build a path area from departure runway and DER runway context."""
    return build_runway_path_area(
        context.departure_runway,
        parameters,
        der_runway=context.der_runway,
        explicit_der_candidates=context.explicit_der_candidates,
        offset_magnetic_bearing_deg=offset_magnetic_bearing_deg,
        magnetic_variation_deg=magnetic_variation_deg,
        clearway_length_m=clearway_length_m,
        scenario_id=scenario_id,
        scenario_name=scenario_name,
    )


def corrected_der_runway_for_context(context: DepartureRunwayContext) -> RunwayRecord:
    """Return the DER runway with coordinates corrected for displaced threshold."""
    return resolve_der_runway_for_context(context).runway


def resolve_der_runway_for_context(context: DepartureRunwayContext) -> DerResolution:
    """Return the DER runway and source diagnostics for a departure context."""
    return resolve_der_runway_for_departure(
        context.departure_runway,
        context.der_runway,
        explicit_der_candidates=context.explicit_der_candidates,
    )


def corrected_der_runway_for_departure(
    departure_runway: RunwayRecord,
    der_runway: RunwayRecord,
    *,
    runway_true_bearing_deg: float | None = None,
    explicit_der_candidates: Sequence[DerCandidateRecord] | None = None,
) -> RunwayRecord:
    """Return the DER runway with coordinates corrected for displaced threshold."""
    return resolve_der_runway_for_departure(
        departure_runway,
        der_runway,
        runway_true_bearing_deg=runway_true_bearing_deg,
        explicit_der_candidates=explicit_der_candidates,
    ).runway


def resolve_der_runway_for_departure(
    departure_runway: RunwayRecord,
    der_runway: RunwayRecord,
    *,
    runway_true_bearing_deg: float | None = None,
    explicit_der_candidates: Sequence[DerCandidateRecord] | None = None,
) -> DerResolution:
    """Return a DER runway record adjusted from reciprocal displaced threshold data.

    Navigation databases commonly store runway threshold coordinates. For a
    departure runway, the DER is the physical end at the reciprocal runway
    threshold side. When that reciprocal threshold is displaced, its threshold
    coordinate must be projected forward along the departure runway bearing to
    recover the DER.
    """
    bearing = (
        departure_runway.bearing
        if runway_true_bearing_deg is None
        else runway_true_bearing_deg
    )
    displacement = _threshold_displacement_m(der_runway.threshold_displacement_m)
    point = corrected_der_point(
        der_runway.latitude,
        der_runway.longitude,
        bearing,
        displacement,
    )
    if displacement == 0.0:
        return DerResolution(
            runway=der_runway,
            source=DER_SOURCE_OPPOSITE_THRESHOLD,
        )

    calculated_runway = replace(der_runway, latitude=point.lat, longitude=point.lon)
    nearest = _nearest_explicit_der_candidate(
        departure_runway,
        point,
        explicit_der_candidates,
    )
    if nearest is None:
        return DerResolution(
            runway=calculated_runway,
            source=DER_SOURCE_DISPLACEMENT_CALCULATED,
        )

    candidate, distance_m = nearest
    if distance_m <= EXPLICIT_DER_MATCH_TOLERANCE_M:
        return DerResolution(
            runway=replace(
                calculated_runway,
                latitude=candidate.latitude,
                longitude=candidate.longitude,
            ),
            source=DER_SOURCE_EXPLICIT_WITHIN_TOLERANCE,
            explicit_der_identifier=candidate.identifier,
            explicit_der_distance_m=distance_m,
        )

    return DerResolution(
        runway=calculated_runway,
        source=DER_SOURCE_EXPLICIT_REJECTED,
        explicit_der_identifier=candidate.identifier,
        explicit_der_distance_m=distance_m,
    )


def _nearest_explicit_der_candidate(
    departure_runway: RunwayRecord,
    calculated_der_point: GeoPoint,
    explicit_der_candidates: Sequence[DerCandidateRecord] | None,
) -> tuple[DerCandidateRecord, float] | None:
    if not explicit_der_candidates:
        return None

    departure_airport = str(departure_runway.airport_icao).strip().upper()
    departure_runway_id = normalize_runway_id(departure_runway.runway_id)
    nearest: tuple[DerCandidateRecord, float] | None = None
    for candidate in explicit_der_candidates:
        if str(candidate.airport_icao).strip().upper() != departure_airport:
            continue
        try:
            candidate_runway_id = normalize_runway_id(candidate.runway_id)
        except ValueError:
            continue
        if candidate_runway_id != departure_runway_id:
            continue
        validate_lat_lon(float(candidate.latitude), float(candidate.longitude))
        distance_m = haversine_m(
            calculated_der_point.lat,
            calculated_der_point.lon,
            float(candidate.latitude),
            float(candidate.longitude),
        )
        if nearest is None or distance_m < nearest[1]:
            nearest = (candidate, distance_m)
    return nearest


def corrected_der_point(
    threshold_latitude: float,
    threshold_longitude: float,
    runway_true_bearing_deg: float,
    threshold_displacement_m: float | None,
) -> GeoPoint:
    """Return the physical DER point from a reciprocal threshold and displacement."""
    validate_lat_lon(float(threshold_latitude), float(threshold_longitude))
    bearing = normalize_bearing(runway_true_bearing_deg)
    displacement = _threshold_displacement_m(threshold_displacement_m)
    if displacement == 0.0:
        return GeoPoint(
            lat=float(threshold_latitude),
            lon=float(threshold_longitude),
            distance_m=0.0,
        )
    point = destination_point(
        float(threshold_latitude),
        float(threshold_longitude),
        bearing,
        displacement,
    )
    return GeoPoint(lat=point.lat, lon=point.lon, distance_m=0.0)


def resolve_departure_bearing(
    runway_true_bearing_deg: float,
    *,
    offset_magnetic_bearing_deg: float | None = None,
    magnetic_variation_deg: float | None = None,
) -> DepartureBearing:
    """Resolve the true bearing used for departure geometry."""
    runway_true_bearing = normalize_bearing(runway_true_bearing_deg)
    if offset_magnetic_bearing_deg is None:
        return DepartureBearing(
            runway_true_bearing_deg=runway_true_bearing,
            effective_true_bearing_deg=runway_true_bearing,
        )

    offset_magnetic_bearing = validate_bearing_input(
        offset_magnetic_bearing_deg,
        "偏置磁方位",
    )
    if magnetic_variation_deg is None:
        raise ValueError("使用偏置磁方位时，导航数据库必须提供机场磁差")
    magnetic_variation = _finite_number(magnetic_variation_deg, "机场磁差")
    effective_true_bearing = true_bearing_from_magnetic(
        offset_magnetic_bearing,
        magnetic_variation,
    )
    return DepartureBearing(
        runway_true_bearing_deg=runway_true_bearing,
        effective_true_bearing_deg=effective_true_bearing,
        offset_magnetic_bearing_deg=offset_magnetic_bearing,
        magnetic_variation_deg=magnetic_variation,
        offset_angle_deg=signed_bearing_delta(runway_true_bearing, effective_true_bearing),
    )


def validate_bearing_input(value: float, label: str) -> float:
    """Validate a manually typed bearing in degrees and normalize 360 to 0."""
    number = _finite_number(value, label)
    if not 0.0 <= number <= 360.0:
        raise ValueError(f"{label} 必须在 0 到 360 度之间，当前值: {value}")
    return normalize_bearing(number)


def true_bearing_from_magnetic(magnetic_bearing_deg: float, magnetic_variation_deg: float) -> float:
    """Convert magnetic bearing to true bearing using signed magnetic variation."""
    return normalize_bearing(
        validate_bearing_input(magnetic_bearing_deg, "磁方位")
        + _finite_number(magnetic_variation_deg, "机场磁差")
    )


def magnetic_bearing_from_true(true_bearing_deg: float, magnetic_variation_deg: float) -> float:
    """Convert true bearing to magnetic bearing using signed magnetic variation."""
    return normalize_bearing(
        normalize_bearing(true_bearing_deg) - _finite_number(magnetic_variation_deg, "机场磁差")
    )


def validate_clearway_length(value: float) -> float:
    """Validate a manually entered clearway length in meters."""
    length_m = require_non_negative(value, "净空道距离")
    if not math.isfinite(length_m):
        raise ValueError(f"净空道距离不是有效数字: {value}")
    return length_m


def _threshold_displacement_m(value: float | None) -> float:
    if value is None:
        return 0.0
    distance_m = require_non_negative(value, "DER 入口内移距离")
    if not math.isfinite(distance_m):
        raise ValueError(f"DER 入口内移距离不是有效数字: {value}")
    return distance_m


def signed_bearing_delta(from_bearing_deg: float, to_bearing_deg: float) -> float:
    """Return clockwise signed delta from one bearing to another in degrees."""
    delta = (normalize_bearing(to_bearing_deg) - normalize_bearing(from_bearing_deg) + 540.0) % 360.0 - 180.0
    return 180.0 if delta == -180.0 else delta


def _finite_number(value: float, label: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} 不是有效数字: {value}")
    return number


def _build_centerline(
    start: GeoPoint,
    bearing: float,
    length_m: float,
    step_m: float,
) -> list[GeoPoint]:
    distances = [0.0]
    current = step_m
    endpoint_tolerance_m = max(1e-9, abs(length_m) * 1e-12, abs(step_m) * 1e-9)
    while current < length_m:
        if math.isclose(current, length_m, rel_tol=0.0, abs_tol=endpoint_tolerance_m):
            distances.append(length_m)
            break
        distances.append(current)
        current += step_m
    if not math.isclose(distances[-1], length_m, rel_tol=0.0, abs_tol=endpoint_tolerance_m):
        distances.append(length_m)
    else:
        distances[-1] = length_m

    points: list[GeoPoint] = []
    for distance_m in distances:
        point = destination_point(start.lat, start.lon, bearing, distance_m)
        points.append(
            GeoPoint(
                lat=point.lat,
                lon=point.lon,
                alt_m=start.alt_m,
                distance_m=distance_m,
            )
        )
    return points


def _protection_start_after_clearway(
    der_start: GeoPoint,
    bearing: float,
    clearway_length_m: float,
) -> GeoPoint:
    if clearway_length_m == 0.0:
        return der_start
    point = destination_point(der_start.lat, der_start.lon, bearing, clearway_length_m)
    return GeoPoint(
        lat=point.lat,
        lon=point.lon,
        alt_m=der_start.alt_m,
        distance_m=0.0,
    )


def _build_area_boundaries(
    start: GeoPoint,
    bearing: float,
    params: PathAreaParameters,
) -> tuple[list[GeoPoint], list[BoundaryPoint], list[BoundaryPoint]]:
    """Sample the analytic track strip, including its exact width transition."""
    initial_points = _build_centerline(
        start, bearing, params.length_m, min(params.step_m, 25_000.0),
    )
    distances = {point.distance_m for point in initial_points}
    if params.splay_ratio > 0.0:
        cap_at = (params.max_half_width_m - params.initial_half_width_m) / params.splay_ratio
        if 0.0 < cap_at < params.length_m:
            distances.add(cap_at)
    ordered = sorted(distances)
    samples: dict[float, tuple[GeoPoint, BoundaryPoint, BoundaryPoint]] = {}

    def at(distance: float) -> tuple[GeoPoint, BoundaryPoint, BoundaryPoint]:
        if distance not in samples:
            point = destination_point(start.lat, start.lon, bearing, distance)
            center = GeoPoint(point.lat, point.lon, start.alt_m, distance)
            tangent = track_bearing_at(start, bearing, distance)
            width = _half_width_at(distance, params)
            samples[distance] = (
                center,
                _boundary_point(center, tangent - 90.0, width),
                _boundary_point(center, tangent + 90.0, width),
            )
        return samples[distance]

    accepted = [at(0.0)]

    def append_interval(start_m: float, end_m: float, depth: int = 0) -> None:
        first = at(start_m)
        last = at(end_m)
        # Use half the display allowance to leave room for coordinate
        # serialization and errors between the quarter-point probes.
        worst_deviation = 0.0
        for side in (1, 2):
            left, right = first[side], last[side]
            chord_length = haversine_m(left.lat, left.lon, right.lat, right.lon)
            chord_bearing = geographic_bearing(left.lat, left.lon, right.lat, right.lon)
            for fraction in (0.25, 0.5, 0.75):
                true_point = at(start_m + (end_m - start_m) * fraction)[side]
                chord_point = destination_point(
                    left.lat, left.lon, chord_bearing, chord_length * fraction,
                )
                worst_deviation = max(worst_deviation, haversine_m(
                    true_point.lat, true_point.lon, chord_point.lat, chord_point.lon,
                ))
        if worst_deviation > KML_MAX_DEVIATION_M / 2.0:
            midpoint = (start_m + end_m) / 2.0
            if depth >= 30 or midpoint in (start_m, end_m):
                raise ValueError("航径区显示边界无法达到 0.1 m 精度，请检查保护区参数")
            append_interval(start_m, midpoint, depth + 1)
            append_interval(midpoint, end_m, depth + 1)
        else:
            accepted.append(last)

    for first, last in zip(ordered, ordered[1:]):
        append_interval(first, last)
    return (
        [sample[0] for sample in accepted],
        [sample[1] for sample in accepted],
        [sample[2] for sample in accepted],
    )


def _half_width_at(distance_m: float, params: PathAreaParameters) -> float:
    return min(
        params.max_half_width_m,
        params.initial_half_width_m + params.splay_ratio * max(0.0, distance_m),
    )


def half_width_at(distance_m: float, parameters: PathAreaParameters) -> float:
    """Return the protection-area half width at a non-negative along-track distance."""
    params = parameters.validate()
    distance = require_non_negative(distance_m, "航径区距离")
    return _half_width_at(distance, params)


def _boundary_point(center: GeoPoint, bearing: float, width_m: float) -> BoundaryPoint:
    point = offset_point(center, bearing, width_m)
    return BoundaryPoint(
        lat=point.lat,
        lon=point.lon,
        alt_m=point.alt_m,
        distance_m=point.distance_m,
        width_m=width_m,
    )
