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
from runway_path_builder.parsers.nav_diagnostics import (
    NavDiagnosticIndex, NavRunwayLocation, NearbyAirportQuery,
    NavQueryContext, diagnostic_from_issue,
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
    latitude: float | None = None
    longitude: float | None = None


class CsvNavParser:
    """Read airport and runway information from a OneNav+ CSV export."""

    def __init__(self, csv_path: str | Path, *, query_context: NavQueryContext | None = None):
        self.csv_path = require_existing_file(csv_path, "CSV 导航数据库")
        self._airports: dict[str, AirportRecord] | None = None
        self._runways: dict[str, list[RunwayRecord]] | None = None
        self._explicit_ders: dict[tuple[str, str], tuple[DerCandidateRecord, ...]] | None = None
        self._issues: list[CsvNavParseIssue] | None = None
        self._query_context = query_context
        self._raw_rows = None
        self._diagnostic_index: NavDiagnosticIndex | None = None
        self._magnetic_variation_overrides: dict[str, float] = {}
        self._source_magnetic_variations: dict[str, float | None] = {}
        self._runway_overrides: dict[tuple[str, str], dict[str, str]] = {}
        self._diagnostic_resolution: dict[object, bool] = {}
        self.data_warnings: list[str] = []

    def __enter__(self) -> "CsvNavParser":
        self.connect()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()
        if exc_type is None and self._query_context is not None:
            self._query_context.validate(self.csv_path)

    def connect(self) -> None:
        """Load the CSV sections needed by the application."""
        if self._airports is None or self._runways is None or self._explicit_ders is None:
            if self._query_context is None:
                self._load()
            else:
                snapshot = self._query_context.cached(self.csv_path, "csv", self._build_snapshot)
                airports, runways, ders, issues, raw_rows, index, source_variations = snapshot
                self._airports = dict(airports)
                self._runways = {icao: list(rows) for icao, rows in runways}
                self._explicit_ders = dict(ders)
                self._issues = list(issues)
                self._raw_rows = {name: list(rows) for name, rows in raw_rows}
                self._diagnostic_index = index
                self._source_magnetic_variations = dict(source_variations)

    def _build_snapshot(self):
        self._load()
        return (
            tuple(self._airports.items()),
            tuple((icao, tuple(rows)) for icao, rows in self._runways.items()),
            tuple(self._explicit_ders.items()), tuple(self._issues),
            tuple((name, tuple((line, tuple(headers), tuple(row)) for line, headers, row in rows))
                  for name, rows in self._raw_rows.items()),
            self.diagnostic_index(),
            tuple(self._source_magnetic_variations.items()),
        )

    def close(self) -> None:
        """Release parsed CSV data."""
        self._airports = None
        self._runways = None
        self._explicit_ders = None
        self._issues = None
        self._raw_rows = None
        self._diagnostic_index = None
        self._source_magnetic_variations.clear()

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
        """Compatibility wrapper; new callers should retain query diagnostics."""
        return list(self.query_nearby_airports(latitude, longitude, radius_m).airport_icaos)

    def query_nearby_airports(
        self, latitude: float, longitude: float, radius_m: float,
    ) -> NearbyAirportQuery:
        """Keep valid row coordinates even when another field cannot be read."""
        self._ensure_loaded()
        validate_lat_lon(float(latitude), float(longitude))
        radius = float(radius_m)
        if not math.isfinite(radius) or radius < 0.0:
            raise ValueError("跑道端点搜索半径必须是大于或等于 0 的有效数字")

        index = self.diagnostic_index()
        airport_icaos: set[str] = set()
        for row in index.runway_locations:
            if row.latitude is None or row.longitude is None:
                continue
            if haversine_m(latitude, longitude, row.latitude, row.longitude) <= radius:
                try:
                    airport_icaos.add(normalize_airport_icao(row.airport_icao))
                except ValueError:
                    pass
        return NearbyAirportQuery(
            tuple(sorted(airport_icaos)),
            index.relevant_diagnostics(latitude, longitude, radius, airport_icaos),
        )

    def diagnostic_index(self) -> NavDiagnosticIndex:
        if self._diagnostic_index is None:
            self._ensure_loaded()
            locations = []
            for _, headers, row in _latest_runway_rows(self._raw_rows["Runways"]):
                values = _row_dict(headers, row)
                lat, lon = _valid_coordinates(values)
                locations.append(NavRunwayLocation(
                    str(values.get("Airport", "")).strip().upper(),
                    str(values.get("Ident", "")).strip().upper(), lat, lon,
                ))
            self._diagnostic_index = NavDiagnosticIndex(
                tuple(diagnostic_from_issue(issue) for issue in self._issues),
                tuple(locations),
            )
        return self._diagnostic_index

    def configure_overrides(
        self, airport_icao: str, *, magnetic_variation=None,
        runway_magnetic_bearings=None, der_elevations=None,
    ) -> None:
        self._ensure_loaded()
        icao = normalize_airport_icao(airport_icao)
        original_index = self.diagnostic_index()
        if magnetic_variation is not None:
            self._magnetic_variation_overrides[icao] = float(magnetic_variation)
        for runway, bearing in (runway_magnetic_bearings or {}).items():
            self._runway_overrides.setdefault((icao, normalize_runway_id(runway)), {})["MagBearing"] = str(bearing)
        for departure, elevation in (der_elevations or {}).items():
            self._runway_overrides.setdefault((icao, opposite_runway_id(departure)), {})["Elevation"] = str(elevation)
        self._load()
        self._diagnostic_index = original_index
        self.data_warnings = [issue.description for issue in original_index.diagnostics if issue.airport_icao == icao]
        self._diagnostic_resolution.clear()

    def diagnostic_is_resolved(self, issue) -> bool:
        """Revalidate the failed source line under only the supplied overrides."""
        if issue in self._diagnostic_resolution:
            return self._diagnostic_resolution[issue]
        self._ensure_loaded()
        resolved = False
        for line_number, headers, row in self._raw_rows.get(issue.table, ()):
            if line_number != issue.line_number:
                continue
            try:
                values = _row_dict(headers, row)
                if issue.table == "Airports":
                    icao = str(values.get("Ident", "")).strip().upper()
                    override = self._magnetic_variation_overrides.get(icao)
                    if override is not None:
                        values["MagVar"] = ("E" if override >= 0 else "W") + str(abs(override))
                    _add_airport(list(values.values()), list(values), {})
                    resolved = True
                elif issue.table == "Runways":
                    self._add_overridden_runway(values, self._airports_by_icao, {})
                    resolved = True
            except (KeyError, TypeError, ValueError):
                resolved = False
            break
        self._diagnostic_resolution[issue] = resolved
        return resolved

    def _add_overridden_runway(
        self,
        values: dict[str, str],
        airports: dict[str, AirportRecord],
        runways: dict[str, list[RunwayRecord]],
    ) -> None:
        """Apply field repairs without changing a valid source true bearing."""
        key = (str(values.get("Airport", "")).strip().upper(),
               normalize_runway_id(values.get("Ident", "")))
        overrides = self._runway_overrides.get(key, {})
        values = {**values, **overrides}
        # A manual magnetic bearing uses the current variation. Automatic rows
        # use the source variation when available; missing/invalid source
        # variation falls back to the supplied repair on the airport record.
        source_variation = (
            None if "MagBearing" in overrides
            else self._source_magnetic_variations.get(key[0])
        )
        _add_runway(
            list(values.values()), list(values), airports, runways,
            bearing_magnetic_variation=source_variation,
        )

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

        if self._raw_rows is not None:
            rows_by_table = self._raw_rows
        else:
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
        self._raw_rows = rows_by_table

        source_airports: dict[str, AirportRecord] = {}
        for line_number, row_headers, row in rows_by_table["Airports"]:
            # Select the source airport independently of repairs. In particular,
            # repairing a damaged duplicate must not replace an existing valid
            # true-bearing reference with the newly supplied magnetic variation.
            try:
                _add_airport(row, row_headers, source_airports)
            except (KeyError, ValueError):
                pass  # The effective-row parse below retains unresolved issues.
            try:
                values = _row_dict(row_headers, row)
                icao = str(values.get("Ident", "")).strip().upper()
                override = self._magnetic_variation_overrides.get(icao)
                if override is not None:
                    values["MagVar"] = ("E" if override >= 0 else "W") + str(abs(override))
                _add_airport(list(values.values()), list(values), airports)
            except (KeyError, ValueError) as exc:
                issues.append(_parse_issue("Airports", line_number, row_headers, row, exc))

        self._source_magnetic_variations = {
            icao: airport.magnetic_variation
            for icao, airport in source_airports.items()
            if airport.magnetic_variation is not None and math.isfinite(airport.magnetic_variation)
        }
        for line_number, row_headers, row in _latest_runway_rows(rows_by_table["Runways"]):
            try:
                values = _row_dict(row_headers, row)
                self._add_overridden_runway(values, airports, runways)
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
    latitude = parse_dms_coordinate(values["Latitude"])
    longitude = parse_dms_coordinate(values["Longitude"])
    validate_lat_lon(latitude, longitude)
    airports[icao] = AirportRecord(
        icao=icao,
        latitude=latitude,
        longitude=longitude,
        elevation=_optional_float(values.get("Elevation")),
        magnetic_variation=parse_magnetic_variation(values.get("MagVar", "")),
    )


def _add_runway(
    row: list[str],
    headers: list[str],
    airports: dict[str, AirportRecord],
    runways: dict[str, list[RunwayRecord]],
    *,
    bearing_magnetic_variation: float | None = None,
) -> None:
    values = _row_dict(headers, row)
    airport_icao = normalize_airport_icao(values["Airport"])
    airport = airports.get(airport_icao)
    if airport is None:
        raise ValueError(f"Runway references an unloaded airport: {airport_icao}")
    runway_id = normalize_runway_id(values["Ident"])
    elevation_ft = _optional_float(values.get("Elevation"))
    latitude = parse_dms_coordinate(values["Latitude"])
    longitude = parse_dms_coordinate(values["Longitude"])
    validate_lat_lon(latitude, longitude)
    runway = RunwayRecord(
        airport_icao=airport_icao,
        runway_id=runway_id,
        latitude=latitude,
        longitude=longitude,
        bearing=true_bearing_from_magnetic(
            float(values["MagBearing"]),
            airport.magnetic_variation if bearing_magnetic_variation is None else bearing_magnetic_variation,
        ),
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


def _latest_runway_rows(rows):
    """A damaged latest revision must not silently revive an older threshold."""
    latest = {}
    for line_number, headers, row in rows:
        values = _row_dict(headers, row)
        airport = str(values.get("Airport", "")).strip().upper()
        raw_id = str(values.get("Ident", "")).strip().upper()
        try:
            runway_id = normalize_runway_id(raw_id)
        except ValueError:
            runway_id = f"{raw_id}@{line_number}"
        latest[(airport, runway_id)] = (line_number, headers, row)
    return sorted(latest.values(), key=lambda item: item[0])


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
        *_valid_coordinates(values, procedure=table == "Procedures"),
    )


def _valid_coordinates(values, *, procedure=False) -> tuple[float | None, float | None]:
    prefix = "Fix" if procedure else ""
    try:
        latitude = parse_dms_coordinate(values[prefix + "Latitude"])
        longitude = parse_dms_coordinate(values[prefix + "Longitude"])
        validate_lat_lon(latitude, longitude)
        return latitude, longitude
    except (KeyError, TypeError, ValueError):
        return None, None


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
    if not math.isfinite(float(magnetic_bearing)) or not math.isfinite(float(magnetic_variation)):
        raise ValueError("跑道磁方位和机场磁差必须是有效数字")
    return (float(magnetic_bearing) + float(magnetic_variation)) % 360.0


def _optional_float(value: str | None) -> float | None:
    text = str(value or "").strip()
    number = float(text) if text else None
    if number is not None and not math.isfinite(number):
        raise ValueError(f"数值必须是有限数字: {value!r}")
    return number


def _optional_feet_as_meters(value: str | None) -> float | None:
    number = _optional_float(value)
    return None if number is None else number * FEET_TO_METERS


def _runway_sort_key(runway_id: str) -> tuple[int, int]:
    match = re.fullmatch(r"(\d{1,2})([LRC]?)", runway_id)
    if not match:
        return (99, 99)
    suffix_order = {"": 0, "L": 1, "C": 2, "R": 3}
    return (int(match.group(1)), suffix_order[match.group(2)])
