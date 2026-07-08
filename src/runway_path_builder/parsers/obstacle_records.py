"""Records shared by obstacle input parsers and check services."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ObstacleRecord:
    """One valid obstacle supplied in direct coordinates or ARP polar form."""

    identifier: str
    name: str
    elevation_m: float
    source_row: int | None = None
    source_values: dict[str, Any] = field(default_factory=dict)
    latitude: float | None = None
    longitude: float | None = None
    magnetic_bearing_deg: float | None = None
    arp_distance_m: float | None = None

    @property
    def uses_direct_coordinates(self) -> bool:
        """Return whether this record has a direct WGS84 coordinate."""
        return self.latitude is not None or self.longitude is not None

    @property
    def uses_arp_polar_coordinates(self) -> bool:
        """Return whether this record is located relative to the airport ARP."""
        return self.magnetic_bearing_deg is not None or self.arp_distance_m is not None


@dataclass(frozen=True)
class ObstacleInputIssue:
    """One source row that could not be used for obstacle checking."""

    source_row: int | None
    source_values: dict[str, Any]
    message: str
    identifier: str = ""
    name: str = ""


@dataclass(frozen=True)
class ObstacleImport:
    """Excel obstacle import result, including recoverable source-row issues."""

    source_headers: list[str]
    records: list[ObstacleRecord]
    issues: list[ObstacleInputIssue]
