"""Navigation database parser factory."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from runway_path_builder.parsers.csv_nav_parser import CsvNavParser
from runway_path_builder.parsers.nav_records import (
    AirportRecord,
    DepartureRunwayContext,
    RunwayRecord,
)
from runway_path_builder.parsers.sqlite_nav_parser import SQLiteNavParser
from runway_path_builder.parsers.nav_diagnostics import (
    NavQueryContext, NearbyAirportQuery, NavDiagnosticIndex, NavDatabaseChangedError,
)
from runway_path_builder.utils.validation import require_existing_file


class NavDatabaseParser(Protocol):
    """Common interface implemented by supported navigation database parsers."""

    def __enter__(self) -> "NavDatabaseParser":
        ...

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        ...

    def get_airport(self, icao: str) -> AirportRecord:
        ...

    def get_runway(self, icao: str, runway_id: str) -> RunwayRecord:
        ...

    def get_runways(self, icao: str) -> list[RunwayRecord]:
        ...

    def list_airport_icaos(self) -> list[str]:
        ...

    def find_airport_icaos_near_runway_ends(
        self,
        latitude: float,
        longitude: float,
        radius_m: float,
    ) -> list[str]:
        ...

    def get_departure_runway_context(self, icao: str, runway_id: str) -> DepartureRunwayContext:
        ...

    def query_nearby_airports(
        self, latitude: float, longitude: float, radius_m: float,
    ) -> NearbyAirportQuery:
        ...

    def diagnostic_index(self) -> NavDiagnosticIndex:
        ...

    def diagnostic_is_resolved(self, issue) -> bool:
        ...


def create_nav_parser(
    nav_db_path: str | Path, *, query_context: NavQueryContext | None = None,
) -> NavDatabaseParser:
    """Create a parser for a supported navigation database file."""
    query_context = query_context or NavQueryContext()
    query_context.validate(nav_db_path)
    path = require_existing_file(nav_db_path, "导航数据库")
    suffix = path.suffix.lower()
    if suffix in {".sqlite", ".db"}:
        return SQLiteNavParser(path, query_context=query_context)
    if suffix == ".csv":
        return CsvNavParser(path, query_context=query_context)
    raise ValueError(f"暂不支持的导航数据库格式: {path.suffix or '无扩展名'}；支持 .sqlite、.db、.csv")


def nav_database_file_filter() -> str:
    """Return the Qt file filter for supported navigation database files."""
    return "Navigation Database (*.sqlite *.db *.csv);;SQLite Database (*.sqlite *.db);;CSV Database (*.csv);;All Files (*)"
