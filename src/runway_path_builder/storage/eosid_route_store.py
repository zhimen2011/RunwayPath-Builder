"""Persistent storage for imported EOSID route KML files."""

from __future__ import annotations

import json
import shutil
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from runway_path_builder.parsers.eosid_kml_parser import (
    GEOMETRY_MODE_CENTERLINE,
    GEOMETRY_MODE_KML_BOUNDARY,
    parse_eosid_kml,
)
from runway_path_builder.parsers.nav_database import create_nav_parser
from runway_path_builder.services.geometry import GeoPoint, haversine_m
from runway_path_builder.services.runway_path_area import corrected_der_runway_for_context
from runway_path_builder.storage.nav_database_store import default_data_dir
from runway_path_builder.utils.validation import normalize_airport_icao, normalize_runway_id


DER_MATCH_TOLERANCE_M = 50.0


@dataclass(frozen=True)
class StoredEosidRoute:
    """One EOSID route imported into the local application data directory."""

    route_id: str
    airport_icao: str
    runway_id: str
    der_runway_id: str | None
    route_name: str
    internal_kml_path: str
    source_path: str
    imported_at: str
    points: list[dict[str, float]]
    der_distance_from_kml_start_m: float
    der_connection_mode: str
    import_note: str = ""
    geometry_mode: str = GEOMETRY_MODE_CENTERLINE
    left_boundary: list[dict[str, float]] | None = None
    right_boundary: list[dict[str, float]] | None = None

    @property
    def path(self) -> Path:
        """Return the copied internal KML path."""
        return Path(self.internal_kml_path)

    @property
    def geo_points(self) -> list[GeoPoint]:
        """Return stored points as GeoPoint values."""
        return [
            GeoPoint(
                lat=float(point["lat"]),
                lon=float(point["lon"]),
                alt_m=float(point.get("alt_m", 0.0)),
            )
            for point in self.points
        ]

    @property
    def left_boundary_points(self) -> list[GeoPoint]:
        """Return stored KML left-boundary points when available."""
        return _deserialize_points(self.left_boundary or [])

    @property
    def right_boundary_points(self) -> list[GeoPoint]:
        """Return stored KML right-boundary points when available."""
        return _deserialize_points(self.right_boundary or [])

    @property
    def has_kml_boundary(self) -> bool:
        """Return whether this route stores imported KML protection boundaries."""
        return (
            self.geometry_mode == GEOMETRY_MODE_KML_BOUNDARY
            and len(self.left_boundary_points) >= 2
            and len(self.right_boundary_points) >= 2
        )


class EosidRouteStore:
    """Import, list and remove EOSID route definitions."""

    def __init__(self, root_dir: str | Path | None = None) -> None:
        self.root_dir = Path(root_dir) if root_dir is not None else default_data_dir()
        self.route_dir = self.root_dir / "eosid_routes"
        self.metadata_path = self.root_dir / "eosid_routes.json"

    def list_routes(self) -> list[StoredEosidRoute]:
        payload = self._read_metadata()
        routes: list[StoredEosidRoute] = []
        for item in payload.get("routes", []):
            if not isinstance(item, dict):
                continue
            try:
                routes.append(StoredEosidRoute(**item))
            except TypeError:
                continue
        return routes

    def routes_for_airport(self, airport_icao: str) -> list[StoredEosidRoute]:
        normalized = normalize_airport_icao(airport_icao)
        return [route for route in self.list_routes() if route.airport_icao == normalized]

    def routes_for_airports(self, airport_icaos: set[str] | list[str] | tuple[str, ...]) -> list[StoredEosidRoute]:
        normalized = {normalize_airport_icao(airport_icao) for airport_icao in airport_icaos}
        return [route for route in self.list_routes() if route.airport_icao in normalized]

    def import_route(
        self,
        source_path: str | Path,
        airport_icao: str,
        runway_id: str,
        route_name: str,
        nav_db_path: str | Path,
    ) -> StoredEosidRoute:
        """Import a KML route and connect its first point to the runway DER."""
        source = Path(source_path).expanduser().resolve()
        parsed = parse_eosid_kml(source)
        normalized_airport = normalize_airport_icao(airport_icao)
        normalized_runway = normalize_runway_id(runway_id)
        display_name = (route_name or parsed.name or source.stem).strip()
        if not display_name:
            raise ValueError("请输入 EOSID 名称")

        with create_nav_parser(nav_db_path) as parser:
            context = parser.get_departure_runway_context(normalized_airport, normalized_runway)
            der = corrected_der_runway_for_context(context)
            der_point = GeoPoint(der.latitude, der.longitude, der.elevation_m or 0.0)
            first = parsed.points[0]
            der_distance = haversine_m(der_point.lat, der_point.lon, first.lat, first.lon)
            points, connection_mode, note = _connect_route_to_der(
                der_point,
                parsed.points,
                der_distance,
            )
            if len(points) < 2:
                raise ValueError("EOSID KML 与 DER 对齐后不足两个不同轨迹点")

        route_id = uuid.uuid4().hex
        self.route_dir.mkdir(parents=True, exist_ok=True)
        target = self.route_dir / f"{source.stem}_{route_id[:8]}{source.suffix.lower() or '.kml'}"
        shutil.copy2(source, target)

        imported = StoredEosidRoute(
            route_id=route_id,
            airport_icao=normalized_airport,
            runway_id=normalized_runway,
            der_runway_id=context.der_runway.runway_id,
            route_name=display_name,
            internal_kml_path=str(target),
            source_path=str(source),
            imported_at=datetime.now(timezone.utc).isoformat(),
            points=_serialize_points(points),
            der_distance_from_kml_start_m=der_distance,
            der_connection_mode=connection_mode,
            import_note=_append_geometry_note(note, parsed.geometry_mode),
            geometry_mode=parsed.geometry_mode,
            left_boundary=_serialize_points(parsed.left_boundary or []) if parsed.left_boundary else None,
            right_boundary=_serialize_points(parsed.right_boundary or []) if parsed.right_boundary else None,
        )
        routes = [route for route in self.list_routes() if route.route_id != route_id]
        routes.append(imported)
        self._write_metadata(routes)
        return imported

    def delete_route(self, route_id: str) -> bool:
        """Remove one stored route and its copied KML when possible."""
        routes = self.list_routes()
        remaining: list[StoredEosidRoute] = []
        removed: StoredEosidRoute | None = None
        for route in routes:
            if route.route_id == route_id:
                removed = route
            else:
                remaining.append(route)
        if removed is None:
            return False
        try:
            removed.path.unlink(missing_ok=True)
        except OSError:
            pass
        self._write_metadata(remaining)
        return True

    def _read_metadata(self) -> dict:
        if not self.metadata_path.exists():
            return {"routes": []}
        try:
            return json.loads(self.metadata_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"routes": []}

    def _write_metadata(self, routes: list[StoredEosidRoute]) -> None:
        self.root_dir.mkdir(parents=True, exist_ok=True)
        payload = {"routes": [asdict(route) for route in routes]}
        self.metadata_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def _connect_route_to_der(
    der_point: GeoPoint,
    parsed_points: list[GeoPoint],
    der_distance_m: float,
) -> tuple[list[GeoPoint], str, str]:
    if der_distance_m <= DER_MATCH_TOLERANCE_M:
        points = [der_point, *parsed_points[1:]]
        return _dedupe_points(points), "replaced_first_point", "KML 首点已按 DER 坐标校准"
    points = [der_point, *parsed_points]
    return (
        _dedupe_points(points),
        "prepended_der",
        f"KML 首点距 DER {der_distance_m:.1f} m，已自动补入 DER 到首点的连接段",
    )


def _dedupe_points(points: list[GeoPoint]) -> list[GeoPoint]:
    result: list[GeoPoint] = []
    for point in points:
        if result and haversine_m(result[-1].lat, result[-1].lon, point.lat, point.lon) <= 0.01:
            continue
        result.append(point)
    return result


def _serialize_points(points: list[GeoPoint]) -> list[dict[str, float]]:
    return [
        {"lat": float(point.lat), "lon": float(point.lon), "alt_m": float(point.alt_m)}
        for point in points
    ]


def _deserialize_points(points: list[dict[str, float]]) -> list[GeoPoint]:
    return [
        GeoPoint(
            lat=float(point["lat"]),
            lon=float(point["lon"]),
            alt_m=float(point.get("alt_m", 0.0)),
        )
        for point in points
    ]


def _append_geometry_note(note: str, geometry_mode: str) -> str:
    if geometry_mode == GEOMETRY_MODE_KML_BOUNDARY:
        return f"{note}；已使用 KML 自带左右保护区"
    return f"{note}；将按中心线自动生成保护区"
