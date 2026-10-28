"""Curved EOSID route protection-area geometry and point assessment."""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import cached_property

from runway_path_builder.parsers.eosid_kml_parser import (
    GEOMETRY_MODE_CENTERLINE,
    GEOMETRY_MODE_KML_BOUNDARY,
)
from runway_path_builder.services.geometry import (
    EARTH_RADIUS_M,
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
KML_MAX_DEVIATION_M = 0.1


@dataclass(frozen=True)
class EosidSegmentComponent:
    """A finite great-circle strip, widened by cumulative route distance."""

    segment_index: int
    start: GeoPoint
    end: GeoPoint
    length_m: float
    initial_bearing_deg: float


@dataclass(frozen=True)
class EosidTurnComponent:
    """The outside circular sector joining two finite strips."""

    segment_index: int
    vertex: GeoPoint
    start_bearing_deg: float
    sweep_deg: float
    radius_m: float
    side_sign: float


EosidProtectionComponent = EosidSegmentComponent | EosidTurnComponent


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

    @cached_property
    def protection_components(self) -> tuple[EosidProtectionComponent, ...]:
        """Analytic components shared by checking and sampled KML export."""
        segments = _route_segments(self.centerline)
        components: list[EosidProtectionComponent] = list(segments)
        for incoming, outgoing in zip(segments, segments[1:]):
            arrival = (bearing_deg(
                incoming.end.lat, incoming.end.lon,
                incoming.start.lat, incoming.start.lon,
            ) + 180.0) % 360.0
            turn = (outgoing.initial_bearing_deg - arrival + 180.0) % 360.0 - 180.0
            # Same-direction collinear vertices do not create a circular bulge.
            if abs(turn) <= 1e-9:
                continue
            radius = half_width_at(incoming.end.distance_m, self.parameters)
            if radius == 0.0:
                continue
            side_sign = -1.0 if turn > 0.0 else 1.0
            components.append(EosidTurnComponent(
                segment_index=incoming.segment_index,
                vertex=incoming.end,
                start_bearing_deg=(arrival + side_sign * 90.0) % 360.0,
                sweep_deg=turn,
                radius_m=radius,
                side_sign=side_sign,
            ))
        return tuple(components)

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
    matched_segment_indices: tuple[int, ...] = ()
    controlling_component: str = ""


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

    # A closer narrow strip must not conceal a wider, later strip. Each
    # candidate is a finite component; an infinite line extension never counts.
    candidates: list[tuple[float, float, int, float, str]] = []
    for component in area.protection_components:
        if isinstance(component, EosidSegmentComponent):
            projection = project_point_to_track(
                component.start, component.initial_bearing_deg, point
            )
            if not -BOUNDARY_TOLERANCE_M <= projection.along_track_m <= (
                component.length_m + BOUNDARY_TOLERANCE_M
            ):
                continue
            segment_along = max(0.0, min(component.length_m, projection.along_track_m))
            chainage = component.start.distance_m + segment_along
            width = half_width_at(chainage, area.parameters)
            if abs(projection.cross_track_m) <= width + BOUNDARY_TOLERANCE_M:
                candidates.append((
                    chainage, projection.cross_track_m, component.segment_index,
                    width, "航段",
                ))
        elif _point_in_turn_sector(point, component):
            radial_distance = haversine_m(
                point.lat, point.lon, component.vertex.lat, component.vertex.lon
            )
            candidates.append((
                component.vertex.distance_m, component.side_sign * radial_distance,
                component.segment_index, component.radius_m, "圆角",
            ))

    if candidates:
        # PathAreaParameters only allows a nonnegative gradient: the earliest
        # chainage is therefore the lowest, most restrictive vertical profile.
        selected = min(candidates, key=lambda value: (value[0], value[2], value[4]))
        along_track_m, cross_track_m, segment_index, allowed_half_width_m, component_name = selected
        matched_indices = tuple(sorted({value[2] for value in candidates}))
        reason = "在 EOSID 保护区内"
        if len(candidates) > 1:
            reason += f"；多保护区分量重叠，按最严格剖面取第 {segment_index + 1} 段{component_name}"
        elif component_name == "圆角":
            reason += f"；第 {segment_index + 1} 段外侧圆角"
        return EosidRouteProjection(
            is_inside=True,
            reason=reason,
            along_track_m=along_track_m,
            protection_along_track_m=along_track_m,
            cross_track_m=cross_track_m,
            allowed_half_width_m=allowed_half_width_m,
            segment_index=segment_index,
            matched_segment_indices=matched_indices,
            controlling_component=component_name,
        )

    return EosidRouteProjection(
        is_inside=False,
        reason="不在 EOSID 有限航段及转弯保护区内",
        along_track_m=along_track_m,
        protection_along_track_m=along_track_m,
        cross_track_m=cross_track_m,
        allowed_half_width_m=half_width_at(along_track_m, area.parameters),
        segment_index=segment_index,
    )


def _point_in_turn_sector(point: GeoPoint, component: EosidTurnComponent) -> bool:
    distance = haversine_m(
        point.lat, point.lon, component.vertex.lat, component.vertex.lon
    )
    if distance > component.radius_m + BOUNDARY_TOLERANCE_M:
        return False
    if distance <= BOUNDARY_TOLERANCE_M:
        return True
    azimuth = bearing_deg(
        component.vertex.lat, component.vertex.lon, point.lat, point.lon
    )
    direction = 1.0 if component.sweep_deg > 0.0 else -1.0
    relative_angle = ((azimuth - component.start_bearing_deg) * direction) % 360.0
    if relative_angle <= abs(component.sweep_deg):
        return True
    # Apply the existing metre tolerance to the two radial sides rather than
    # a fixed angular tolerance, which would widen distant points too much.
    for angle in (component.start_bearing_deg,
                  component.start_bearing_deg + component.sweep_deg):
        endpoint = destination_point(
            component.vertex.lat, component.vertex.lon, angle, component.radius_m
        )
        if _distance_to_segment_m(point, component.vertex, endpoint) <= BOUNDARY_TOLERANCE_M:
            return True
    return False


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


def sampled_eosid_polygons(area: EosidRouteArea) -> list[list[GeoPoint]]:
    """Sample the analytic union for display, never for obstacle assessment.

    Each ring belongs to one finite strip or outside turn sector. Keeping the
    components separate avoids self-intersecting outlines at folds/crossings.
    The curved edges are approximated within KML_MAX_DEVIATION_M (0.1 metre).
    """
    if area.uses_kml_boundary:
        return [area.polygon] if area.polygon else []
    rings: list[list[GeoPoint]] = []
    for component in area.protection_components:
        if isinstance(component, EosidSegmentComponent):
            left, right = _sample_segment_boundaries(component, area.parameters)
            # A zero-width route is exported as the centerline, not an invalid
            # degenerate polygon; it is still checked analytically as a line.
            if not any(point.width_m > 0.0 for point in left):
                continue
            rings.append([*left, *reversed(right), left[0]])
        else:
            arc = _sample_turn_arc(component)
            rings.append([component.vertex, *arc, component.vertex])
    return rings


def _sample_turn_arc(component: EosidTurnComponent) -> list[GeoPoint]:
    # Half the public error budget leaves margin for floating-point arithmetic
    # and the small-circle versus great-circle chord geometry on the sphere.
    target = KML_MAX_DEVIATION_M / 2.0
    radius_angle = component.radius_m / EARTH_RADIUS_M
    if 0.0 < radius_angle < math.pi / 2.0:
        ratio = math.tan(max(0.0, component.radius_m - target) / EARTH_RADIUS_M) / math.tan(radius_angle)
        max_angle = 2.0 * math.acos(max(-1.0, min(1.0, ratio)))
    else:
        max_angle = 2.0 * math.acos(max(-1.0, min(1.0, 1.0 - target / component.radius_m)))
    steps = max(1, math.ceil(math.radians(abs(component.sweep_deg)) / max(max_angle, 1e-8)))
    return [
        destination_point(
            component.vertex.lat, component.vertex.lon,
            component.start_bearing_deg + component.sweep_deg * index / steps,
            component.radius_m,
        )
        for index in range(steps + 1)
    ]


def _segment_boundary_point(
    component: EosidSegmentComponent,
    parameters: PathAreaParameters,
    distance_m: float,
    side_sign: float,
) -> BoundaryPoint:
    center = destination_point(
        component.start.lat, component.start.lon,
        component.initial_bearing_deg, distance_m,
    )
    if distance_m >= component.length_m:
        tangent = (bearing_deg(
            component.end.lat, component.end.lon,
            component.start.lat, component.start.lon,
        ) + 180.0) % 360.0
    else:
        tangent = bearing_deg(center.lat, center.lon, component.end.lat, component.end.lon)
    chainage = component.start.distance_m + distance_m
    width = half_width_at(chainage, parameters)
    boundary = destination_point(center.lat, center.lon, tangent + side_sign * 90.0, width)
    return BoundaryPoint(
        lat=boundary.lat,
        lon=boundary.lon,
        alt_m=component.start.alt_m + (
            component.end.alt_m - component.start.alt_m
        ) * distance_m / component.length_m,
        distance_m=chainage,
        width_m=width,
    )


def _sample_segment_boundaries(
    component: EosidSegmentComponent,
    parameters: PathAreaParameters,
) -> tuple[list[BoundaryPoint], list[BoundaryPoint]]:
    step = min(25_000.0, max(1.0, parameters.step_m))
    steps = max(1, math.ceil(component.length_m / step))
    distances = {component.length_m * index / steps for index in range(steps + 1)}
    if parameters.splay_ratio > 0.0:
        cap_at = (
            (parameters.max_half_width_m - parameters.initial_half_width_m) / parameters.splay_ratio
            - component.start.distance_m
        )
        if 0.0 < cap_at < component.length_m:
            distances.add(cap_at)
    ordered = sorted(distances)

    def sample_side(side_sign: float) -> list[BoundaryPoint]:
        result = [_segment_boundary_point(component, parameters, 0.0, side_sign)]

        def append_interval(start_m: float, end_m: float, depth: int = 0) -> None:
            start = result[-1]
            end = _segment_boundary_point(component, parameters, end_m, side_sign)
            probes = [
                _segment_boundary_point(
                    component, parameters, start_m + (end_m - start_m) * fraction, side_sign
                )
                for fraction in (0.25, 0.5, 0.75)
            ]
            if max(_distance_to_segment_m(probe, start, end) for probe in probes) > KML_MAX_DEVIATION_M / 2.0:
                if depth >= 30:
                    raise ValueError("EOSID KML 边界无法在要求精度内采样")
                mid_m = (start_m + end_m) / 2.0
                append_interval(start_m, mid_m, depth + 1)
                append_interval(mid_m, end_m, depth + 1)
            else:
                result.append(end)

        for start_m, end_m in zip(ordered, ordered[1:]):
            append_interval(start_m, end_m)
        return result

    return sample_side(-1.0), sample_side(1.0)


def _nearest_segment_projection(point: GeoPoint, centerline: list[GeoPoint]) -> tuple[float, float, int] | None:
    best: tuple[float, float, int, float] | None = None
    for component in _route_segments(centerline):
        projection = project_point_to_track(component.start, component.initial_bearing_deg, point)
        clamped_segment_along = max(0.0, min(component.length_m, projection.along_track_m))
        projection_point = destination_point(
            component.start.lat, component.start.lon,
            component.initial_bearing_deg, clamped_segment_along,
        )
        distance_to_projection = haversine_m(point.lat, point.lon, projection_point.lat, projection_point.lon)
        along_track_m = component.start.distance_m + clamped_segment_along
        on_segment = 0.0 <= projection.along_track_m <= component.length_m
        cross_track_m = (
            projection.cross_track_m if on_segment
            else math.copysign(distance_to_projection, projection.cross_track_m)
        )
        ranking_distance = abs(cross_track_m)
        if best is None or ranking_distance < best[3]:
            best = (along_track_m, cross_track_m, component.segment_index, ranking_distance)
    if best is None:
        return None
    return best[0], best[1], best[2]


def _route_segments(centerline: list[GeoPoint]) -> tuple[EosidSegmentComponent, ...]:
    return tuple(
        EosidSegmentComponent(
            segment_index=index,
            start=start,
            end=end,
            length_m=end.distance_m - start.distance_m,
            initial_bearing_deg=bearing_deg(start.lat, start.lon, end.lat, end.lon),
        )
        for index, (start, end) in enumerate(zip(centerline, centerline[1:]))
        if end.distance_m - start.distance_m > BOUNDARY_TOLERANCE_M
    )


def _with_cumulative_distances(points: list[GeoPoint]) -> list[GeoPoint]:
    if not points:
        return []
    result = [GeoPoint(points[0].lat, points[0].lon, points[0].alt_m, 0.0)]
    total = 0.0
    previous = points[0]
    for point in points[1:]:
        length = haversine_m(previous.lat, previous.lon, point.lat, point.lon)
        if length <= BOUNDARY_TOLERANCE_M:
            continue
        total += length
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
