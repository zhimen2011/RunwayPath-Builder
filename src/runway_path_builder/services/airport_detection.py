"""Airport detection helpers based on WGS84 coordinates."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from runway_path_builder.parsers.nav_database import create_nav_parser
from runway_path_builder.services.geometry import haversine_m, validate_lat_lon


@dataclass(frozen=True)
class AirportCandidate:
    """One airport candidate near a supplied coordinate."""

    airport_icao: str
    distance_m: float
    latitude: float
    longitude: float


def find_nearest_airports(
    nav_db_path: str | Path,
    latitude: float,
    longitude: float,
    radius_m: float = 30_000.0,
    max_candidates: int = 5,
) -> list[AirportCandidate]:
    """Return airports nearest to a coordinate, limited by radius."""
    validate_lat_lon(latitude, longitude)
    if radius_m < 0.0:
        raise ValueError("机场识别半径不能小于 0")
    if max_candidates <= 0:
        raise ValueError("候选机场数量必须大于 0")

    candidates: list[AirportCandidate] = []
    with create_nav_parser(nav_db_path) as parser:
        for airport_icao in parser.list_airport_icaos():
            airport = parser.get_airport(airport_icao)
            distance_m = haversine_m(
                latitude,
                longitude,
                airport.latitude,
                airport.longitude,
            )
            if distance_m <= radius_m:
                candidates.append(
                    AirportCandidate(
                        airport_icao=airport.icao,
                        distance_m=distance_m,
                        latitude=airport.latitude,
                        longitude=airport.longitude,
                    )
                )

    candidates.sort(key=lambda candidate: candidate.distance_m)
    return candidates[:max_candidates]
