"""Immutable navigation diagnostics and task-local parser snapshots."""

from __future__ import annotations

from dataclasses import dataclass, replace
from functools import cached_property
import os
from pathlib import Path
from types import MappingProxyType
from typing import Callable

from runway_path_builder.services.geometry import haversine_m
from runway_path_builder.utils.validation import normalize_runway_id, opposite_runway_id


class NavDatabaseChangedError(ValueError):
    """A database changed after the current task started reading it."""


@dataclass(frozen=True)
class NavDiagnostic:
    table: str
    line_number: int
    message: str
    airport_icao: str = ""
    runway_id: str = ""
    latitude: float | None = None
    longitude: float | None = None
    range_unknown: bool = False

    @property
    def is_explicit_der(self) -> bool:
        return self.table in {"Procedures", "v_sid_legs/waypoint"}

    @property
    def description(self) -> str:
        location = f"{self.table} 第 {self.line_number} 行"
        scope = "；范围无法确认" if self.range_unknown else ""
        return f"{location}：{self.message}{scope}"


@dataclass(frozen=True)
class NavRunwayLocation:
    airport_icao: str
    runway_id: str
    latitude: float | None
    longitude: float | None


@dataclass(frozen=True)
class NearbyAirportQuery:
    airport_icaos: tuple[str, ...]
    diagnostics: tuple[NavDiagnostic, ...]


@dataclass(frozen=True)
class NavDiagnosticIndex:
    diagnostics: tuple[NavDiagnostic, ...]
    runway_locations: tuple[NavRunwayLocation, ...]

    @cached_property
    def locations_by_airport(self):
        grouped: dict[str, list[NavRunwayLocation]] = {}
        for row in self.runway_locations:
            grouped.setdefault(row.airport_icao, []).append(row)
        return MappingProxyType({airport: tuple(rows) for airport, rows in grouped.items()})

    def expected_runway_ids(self, airport_icao: str) -> list[str]:
        result: list[str] = []
        for row in self.locations_by_airport.get(airport_icao, ()):
            try:
                runway_id = normalize_runway_id(row.runway_id)
            except ValueError:
                continue
            if runway_id not in result:
                result.append(runway_id)
        return result

    def relevant_diagnostics(
        self, latitude: float, longitude: float, radius_m: float,
        candidate_icaos: set[str],
    ) -> tuple[NavDiagnostic, ...]:
        # Airport reference points cannot exclude damaged runway coordinates.
        result: list[NavDiagnostic] = []
        for issue in self.diagnostics:
            # DER procedure rows only participate when the reciprocal threshold
            # is displaced; the area builder checks those actual dependencies.
            if issue.is_explicit_der:
                continue
            airport_rows = self.locations_by_airport.get(issue.airport_icao, ())
            airport_nearby = issue.airport_icao in candidate_icaos
            if issue.runway_id:
                state = self.runway_pair_in_range(
                    issue.airport_icao, issue.runway_id, latitude, longitude, radius_m
                )
                if state is None:
                    result.append(replace(issue, range_unknown=True))
                elif state:
                    result.append(issue)
            elif airport_nearby:
                result.append(issue)
            elif not airport_rows or any(
                row.latitude is None or row.longitude is None for row in airport_rows
            ):
                result.append(replace(issue, range_unknown=True))
            elif any(
                haversine_m(latitude, longitude, row.latitude, row.longitude) <= radius_m
                for row in airport_rows
            ):
                result.append(issue)
        return tuple(dict.fromkeys(result))

    def runway_pair_in_range(
        self, airport_icao: str, runway_id: str,
        latitude: float, longitude: float, radius_m: float,
    ) -> bool | None:
        """Exclude a damaged direction only when both relevant ends are known."""
        try:
            wanted = {normalize_runway_id(runway_id), opposite_runway_id(runway_id)}
        except ValueError:
            return None
        matched = set()
        rows = []
        for row in self.locations_by_airport.get(airport_icao, ()):
            try:
                normalized = normalize_runway_id(row.runway_id)
            except ValueError:
                continue
            if normalized in wanted:
                matched.add(normalized)
                rows.append(row)
        if matched != wanted or any(row.latitude is None or row.longitude is None for row in rows):
            return None
        return any(
            haversine_m(latitude, longitude, row.latitude, row.longitude) <= radius_m
            for row in rows
        )


class _UnstableFileSignature(Exception):
    pass


def _stat_signature(info) -> tuple:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _read_file_signature(path: Path, *, empty_limit: int | None = None) -> tuple | None:
    try:
        before = path.stat()
    except FileNotFoundError:
        return None
    # A WAL has a 32-byte header. Without frames it contains no database pages.
    # Read-only SQLite connections may create/remove this file during SELECTs.
    if empty_limit is not None and before.st_size <= empty_limit:
        return None
    try:
        with path.open("rb") as handle:
            opened = os.fstat(handle.fileno())
            head = handle.read(128)
            handle.seek(max(0, opened.st_size - 128))
            tail = handle.read(128)
            finished = os.fstat(handle.fileno())
        after = path.stat()
    except FileNotFoundError as exc:
        raise _UnstableFileSignature from exc
    stamp = _stat_signature(before)
    # On Windows, stat() and fstat() can report different ctime semantics.
    # Compare ctime only between path stats, and identity/size/mtime for handles.
    if (
        _stat_signature(after) != stamp
        or any(_stat_signature(info)[:4] != stamp[:4] for info in (opened, finished))
    ):
        raise _UnstableFileSignature
    # Include the SQLite transaction counter in the header as well as file
    # identity/timestamps; rapid writes can share a filesystem timestamp.
    return stamp, head, tail


def file_signature(path: Path) -> tuple:
    """Read a stable main/WAL signature, ignoring only WALs without data pages."""
    path = Path(path)

    def collect() -> tuple:
        return (
            _read_file_signature(path),
            _read_file_signature(Path(str(path) + "-wal"), empty_limit=32),
        )

    for _ in range(3):
        try:
            first = collect()
            if first == collect():
                return first
        except _UnstableFileSignature:
            continue
    raise NavDatabaseChangedError(
        f"导航数据库状态不稳定：{path.name}；请停止修改数据库后重新初筛"
    )


class NavQueryContext:
    """One task's immutable data cache; never retains open SQLite connections."""

    def __init__(self):
        self._signatures: dict[Path, tuple] = {}
        self._snapshots: dict[tuple[Path, str], object] = {}

    def validate(self, path: str | Path) -> Path:
        resolved = Path(path).resolve()
        signature = file_signature(resolved)
        if resolved in self._signatures and self._signatures[resolved] != signature:
            raise NavDatabaseChangedError(f"导航数据库在任务期间发生变化：{resolved.name}；请重新初筛")
        self._signatures.setdefault(resolved, signature)
        return resolved

    def cached(self, path: str | Path, part: str, build: Callable):
        resolved = self.validate(path)
        key = (resolved, part)
        if key not in self._snapshots:
            snapshot = build()
            self.validate(resolved)
            self._snapshots[key] = snapshot
        return self._snapshots[key]

    def validate_all(self) -> None:
        for path in self._signatures:
            self.validate(path)


def diagnostic_from_issue(issue) -> NavDiagnostic:
    return NavDiagnostic(
        issue.table, issue.line_number, issue.message,
        issue.airport_icao, issue.runway_id,
        getattr(issue, "latitude", None), getattr(issue, "longitude", None),
    )
