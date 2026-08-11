"""Curved EOSID route protection-area geometry and point assessment."""

from __future__ import annotations

import math
from dataclasses import dataclass

from runway_path_builder.parsers.eosid_kml_parser import (
    GEOMETRY_MODE_CENTERLINE,
    GEOMETRY_MODE_KML_BOUNDARY,
)
from runway_path_builder.services.geometry import (
    GeoPoint,
    bearing_deg,
    destination_point,
    haversine_m,
    offset_point,
    project_point_to_track,
)
from runway_path_builder.services.runway_path_area import (
    BoundaryPoint,
    PathAreaParameters,
    half_width_at,
)
from runway_path_builder.utils.validation import normalize_airport_icao, normalize_runway_id


BOUNDARY_TOLERANCE_M = 0.001


@dataclass(frozen=True)
class EosidRouteArea:
    """Protection area for an imported EOSID route."""

    route_id: str
    airport_icao: str
    runway_id: str
    route_name: str
    centerline: list[GeoPoint]
    parameters: PathAreaParameters
    der_runway_id: str | None = None
    der_elevation_m: float | None = None
    der_elevation_ft: float | None = None
    scenario_id: str = ""
    scenario_name: str = ""
    runway_true_bearing_deg: float | None = None
    geometry_mode: str = GEOMETRY_MODE_CENTERLINE
    kml_left_boundary: list[BoundaryPoint] | None = None
    kml_right_boundary: list[BoundaryPoint] | None = None

    @property
    def runway_start(self) -> GeoPoint:
        """Return the DER point used as distance zero."""
        return self.centerline[0]

    @property
    def bearing_deg(self) -> float:
        """Return the first-segment bearing for legacy table/export fields."""
        if len(self.centerline) < 2:
            return 0.0
        return bearing_deg(
            self.centerline[0].lat,
            self.centerline[0].lon,
            self.centerline[1].lat,
            self.centerline[1].lon,
        )

    @property
    def effective_true_bearing_deg(self) -> float:
        """Return the representative true bearing used for display only."""
        return self.bearing_deg

    @property
    def clearway_length_m(self) -> float:
        """EOSID imported routes are measured directly from DER."""
        return 0.0

    @property
    def uses_offset_bearing(self) -> bool:
        """EOSID routes are not straight offset-bearing scenarios."""
        return False

    @property
    def offset_magnetic_bearing_deg(self) -> None:
        return None

    @property
    def magnetic_variation_deg(self) -> None:
        return None

    @property
    def offset_angle_deg(self) -> None:
        return None

    @property
    def uses_kml_boundary(self) -> bool:
        """Return whether imported KML boundaries define the horizontal area."""
        return (
            self.geometry_mode == GEOMETRY_MODE_KML_BOUNDARY
            and bool(self.kml_left_boundary)
            and bool(self.kml_right_boundary)
        )

    @property
    def left_boundary(self) -> list[BoundaryPoint]:
        """Return left boundary points for KML export and polygon checks."""
        if self.uses_kml_boundary:
            return list(self.kml_left_boundary or [])
        return _boundary_points(self.centerline, self.parameters, side="left")

    @property
    def right_boundary(self) -> list[BoundaryPoint]:
        """Return right boundary points for KML export and polygon checks."""
        if self.uses_kml_boundary:
            return list(self.kml_right_boundary or [])
        return _boundary_points(self.centerline, self.parameters, side="right")

    @property
    def polygon(self) -> list[GeoPoint]:
        """Return a closed polygon for the EOSID protection area."""
        left = self.left_boundary
        right = self.right_boundary
        if not left or not right:
            return []
        return [*left, *reversed(right), left[0]]


@dataclass(frozen=True)
class EosidRouteProjection:
    """Point projection result against a curved EOSID route."""

    is_inside: bool
    reason: str
    along_track_m: float
    protection_along_track_m: float
    cross_track_m: float
    allowed_half_width_m: float | None
    segment_index: int | None = None


def build_eosid_route_area(
    route,
    parameters: PathAreaParameters,
    *,
    der_elevation_m: float | None = None,
    der_elevation_ft: float | None = None,
    runway_true_bearing_deg: float | None = None,
) -> EosidRouteArea:
    """Build an EOSID route area from a stored route record."""
    params = parameters.validate()
    centerline = _with_cumulative_distances(route.geo_points)
    if len(centerline) < 2:
        raise ValueError("EOSID 轨迹至少需要两个点")

    geometry_mode = GEOMETRY_MODE_KML_BOUNDARY if route.has_kml_boundary else GEOMETRY_MODE_CENTERLINE
    return EosidRouteArea(
        route_id=route.route_id,
        airport_icao=normalize_airport_icao(route.airport_icao),
        runway_id=normalize_runway_id(route.runway_id),
        der_runway_id=normalize_runway_id(route.der_runway_id) if route.der_runway_id else None,
        route_name=route.route_name,
        centerline=centerline,
        parameters=params,
        der_elevation_m=der_elevation_m,
        der_elevation_ft=der_elevation_ft,
        runway_true_bearing_deg=runway_true_bearing_deg,
        scenario_id=f"eosid:{route.route_id}",
        scenario_name=f"EOSID {route.route_name}",
        geometry_mode=geometry_mode,
        kml_left_boundary=_to_boundary_points(route.left_boundary_points) if route.has_kml_boundary else None,
        kml_right_boundary=_to_boundary_points(route.right_boundary_points) if route.has_kml_boundary else None,
    )


def assess_point_against_eosid_area(
    latitude: float,
    longitude: float,
    area: EosidRouteArea,
) -> EosidRouteProjection:
    """Assess whether a WGS84 point is inside the EOSID protection area."""
    if len(area.centerline) < 2:
        return EosidRouteProjection(
            is_inside=False,
            reason="EOSID 轨迹点不足",
            along_track_m=0.0,
            protection_along_track_m=0.0,
            cross_track_m=0.0,
            allowed_half_width_m=None,
        )

    point = GeoPoint(latitude, longitude)
    candidate = _nearest_segment_projection(point, area.centerline)
    if candidate is None:
        return EosidRouteProjection(
            is_inside=False,
            reason="EOSID 轨迹无法投影",
            along_track_m=0.0,
            protection_along_track_m=0.0,
            cross_track_m=0.0,
            allowed_half_width_m=None,
        )

    along_track_m, cross_track_m, segment_index = candidate
    route_length_m = area.centerline[-1].distance_m
    allowed_half_width_m: float | None = None

    if area.uses_kml_boundary:
        is_inside = _point_in_polygon(point, area.polygon)
        if is_inside:
            along_track_m = max(0.0, min(route_length_m, along_track_m))
            reason = "在 EOSID KML 保护区内"
        else:
            reason = "不在 EOSID KML 保护区内"
        return EosidRouteProjection(
            is_inside=is_inside,
            reason=reason,
            along_track_m=along_track_m,
            protection_along_track_m=along_track_m,
            cross_track_m=cross_track_m,
            allowed_half_width_m=allowed_half_width_m,
            segment_index=segment_index,
        )

    if along_track_m < -BOUNDARY_TOLERANCE_M:
        is_inside = False
        reason = "位于 EOSID 起点后方"
    elif along_track_m > route_length_m + BOUNDARY_TOLERANCE_M:
        is_inside = False
        reason = "超过 EOSID 轨迹终点"
    else:
        along_track_m = max(0.0, min(route_length_m, along_track_m))
        allowed_half_width_m = half_width_at(along_track_m, area.parameters)
        if abs(cross_track_m) <= allowed_half_width_m + BOUNDARY_TOLERANCE_M:
            is_inside = True
            reason = "在 EOSID 保护区内"
        else:
            is_inside = False
            reason = "横向距离超过 EOSID 保护区半宽"

    return EosidRouteProjection(
        is_inside=is_inside,
        reason=reason,
        along_track_m=along_track_m,
        protection_along_track_m=along_track_m,
        cross_track_m=cross_track_m,
        allowed_half_width_m=allowed_half_width_m,
        segment_index=segment_index,
    )


def sampled_eosid_centerline(area: EosidRouteArea) -> list[GeoPoint]:
    """Return the centerline used for EOSID KML export."""
    if area.uses_kml_boundary:
        return area.centerline
    return _sample_centerline(area.centerline, area.parameters.step_m)


def sampled_eosid_boundaries(area: EosidRouteArea) -> tuple[list[BoundaryPoint], list[BoundaryPoint]]:
    """Return left and right EOSID boundaries for export."""
    if area.uses_kml_boundary:
        return area.left_boundary, area.right_boundary
    centerline = sampled_eosid_centerline(area)
    return (
        _boundary_points(centerline, area.parameters, side="left"),
        _boundary_points(centerline, area.parameters, side="right"),
    )


def _nearest_segment_projection(point: GeoPoint, centerline: list[GeoPoint]) -> tuple[float, float, int] | None:
    best: tuple[float, float, int, float] | None = None
    for index, (start, end) in enumerate(zip(centerline, centerline[1:])):
        segment_length = end.distance_m - start.distance_m
        if segment_length <= 0.0:
            continue
        track_bearing = bearing_deg(start.lat, start.lon, end.lat, end.lon)
        projection = project_point_to_track(start, track_bearing, point)
        clamped_segment_along = max(0.0, min(segment_length, projection.along_track_m))
        projection_point = destination_point(start.lat, start.lon, track_bearing, clamped_segment_along)
        distance_to_projection = haversine_m(point.lat, point.lon, projection_point.lat, projection_point.lon)
        along_track_m = start.distance_m + projection.along_track_m
        cross_track_m = projection.cross_track_m
        ranking_distance = abs(cross_track_m) if 0.0 <= projection.along_track_m <= segment_length else distance_to_projection
        if best is None or ranking_distance < best[3]:
            best = (along_track_m, cross_track_m, index, ranking_distance)
    if best is None:
        return None
    return best[0], best[1], best[2]


def _with_cumulative_distances(points: list[GeoPoint]) -> list[GeoPoint]:
    if not points:
        return []
    result = [GeoPoint(points[0].lat, points[0].lon, points[0].alt_m, 0.0)]
    total = 0.0
    previous = points[0]
    for point in points[1:]:
        total += haversine_m(previous.lat, previous.lon, point.lat, point.lon)
        result.append(GeoPoint(point.lat, point.lon, point.alt_m, total))
        previous = point
    return result


def _sample_centerline(centerline: list[GeoPoint], step_m: float) -> list[GeoPoint]:
    if len(centerline) < 2:
        return centerline
    samples: list[GeoPoint] = [centerline[0]]
    step = max(1.0, float(step_m))
    for start, end in zip(centerline, centerline[1:]):
        segment_length = end.distance_m - start.distance_m
        if segment_length <= 0.0:
            continue
        track_bearing = bearing_deg(start.lat, start.lon, end.lat, end.lon)
        segment_steps = max(1, int(math.ceil(segment_length / step)))
        for offset_index in range(1, segment_steps + 1):
            distance_on_segment = min(segment_length, segment_length * offset_index / segment_steps)
            destination = destination_point(start.lat, start.lon, track_bearing, distance_on_segment)
            samples.append(
                GeoPoint(
                    lat=destination.lat,
                    lon=destination.lon,
                    alt_m=start.alt_m + (end.alt_m - start.alt_m) * (distance_on_segment / segment_length),
                    distance_m=start.distance_m + distance_on_segment,
                )
            )
    return samples


def _boundary_points(
    centerline: list[GeoPoint],
    parameters: PathAreaParameters,
    *,
    side: str,
) -> list[BoundaryPoint]:
    if len(centerline) < 2:
        return []
    points: list[BoundaryPoint] = []
    for index, point in enumerate(centerline):
        if index == len(centerline) - 1:
            next_point = point
            previous_point = centerline[index - 1]
        else:
            previous_point = point
            next_point = centerline[index + 1]
        track_bearing = bearing_deg(previous_point.lat, previous_point.lon, next_point.lat, next_point.lon)
        offset_bearing = track_bearing - 90.0 if side == "left" else track_bearing + 90.0
        width_m = half_width_at(point.distance_m, parameters)
        boundary = offset_point(point, offset_bearing, width_m)
        points.append(
            BoundaryPoint(
                lat=boundary.lat,
                lon=boundary.lon,
                alt_m=boundary.alt_m,
                distance_m=point.distance_m,
                width_m=width_m,
            )
        )
    return points


def _to_boundary_points(points: list[GeoPoint]) -> list[BoundaryPoint]:
    return [
        BoundaryPoint(
            lat=point.lat,
            lon=point.lon,
            alt_m=point.alt_m,
            distance_m=point.distance_m,
            width_m=0.0,
        )
        for point in points
    ]


def _point_in_polygon(point: GeoPoint, polygon: list[GeoPoint]) -> bool:
    if len(polygon) < 4:
        return False
    ring = polygon if _same_position(polygon[0], polygon[-1]) else [*polygon, polygon[0]]
    if _point_on_polygon_boundary(point, ring):
        return True

    inside = False
    unwrapped_longitudes = [ring[0].lon]
    for vertex in ring[1:]:
        unwrapped_longitudes.append(
            _unwrap_longitude(vertex.lon, unwrapped_longitudes[-1])
        )
    x = _unwrap_longitude(point.lon, unwrapped_longitudes[0])
    y = point.lat
    for index, (start, end) in enumerate(zip(ring, ring[1:])):
        y1 = start.lat
        y2 = end.lat
        if (y1 > y) == (y2 > y):
            continue
        x1 = unwrapped_longitudes[index]
        x2 = unwrapped_longitudes[index + 1]
        x_intersection = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
        if x_intersection >= x:
            inside = not inside
    return inside


def _unwrap_longitude(longitude: float, reference: float) -> float:
    """Return the equivalent longitude closest to a reference meridian."""
    return reference + ((longitude - reference + 180.0) % 360.0) - 180.0


def _point_on_polygon_boundary(point: GeoPoint, ring: list[GeoPoint]) -> bool:
    for start, end in zip(ring, ring[1:]):
        if _distance_to_segment_m(point, start, end) <= BOUNDARY_TOLERANCE_M:
            return True
    return False


def _distance_to_segment_m(point: GeoPoint, start: GeoPoint, end: GeoPoint) -> float:
    segment_length = haversine_m(start.lat, start.lon, end.lat, end.lon)
    if segment_length <= BOUNDARY_TOLERANCE_M:
        return haversine_m(point.lat, point.lon, start.lat, start.lon)
    track_bearing = bearing_deg(start.lat, start.lon, end.lat, end.lon)
    projection = project_point_to_track(start, track_bearing, point)
    if 0.0 <= projection.along_track_m <= segment_length:
        return abs(projection.cross_track_m)
    return min(
        haversine_m(point.lat, point.lon, start.lat, start.lon),
        haversine_m(point.lat, point.lon, end.lat, end.lon),
    )


def _same_position(first: GeoPoint, second: GeoPoint) -> bool:
    return haversine_m(first.lat, first.lon, second.lat, second.lon) <= BOUNDARY_TOLERANCE_M
