"""Shared records returned by navigation database parsers."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AirportRecord:
    """Airport data read from the navigation database."""

    icao: str
    latitude: float
    longitude: float
    elevation: float | None = None
    magnetic_variation: float | None = None


@dataclass(frozen=True)
class RunwayRecord:
    """Runway threshold data read from the navigation database."""

    airport_icao: str
    runway_id: str
    latitude: float
    longitude: float
    bearing: float
    length_m: float | None = None
    elevation_m: float | None = None
    elevation_ft: float | None = None
    width_m: float | None = None
    threshold_displacement_m: float | None = None


@dataclass(frozen=True)
class DerCandidateRecord:
    """Explicit DER point associated with one departure runway."""

    airport_icao: str
    runway_id: str
    identifier: str
    latitude: float
    longitude: float


@dataclass(frozen=True)
class DepartureRunwayContext:
    """Runway pair used to build a departure path area."""

    departure_runway: RunwayRecord
    der_runway: RunwayRecord
    explicit_der_candidates: tuple[DerCandidateRecord, ...] = ()
