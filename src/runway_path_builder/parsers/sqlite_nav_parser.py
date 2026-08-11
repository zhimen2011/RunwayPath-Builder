"""SQLite navigation database parser.

The parser reads only the fields needed for the first version of the runway
path area builder: airport identity and runway threshold coordinates.
"""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from runway_path_builder.parsers.nav_records import (
    AirportRecord,
    DerCandidateRecord,
    DepartureRunwayContext,
    RunwayRecord,
)
from runway_path_builder.utils.validation import (
    normalize_airport_icao,
    normalize_runway_id,
    opposite_runway_id,
    require_existing_file,
)
from runway_path_builder.utils.units import feet_to_meters
from runway_path_builder.services.geometry import haversine_m, validate_lat_lon


@dataclass(frozen=True)
class SQLiteNavParseIssue:
    table: str
    line_number: int
    message: str
    row: tuple[str, ...]
    error_code: str = "NAV_ROW_INVALID"
    airport_icao: str = ""
    runway_id: str = ""


class SQLiteNavParser:
    """Read airport and runway information from a Jeppesen-style SQLite DB."""

    def __init__(self, db_path: str | Path):
        self.db_path = require_existing_file(db_path, "SQLite 导航数据库")
        self._conn: sqlite3.Connection | None = None
        self._issues: list[SQLiteNavParseIssue] = []

    def __enter__(self) -> "SQLiteNavParser":
        self.connect()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def connect(self) -> None:
        """Open the SQLite database connection."""
        if self._conn is None:
            self._conn = sqlite3.connect(self.db_path)
            self._conn.row_factory = sqlite3.Row

    def close(self) -> None:
        """Close the SQLite database connection."""
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    @property
    def conn(self) -> sqlite3.Connection:
        """Return an open connection, opening one lazily if needed."""
        if self._conn is None:
            self.connect()
        if self._conn is None:
            raise RuntimeError("SQLite 数据库连接未打开")
        return self._conn

    def get_airport(self, icao: str) -> AirportRecord:
        """Read one airport by ICAO code."""
        normalized_icao = normalize_airport_icao(icao)
        row = self.conn.execute(
            "SELECT * FROM airport WHERE UPPER(identifier) = ?",
            (normalized_icao,),
        ).fetchone()
        if row is None:
            raise LookupError(f"导航数据库中未找到机场: {normalized_icao}")

        return AirportRecord(
            icao=str(row["identifier"]).upper(),
            latitude=_required_float(row, "latitude", "机场纬度"),
            longitude=_required_float(row, "longitude", "机场经度"),
            elevation=feet_to_meters(_optional_float(row, "elevation")),
            magnetic_variation=_optional_float(row, "magnetic_variation"),
        )

    def get_runway(self, icao: str, runway_id: str) -> RunwayRecord:
        """Read one runway threshold by airport ICAO and runway ID."""
        airport = self.get_airport(icao)
        airport_id = self._get_airport_id(airport.icao)
        wanted = normalize_runway_id(runway_id)

        for row in self._runway_rows(airport_id):
            runway = self._parse_runway_row(airport.icao, row)
            if runway is not None and runway.runway_id == wanted:
                return runway

        available = ", ".join(r.runway_id for r in self.get_runways(airport.icao))
        raise LookupError(f"{airport.icao} 未找到跑道 {wanted}；可用跑道: {available or '无'}")

    def get_runways(self, icao: str) -> list[RunwayRecord]:
        """Read all runway thresholds for an airport."""
        airport = self.get_airport(icao)
        airport_id = self._get_airport_id(airport.icao)
        runways: list[RunwayRecord] = []
        for row in self._runway_rows(airport_id):
            runway = self._parse_runway_row(airport.icao, row)
            if runway is not None:
                runways.append(runway)
        return runways

    def parse_issues(self) -> list[SQLiteNavParseIssue]:
        return list(self._issues)

    def _parse_runway_row(self, airport_icao: str, row: sqlite3.Row) -> RunwayRecord | None:
        raw_identifier = row["identifier"] if "identifier" in row.keys() else None
        try:
            runway_id = normalize_runway_id(raw_identifier)
            return _runway_from_row(airport_icao, row, runway_id)
        except (TypeError, ValueError) as exc:
            issue = SQLiteNavParseIssue(
                table="runway",
                line_number=int(row["runway_id"]) if "runway_id" in row.keys() and row["runway_id"] is not None else 0,
                message=str(exc),
                row=tuple("" if row[key] is None else str(row[key]) for key in row.keys()),
                error_code="RUNWAY_INVALID",
                airport_icao=airport_icao,
                runway_id="" if raw_identifier is None else str(raw_identifier),
            )
            if issue not in self._issues:
                self._issues.append(issue)
            return None

    def list_airport_icaos(self) -> list[str]:
        """Read all airport identifiers available in the navigation database."""
        rows = self.conn.execute(
            """
            SELECT identifier
            FROM airport
            WHERE identifier IS NOT NULL AND TRIM(identifier) <> ''
            """
        ).fetchall()
        airport_icaos = {str(row["identifier"]).strip().upper() for row in rows}
        return sorted(airport_icaos)

    def find_airport_icaos_near_runway_ends(
        self,
        latitude: float,
        longitude: float,
        radius_m: float,
    ) -> list[str]:
        """Return airports with at least one runway end within the given radius."""
        validate_lat_lon(float(latitude), float(longitude))
        radius = float(radius_m)
        if not math.isfinite(radius) or radius < 0.0:
            raise ValueError("跑道端点搜索半径必须是大于或等于 0 的有效数字")

        latitude_delta = radius / 110_574.0
        latitude_min = max(-90.0, latitude - latitude_delta)
        latitude_max = min(90.0, latitude + latitude_delta)
        poleward_latitude = max(abs(latitude_min), abs(latitude_max))
        longitude_scale = max(111_320.0 * abs(math.cos(math.radians(poleward_latitude))), 1.0)
        longitude_delta = radius / longitude_scale
        longitude_min = longitude - longitude_delta
        longitude_max = longitude + longitude_delta

        if longitude_delta >= 180.0:
            longitude_clause, longitude_params = "1 = 1", ()
        else:
            longitude_clause, longitude_params = _longitude_range_clause(longitude_min, longitude_max)
        rows = self.conn.execute(
            f"""
            SELECT DISTINCT a.identifier, r.latitude, r.longitude
            FROM runway AS r
            JOIN airport AS a ON a.airport_id = r.airport_id
            WHERE r.latitude BETWEEN ? AND ?
              AND {longitude_clause}
            """,
            (latitude_min, latitude_max, *longitude_params),
        ).fetchall()
        airport_icaos = {
            str(row["identifier"]).strip().upper()
            for row in rows
            if haversine_m(latitude, longitude, float(row["latitude"]), float(row["longitude"]))
            <= radius
        }
        return sorted(airport_icaos)

    def get_departure_runway_context(self, icao: str, runway_id: str) -> DepartureRunwayContext:
        """Read departure runway plus the reciprocal runway used as DER.

        For example, requesting RWY15 returns RWY15 as the departure runway and
        RWY33 as the DER runway. The generated path starts at RWY33 coordinates
        and extends along RWY15 bearing.
        """
        departure_runway = self.get_runway(icao, runway_id)
        der_id = opposite_runway_id(departure_runway.runway_id)
        try:
            der_runway = self.get_runway(icao, der_id)
        except LookupError as exc:
            raise LookupError(
                f"{departure_runway.airport_icao} 跑道 {departure_runway.runway_id} "
                f"缺少相反跑道 {der_id}，无法确定离地端 DER 坐标"
            ) from exc

        explicit_der_candidates = ()
        if der_runway.threshold_displacement_m and der_runway.threshold_displacement_m > 0.0:
            explicit_der_candidates = self._explicit_der_candidates(
                departure_runway.airport_icao,
                departure_runway.runway_id,
            )

        return DepartureRunwayContext(
            departure_runway=departure_runway,
            der_runway=der_runway,
            explicit_der_candidates=explicit_der_candidates,
        )

    def _get_airport_id(self, icao: str) -> int:
        row = self.conn.execute(
            "SELECT airport_id FROM airport WHERE UPPER(identifier) = ?",
            (normalize_airport_icao(icao),),
        ).fetchone()
        if row is None:
            raise LookupError(f"导航数据库中未找到机场 ID: {icao}")
        return int(row["airport_id"])

    def _runway_rows(self, airport_id: int) -> Iterable[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM runway WHERE airport_id = ? ORDER BY identifier",
            (airport_id,),
        ).fetchall()

    def _explicit_der_candidates(
        self,
        airport_icao: str,
        runway_id: str,
    ) -> tuple[DerCandidateRecord, ...]:
        expected_identifiers = _der_candidate_identifiers(runway_id)
        candidates: list[DerCandidateRecord] = []
        try:
            rows = self.conn.execute(
                """
                SELECT DISTINCT
                    v.route_identifier,
                    v.fix_identifier,
                    w.latitude,
                    w.longitude
                FROM v_sid_legs AS v
                JOIN waypoint AS w ON w.waypoint_id = v.fix_id
                WHERE UPPER(v.airport_identifier) = ?
                  AND v.route_identifier IS NOT NULL
                  AND v.fix_identifier IS NOT NULL
                  AND v.fix_id IS NOT NULL
                """,
                (normalize_airport_icao(airport_icao),),
            ).fetchall()
        except sqlite3.Error as exc:
            message = str(exc).lower()
            if "no such table" in message and ("v_sid_legs" in message or "waypoint" in message):
                return ()
            raise

        normalized_runway_id = normalize_runway_id(runway_id)
        seen: set[tuple[str, float, float]] = set()
        for row in rows:
            try:
                row_runway_id = normalize_runway_id(row["route_identifier"])
            except ValueError:
                continue
            identifier = str(row["fix_identifier"]).strip().upper()
            if row_runway_id != normalized_runway_id or identifier not in expected_identifiers:
                continue
            try:
                latitude = _required_float(row, "latitude", "DER 纬度")
                longitude = _required_float(row, "longitude", "DER 经度")
                validate_lat_lon(latitude, longitude)
            except ValueError as exc:
                issue = SQLiteNavParseIssue(
                    table="v_sid_legs/waypoint",
                    line_number=0,
                    message=str(exc),
                    row=(identifier,),
                    error_code="DER_COORDINATE_INVALID",
                    airport_icao=normalize_airport_icao(airport_icao),
                    runway_id=normalized_runway_id,
                )
                if issue not in self._issues:
                    self._issues.append(issue)
                continue
            key = (identifier, latitude, longitude)
            if key in seen:
                continue
            seen.add(key)
            candidates.append(
                DerCandidateRecord(
                    airport_icao=normalize_airport_icao(airport_icao),
                    runway_id=normalized_runway_id,
                    identifier=identifier,
                    latitude=latitude,
                    longitude=longitude,
                )
            )
        return tuple(candidates)


def _optional_float(row: sqlite3.Row, key: str) -> float | None:
    if key not in row.keys() or row[key] is None:
        return None
    try:
        value = float(row[key])
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{key} 不是有效数字: {row[key]!r}") from exc
    if not math.isfinite(value):
        raise ValueError(f"{key} 不是有效数字: {row[key]!r}")
    return value


def _required_float(row: sqlite3.Row, key: str, label: str) -> float:
    value = _optional_float(row, key)
    if value is None:
        raise ValueError(f"{label}不能为空")
    return value


def _longitude_range_clause(minimum: float, maximum: float) -> tuple[str, tuple[float, ...]]:
    if minimum < -180.0:
        return "(r.longitude >= ? OR r.longitude <= ?)", (minimum + 360.0, maximum)
    if maximum > 180.0:
        return "(r.longitude >= ? OR r.longitude <= ?)", (minimum, maximum - 360.0)
    return "r.longitude BETWEEN ? AND ?", (minimum, maximum)


def _der_candidate_identifiers(runway_id: str) -> set[str]:
    normalized = normalize_runway_id(runway_id)
    suffix = normalized[-1] if normalized[-1].isalpha() else ""
    number_text = normalized[:-1] if suffix else normalized
    number = int(number_text)
    return {
        f"DER{number}{suffix}",
        f"DER{number:02d}{suffix}",
    }


def _runway_from_row(airport_icao: str, row: sqlite3.Row, runway_id: str) -> RunwayRecord:
    elevation_ft = _optional_float(row, "elevation")
    return RunwayRecord(
        airport_icao=airport_icao,
        runway_id=runway_id,
        latitude=_required_float(row, "latitude", "跑道纬度"),
        longitude=_required_float(row, "longitude", "跑道经度"),
        bearing=_required_float(row, "bearing", "跑道真方位"),
        length_m=_optional_float(row, "length"),
        elevation_m=feet_to_meters(elevation_ft),
        elevation_ft=elevation_ft,
        width_m=_optional_float(row, "width"),
        threshold_displacement_m=feet_to_meters(
            _optional_float(row, "threshold_displacement_distance")
        ),
    )
