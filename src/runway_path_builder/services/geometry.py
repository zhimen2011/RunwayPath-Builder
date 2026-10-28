"""Geographic calculations used by runway path area services."""

from __future__ import annotations

import math
from dataclasses import dataclass


EARTH_RADIUS_M = 6_371_008.8


@dataclass(frozen=True)
class GeoPoint:
    """A geographic point in decimal degrees."""

    lat: float
    lon: float
    alt_m: float = 0.0
    distance_m: float = 0.0


@dataclass(frozen=True)
class TrackProjection:
    """Signed projection of a point onto a great-circle track.

    Cross-track distance is positive on the right-hand side of the track and
    negative on the left-hand side when facing the track bearing.
    """

    along_track_m: float
    cross_track_m: float


def validate_lat_lon(lat: float, lon: float) -> None:
    """Raise ValueError when coordinates are outside normal WGS84 ranges."""
    if not math.isfinite(lat) or not -90.0 <= lat <= 90.0:
        raise ValueError(f"纬度超出范围: {lat}")
    if not math.isfinite(lon) or not -180.0 <= lon <= 180.0:
        raise ValueError(f"经度超出范围: {lon}")


def normalize_bearing(bearing_deg: float) -> float:
    """Normalize a bearing into the [0, 360) range."""
    value = float(bearing_deg)
    if not math.isfinite(value):
        raise ValueError(f"方位角不是有效数字: {bearing_deg}")
    return value % 360.0


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate great-circle distance between two points in meters."""
    validate_lat_lon(lat1, lon1)
    validate_lat_lon(lat2, lon2)

    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)

    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    a = min(1.0, max(0.0, a))
    return 2.0 * EARTH_RADIUS_M * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate initial bearing from point 1 to point 2 in degrees."""
    validate_lat_lon(lat1, lon1)
    validate_lat_lon(lat2, lon2)

    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_lambda = math.radians(lon2 - lon1)

    x = math.sin(d_lambda) * math.cos(phi2)
    y = (
        math.cos(phi1) * math.sin(phi2)
        - math.sin(phi1) * math.cos(phi2) * math.cos(d_lambda)
    )
    return normalize_bearing(math.degrees(math.atan2(x, y)))


def destination_point(lat: float, lon: float, bearing: float, distance_m: float) -> GeoPoint:
    """Calculate the point reached from a start point, bearing, and distance."""
    validate_lat_lon(lat, lon)
    bearing_rad = math.radians(normalize_bearing(bearing))
    distance = float(distance_m)
    if not math.isfinite(distance) or distance < 0:
        raise ValueError(f"距离必须是大于或等于 0 的有效数字: {distance_m}")
    point, _ = _great_circle_frame(lat, lon, bearing_rad, distance)
    # atan2 retains small horizontal components near a pole, unlike asin(z),
    # which can round an interval of nearby coordinates to exactly 90 degrees.
    latitude = math.degrees(math.atan2(point[2], math.hypot(point[0], point[1])))
    longitude = ((math.degrees(math.atan2(point[1], point[0])) + 540.0) % 360.0) - 180.0
    return GeoPoint(lat=latitude, lon=longitude, distance_m=distance)


def offset_point(center: GeoPoint, track_bearing: float, offset_m: float) -> GeoPoint:
    """Offset a centerline point sideways from the track bearing."""
    point = destination_point(center.lat, center.lon, track_bearing, offset_m)
    return GeoPoint(
        lat=point.lat,
        lon=point.lon,
        alt_m=center.alt_m,
        distance_m=center.distance_m,
    )


def track_bearing_at(start: GeoPoint, initial_bearing: float, distance_m: float) -> float:
    """Return the local forward tangent of a great-circle track.

    The initial compass bearing changes along a great circle. Rotating the
    start vector and tangent avoids estimating that change from nearby points,
    which loses precision at short distances and near the poles.
    """
    validate_lat_lon(start.lat, start.lon)
    bearing = math.radians(normalize_bearing(initial_bearing))
    distance = float(distance_m)
    if not math.isfinite(distance) or distance < 0.0:
        raise ValueError(f"距离必须是大于或等于 0 的有效数字: {distance_m}")
    point, forward = _great_circle_frame(start.lat, start.lon, bearing, distance)
    local_lon = math.atan2(point[1], point[0])
    local_lat = math.atan2(point[2], math.hypot(point[0], point[1]))
    local_north = (
        -math.sin(local_lat) * math.cos(local_lon),
        -math.sin(local_lat) * math.sin(local_lon),
        math.cos(local_lat),
    )
    local_east = (-math.sin(local_lon), math.cos(local_lon), 0.0)
    return normalize_bearing(math.degrees(math.atan2(
        sum(f * e for f, e in zip(forward, local_east)),
        sum(f * n for f, n in zip(forward, local_north)),
    )))


def _great_circle_frame(
    lat: float, lon: float, bearing_rad: float, distance_m: float,
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """Rotate a start point and forward tangent on the spherical Earth."""
    latitude = math.radians(lat)
    longitude = math.radians(lon)
    sin_lat, cos_lat = math.sin(latitude), math.cos(latitude)
    sin_lon, cos_lon = math.sin(longitude), math.cos(longitude)
    origin = (cos_lat * cos_lon, cos_lat * sin_lon, sin_lat)
    north = (-sin_lat * cos_lon, -sin_lat * sin_lon, cos_lat)
    east = (-sin_lon, cos_lon, 0.0)
    tangent = tuple(
        n * math.cos(bearing_rad) + e * math.sin(bearing_rad)
        for n, e in zip(north, east)
    )
    angle = distance_m / EARTH_RADIUS_M
    point = tuple(
        o * math.cos(angle) + t * math.sin(angle)
        for o, t in zip(origin, tangent)
    )
    forward = tuple(
        -o * math.sin(angle) + t * math.cos(angle)
        for o, t in zip(origin, tangent)
    )
    return point, forward


def project_point_to_track(
    start: GeoPoint,
    track_bearing: float,
    point: GeoPoint,
) -> TrackProjection:
    """Project a point onto the great-circle track from ``start``.

    The returned along-track distance is negative behind the start point.
    The calculation uses the same spherical Earth model as ``destination_point``
    so obstacle checks align with the generated protection-area geometry.
    """
    validate_lat_lon(start.lat, start.lon)
    validate_lat_lon(point.lat, point.lon)
    bearing = normalize_bearing(track_bearing)
    distance_m = haversine_m(start.lat, start.lon, point.lat, point.lon)
    angular_distance = distance_m / EARTH_RADIUS_M
    bearing_to_point = bearing_deg(start.lat, start.lon, point.lat, point.lon)
    bearing_difference = math.radians(bearing_to_point - bearing)

    cross_track_angle = math.asin(
        max(
            -1.0,
            min(
                1.0,
                math.sin(angular_distance) * math.sin(bearing_difference),
            ),
        )
    )
    along_track_angle = math.atan2(
        math.sin(angular_distance) * math.cos(bearing_difference),
        math.cos(angular_distance),
    )
    return TrackProjection(
        along_track_m=along_track_angle * EARTH_RADIUS_M,
        cross_track_m=cross_track_angle * EARTH_RADIUS_M,
    )
