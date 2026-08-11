"""OneNav+ multi-section CSV navigation database parser."""

from __future__ import annotations

import csv
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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
from runway_path_builder.utils.units import FEET_TO_METERS
from runway_path_builder.services.geometry import haversine_m, validate_lat_lon


TARGET_TABLES = {"Airports", "Runways", "Procedures"}


@dataclass(frozen=True)
class CsvNavParseIssue:
    """One CSV navigation row that could not be loaded."""

    table: str
    line_number: int
    message: str
    row: tuple[str, ...]
    error_code: str = "NAV_ROW_INVALID"
    airport_icao: str = ""
    runway_id: str = ""


class CsvNavParser:
    """Read airport and runway information from a OneNav+ CSV export."""

    def __init__(self, csv_path: str | Path):
        self.csv_path = require_existing_file(csv_path, "CSV 导航数据库")
        self._airports: dict[str, AirportRecord] | None = None
        self._runways: dict[str, list[RunwayRecord]] | None = None
        self._explicit_ders: dict[tuple[str, str], tuple[DerCandidateRecord, ...]] | None = None
        self._issues: list[CsvNavParseIssue] | None = None

    def __enter__(self) -> "CsvNavParser":
        self.connect()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def connect(self) -> None:
        """Load the CSV sections needed by the application."""
        if self._airports is None or self._runways is None or self._explicit_ders is None:
            self._load()

    def close(self) -> None:
        """Release parsed CSV data."""
        self._airports = None
        self._runways = None
        self._explicit_ders = None
        self._issues = None

    def get_airport(self, icao: str) -> AirportRecord:
        """Read one airport by ICAO code."""
        self._ensure_loaded()
        normalized_icao = normalize_airport_icao(icao)
        airport = self._airports_by_icao.get(normalized_icao)
        if airport is None:
            raise LookupError(f"导航数据库中未找到机场: {normalized_icao}")
        return airport

    def get_runway(self, icao: str, runway_id: str) -> RunwayRecord:
        """Read one runway threshold by airport ICAO and runway ID."""
        self._ensure_loaded()
        normalized_icao = normalize_airport_icao(icao)
        wanted = normalize_runway_id(runway_id)
        for runway in self.get_runways(normalized_icao):
            if runway.runway_id == wanted:
                return runway

        available = ", ".join(r.runway_id for r in self.get_runways(normalized_icao))
        raise LookupError(f"{normalized_icao} 未找到跑道 {wanted}；可用跑道: {available or '无'}")

    def get_runways(self, icao: str) -> list[RunwayRecord]:
        """Read all runway thresholds for an airport."""
        self._ensure_loaded()
        airport = self.get_airport(icao)
        return list(self._runways_by_icao.get(airport.icao, []))

    def list_airport_icaos(self) -> list[str]:
        """Read all airport identifiers available in the navigation database."""
        self._ensure_loaded()
        return sorted(self._airports_by_icao)

    def parse_issues(self) -> list[CsvNavParseIssue]:
        """Return recoverable CSV rows skipped during loading."""
        self._ensure_loaded()
        return list(self._issues or [])

    def find_airport_icaos_near_runway_ends(
        self,
        latitude: float,
        longitude: float,
        radius_m: float,
    ) -> list[str]:
        """Return airports with at least one loaded runway end inside the radius."""
        self._ensure_loaded()
        validate_lat_lon(float(latitude), float(longitude))
        radius = float(radius_m)
        if not math.isfinite(radius) or radius < 0.0:
            raise ValueError("跑道端点搜索半径必须是大于或等于 0 的有效数字")

        airport_icaos = {
            runway.airport_icao
            for airport_runways in self._runways_by_icao.values()
            for runway in airport_runways
            if haversine_m(latitude, longitude, runway.latitude, runway.longitude) <= radius
        }
        return sorted(airport_icaos)

    def get_departure_runway_context(self, icao: str, runway_id: str) -> DepartureRunwayContext:
        """Read departure runway plus the reciprocal runway used as DER."""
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

    @property
    def _airports_by_icao(self) -> dict[str, AirportRecord]:
        if self._airports is None:
            raise RuntimeError("CSV 导航数据库未加载")
        return self._airports

    @property
    def _runways_by_icao(self) -> dict[str, list[RunwayRecord]]:
        if self._runways is None:
            raise RuntimeError("CSV 导航数据库未加载")
        return self._runways

    @property
    def _explicit_ders_by_airport_runway(self) -> dict[tuple[str, str], tuple[DerCandidateRecord, ...]]:
        if self._explicit_ders is None:
            raise RuntimeError("CSV navigation database is not loaded")
        return self._explicit_ders

    def _ensure_loaded(self) -> None:
        if self._airports is None or self._runways is None or self._explicit_ders is None:
            self.connect()

    def _explicit_der_candidates(
        self,
        airport_icao: str,
        runway_id: str,
    ) -> tuple[DerCandidateRecord, ...]:
        key = (normalize_airport_icao(airport_icao), normalize_runway_id(runway_id))
        return self._explicit_ders_by_airport_runway.get(key, ())

    def _load(self) -> None:
        airports: dict[str, AirportRecord] = {}
        runways: dict[str, list[RunwayRecord]] = {}
        explicit_ders: dict[tuple[str, str], list[DerCandidateRecord]] = {}
        issues: list[CsvNavParseIssue] = []
        rows_by_table: dict[str, list[tuple[int, list[str], list[str]]]] = {
            "Airports": [],
            "Runways": [],
            "Procedures": [],
        }
        pending_table: str | None = None
        active_table: str | None = None
        headers: list[str] = []

        with self.csv_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
            for line_number, raw_row in enumerate(csv.reader(handle), start=1):
                row = [cell.strip() for cell in raw_row]
                if not any(row):
                    continue

                section_name = _single_cell_section_name(row)
                if section_name is not None:
                    pending_table = section_name if section_name in TARGET_TABLES else None
                    active_table = None
                    headers = []
                    continue

                if pending_table is not None:
                    if _is_separator(row):
                        continue
                    headers = row
                    active_table = pending_table
                    pending_table = None
                    continue

                if active_table in rows_by_table:
                    rows_by_table[active_table].append((line_number, list(headers), row))

        for line_number, row_headers, row in rows_by_table["Airports"]:
            try:
                _add_airport(row, row_headers, airports)
            except (KeyError, ValueError) as exc:
                issues.append(_parse_issue("Airports", line_number, row_headers, row, exc))

        for line_number, row_headers, row in rows_by_table["Runways"]:
            try:
                _add_runway(row, row_headers, airports, runways)
            except (KeyError, ValueError) as exc:
                issues.append(_parse_issue("Runways", line_number, row_headers, row, exc))

        for line_number, row_headers, row in rows_by_table["Procedures"]:
            try:
                _add_explicit_der_candidate(row, row_headers, explicit_ders)
            except (KeyError, ValueError) as exc:
                issues.append(_parse_issue("Procedures", line_number, row_headers, row, exc))

        for airport_icao, airport_runways in list(runways.items()):
            runways[airport_icao] = _deduplicate_runways(airport_runways)

        self._airports = airports
        self._runways = runways
        self._explicit_ders = {
            key: tuple(candidates)
            for key, candidates in explicit_ders.items()
        }
        self._issues = issues


def _single_cell_section_name(row: list[str]) -> str | None:
    if len(row) != 1:
        return None
    value = row[0].strip()
    if not value or _is_separator(row):
        return None
    return value


def _is_separator(row: list[str]) -> bool:
    return len(row) == 1 and bool(re.fullmatch(r"-+", row[0].strip()))


def _add_airport(
    row: list[str],
    headers: list[str],
    airports: dict[str, AirportRecord],
) -> None:
    values = _row_dict(headers, row)
    ident = values.get("Ident", "")
    icao = normalize_airport_icao(ident)
    airports[icao] = AirportRecord(
        icao=icao,
        latitude=parse_dms_coordinate(values["Latitude"]),
        longitude=parse_dms_coordinate(values["Longitude"]),
        elevation=_optional_float(values.get("Elevation")),
        magnetic_variation=parse_magnetic_variation(values.get("MagVar", "")),
    )


def _add_runway(
    row: list[str],
    headers: list[str],
    airports: dict[str, AirportRecord],
    runways: dict[str, list[RunwayRecord]],
) -> None:
    values = _row_dict(headers, row)
    airport_icao = normalize_airport_icao(values["Airport"])
    airport = airports.get(airport_icao)
    if airport is None:
        raise ValueError(f"Runway references an unloaded airport: {airport_icao}")
    runway_id = normalize_runway_id(values["Ident"])
    elevation_ft = _optional_float(values.get("Elevation"))
    runway = RunwayRecord(
        airport_icao=airport_icao,
        runway_id=runway_id,
        latitude=parse_dms_coordinate(values["Latitude"]),
        longitude=parse_dms_coordinate(values["Longitude"]),
        bearing=true_bearing_from_magnetic(float(values["MagBearing"]), airport.magnetic_variation),
        length_m=_optional_feet_as_meters(values.get("Length")),
        elevation_m=None if elevation_ft is None else elevation_ft * FEET_TO_METERS,
        elevation_ft=elevation_ft,
        threshold_displacement_m=_optional_feet_as_meters(values.get("ThrDisp")),
    )

    runways.setdefault(airport_icao, []).append(runway)


def _add_explicit_der_candidate(
    row: list[str],
    headers: list[str],
    explicit_ders: dict[tuple[str, str], list[DerCandidateRecord]],
) -> None:
    values = _row_dict(headers, row)
    fix_identifier = str(values.get("Fix", "")).strip().upper()
    runway_text = values.get("Runway", "")
    try:
        runway_id = normalize_runway_id(runway_text)
    except ValueError:
        return
    if fix_identifier not in _der_candidate_identifiers(runway_id):
        return

    airport_icao = normalize_airport_icao(values.get("Airport", ""))
    latitude = parse_dms_coordinate(values["FixLatitude"])
    longitude = parse_dms_coordinate(values["FixLongitude"])
    candidate = DerCandidateRecord(
        airport_icao=airport_icao,
        runway_id=runway_id,
        identifier=fix_identifier,
        latitude=latitude,
        longitude=longitude,
    )
    candidates = explicit_ders.setdefault((airport_icao, runway_id), [])
    candidate_key = (candidate.identifier, candidate.latitude, candidate.longitude)
    if candidate_key not in {
        (existing.identifier, existing.latitude, existing.longitude)
        for existing in candidates
    }:
        candidates.append(candidate)


def _deduplicate_runways(runways: list[RunwayRecord]) -> list[RunwayRecord]:
    """Keep one runway threshold per identifier.

    OneNav+ exports can contain consecutive revision rows such as RevCode 1/2
    for the same runway. The later row supersedes the earlier row in the export.
    """
    by_runway_id: dict[str, RunwayRecord] = {}
    order: list[str] = []
    for runway in runways:
        if runway.runway_id not in by_runway_id:
            order.append(runway.runway_id)
        by_runway_id[runway.runway_id] = runway

    deduplicated = [by_runway_id[runway_id] for runway_id in order]
    deduplicated.sort(key=lambda runway: _runway_sort_key(runway.runway_id))
    return deduplicated


def _row_dict(headers: list[str], row: list[str]) -> dict[str, str]:
    padded_row = [*row, *([""] * max(0, len(headers) - len(row)))]
    return dict(zip(headers, padded_row))


def _parse_issue(
    table: str,
    line_number: int,
    headers: list[str],
    row: list[str],
    error: Exception,
) -> CsvNavParseIssue:
    values = _row_dict(headers, row)
    airport = str(values.get("Airport") or values.get("Ident") or "").strip().upper()
    runway = str(values.get("Runway") or (values.get("Ident") if table == "Runways" else "") or "").strip().upper()
    message = str(error)
    code = "NAV_ROW_INVALID"
    if "磁差" in message:
        code = "MAGVAR_MISSING_OR_INVALID"
    elif "跑道" in message or table == "Runways":
        code = "RUNWAY_INVALID"
    elif "经纬度" in message or "坐标" in message:
        code = "COORDINATE_INVALID"
    return CsvNavParseIssue(
        table,
        line_number,
        message,
        tuple(row),
        code,
        airport,
        runway,
    )


def _der_candidate_identifiers(runway_id: str) -> set[str]:
    normalized = normalize_runway_id(runway_id)
    suffix = normalized[-1] if normalized[-1].isalpha() else ""
    number_text = normalized[:-1] if suffix else normalized
    number = int(number_text)
    return {
        f"DER{number}{suffix}",
        f"DER{number:02d}{suffix}",
    }


def parse_dms_coordinate(value: str) -> float:
    """Parse OneNav+ coordinates such as N22-39-10.70 into decimal degrees."""
    text = str(value).strip().upper()
    match = re.fullmatch(r"([NSEW])(\d{2,3})-(\d{2})-(\d{2}(?:\.\d+)?)", text)
    if not match:
        raise ValueError(f"经纬度格式不正确: {value!r}")

    hemisphere = match.group(1)
    degrees = int(match.group(2))
    minutes = int(match.group(3))
    seconds = float(match.group(4))
    if minutes >= 60 or seconds >= 60:
        raise ValueError(f"经纬度分和秒必须小于 60: {value!r}")
    maximum = 90 if hemisphere in {"N", "S"} else 180
    if degrees > maximum or (degrees == maximum and (minutes or seconds)):
        raise ValueError(f"经纬度超出范围: {value!r}")
    decimal = degrees + minutes / 60.0 + seconds / 3600.0
    if hemisphere in {"S", "W"}:
        decimal *= -1
    return decimal


def parse_magnetic_variation(value: str) -> float | None:
    """Parse magnetic variation such as W03.0 into signed degrees."""
    text = str(value).strip().upper()
    if not text:
        return None
    match = re.fullmatch(r"([EW])(\d+(?:\.\d+)?)", text)
    if not match:
        raise ValueError(f"磁差格式不正确: {value!r}")
    sign = -1.0 if match.group(1) == "W" else 1.0
    return sign * float(match.group(2))


def true_bearing_from_magnetic(magnetic_bearing: float, magnetic_variation: float | None) -> float:
    """Convert a magnetic bearing to true bearing using signed variation."""
    if magnetic_variation is None:
        raise ValueError("CSV 跑道磁方位缺少机场磁差，无法换算真方位")
    return (float(magnetic_bearing) + float(magnetic_variation)) % 360.0


def _optional_float(value: str | None) -> float | None:
    text = str(value or "").strip()
    return float(text) if text else None


def _optional_feet_as_meters(value: str | None) -> float | None:
    number = _optional_float(value)
    return None if number is None else number * FEET_TO_METERS


def _runway_sort_key(runway_id: str) -> tuple[int, int]:
    match = re.fullmatch(r"(\d{1,2})([LRC]?)", runway_id)
    if not match:
        return (99, 99)
    suffix_order = {"": 0, "L": 1, "C": 2, "R": 3}
    return (int(match.group(1)), suffix_order[match.group(2)])
