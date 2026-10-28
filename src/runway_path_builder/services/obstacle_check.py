"""Obstacle checks against all available airport departure protection areas."""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Mapping, Sequence

from runway_path_builder.parsers.nav_database import (
    create_nav_parser, NavQueryContext, NavDatabaseChangedError,
)
from runway_path_builder.parsers.nav_records import AirportRecord
from runway_path_builder.parsers.nav_diagnostics import diagnostic_from_issue
from runway_path_builder.parsers.arp_reference import ArpReference
from runway_path_builder.parsers.faa_case import FaaCaseRecord
from runway_path_builder.parsers.manual_polar_parser import ManualRunwayPolarInput
from runway_path_builder.parsers.obstacle_records import (
    ObstacleInputIssue,
    ObstacleRecord,
)
from runway_path_builder.services.geometry import (
    GeoPoint,
    destination_point,
    haversine_m,
    normalize_bearing,
    project_point_to_track,
    validate_lat_lon,
)
from runway_path_builder.services.eosid_route_area import (
    EosidRouteArea,
    assess_point_against_eosid_area,
    build_eosid_route_area,
)
from runway_path_builder.services.runway_path_area import (
    DER_SOURCE_EXPLICIT_REJECTED,
    PathAreaParameters,
    RunwayPathArea,
    build_departure_path_area,
    half_width_at,
    true_bearing_from_magnetic,
    validate_bearing_input,
    validate_clearway_length,
)
from runway_path_builder.storage.eosid_route_store import StoredEosidRoute
from runway_path_builder.services.vertical_profile import assess_vertical_profile
from runway_path_builder.utils.units import feet_to_meters, meters_to_feet
from runway_path_builder.utils.validation import (
    normalize_airport_icao, normalize_runway_id, opposite_runway_id,
)


BOUNDARY_TOLERANCE_M = 0.001
NEARBY_RUNWAY_SEARCH_RADIUS_M = 100_000.0
ProtectionArea = RunwayPathArea | EosidRouteArea
OFFSET_OUTPUT_ORIGINAL_ONLY = "original_only"
OFFSET_OUTPUT_OFFSET_ONLY = "offset_only"
OFFSET_OUTPUT_ORIGINAL_AND_OFFSET = "original_and_offset"
OFFSET_OUTPUT_MODES = {
    OFFSET_OUTPUT_ORIGINAL_ONLY,
    OFFSET_OUTPUT_OFFSET_ONLY,
    OFFSET_OUTPUT_ORIGINAL_AND_OFFSET,
}
DER_REJECTED_REVIEW_NOTE_TEMPLATE = (
    "DER点与反算跑道末端相差 {distance_m:.2f} m，"
    "现基于反算的跑道末端进行计算，使用数据时请人工复核。"
)


@dataclass(frozen=True)
class ResolvedObstacle:
    """An obstacle with its position normalized to WGS84 decimal degrees."""

    record: ObstacleRecord
    latitude: float
    longitude: float
    input_mode: str


@dataclass(frozen=True)
class ManualObstaclePoint:
    """A direct WGS84 point used for horizontal screening before height is known."""

    latitude: float
    longitude: float
    original_input: str = ""
    faa_case: FaaCaseRecord | None = None


@dataclass(frozen=True)
class NearbySearchDatabase:
    """One local navigation database available to an automatic nearby search."""

    path: Path
    display_name: str
    database_id: str = ""


@dataclass(frozen=True)
class EosidWarning:
    """A stored EOSID route that could not be built for checking."""

    route_name: str
    airport_icao: str
    runway_id: str
    message: str

    def __str__(self) -> str:
        return f"{self.route_name}（{self.airport_icao} RWY{self.runway_id}）：{self.message}"


@dataclass(frozen=True)
class ManualRunwayPolarPoint:
    """A runway-threshold polar input resolved to a WGS84 point."""

    sequence: int
    source_airport_icao: str
    source_runway_id: str
    threshold_latitude: float
    threshold_longitude: float
    magnetic_variation_deg: float
    magnetic_bearing_deg: float
    true_bearing_deg: float
    distance_m: float
    latitude: float
    longitude: float
    source_line: int
    source_text: str

    @property
    def label(self) -> str:
        """Return a short point label for UI and exports."""
        return f"P{self.sequence}"

    @property
    def original_input(self) -> str:
        """Return a user-facing description of the polar source."""
        return (
            f"{self.label} {self.source_airport_icao} RWY{self.source_runway_id} THR: "
            f"MAG {self.magnetic_bearing_deg:.3f} deg, DIST {self.distance_m:.2f} m"
        )


@dataclass(frozen=True)
class ManualReferencePolarPoint:
    """A reference-point polar input resolved to a WGS84 point."""

    sequence: int
    source_airport_icao: str
    reference_latitude: float
    reference_longitude: float
    magnetic_variation_deg: float
    magnetic_bearing_deg: float
    true_bearing_deg: float
    distance_m: float
    latitude: float
    longitude: float
    source_line: int
    source_text: str

    @property
    def label(self) -> str:
        """Return a short point label for UI and exports."""
        return f"P{self.sequence}"

    @property
    def original_input(self) -> str:
        """Return a user-facing description of the reference-point polar source."""
        return (
            f"{self.label} {self.source_airport_icao} REF: "
            f"MAG {self.magnetic_bearing_deg:.3f} deg, DIST {self.distance_m:.2f} m"
        )


@dataclass(frozen=True)
class ObstacleCheckResult:
    """The check result for one obstacle against one departure runway."""

    obstacle: ResolvedObstacle
    runway_id: str
    der_runway_id: str | None
    scenario_id: str
    scenario_name: str
    runway_bearing_deg: float
    effective_bearing_deg: float
    offset_magnetic_bearing_deg: float | None
    magnetic_variation_deg: float | None
    offset_angle_deg: float | None
    der_elevation_m: float | None
    is_inside: bool
    reason: str
    along_track_m: float
    protection_along_track_m: float
    cross_track_m: float
    allowed_half_width_m: float | None
    clearway_length_m: float
    height_difference_m: float | None
    climb_gradient_percent: float
    profile_elevation_m: float | None
    vertical_clearance_m: float | None
    is_vertical_penetration: bool | None
    vertical_reason: str
    is_boundary_review: bool
    der_source: str
    explicit_der_identifier: str | None
    explicit_der_distance_m: float | None

    @property
    def is_intruding(self) -> bool:
        """Return whether this obstacle is a final three-dimensional intrusion."""
        return self.is_inside and self.is_vertical_penetration is True

    @property
    def uses_offset_bearing(self) -> bool:
        """Return whether the checked area used a manual offset bearing."""
        return self.offset_magnetic_bearing_deg is not None

    @property
    def needs_manual_review(self) -> bool:
        """Return whether a horizontal hit cannot be assessed vertically."""
        return self.is_inside and self.is_vertical_penetration is None

    @property
    def horizontal_status(self) -> str:
        """Return the horizontal result without changing the legacy is_inside meaning."""
        if self.is_boundary_review:
            return "边界外30m纳入"
        return "水平保护区内" if self.is_inside else "水平保护区外"

    @property
    def vertical_status(self) -> str:
        """Return the vertical-profile result relevant to this runway check."""
        if not self.is_inside:
            return "不适用（水平保护区外）"
        if self.is_vertical_penetration is None:
            return "无法判定"
        return "侵入剖面" if self.is_vertical_penetration else "未侵入剖面"

    @property
    def final_status(self) -> str:
        """Return the user-facing three-dimensional assessment status."""
        if self.is_intruding:
            return "侵入起飞保护区"
        if self.needs_manual_review:
            return "需人工复核"
        if self.is_inside:
            return "水平命中，未侵入剖面"
        return "水平保护区外"

    @property
    def final_reason(self) -> str:
        """Return the reason supporting the final assessment status."""
        if self.is_inside and "EOSID" in self.reason:
            return f"{self.reason}；{self.vertical_reason}"
        return self.vertical_reason if self.is_inside else self.reason

    @property
    def review_note(self) -> str:
        """Return extra human-review note for exports."""
        notes = []
        if self.is_boundary_review:
            notes.append("边界外30m，需人工复核")
        if self.der_warning_note:
            notes.append(self.der_warning_note)
        return "\n".join(notes)

    @property
    def der_warning_note(self) -> str:
        """Return DER mismatch warning when explicit DER is rejected."""
        return der_rejected_review_note(self.der_source, self.explicit_der_distance_m)

    @property
    def cross_track_distance_m(self) -> float:
        """Return the unsigned perpendicular distance to the centerline."""
        return abs(self.cross_track_m)

    @property
    def height_difference_ft(self) -> int | None:
        """Return the relative DER height in feet, rounded upward."""
        height_ft = meters_to_feet(self.height_difference_m)
        return None if height_ft is None else math.ceil(height_ft)

    @property
    def side(self) -> str:
        """Return the side of the runway centerline containing the obstacle."""
        if abs(self.cross_track_m) <= BOUNDARY_TOLERANCE_M:
            return "中心线"
        return "右侧" if self.cross_track_m > 0.0 else "左侧"


@dataclass(frozen=True)
class RunwayCheckIssue:
    """A runway that could not be checked because its departure context is incomplete."""

    runway_id: str
    message: str


@dataclass(frozen=True)
class RunwaySearchIssue:
    """A departure area omitted from a manual search, with its data source."""

    airport_icao: str
    runway_id: str
    message: str
    source_database_id: str = ""
    source_database_name: str = ""

    def __str__(self) -> str:
        source = f"{self.source_database_name}：" if self.source_database_name else ""
        runway = f" RWY{self.runway_id}" if self.runway_id else ""
        return f"{source}{self.airport_icao}{runway} 未完成校核：{self.message}"


class _SearchCompleteness:
    @property
    def search_warnings(self) -> list[str]:
        return list(dict.fromkeys([
            *getattr(self, "database_warnings", []),
            *(str(issue) for issue in getattr(self, "eosid_warnings", [])),
            *(str(issue) for issue in self.runway_issues),
        ]))

    @property
    def search_complete(self) -> bool:
        """Completeness of horizontal search, separate from height assessment."""
        return not self.search_warnings

    @property
    def search_status(self) -> str:
        has_hits = bool(self.matches or getattr(self, "manual_reviews", []))
        if not self.search_complete:
            return (
                "已确认水平命中，但检索不完整，需复核"
                if has_hits else "存在未完成校核项，不能据此排除影响"
            )
        return "已找到航径区命中" if has_hits else "本次检索范围内未命中保护区"


@dataclass(frozen=True)
class AirportObstacleCheckResult:
    """All obstacle checks and diagnostics for one airport."""

    airport_icao: str
    source_headers: list[str]
    valid_obstacle_count: int
    arp_reference: ArpReference | None
    magnetic_variation: float | None
    areas: list[RunwayPathArea]
    resolved_obstacles: list[ResolvedObstacle]
    checks: list[ObstacleCheckResult]
    input_issues: list[ObstacleInputIssue]
    skipped_runways: list[RunwayCheckIssue]
    magnetic_variation_source: str = "导航数据库"
    data_warnings: list[str] = field(default_factory=list)

    @property
    def check_complete(self) -> bool:
        return bool(
            self.valid_obstacle_count and self.areas
            and not self.input_issues and not self.skipped_runways
            and not self.manual_review_count
        )

    @property
    def completeness_status(self) -> str:
        if not self.valid_obstacle_count:
            return "无有效障碍物数据，无法形成校核结论"
        if self.check_complete:
            return "校核完整"
        return (
            f"校核不完整：输入错误 {len(self.input_issues)} 条，"
            f"待复核 {self.manual_review_count} 条，"
            f"未校核跑道 {len(self.skipped_runways)} 条"
            + ("；无可用保护区" if not self.areas else "")
        )

    @property
    def inside_count(self) -> int:
        """Return the number of final three-dimensional intrusions."""
        return sum(check.is_intruding for check in self.checks)

    @property
    def horizontal_inside_count(self) -> int:
        """Return the number of obstacle/runway combinations inside horizontally."""
        return sum(check.is_inside for check in self.checks)

    @property
    def horizontal_clear_count(self) -> int:
        """Return the number of horizontal hits that do not penetrate the profile."""
        return sum(
            check.is_inside and check.is_vertical_penetration is False
            for check in self.checks
        )

    @property
    def manual_review_count(self) -> int:
        """Return the number of horizontal hits without a usable DER elevation."""
        return sum(check.needs_manual_review for check in self.checks)


@dataclass(frozen=True)
class NearbyAirportObstacleMatch:
    """One matched departure area found by an automatic nearby-airport search."""

    airport_icao: str
    check: ObstacleCheckResult
    area: ProtectionArea


@dataclass(frozen=True)
class NearbyAirportObstacleSearchResult(_SearchCompleteness):
    """Automatic direct-coordinate search result across nearby airports."""

    obstacle: ResolvedObstacle
    candidate_radius_m: float
    candidate_airport_icaos: list[str]
    matches: list[NearbyAirportObstacleMatch]
    manual_reviews: list[NearbyAirportObstacleMatch]
    runway_issues: list[RunwaySearchIssue] = field(default_factory=list)
    eosid_warnings: list[EosidWarning] = field(default_factory=list)

    @property
    def has_matches(self) -> bool:
        """Return whether the obstacle is inside at least one departure area."""
        return bool(self.matches)

    @property
    def has_manual_reviews(self) -> bool:
        """Return whether a horizontal hit cannot be assessed vertically."""
        return bool(self.manual_reviews)


@dataclass(frozen=True)
class HorizontalObstacleCheckResult:
    """Horizontal-only check result before an obstacle height is supplied."""

    point: ManualObstaclePoint
    runway_id: str
    der_runway_id: str | None
    scenario_id: str
    scenario_name: str
    runway_bearing_deg: float
    effective_bearing_deg: float
    der_elevation_m: float | None
    der_elevation_ft: float | None
    is_inside: bool
    reason: str
    along_track_m: float
    protection_along_track_m: float
    cross_track_m: float
    allowed_half_width_m: float | None
    clearway_length_m: float

    @property
    def horizontal_status(self) -> str:
        """Return the user-facing horizontal screening status."""
        return "在保护区内" if self.is_inside else "不在保护区内"

    @property
    def cross_track_distance_m(self) -> float:
        """Return the unsigned perpendicular distance to the centerline."""
        return abs(self.cross_track_m)

    @property
    def side(self) -> str:
        """Return the side of the runway centerline containing the point."""
        if abs(self.cross_track_m) <= BOUNDARY_TOLERANCE_M:
            return "中心线"
        return "右侧" if self.cross_track_m > 0.0 else "左侧"


@dataclass(frozen=True)
class NearbyAirportHorizontalMatch:
    """One horizontal departure-area hit found before height assessment."""

    airport_icao: str
    check: HorizontalObstacleCheckResult
    area: ProtectionArea
    source_database_name: str = ""
    source_database_id: str = ""


@dataclass(frozen=True)
class NearbyAirportHorizontalSearchResult(_SearchCompleteness):
    """Horizontal-only automatic search result across nearby airports."""

    point: ManualObstaclePoint
    candidate_radius_m: float
    candidate_airport_icaos: list[str]
    matches: list[NearbyAirportHorizontalMatch]
    searched_database_names: list[str] = field(default_factory=list)
    searched_database_ids: list[str] = field(default_factory=list)
    fallback_used: bool = False
    database_warnings: list[str] = field(default_factory=list)
    eosid_warnings: list[EosidWarning] = field(default_factory=list)
    runway_issues: list[RunwaySearchIssue] = field(default_factory=list)

    @property
    def has_matches(self) -> bool:
        """Return whether the point is inside at least one departure area."""
        return bool(self.matches)


@dataclass(frozen=True)
class ManualRunwayPolarHorizontalPointResult:
    """Horizontal search result for one resolved runway-threshold polar point."""

    source_point: ManualRunwayPolarPoint
    search_result: NearbyAirportHorizontalSearchResult


@dataclass(frozen=True)
class ManualRunwayPolarHorizontalBatchResult:
    """Horizontal search results for multiple runway-threshold polar points."""

    source_airport_icao: str
    source_runway_id: str
    point_results: list[ManualRunwayPolarHorizontalPointResult]

    @property
    def points(self) -> list[ManualRunwayPolarPoint]:
        """Return resolved WGS84 points in input order."""
        return [item.source_point for item in self.point_results]

    @property
    def has_matches(self) -> bool:
        """Return whether any input point is horizontally inside a protection area."""
        return any(item.search_result.has_matches for item in self.point_results)

    @property
    def total_match_count(self) -> int:
        """Return the total number of horizontal hits across all points."""
        return sum(len(item.search_result.matches) for item in self.point_results)

    @property
    def candidate_airport_icaos(self) -> list[str]:
        """Return unique candidate airports across all points."""
        seen: set[str] = set()
        values: list[str] = []
        for item in self.point_results:
            for airport_icao in item.search_result.candidate_airport_icaos:
                if airport_icao not in seen:
                    values.append(airport_icao)
                    seen.add(airport_icao)
        return values


@dataclass(frozen=True)
class ManualReferencePolarHorizontalPointResult:
    """Horizontal search result for one reference-point polar point."""

    source_point: ManualReferencePolarPoint
    search_result: NearbyAirportHorizontalSearchResult


@dataclass(frozen=True)
class ManualReferencePolarHorizontalBatchResult:
    """Horizontal search results for reference-point polar inputs."""

    source_airport_icao: str
    reference_latitude: float
    reference_longitude: float
    magnetic_variation_deg: float
    point_results: list[ManualReferencePolarHorizontalPointResult]

    @property
    def points(self) -> list[ManualReferencePolarPoint]:
        """Return resolved WGS84 points in input order."""
        return [item.source_point for item in self.point_results]

    @property
    def has_matches(self) -> bool:
        """Return whether any input point is horizontally inside a protection area."""
        return any(item.search_result.has_matches for item in self.point_results)

    @property
    def total_match_count(self) -> int:
        """Return the total number of horizontal hits across all points."""
        return sum(len(item.search_result.matches) for item in self.point_results)

    @property
    def candidate_airport_icaos(self) -> list[str]:
        """Return the single airport selected for this mode."""
        return [self.source_airport_icao]


@dataclass(frozen=True)
class ManualFtObstacle:
    """A manual-coordinate obstacle whose height is assessed in feet."""

    latitude: float
    longitude: float
    elevation_ft: float
    elevation_m: float
    original_input: str = ""
    faa_case: FaaCaseRecord | None = None


@dataclass(frozen=True)
class ManualFtObstacleCheckResult:
    """Manual-coordinate check result with vertical quantities in feet."""

    obstacle: ManualFtObstacle
    runway_id: str
    der_runway_id: str | None
    scenario_id: str
    scenario_name: str
    runway_bearing_deg: float
    effective_bearing_deg: float
    der_elevation_ft: float | None
    is_inside: bool
    reason: str
    along_track_m: float
    along_track_ft: float
    protection_along_track_m: float
    cross_track_m: float
    allowed_half_width_m: float | None
    clearway_length_m: float
    height_difference_ft: float | None
    climb_gradient_percent: float
    profile_elevation_ft: float | None
    vertical_clearance_ft: float | None
    is_vertical_penetration: bool | None
    vertical_reason: str
    der_source: str
    explicit_der_identifier: str | None
    explicit_der_distance_m: float | None

    @property
    def is_intruding(self) -> bool:
        """Return whether this obstacle penetrates the departure profile."""
        return self.is_inside and self.is_vertical_penetration is True

    @property
    def needs_manual_review(self) -> bool:
        """Return whether a horizontal hit cannot be assessed vertically."""
        return self.is_inside and self.is_vertical_penetration is None

    @property
    def horizontal_status(self) -> str:
        """Return the horizontal result."""
        return "水平保护区内" if self.is_inside else "水平保护区外"

    @property
    def vertical_status(self) -> str:
        """Return the vertical-profile result."""
        if not self.is_inside:
            return "不适用（水平保护区外）"
        if self.is_vertical_penetration is None:
            return "无法判定"
        return "侵入剖面" if self.is_vertical_penetration else "未侵入剖面"

    @property
    def final_status(self) -> str:
        """Return the final user-facing assessment."""
        if self.is_intruding:
            return "侵入起飞保护区"
        if self.needs_manual_review:
            return "需人工复核"
        if self.is_inside:
            return "水平命中，未侵入剖面"
        return "水平保护区外"

    @property
    def final_reason(self) -> str:
        """Return the reason supporting the final status."""
        if self.is_inside and "EOSID" in self.reason:
            return f"{self.reason}；{self.vertical_reason}"
        return self.vertical_reason if self.is_inside else self.reason

    @property
    def der_warning_note(self) -> str:
        """Return DER mismatch warning when explicit DER is rejected."""
        return der_rejected_review_note(self.der_source, self.explicit_der_distance_m)

    @property
    def cross_track_distance_m(self) -> float:
        """Return the unsigned perpendicular distance to the centerline."""
        return abs(self.cross_track_m)

    @property
    def side(self) -> str:
        """Return the side of the runway centerline containing the obstacle."""
        if abs(self.cross_track_m) <= BOUNDARY_TOLERANCE_M:
            return "中心线"
        return "右侧" if self.cross_track_m > 0.0 else "左侧"


@dataclass(frozen=True)
class NearbyAirportManualFtMatch:
    """One manual-coordinate ft check hit found near the obstacle point."""

    airport_icao: str
    check: ManualFtObstacleCheckResult
    area: ProtectionArea
    source_database_name: str = ""
    source_database_id: str = ""


@dataclass(frozen=True)
class NearbyAirportManualFtSearchResult(_SearchCompleteness):
    """Manual-coordinate search result with ft-based vertical assessment."""

    obstacle: ManualFtObstacle
    candidate_radius_m: float
    candidate_airport_icaos: list[str]
    matches: list[NearbyAirportManualFtMatch]
    manual_reviews: list[NearbyAirportManualFtMatch]
    searched_database_names: list[str] = field(default_factory=list)
    searched_database_ids: list[str] = field(default_factory=list)
    fallback_used: bool = False
    database_warnings: list[str] = field(default_factory=list)
    eosid_warnings: list[EosidWarning] = field(default_factory=list)
    runway_issues: list[RunwaySearchIssue] = field(default_factory=list)

    @property
    def has_matches(self) -> bool:
        """Return whether any hit has a complete vertical assessment."""
        return bool(self.matches)

    @property
    def has_manual_reviews(self) -> bool:
        """Return whether any horizontal hit lacks DER height in feet."""
        return bool(self.manual_reviews)


@dataclass(frozen=True)
class ManualRunwayPolarFtPointResult:
    """Feet-based final check for one runway-threshold polar point."""

    source_point: ManualRunwayPolarPoint
    search_result: NearbyAirportManualFtSearchResult


@dataclass(frozen=True)
class ManualRunwayPolarFtBatchResult:
    """Feet-based final checks for multiple runway-threshold polar points."""

    source_airport_icao: str
    source_runway_id: str
    elevation_ft: float
    point_results: list[ManualRunwayPolarFtPointResult]

    @property
    def points(self) -> list[ManualRunwayPolarPoint]:
        """Return resolved WGS84 points in input order."""
        return [item.source_point for item in self.point_results]

    @property
    def matches(self) -> list[tuple[ManualRunwayPolarPoint, NearbyAirportManualFtMatch]]:
        """Return all complete vertical-assessment matches."""
        return [
            (item.source_point, match)
            for item in self.point_results
            for match in item.search_result.matches
        ]

    @property
    def manual_reviews(self) -> list[tuple[ManualRunwayPolarPoint, NearbyAirportManualFtMatch]]:
        """Return all horizontal hits needing manual review."""
        return [
            (item.source_point, review)
            for item in self.point_results
            for review in item.search_result.manual_reviews
        ]

    @property
    def has_matches(self) -> bool:
        """Return whether any point has a complete vertical-assessment match."""
        return any(item.search_result.has_matches for item in self.point_results)

    @property
    def has_manual_reviews(self) -> bool:
        """Return whether any point needs manual review."""
        return any(item.search_result.has_manual_reviews for item in self.point_results)

    @property
    def candidate_airport_icaos(self) -> list[str]:
        """Return unique candidate airports across all points."""
        seen: set[str] = set()
        values: list[str] = []
        for item in self.point_results:
            for airport_icao in item.search_result.candidate_airport_icaos:
                if airport_icao not in seen:
                    values.append(airport_icao)
                    seen.add(airport_icao)
        return values


@dataclass(frozen=True)
class ManualReferencePolarFtPointResult:
    """Feet-based final check for one reference-point polar point."""

    source_point: ManualReferencePolarPoint
    search_result: NearbyAirportManualFtSearchResult


@dataclass(frozen=True)
class ManualReferencePolarFtBatchResult:
    """Feet-based final checks for reference-point polar inputs."""

    source_airport_icao: str
    reference_latitude: float
    reference_longitude: float
    magnetic_variation_deg: float
    elevation_ft: float
    point_results: list[ManualReferencePolarFtPointResult]

    @property
    def points(self) -> list[ManualReferencePolarPoint]:
        """Return resolved WGS84 points in input order."""
        return [item.source_point for item in self.point_results]

    @property
    def matches(self) -> list[tuple[ManualReferencePolarPoint, NearbyAirportManualFtMatch]]:
        """Return all complete vertical-assessment matches."""
        return [
            (item.source_point, match)
            for item in self.point_results
            for match in item.search_result.matches
        ]

    @property
    def manual_reviews(self) -> list[tuple[ManualReferencePolarPoint, NearbyAirportManualFtMatch]]:
        """Return all horizontal hits needing manual review."""
        return [
            (item.source_point, review)
            for item in self.point_results
            for review in item.search_result.manual_reviews
        ]

    @property
    def has_matches(self) -> bool:
        """Return whether any point has a complete vertical-assessment match."""
        return any(item.search_result.has_matches for item in self.point_results)

    @property
    def has_manual_reviews(self) -> bool:
        """Return whether any point needs manual review."""
        return any(item.search_result.has_manual_reviews for item in self.point_results)

    @property
    def candidate_airport_icaos(self) -> list[str]:
        """Return the single airport selected for this mode."""
        return [self.source_airport_icao]


@dataclass(frozen=True)
class _CheckArea:
    area: ProtectionArea
    der_elevation_m: float | None
    der_elevation_ft: float | None


@dataclass(frozen=True)
class _HorizontalAreaAssessment:
    is_inside: bool
    reason: str
    along_track_m: float
    protection_along_track_m: float
    cross_track_m: float
    allowed_half_width_m: float | None
    is_boundary_review: bool = False


def check_obstacles_for_airport(
    nav_db_path: str | Path,
    airport_icao: str,
    obstacles: Sequence[ObstacleRecord],
    parameters: PathAreaParameters | None = None,
    *,
    source_headers: Sequence[str] = (),
    input_issues: Sequence[ObstacleInputIssue] = (),
    arp_reference: ArpReference | None = None,
    runway_ids: Sequence[str] | None = None,
    offset_magnetic_bearings: Mapping[str, float] | None = None,
    runway_offset_output_modes: Mapping[str, str] | None = None,
    offset_output_mode: str = OFFSET_OUTPUT_ORIGINAL_AND_OFFSET,
    clearway_lengths_m: Mapping[str, float] | None = None,
    der_elevation_overrides_ft: Mapping[str, float] | None = None,
    magnetic_variation_override: float | None = None,
    runway_magnetic_bearings: Mapping[str, float] | None = None,
    boundary_inclusion_margin_m: float = 0.0,
    progress_callback=None,
    cancel_check=None,
) -> AirportObstacleCheckResult:
    """Check obstacles against every runway with a usable DER at an airport."""
    normalized_icao = normalize_airport_icao(airport_icao)
    params = (parameters or PathAreaParameters()).validate()

    with create_nav_parser(nav_db_path) as parser:
        if any(value is not None for value in (
            magnetic_variation_override, runway_magnetic_bearings, der_elevation_overrides_ft,
        )):
            parser.configure_overrides(
                normalized_icao,
                magnetic_variation=(
                    None if magnetic_variation_override is None
                    else _finite_number(magnetic_variation_override, "机场磁差")
                ),
                runway_magnetic_bearings=_normalize_runway_magnetic_bearing_map(runway_magnetic_bearings),
                der_elevations=_normalize_der_elevation_ft_map(der_elevation_overrides_ft),
            )
        return _check_obstacles_with_parser(
            parser,
            normalized_icao,
            obstacles,
            params,
            source_headers=source_headers,
            input_issues=input_issues,
            arp_reference=arp_reference,
            runway_ids=runway_ids,
            offset_magnetic_bearings=offset_magnetic_bearings,
            runway_offset_output_modes=runway_offset_output_modes,
            offset_output_mode=offset_output_mode,
            clearway_lengths_m=clearway_lengths_m,
            der_elevation_overrides_ft=der_elevation_overrides_ft,
            magnetic_variation_override=magnetic_variation_override,
            runway_magnetic_bearings=runway_magnetic_bearings,
            boundary_inclusion_margin_m=boundary_inclusion_margin_m,
            progress_callback=progress_callback,
            cancel_check=cancel_check,
        )


def locate_manual_point_nearby_airports(
    nav_db_path: str | Path,
    latitude: float,
    longitude: float,
    parameters: PathAreaParameters | None = None,
    *,
    original_input: str = "",
    faa_case: FaaCaseRecord | None = None,
    eosid_routes: Sequence[StoredEosidRoute] = (),
    cancel_check=None,
    query_context: NavQueryContext | None = None,
) -> NearbyAirportHorizontalSearchResult:
    """Screen a direct-coordinate point against nearby departure areas.

    This first-stage search intentionally does not require obstacle elevation.
    It only answers whether the coordinate is horizontally inside any nearby
    runway departure protection area.
    """
    params = (parameters or PathAreaParameters()).validate()
    lat = float(latitude)
    lon = float(longitude)
    validate_lat_lon(lat, lon)
    point = ManualObstaclePoint(lat, lon, original_input, faa_case)
    candidate_radius_m = NEARBY_RUNWAY_SEARCH_RADIUS_M

    with create_nav_parser(nav_db_path, query_context=query_context) as parser:
        _raise_if_cancelled(cancel_check)
        nearby_query = parser.query_nearby_airports(
            point.latitude,
            point.longitude,
            candidate_radius_m,
        )
        candidate_icaos = list(nearby_query.airport_icaos)
        matches: list[NearbyAirportHorizontalMatch] = []
        runway_issues = [
            RunwaySearchIssue(issue.airport_icao, issue.runway_id, issue.description)
            for issue in nearby_query.diagnostics
        ]
        for airport_icao in candidate_icaos:
            _raise_if_cancelled(cancel_check)
            try:
                airport = parser.get_airport(airport_icao)
            except (LookupError, ValueError) as exc:
                runway_issues.append(RunwaySearchIssue(airport_icao, "", str(exc)))
                continue
            for check_area in _check_areas_for_airport(
                parser, airport, params, runway_issues,
                search_point=point, search_radius_m=candidate_radius_m,
            ):
                _raise_if_cancelled(cancel_check)
                if not _area_start_is_within_radius(check_area.area, point, candidate_radius_m):
                    continue
                check = _check_point_against_area(point, check_area)
                if check.is_inside:
                    matches.append(
                        NearbyAirportHorizontalMatch(
                            airport_icao=airport.icao,
                            check=check,
                            area=check_area.area,
                        )
                    )
        eosid_warnings: list[EosidWarning] = []
        eosid_matches = _horizontal_matches_for_eosid_routes(
            parser,
            point,
            params,
            eosid_routes,
            eosid_warnings,
        )
        matches.extend(eosid_matches)
        candidate_icaos = _unique_in_order(
            [*candidate_icaos, *(match.airport_icao for match in eosid_matches)]
        )

    return NearbyAirportHorizontalSearchResult(
        point=point,
        candidate_radius_m=candidate_radius_m,
        candidate_airport_icaos=candidate_icaos,
        matches=matches,
        eosid_warnings=eosid_warnings,
        runway_issues=runway_issues,
    )


def locate_manual_ft_obstacle_nearby_airports(
    nav_db_path: str | Path,
    latitude: float,
    longitude: float,
    elevation_ft: float,
    parameters: PathAreaParameters | None = None,
    *,
    original_input: str = "",
    faa_case: FaaCaseRecord | None = None,
    eosid_routes: Sequence[StoredEosidRoute] = (),
    cancel_check=None,
    query_context: NavQueryContext | None = None,
) -> NearbyAirportManualFtSearchResult:
    """Run the final manual-coordinate check using feet for vertical quantities."""
    params = (parameters or PathAreaParameters()).validate()
    lat = float(latitude)
    lon = float(longitude)
    validate_lat_lon(lat, lon)
    obstacle_elevation_ft = _finite_number(elevation_ft, "障碍物海拔高度（ft）")
    obstacle = ManualFtObstacle(
        latitude=lat,
        longitude=lon,
        elevation_ft=obstacle_elevation_ft,
        elevation_m=float(feet_to_meters(obstacle_elevation_ft)),
        original_input=original_input,
        faa_case=faa_case,
    )
    candidate_radius_m = NEARBY_RUNWAY_SEARCH_RADIUS_M

    with create_nav_parser(nav_db_path, query_context=query_context) as parser:
        _raise_if_cancelled(cancel_check)
        nearby_query = parser.query_nearby_airports(
            obstacle.latitude,
            obstacle.longitude,
            candidate_radius_m,
        )
        candidate_icaos = list(nearby_query.airport_icaos)
        matches: list[NearbyAirportManualFtMatch] = []
        manual_reviews: list[NearbyAirportManualFtMatch] = []
        runway_issues = [
            RunwaySearchIssue(issue.airport_icao, issue.runway_id, issue.description)
            for issue in nearby_query.diagnostics
        ]
        for airport_icao in candidate_icaos:
            _raise_if_cancelled(cancel_check)
            try:
                airport = parser.get_airport(airport_icao)
            except (LookupError, ValueError) as exc:
                runway_issues.append(RunwaySearchIssue(airport_icao, "", str(exc)))
                continue
            for check_area in _check_areas_for_airport(
                parser, airport, params, runway_issues,
                search_point=obstacle, search_radius_m=candidate_radius_m,
            ):
                _raise_if_cancelled(cancel_check)
                if not _area_start_is_within_radius(check_area.area, obstacle, candidate_radius_m):
                    continue
                check = _check_manual_ft_obstacle_against_area(obstacle, check_area)
                if check.is_inside and not check.needs_manual_review:
                    matches.append(
                        NearbyAirportManualFtMatch(
                            airport_icao=airport.icao,
                            check=check,
                            area=check_area.area,
                        )
                    )
                elif check.needs_manual_review:
                    manual_reviews.append(
                        NearbyAirportManualFtMatch(
                            airport_icao=airport.icao,
                            check=check,
                            area=check_area.area,
                        )
                    )
        eosid_warnings: list[EosidWarning] = []
        eosid_matches, eosid_reviews = _manual_ft_matches_for_eosid_routes(
            parser,
            obstacle,
            params,
            eosid_routes,
            eosid_warnings,
        )
        matches.extend(eosid_matches)
        manual_reviews.extend(eosid_reviews)
        candidate_icaos = _unique_in_order(
            [
                *candidate_icaos,
                *(match.airport_icao for match in eosid_matches),
                *(review.airport_icao for review in eosid_reviews),
            ]
        )

    return NearbyAirportManualFtSearchResult(
        obstacle=obstacle,
        candidate_radius_m=candidate_radius_m,
        candidate_airport_icaos=candidate_icaos,
        matches=matches,
        manual_reviews=manual_reviews,
        eosid_warnings=eosid_warnings,
        runway_issues=runway_issues,
    )


def locate_manual_point_nearby_databases(
    databases: Sequence[NearbySearchDatabase],
    latitude: float,
    longitude: float,
    parameters: PathAreaParameters | None = None,
    *,
    original_input: str = "",
    faa_case: FaaCaseRecord | None = None,
    eosid_routes: Sequence[StoredEosidRoute] = (),
    force_all_databases: bool = False,
    cancel_check=None,
    query_context: NavQueryContext | None = None,
) -> NearbyAirportHorizontalSearchResult:
    """Screen a coordinate in the primary database and, if needed, fall back locally.

    The first database is always the active database.  Other imported databases
    are only searched after the primary database has no horizontal hit, unless a
    previous horizontal search explicitly requests the same database set again.
    """
    query_context = query_context or NavQueryContext()
    query_context.validate_all()
    sources = _normalize_nearby_search_databases(databases)
    successful: list[tuple[NearbySearchDatabase, NearbyAirportHorizontalSearchResult]] = []
    warnings: list[str] = []
    primary = sources[0]
    _raise_if_cancelled(cancel_check)
    primary_result = locate_manual_point_nearby_airports(
        primary.path,
        latitude,
        longitude,
        parameters,
        original_input=original_input,
        faa_case=faa_case,
        eosid_routes=eosid_routes,
        cancel_check=cancel_check,
        query_context=query_context,
    )
    successful.append((primary, primary_result))

    if force_all_databases or not primary_result.matches or not primary_result.search_complete:
        for source in sources[1:]:
            _raise_if_cancelled(cancel_check)
            try:
                successful.append(
                    (
                        source,
                        locate_manual_point_nearby_airports(
                            source.path,
                            latitude,
                            longitude,
                            parameters,
                            original_input=original_input,
                            faa_case=faa_case,
                            eosid_routes=eosid_routes,
                            cancel_check=cancel_check,
                            query_context=query_context,
                        ),
                    )
                )
            except (InterruptedError, NavDatabaseChangedError):
                raise
            except Exception as exc:
                warnings.append(f"备用导航库 {source.display_name} 无法检索：{exc}")

    first_result = successful[0][1]
    matches: list[NearbyAirportHorizontalMatch] = []
    seen_matches: set[tuple[str, str, str]] = set()
    for source, result in successful:
        for match in result.matches:
            key = _nearby_match_key(match.airport_icao, match.check.runway_id, match.check.scenario_id)
            if key in seen_matches:
                continue
            seen_matches.add(key)
            matches.append(
                replace(
                    match,
                    source_database_name=source.display_name,
                    source_database_id=source.database_id,
                )
            )
    query_context.validate_all()
    return NearbyAirportHorizontalSearchResult(
        point=first_result.point,
        candidate_radius_m=first_result.candidate_radius_m,
        candidate_airport_icaos=_unique_in_order(
            airport_icao
            for _, result in successful
            for airport_icao in result.candidate_airport_icaos
        ),
        matches=matches,
        searched_database_names=[source.display_name for source, _ in successful],
        searched_database_ids=[source.database_id for source, _ in successful],
        fallback_used=len(successful) > 1,
        database_warnings=list(dict.fromkeys([
            *warnings, *(warning for _, result in successful for warning in result.database_warnings)
        ])),
        runway_issues=_source_runway_issues(successful),
        eosid_warnings=_unique_warnings(
            warning
            for _, result in successful
            for warning in result.eosid_warnings
        ),
    )


def locate_manual_ft_obstacle_nearby_databases(
    databases: Sequence[NearbySearchDatabase],
    latitude: float,
    longitude: float,
    elevation_ft: float,
    parameters: PathAreaParameters | None = None,
    *,
    original_input: str = "",
    faa_case: FaaCaseRecord | None = None,
    eosid_routes: Sequence[StoredEosidRoute] = (),
    force_all_databases: bool = False,
    cancel_check=None,
    query_context: NavQueryContext | None = None,
) -> NearbyAirportManualFtSearchResult:
    """Run feet-based nearby checks across the database set selected at screening."""
    query_context = query_context or NavQueryContext()
    query_context.validate_all()
    sources = _normalize_nearby_search_databases(databases)
    successful: list[tuple[NearbySearchDatabase, NearbyAirportManualFtSearchResult]] = []
    warnings: list[str] = []
    primary = sources[0]
    _raise_if_cancelled(cancel_check)
    primary_result = locate_manual_ft_obstacle_nearby_airports(
        primary.path,
        latitude,
        longitude,
        elevation_ft,
        parameters,
        original_input=original_input,
        faa_case=faa_case,
        eosid_routes=eosid_routes,
        cancel_check=cancel_check,
        query_context=query_context,
    )
    successful.append((primary, primary_result))

    if (
        force_all_databases or not primary_result.search_complete
        or (not primary_result.matches and not primary_result.manual_reviews)
    ):
        for source in sources[1:]:
            _raise_if_cancelled(cancel_check)
            try:
                successful.append(
                    (
                        source,
                        locate_manual_ft_obstacle_nearby_airports(
                            source.path,
                            latitude,
                            longitude,
                            elevation_ft,
                            parameters,
                            original_input=original_input,
                            faa_case=faa_case,
                            eosid_routes=eosid_routes,
                            cancel_check=cancel_check,
                            query_context=query_context,
                        ),
                    )
                )
            except (InterruptedError, NavDatabaseChangedError):
                raise
            except Exception as exc:
                warnings.append(f"备用导航库 {source.display_name} 无法检索：{exc}")

    first_result = successful[0][1]
    matches: list[NearbyAirportManualFtMatch] = []
    reviews: list[NearbyAirportManualFtMatch] = []
    seen_matches: set[tuple[str, str, str]] = set()
    seen_reviews: set[tuple[str, str, str]] = set()
    decorated_matches: list[NearbyAirportManualFtMatch] = []
    decorated_reviews: list[NearbyAirportManualFtMatch] = []
    for source, result in successful:
        for match in result.matches:
            decorated_matches.append(
                replace(match, source_database_name=source.display_name, source_database_id=source.database_id)
            )
        for review in result.manual_reviews:
            decorated_reviews.append(
                replace(review, source_database_name=source.display_name, source_database_id=source.database_id)
            )
    for match in decorated_matches:
        key = _nearby_match_key(match.airport_icao, match.check.runway_id, match.check.scenario_id)
        if key not in seen_matches:
            seen_matches.add(key)
            matches.append(match)
    for review in decorated_reviews:
        key = _nearby_match_key(review.airport_icao, review.check.runway_id, review.check.scenario_id)
        if key not in seen_matches and key not in seen_reviews:
            seen_reviews.add(key)
            reviews.append(review)
    query_context.validate_all()
    return NearbyAirportManualFtSearchResult(
        obstacle=first_result.obstacle,
        candidate_radius_m=first_result.candidate_radius_m,
        candidate_airport_icaos=_unique_in_order(
            airport_icao
            for _, result in successful
            for airport_icao in result.candidate_airport_icaos
        ),
        matches=matches,
        manual_reviews=reviews,
        searched_database_names=[source.display_name for source, _ in successful],
        searched_database_ids=[source.database_id for source, _ in successful],
        fallback_used=len(successful) > 1,
        database_warnings=list(dict.fromkeys([
            *warnings, *(warning for _, result in successful for warning in result.database_warnings)
        ])),
        runway_issues=_source_runway_issues(successful),
        eosid_warnings=_unique_warnings(
            warning
            for _, result in successful
            for warning in result.eosid_warnings
        ),
    )


def locate_manual_point_for_airport(
    nav_db_path: str | Path,
    airport_icao: str,
    latitude: float,
    longitude: float,
    parameters: PathAreaParameters | None = None,
    *,
    original_input: str = "",
    eosid_routes: Sequence[StoredEosidRoute] = (),
    cancel_check=None,
    query_context: NavQueryContext | None = None,
) -> NearbyAirportHorizontalSearchResult:
    """Screen a direct-coordinate point against one selected airport."""
    params = (parameters or PathAreaParameters()).validate()
    lat = float(latitude)
    lon = float(longitude)
    validate_lat_lon(lat, lon)
    point = ManualObstaclePoint(lat, lon, original_input)
    normalized_icao = normalize_airport_icao(airport_icao)

    with create_nav_parser(nav_db_path, query_context=query_context) as parser:
        _raise_if_cancelled(cancel_check)
        airport = parser.get_airport(normalized_icao)
        matches: list[NearbyAirportHorizontalMatch] = []
        runway_issues: list[RunwaySearchIssue] = []
        eosid_warnings: list[EosidWarning] = []
        for check_area in _check_areas_for_airport(parser, airport, params, runway_issues):
            _raise_if_cancelled(cancel_check)
            check = _check_point_against_area(point, check_area)
            if check.is_inside:
                matches.append(
                    NearbyAirportHorizontalMatch(
                        airport_icao=airport.icao,
                        check=check,
                        area=check_area.area,
                    )
                )
        matches.extend(
            _horizontal_matches_for_eosid_routes(
                parser,
                point,
                params,
                _eosid_routes_for_airport(eosid_routes, airport.icao),
                eosid_warnings,
            )
        )
    return NearbyAirportHorizontalSearchResult(
        point=point,
        candidate_radius_m=0.0,
        candidate_airport_icaos=[airport.icao],
        matches=matches,
        runway_issues=runway_issues,
        eosid_warnings=eosid_warnings,
    )


def locate_manual_ft_obstacle_for_airport(
    nav_db_path: str | Path,
    airport_icao: str,
    latitude: float,
    longitude: float,
    elevation_ft: float,
    parameters: PathAreaParameters | None = None,
    *,
    original_input: str = "",
    eosid_routes: Sequence[StoredEosidRoute] = (),
    cancel_check=None,
    query_context: NavQueryContext | None = None,
) -> NearbyAirportManualFtSearchResult:
    """Run the final feet-based check against one selected airport."""
    params = (parameters or PathAreaParameters()).validate()
    lat = float(latitude)
    lon = float(longitude)
    validate_lat_lon(lat, lon)
    obstacle_elevation_ft = _finite_number(elevation_ft, "障碍物海拔高度（ft）")
    obstacle = ManualFtObstacle(
        latitude=lat,
        longitude=lon,
        elevation_ft=obstacle_elevation_ft,
        elevation_m=float(feet_to_meters(obstacle_elevation_ft)),
        original_input=original_input,
    )
    normalized_icao = normalize_airport_icao(airport_icao)

    with create_nav_parser(nav_db_path, query_context=query_context) as parser:
        _raise_if_cancelled(cancel_check)
        airport = parser.get_airport(normalized_icao)
        matches: list[NearbyAirportManualFtMatch] = []
        manual_reviews: list[NearbyAirportManualFtMatch] = []
        runway_issues: list[RunwaySearchIssue] = []
        eosid_warnings: list[EosidWarning] = []
        for check_area in _check_areas_for_airport(parser, airport, params, runway_issues):
            _raise_if_cancelled(cancel_check)
            check = _check_manual_ft_obstacle_against_area(obstacle, check_area)
            if check.is_inside and not check.needs_manual_review:
                matches.append(
                    NearbyAirportManualFtMatch(
                        airport_icao=airport.icao,
                        check=check,
                        area=check_area.area,
                    )
                )
            elif check.needs_manual_review:
                manual_reviews.append(
                    NearbyAirportManualFtMatch(
                        airport_icao=airport.icao,
                        check=check,
                        area=check_area.area,
                    )
                )
        eosid_matches, eosid_reviews = _manual_ft_matches_for_eosid_routes(
            parser,
            obstacle,
            params,
            _eosid_routes_for_airport(eosid_routes, airport.icao),
            eosid_warnings,
        )
        matches.extend(eosid_matches)
        manual_reviews.extend(eosid_reviews)
    return NearbyAirportManualFtSearchResult(
        obstacle=obstacle,
        candidate_radius_m=0.0,
        candidate_airport_icaos=[airport.icao],
        matches=matches,
        manual_reviews=manual_reviews,
        runway_issues=runway_issues,
        eosid_warnings=eosid_warnings,
    )


def resolve_manual_reference_polar_points(
    nav_db_path: str | Path,
    airport_icao: str,
    reference: ArpReference,
    entries: Sequence[ManualRunwayPolarInput],
    magnetic_variation_deg: float,
) -> list[ManualReferencePolarPoint]:
    """Resolve reference-point magnetic bearing/distance inputs to WGS84 points."""
    if not entries:
        raise ValueError("请至少输入一组磁方位和距离")
    reference_lat = float(reference.latitude)
    reference_lon = float(reference.longitude)
    validate_lat_lon(reference_lat, reference_lon)
    magnetic_variation = _finite_number(magnetic_variation_deg, "机场磁差")

    with create_nav_parser(nav_db_path) as parser:
        airport = parser.get_airport(normalize_airport_icao(airport_icao))

    points: list[ManualReferencePolarPoint] = []
    for sequence, entry in enumerate(entries, start=1):
        true_bearing = true_bearing_from_magnetic(
            entry.magnetic_bearing_deg,
            magnetic_variation,
        )
        destination = destination_point(
            reference_lat,
            reference_lon,
            true_bearing,
            entry.distance_m,
        )
        points.append(
            ManualReferencePolarPoint(
                sequence=sequence,
                source_airport_icao=airport.icao,
                reference_latitude=reference_lat,
                reference_longitude=reference_lon,
                magnetic_variation_deg=magnetic_variation,
                magnetic_bearing_deg=entry.magnetic_bearing_deg,
                true_bearing_deg=true_bearing,
                distance_m=entry.distance_m,
                latitude=destination.lat,
                longitude=destination.lon,
                source_line=entry.source_line,
                source_text=entry.source_text,
            )
        )
    return points


def locate_manual_reference_polar_points_for_airport(
    nav_db_path: str | Path,
    airport_icao: str,
    reference: ArpReference,
    entries: Sequence[ManualRunwayPolarInput],
    magnetic_variation_deg: float,
    parameters: PathAreaParameters | None = None,
    *,
    eosid_routes: Sequence[StoredEosidRoute] = (),
    cancel_check=None,
) -> ManualReferencePolarHorizontalBatchResult:
    """Screen reference-point polar points against one selected airport."""
    query_context = NavQueryContext()
    params = (parameters or PathAreaParameters()).validate()
    query_context.validate(nav_db_path)
    points = resolve_manual_reference_polar_points(
        nav_db_path,
        airport_icao,
        reference,
        entries,
        magnetic_variation_deg,
    )
    point_results: list[ManualReferencePolarHorizontalPointResult] = []
    for point in points:
        _raise_if_cancelled(cancel_check)
        point_results.append(
            ManualReferencePolarHorizontalPointResult(
                source_point=point,
                search_result=locate_manual_point_for_airport(
                    nav_db_path,
                    point.source_airport_icao,
                    point.latitude,
                    point.longitude,
                    params,
                    original_input=point.original_input,
                    eosid_routes=eosid_routes,
                    cancel_check=cancel_check,
                    query_context=query_context,
                ),
            )
        )
    query_context.validate_all()
    return ManualReferencePolarHorizontalBatchResult(
        source_airport_icao=points[0].source_airport_icao,
        reference_latitude=points[0].reference_latitude,
        reference_longitude=points[0].reference_longitude,
        magnetic_variation_deg=points[0].magnetic_variation_deg,
        point_results=point_results,
    )


def locate_manual_reference_polar_ft_points_for_airport(
    nav_db_path: str | Path,
    points: Sequence[ManualReferencePolarPoint],
    elevation_ft: float,
    parameters: PathAreaParameters | None = None,
    *,
    eosid_routes: Sequence[StoredEosidRoute] = (),
    cancel_check=None,
) -> ManualReferencePolarFtBatchResult:
    """Run final feet-based checks for reference-point polar points."""
    query_context = NavQueryContext()
    params = (parameters or PathAreaParameters()).validate()
    if not points:
        raise ValueError("请先完成基准点磁方位距离初筛")
    obstacle_elevation_ft = _finite_number(elevation_ft, "障碍物海拔高度（ft）")
    point_results: list[ManualReferencePolarFtPointResult] = []
    for point in points:
        _raise_if_cancelled(cancel_check)
        point_results.append(
            ManualReferencePolarFtPointResult(
                source_point=point,
                search_result=locate_manual_ft_obstacle_for_airport(
                    nav_db_path,
                    point.source_airport_icao,
                    point.latitude,
                    point.longitude,
                    obstacle_elevation_ft,
                    params,
                    original_input=point.original_input,
                    eosid_routes=eosid_routes,
                    cancel_check=cancel_check,
                    query_context=query_context,
                ),
            )
        )
    query_context.validate_all()
    return ManualReferencePolarFtBatchResult(
        source_airport_icao=points[0].source_airport_icao,
        reference_latitude=points[0].reference_latitude,
        reference_longitude=points[0].reference_longitude,
        magnetic_variation_deg=points[0].magnetic_variation_deg,
        elevation_ft=obstacle_elevation_ft,
        point_results=point_results,
    )


def resolve_manual_runway_polar_points(
    nav_db_path: str | Path,
    airport_icao: str,
    runway_id: str,
    entries: Sequence[ManualRunwayPolarInput],
) -> list[ManualRunwayPolarPoint]:
    """Resolve runway-threshold magnetic bearing/distance inputs to WGS84 points."""
    if not entries:
        raise ValueError("请至少输入一组磁方位和距离")

    with create_nav_parser(nav_db_path) as parser:
        airport = parser.get_airport(airport_icao)
        if airport.magnetic_variation is None:
            raise ValueError(f"{airport.icao} 缺少机场磁差，无法把磁方位转换为真方位")
        runway = parser.get_runway(airport.icao, runway_id)
        points: list[ManualRunwayPolarPoint] = []
        for sequence, entry in enumerate(entries, start=1):
            true_bearing = true_bearing_from_magnetic(
                entry.magnetic_bearing_deg,
                airport.magnetic_variation,
            )
            destination = destination_point(
                runway.latitude,
                runway.longitude,
                true_bearing,
                entry.distance_m,
            )
            points.append(
                ManualRunwayPolarPoint(
                    sequence=sequence,
                    source_airport_icao=airport.icao,
                    source_runway_id=runway.runway_id,
                    threshold_latitude=runway.latitude,
                    threshold_longitude=runway.longitude,
                    magnetic_variation_deg=float(airport.magnetic_variation),
                    magnetic_bearing_deg=entry.magnetic_bearing_deg,
                    true_bearing_deg=true_bearing,
                    distance_m=entry.distance_m,
                    latitude=destination.lat,
                    longitude=destination.lon,
                    source_line=entry.source_line,
                    source_text=entry.source_text,
                )
            )
    return points


def locate_manual_runway_polar_points_nearby_airports(
    nav_db_path: str | Path,
    airport_icao: str,
    runway_id: str,
    entries: Sequence[ManualRunwayPolarInput],
    parameters: PathAreaParameters | None = None,
    *,
    eosid_routes: Sequence[StoredEosidRoute] = (),
    cancel_check=None,
) -> ManualRunwayPolarHorizontalBatchResult:
    """Screen runway-threshold polar points using the existing nearby-runway search."""
    query_context = NavQueryContext()
    params = (parameters or PathAreaParameters()).validate()
    query_context.validate(nav_db_path)
    points = resolve_manual_runway_polar_points(nav_db_path, airport_icao, runway_id, entries)
    point_results: list[ManualRunwayPolarHorizontalPointResult] = []
    for point in points:
        _raise_if_cancelled(cancel_check)
        point_results.append(
            ManualRunwayPolarHorizontalPointResult(
                source_point=point,
                search_result=locate_manual_point_nearby_airports(
                    nav_db_path,
                    point.latitude,
                    point.longitude,
                    params,
                    original_input=point.original_input,
                    eosid_routes=eosid_routes,
                    cancel_check=cancel_check,
                    query_context=query_context,
                ),
            )
        )
    query_context.validate_all()
    return ManualRunwayPolarHorizontalBatchResult(
        source_airport_icao=points[0].source_airport_icao,
        source_runway_id=points[0].source_runway_id,
        point_results=point_results,
    )


def locate_manual_runway_polar_ft_points_nearby_airports(
    nav_db_path: str | Path,
    points: Sequence[ManualRunwayPolarPoint],
    elevation_ft: float,
    parameters: PathAreaParameters | None = None,
    *,
    eosid_routes: Sequence[StoredEosidRoute] = (),
    cancel_check=None,
) -> ManualRunwayPolarFtBatchResult:
    """Run the final feet-based checks for resolved runway-threshold polar points."""
    query_context = NavQueryContext()
    params = (parameters or PathAreaParameters()).validate()
    if not points:
        raise ValueError("请先完成跑道入口磁方位距离初筛")
    obstacle_elevation_ft = _finite_number(elevation_ft, "障碍物海拔高度（ft）")
    point_results: list[ManualRunwayPolarFtPointResult] = []
    for point in points:
        _raise_if_cancelled(cancel_check)
        point_results.append(
            ManualRunwayPolarFtPointResult(
                source_point=point,
                search_result=locate_manual_ft_obstacle_nearby_airports(
                    nav_db_path,
                    point.latitude,
                    point.longitude,
                    obstacle_elevation_ft,
                    params,
                    original_input=point.original_input,
                    eosid_routes=eosid_routes,
                    cancel_check=cancel_check,
                    query_context=query_context,
                ),
            )
        )
    query_context.validate_all()
    return ManualRunwayPolarFtBatchResult(
        source_airport_icao=points[0].source_airport_icao,
        source_runway_id=points[0].source_runway_id,
        elevation_ft=obstacle_elevation_ft,
        point_results=point_results,
    )


def locate_manual_runway_polar_points_nearby_databases(
    databases: Sequence[NearbySearchDatabase],
    airport_icao: str,
    runway_id: str,
    entries: Sequence[ManualRunwayPolarInput],
    parameters: PathAreaParameters | None = None,
    *,
    eosid_routes: Sequence[StoredEosidRoute] = (),
    cancel_check=None,
) -> ManualRunwayPolarHorizontalBatchResult:
    """Resolve the selected primary runway, then screen each point across local DBs."""
    sources = _normalize_nearby_search_databases(databases)
    query_context = NavQueryContext()
    params = (parameters or PathAreaParameters()).validate()
    query_context.validate(sources[0].path)
    points = resolve_manual_runway_polar_points(sources[0].path, airport_icao, runway_id, entries)
    query_context.validate_all()
    return ManualRunwayPolarHorizontalBatchResult(
        source_airport_icao=points[0].source_airport_icao,
        source_runway_id=points[0].source_runway_id,
        point_results=[
            ManualRunwayPolarHorizontalPointResult(
                source_point=point,
                search_result=locate_manual_point_nearby_databases(
                    sources,
                    point.latitude,
                    point.longitude,
                    params,
                    original_input=point.original_input,
                    eosid_routes=eosid_routes,
                    cancel_check=cancel_check,
                    query_context=query_context,
                ),
            )
            for point in points
        ],
    )


def locate_manual_runway_polar_ft_points_nearby_databases(
    databases: Sequence[NearbySearchDatabase],
    screening: ManualRunwayPolarHorizontalBatchResult,
    elevation_ft: float,
    parameters: PathAreaParameters | None = None,
    *,
    eosid_routes: Sequence[StoredEosidRoute] = (),
    cancel_check=None,
) -> ManualRunwayPolarFtBatchResult:
    """Reuse each point's horizontal database set for final height assessment."""
    sources = _normalize_nearby_search_databases(databases)
    query_context = NavQueryContext()
    params = (parameters or PathAreaParameters()).validate()
    obstacle_elevation_ft = _finite_number(elevation_ft, "障碍物海拔高度（ft）")
    point_results: list[ManualRunwayPolarFtPointResult] = []
    for horizontal_point in screening.point_results:
        _raise_if_cancelled(cancel_check)
        point_sources = _sources_for_screening_result(sources, horizontal_point.search_result)
        point_results.append(
            ManualRunwayPolarFtPointResult(
                source_point=horizontal_point.source_point,
                search_result=retain_screening_diagnostics(
                    locate_manual_ft_obstacle_nearby_databases(
                        point_sources,
                        horizontal_point.source_point.latitude,
                        horizontal_point.source_point.longitude,
                        obstacle_elevation_ft,
                        params,
                        original_input=horizontal_point.source_point.original_input,
                        eosid_routes=eosid_routes,
                        force_all_databases=True,
                        cancel_check=cancel_check,
                        query_context=query_context,
                    ),
                    horizontal_point.search_result,
                ),
            )
        )
    query_context.validate_all()
    return ManualRunwayPolarFtBatchResult(
        source_airport_icao=screening.source_airport_icao,
        source_runway_id=screening.source_runway_id,
        elevation_ft=obstacle_elevation_ft,
        point_results=point_results,
    )


def locate_manual_obstacle_nearby_airports(
    nav_db_path: str | Path,
    obstacle: ObstacleRecord,
    parameters: PathAreaParameters | None = None,
    *,
    eosid_routes: Sequence[StoredEosidRoute] = (),
    query_context: NavQueryContext | None = None,
) -> NearbyAirportObstacleSearchResult:
    """Locate one direct-coordinate obstacle inside nearby airport departure areas.

    Candidate airports are selected from runway ends within the largest possible
    ground distance to the requested obstacle. Exact protection checks still run
    after this inexpensive geographic filter.
    """
    params = (parameters or PathAreaParameters()).validate()
    resolved_obstacle = resolve_manual_obstacle_location(obstacle)
    candidate_radius_m = NEARBY_RUNWAY_SEARCH_RADIUS_M

    with create_nav_parser(nav_db_path, query_context=query_context) as parser:
        nearby_query = parser.query_nearby_airports(
            resolved_obstacle.latitude,
            resolved_obstacle.longitude,
            candidate_radius_m,
        )
        candidate_icaos = list(nearby_query.airport_icaos)
        matches: list[NearbyAirportObstacleMatch] = []
        manual_reviews: list[NearbyAirportObstacleMatch] = []
        runway_issues = [
            RunwaySearchIssue(issue.airport_icao, issue.runway_id, issue.description)
            for issue in nearby_query.diagnostics
        ]
        eosid_warnings: list[EosidWarning] = []
        for airport_icao in candidate_icaos:
            try:
                airport_result = _check_obstacles_with_parser(
                    parser, airport_icao, [obstacle], params,
                )
            except (LookupError, ValueError) as exc:
                runway_issues.append(RunwaySearchIssue(airport_icao, "", str(exc)))
                continue
            runway_issues.extend(
                RunwaySearchIssue(airport_icao, issue.runway_id, issue.message)
                for issue in airport_result.skipped_runways
                if parser.diagnostic_index().runway_pair_in_range(
                    airport_icao, issue.runway_id,
                    resolved_obstacle.latitude, resolved_obstacle.longitude, candidate_radius_m,
                ) is not False
            )
            areas_by_runway = {area.runway_id: area for area in airport_result.areas}
            for check in airport_result.checks:
                area = areas_by_runway[check.runway_id]
                if not _area_start_is_within_radius(area, resolved_obstacle, candidate_radius_m):
                    continue
                if check.is_inside and not check.needs_manual_review:
                    matches.append(
                        NearbyAirportObstacleMatch(
                            airport_icao=airport_result.airport_icao,
                            check=check,
                            area=area,
                        )
                    )
                elif check.needs_manual_review:
                    manual_reviews.append(
                        NearbyAirportObstacleMatch(
                            airport_icao=airport_result.airport_icao,
                            check=check,
                            area=area,
                        )
                    )
        eosid_matches, eosid_reviews = _obstacle_matches_for_eosid_routes(
            parser,
            resolved_obstacle,
            params,
            eosid_routes,
            eosid_warnings,
        )
        matches.extend(eosid_matches)
        manual_reviews.extend(eosid_reviews)
        candidate_icaos = _unique_in_order(
            [
                *candidate_icaos,
                *(match.airport_icao for match in eosid_matches),
                *(review.airport_icao for review in eosid_reviews),
            ]
        )

    return NearbyAirportObstacleSearchResult(
        obstacle=resolved_obstacle,
        candidate_radius_m=candidate_radius_m,
        candidate_airport_icaos=candidate_icaos,
        matches=matches,
        manual_reviews=manual_reviews,
        runway_issues=runway_issues,
        eosid_warnings=eosid_warnings,
    )


def _horizontal_matches_for_eosid_routes(
    parser,
    point: ManualObstaclePoint,
    parameters: PathAreaParameters,
    eosid_routes: Sequence[StoredEosidRoute],
    warnings: list[EosidWarning] | None = None,
) -> list[NearbyAirportHorizontalMatch]:
    matches: list[NearbyAirportHorizontalMatch] = []
    for check_area in _eosid_check_areas(parser, eosid_routes, parameters, warnings):
        check = _check_point_against_area(point, check_area)
        if check.is_inside:
            matches.append(
                NearbyAirportHorizontalMatch(
                    airport_icao=check_area.area.airport_icao,
                    check=check,
                    area=check_area.area,
                )
            )
    return matches


def _eosid_routes_for_airport(
    eosid_routes: Sequence[StoredEosidRoute],
    airport_icao: str,
) -> list[StoredEosidRoute]:
    normalized = normalize_airport_icao(airport_icao)
    return [route for route in eosid_routes if route.airport_icao == normalized]


def _manual_ft_matches_for_eosid_routes(
    parser,
    obstacle: ManualFtObstacle,
    parameters: PathAreaParameters,
    eosid_routes: Sequence[StoredEosidRoute],
    warnings: list[EosidWarning] | None = None,
) -> tuple[list[NearbyAirportManualFtMatch], list[NearbyAirportManualFtMatch]]:
    matches: list[NearbyAirportManualFtMatch] = []
    manual_reviews: list[NearbyAirportManualFtMatch] = []
    for check_area in _eosid_check_areas(parser, eosid_routes, parameters, warnings):
        check = _check_manual_ft_obstacle_against_area(obstacle, check_area)
        if check.is_inside and not check.needs_manual_review:
            matches.append(
                NearbyAirportManualFtMatch(
                    airport_icao=check_area.area.airport_icao,
                    check=check,
                    area=check_area.area,
                )
            )
        elif check.needs_manual_review:
            manual_reviews.append(
                NearbyAirportManualFtMatch(
                    airport_icao=check_area.area.airport_icao,
                    check=check,
                    area=check_area.area,
                )
            )
    return matches, manual_reviews


def _obstacle_matches_for_eosid_routes(
    parser,
    obstacle: ResolvedObstacle,
    parameters: PathAreaParameters,
    eosid_routes: Sequence[StoredEosidRoute],
    warnings: list[EosidWarning] | None = None,
) -> tuple[list[NearbyAirportObstacleMatch], list[NearbyAirportObstacleMatch]]:
    matches: list[NearbyAirportObstacleMatch] = []
    manual_reviews: list[NearbyAirportObstacleMatch] = []
    for check_area in _eosid_check_areas(parser, eosid_routes, parameters, warnings):
        check = _check_obstacle_against_area(obstacle, check_area, parameters)
        if check.is_inside and not check.needs_manual_review:
            matches.append(
                NearbyAirportObstacleMatch(
                    airport_icao=check_area.area.airport_icao,
                    check=check,
                    area=check_area.area,
                )
            )
        elif check.needs_manual_review:
            manual_reviews.append(
                NearbyAirportObstacleMatch(
                    airport_icao=check_area.area.airport_icao,
                    check=check,
                    area=check_area.area,
                )
            )
    return matches, manual_reviews


def _eosid_check_areas(
    parser,
    eosid_routes: Sequence[StoredEosidRoute],
    parameters: PathAreaParameters,
    warnings: list[EosidWarning] | None = None,
) -> list[_CheckArea]:
    check_areas: list[_CheckArea] = []
    for route in eosid_routes:
        try:
            context = parser.get_departure_runway_context(route.airport_icao, route.runway_id)
            area = build_eosid_route_area(
                route,
                parameters,
                der_elevation_m=context.der_runway.elevation_m,
                der_elevation_ft=context.der_runway.elevation_ft,
                runway_true_bearing_deg=context.departure_runway.bearing,
            )
        except (LookupError, ValueError) as exc:
            if warnings is not None:
                warnings.append(
                    EosidWarning(
                        route_name=route.route_name,
                        airport_icao=route.airport_icao,
                        runway_id=route.runway_id,
                        message=str(exc),
                    )
                )
            continue
        check_areas.append(
            _CheckArea(
                area=area,
                der_elevation_m=context.der_runway.elevation_m,
                der_elevation_ft=context.der_runway.elevation_ft,
            )
        )
    return check_areas


def _check_obstacles_with_parser(
    parser,
    airport_icao: str,
    obstacles: Sequence[ObstacleRecord],
    parameters: PathAreaParameters,
    *,
    source_headers: Sequence[str] = (),
    input_issues: Sequence[ObstacleInputIssue] = (),
    arp_reference: ArpReference | None = None,
    runway_ids: Sequence[str] | None = None,
    offset_magnetic_bearings: Mapping[str, float] | None = None,
    runway_offset_output_modes: Mapping[str, str] | None = None,
    offset_output_mode: str = OFFSET_OUTPUT_ORIGINAL_AND_OFFSET,
    clearway_lengths_m: Mapping[str, float] | None = None,
    der_elevation_overrides_ft: Mapping[str, float] | None = None,
    magnetic_variation_override: float | None = None,
    runway_magnetic_bearings: Mapping[str, float] | None = None,
    boundary_inclusion_margin_m: float = 0.0,
    progress_callback=None,
    cancel_check=None,
) -> AirportObstacleCheckResult:
    _raise_if_cancelled(cancel_check)
    _report_progress(progress_callback, 25, "读取机场和跑道")
    issues = list(input_issues)
    skipped_runways: list[RunwayCheckIssue] = []
    boundary_margin = _non_negative_finite(boundary_inclusion_margin_m, "边界外纳入范围")
    airport = parser.get_airport(airport_icao)
    magnetic_variation = _effective_magnetic_variation(
        airport.magnetic_variation,
        magnetic_variation_override,
    )
    magnetic_variation_source = "人工输入" if magnetic_variation_override is not None else "导航数据库"
    check_areas, skipped_runways = _check_areas_and_issues_for_airport(
        parser,
        airport,
        parameters,
        runway_ids=runway_ids,
        offset_magnetic_bearings=offset_magnetic_bearings,
        runway_offset_output_modes=runway_offset_output_modes,
        offset_output_mode=offset_output_mode,
        clearway_lengths_m=clearway_lengths_m,
        der_elevation_overrides_ft=der_elevation_overrides_ft,
        magnetic_variation=magnetic_variation,
        runway_magnetic_bearings=runway_magnetic_bearings,
    )

    resolved_obstacles: list[ResolvedObstacle] = []
    obstacle_count = max(1, len(obstacles))
    for obstacle_index, obstacle in enumerate(obstacles):
        _raise_if_cancelled(cancel_check)
        try:
            resolved_obstacles.append(
                resolve_obstacle_location(
                    obstacle,
                    airport,
                    arp_reference,
                    magnetic_variation_deg=magnetic_variation,
                )
            )
        except ValueError as exc:
            issues.append(
                ObstacleInputIssue(
                    source_row=obstacle.source_row,
                    source_values=obstacle.source_values,
                    message=str(exc),
                    identifier=obstacle.identifier,
                    name=obstacle.name,
                )
            )
        _report_progress(
            progress_callback,
            30 + int(25 * (obstacle_index + 1) / obstacle_count),
            "解析障碍物坐标",
        )

    checks: list[ObstacleCheckResult] = []
    total_checks = max(1, len(resolved_obstacles) * len(check_areas))
    completed_checks = 0
    for resolved_obstacle in resolved_obstacles:
        for check_area in check_areas:
            _raise_if_cancelled(cancel_check)
            checks.append(
                _check_obstacle_against_area(
                    resolved_obstacle,
                    check_area,
                    parameters,
                    boundary_inclusion_margin_m=boundary_margin,
                )
            )
            completed_checks += 1
            _report_progress(
                progress_callback,
                55 + int(30 * completed_checks / total_checks),
                "校核障碍物",
            )
    return AirportObstacleCheckResult(
        airport_icao=airport.icao,
        source_headers=list(source_headers),
        valid_obstacle_count=len(resolved_obstacles),
        arp_reference=arp_reference,
        magnetic_variation=magnetic_variation,
        areas=[check_area.area for check_area in check_areas],
        resolved_obstacles=resolved_obstacles,
        checks=checks,
        input_issues=issues,
        skipped_runways=skipped_runways,
        magnetic_variation_source=magnetic_variation_source,
        data_warnings=[
            issue.description
            for issue in _airport_navigation_diagnostics(parser, airport.icao, runway_ids)
            if issue.description in getattr(parser, "data_warnings", ())
        ],
    )


def _check_areas_for_airport(
    parser,
    airport: AirportRecord,
    parameters: PathAreaParameters,
    issues: list[RunwaySearchIssue],
    *,
    search_point=None,
    search_radius_m: float | None = None,
) -> list[_CheckArea]:
    try:
        check_areas, skipped = _check_areas_and_issues_for_airport(parser, airport, parameters)
    except (LookupError, ValueError) as exc:
        issues.append(RunwaySearchIssue(airport.icao, "", str(exc)))
        return []
    if search_point is not None and search_radius_m is not None:
        index = parser.diagnostic_index()
        skipped = [
            issue for issue in skipped
            if index.runway_pair_in_range(
                airport.icao, issue.runway_id,
                search_point.latitude, search_point.longitude, search_radius_m,
            ) is not False
        ]
    issues.extend(RunwaySearchIssue(airport.icao, item.runway_id, item.message) for item in skipped)
    if not check_areas and not skipped:
        issues.append(RunwaySearchIssue(airport.icao, "", "导航库缺少可用于校核的跑道"))
    return check_areas


def _check_areas_and_issues_for_airport(
    parser,
    airport: AirportRecord,
    parameters: PathAreaParameters,
    *,
    runway_ids: Sequence[str] | None = None,
    offset_magnetic_bearings: Mapping[str, float] | None = None,
    runway_offset_output_modes: Mapping[str, str] | None = None,
    offset_output_mode: str = OFFSET_OUTPUT_ORIGINAL_AND_OFFSET,
    clearway_lengths_m: Mapping[str, float] | None = None,
    der_elevation_overrides_ft: Mapping[str, float] | None = None,
    magnetic_variation: float | None = None,
    runway_magnetic_bearings: Mapping[str, float] | None = None,
) -> tuple[list[_CheckArea], list[RunwayCheckIssue]]:
    offset_map = _normalize_offset_map(offset_magnetic_bearings)
    runway_mode_map = _normalize_runway_offset_mode_map(runway_offset_output_modes)
    clearway_map = _normalize_clearway_map(clearway_lengths_m)
    der_elevation_map = _normalize_der_elevation_ft_map(der_elevation_overrides_ft)
    runway_magnetic_map = _normalize_runway_magnetic_bearing_map(runway_magnetic_bearings)
    default_mode = _validate_offset_output_mode(offset_output_mode)
    runway_ids_to_check = _runway_ids_to_check(parser, airport, runway_ids)
    effective_magnetic_variation = airport.magnetic_variation if magnetic_variation is None else magnetic_variation
    check_areas: list[_CheckArea] = []
    skipped_runways: list[RunwayCheckIssue] = []
    diagnostics = _airport_navigation_diagnostics(parser, airport.icao, runway_ids)
    for issue in diagnostics:
        if issue.airport_icao != airport.icao and not issue.is_explicit_der:
            skipped_runways.append(RunwayCheckIssue(
                issue.runway_id or "未识别", f"{issue.description}；无法确定关联机场",
            ))
            continue
        if issue.runway_id:
            try:
                normalize_runway_id(issue.runway_id)
            except ValueError:
                skipped_runways.append(RunwayCheckIssue(
                    issue.runway_id, f"{issue.description}；无法确定对应跑道",
                ))
    for runway_id in runway_ids_to_check:
        try:
            context = parser.get_departure_runway_context(airport.icao, runway_id)
            unresolved = _unresolved_context_diagnostics(
                parser, airport.icao, runway_id, context,
            )
            if unresolved:
                skipped_runways.append(RunwayCheckIssue(
                    runway_id, "源数据不完整：" + "；".join(issue.description for issue in unresolved),
                ))
            configured_mode = runway_mode_map.get(context.departure_runway.runway_id)
            mode = configured_mode or default_mode
            offset_magnetic_bearing = offset_map.get(context.departure_runway.runway_id)
            runway_magnetic_bearing = runway_magnetic_map.get(context.departure_runway.runway_id)
            runway_true_bearing_override = None
            if runway_magnetic_bearing is not None:
                if effective_magnetic_variation is None:
                    raise ValueError(
                        f"RWY{context.departure_runway.runway_id} 跑道磁方位需要机场磁差"
                    )
                runway_true_bearing_override = true_bearing_from_magnetic(
                    runway_magnetic_bearing,
                    effective_magnetic_variation,
                )
            if configured_mode in {OFFSET_OUTPUT_OFFSET_ONLY, OFFSET_OUTPUT_ORIGINAL_AND_OFFSET}:
                if offset_magnetic_bearing is None:
                    raise ValueError(
                        f"RWY{context.departure_runway.runway_id} 选择了偏置场景，"
                        "但未填写偏置磁方位"
                    )
            check_areas.extend(
                _check_areas_for_context(
                    context,
                    parameters,
                    effective_magnetic_variation,
                    offset_magnetic_bearing,
                    mode,
                    clearway_map.get(context.departure_runway.runway_id, 0.0),
                    der_elevation_map.get(context.departure_runway.runway_id),
                    runway_true_bearing_override,
                )
            )
        except (LookupError, ValueError) as exc:
            dependency_ids = {runway_id, opposite_runway_id(runway_id)}
            details = []
            for issue in diagnostics:
                try:
                    relevant = not issue.runway_id or normalize_runway_id(issue.runway_id) in dependency_ids
                except ValueError:
                    relevant = False
                if relevant:
                    details.append(issue.description)
            skipped_runways.append(RunwayCheckIssue(
                runway_id, "；".join(dict.fromkeys([str(exc), *details])),
            ))
    return check_areas, skipped_runways


def resolve_obstacle_location(
    obstacle: ObstacleRecord,
    airport: AirportRecord,
    arp_reference: ArpReference | None = None,
    *,
    magnetic_variation_deg: float | None = None,
) -> ResolvedObstacle:
    """Resolve direct or reference-point polar obstacle input to a WGS84 point."""
    _finite_number(obstacle.elevation_m, "障碍物海拔高度")

    uses_direct = obstacle.uses_direct_coordinates
    uses_polar = obstacle.uses_arp_polar_coordinates
    if uses_direct and uses_polar:
        raise ValueError("障碍物位置不能同时使用经纬度和基准点极坐标")

    if uses_direct:
        return resolve_manual_obstacle_location(obstacle)

    if uses_polar:
        if obstacle.magnetic_bearing_deg is None or obstacle.arp_distance_m is None:
            raise ValueError("基准点极坐标必须同时提供磁方位和距离")
        magnetic_variation = (
            airport.magnetic_variation
            if magnetic_variation_deg is None
            else _finite_number(magnetic_variation_deg, "机场磁差")
        )
        if magnetic_variation is None:
            raise ValueError("导航数据库缺少机场磁差，无法把障碍物磁方位转换为真方位")
        if arp_reference is None:
            raise ValueError("基准点极坐标障碍物需要手工输入机场基准点坐标")
        distance_m = float(obstacle.arp_distance_m)
        if not math.isfinite(distance_m) or distance_m < 0.0:
            raise ValueError("基准点距离必须是大于或等于 0 的有效数字")
        true_bearing = normalize_bearing(
            float(obstacle.magnetic_bearing_deg) + float(magnetic_variation)
        )
        point = destination_point(
            arp_reference.latitude,
            arp_reference.longitude,
            true_bearing,
            distance_m,
        )
        return ResolvedObstacle(
            record=obstacle,
            latitude=point.lat,
            longitude=point.lon,
            input_mode="基准点极坐标",
        )

    raise ValueError("障碍物缺少位置；请提供经纬度或基准点极坐标")


def resolve_manual_obstacle_location(obstacle: ObstacleRecord) -> ResolvedObstacle:
    """Resolve and validate one direct-coordinate manual obstacle."""
    _finite_number(obstacle.elevation_m, "障碍物海拔高度")
    if obstacle.uses_arp_polar_coordinates:
        raise ValueError("附近机场自动定位只支持手工经纬度障碍物")
    if obstacle.latitude is None or obstacle.longitude is None:
        raise ValueError("手工输入必须同时提供纬度和经度")
    validate_lat_lon(float(obstacle.latitude), float(obstacle.longitude))
    return ResolvedObstacle(
        record=obstacle,
        latitude=float(obstacle.latitude),
        longitude=float(obstacle.longitude),
        input_mode="手工经纬度",
    )


def _runway_bearing_for_result(area: RunwayPathArea) -> float:
    return area.runway_true_bearing_deg if area.runway_true_bearing_deg is not None else area.bearing_deg


def der_rejected_review_note(der_source: str, explicit_der_distance_m: float | None) -> str:
    if der_source != DER_SOURCE_EXPLICIT_REJECTED or explicit_der_distance_m is None:
        return ""
    return DER_REJECTED_REVIEW_NOTE_TEMPLATE.format(
        distance_m=float(explicit_der_distance_m),
    )


def _area_der_source(area: ProtectionArea) -> str:
    return str(getattr(area, "der_source", ""))


def _area_explicit_der_identifier(area: ProtectionArea) -> str | None:
    return getattr(area, "explicit_der_identifier", None)


def _area_explicit_der_distance_m(area: ProtectionArea) -> float | None:
    return getattr(area, "explicit_der_distance_m", None)


def _check_obstacle_against_area(
    obstacle: ResolvedObstacle,
    check_area: _CheckArea,
    parameters: PathAreaParameters,
    *,
    boundary_inclusion_margin_m: float = 0.0,
) -> ObstacleCheckResult:
    area = check_area.area
    horizontal = _assess_horizontal_position(
        obstacle.latitude,
        obstacle.longitude,
        area,
        boundary_inclusion_margin_m=boundary_inclusion_margin_m,
    )

    height_difference_m = None
    if check_area.der_elevation_m is not None:
        height_difference_m = obstacle.record.elevation_m - check_area.der_elevation_m

    profile_elevation_m: float | None = None
    vertical_clearance_m: float | None = None
    is_vertical_penetration: bool | None = None
    if horizontal.is_inside:
        if check_area.der_elevation_m is None:
            vertical_reason = "DER 跑道端缺少海拔高度，垂直剖面无法判定"
        else:
            vertical_assessment = assess_vertical_profile(
                check_area.der_elevation_m,
                obstacle.record.elevation_m,
                horizontal.along_track_m,
                area.parameters,
            )
            profile_elevation_m = vertical_assessment.profile_elevation_m
            vertical_clearance_m = vertical_assessment.clearance_m
            is_vertical_penetration = vertical_assessment.is_penetrating
            vertical_reason = vertical_assessment.reason
    else:
        vertical_reason = "不适用：障碍物未进入水平保护区"

    return ObstacleCheckResult(
        obstacle=obstacle,
        runway_id=area.runway_id,
        der_runway_id=area.der_runway_id,
        scenario_id=area.scenario_id,
        scenario_name=area.scenario_name,
        runway_bearing_deg=_runway_bearing_for_result(area),
        effective_bearing_deg=area.bearing_deg,
        offset_magnetic_bearing_deg=area.offset_magnetic_bearing_deg,
        magnetic_variation_deg=area.magnetic_variation_deg,
        offset_angle_deg=area.offset_angle_deg,
        der_elevation_m=check_area.der_elevation_m,
        is_inside=horizontal.is_inside,
        reason=horizontal.reason,
        along_track_m=horizontal.along_track_m,
        protection_along_track_m=horizontal.protection_along_track_m,
        cross_track_m=horizontal.cross_track_m,
        allowed_half_width_m=horizontal.allowed_half_width_m,
        clearway_length_m=area.clearway_length_m,
        height_difference_m=height_difference_m,
        climb_gradient_percent=area.parameters.climb_gradient_percent,
        profile_elevation_m=profile_elevation_m,
        vertical_clearance_m=vertical_clearance_m,
        is_vertical_penetration=is_vertical_penetration,
        vertical_reason=vertical_reason,
        is_boundary_review=horizontal.is_boundary_review,
        der_source=_area_der_source(area),
        explicit_der_identifier=_area_explicit_der_identifier(area),
        explicit_der_distance_m=_area_explicit_der_distance_m(area),
    )


def _check_point_against_area(
    point: ManualObstaclePoint,
    check_area: _CheckArea,
) -> HorizontalObstacleCheckResult:
    area = check_area.area
    horizontal = _assess_horizontal_position(point.latitude, point.longitude, area)
    return HorizontalObstacleCheckResult(
        point=point,
        runway_id=area.runway_id,
        der_runway_id=area.der_runway_id,
        scenario_id=area.scenario_id,
        scenario_name=area.scenario_name,
        runway_bearing_deg=_runway_bearing_for_result(area),
        effective_bearing_deg=area.bearing_deg,
        der_elevation_m=check_area.der_elevation_m,
        der_elevation_ft=check_area.der_elevation_ft,
        is_inside=horizontal.is_inside,
        reason=horizontal.reason,
        along_track_m=horizontal.along_track_m,
        protection_along_track_m=horizontal.protection_along_track_m,
        cross_track_m=horizontal.cross_track_m,
        allowed_half_width_m=horizontal.allowed_half_width_m,
        clearway_length_m=area.clearway_length_m,
    )


def _check_manual_ft_obstacle_against_area(
    obstacle: ManualFtObstacle,
    check_area: _CheckArea,
) -> ManualFtObstacleCheckResult:
    area = check_area.area
    horizontal = _assess_horizontal_position(obstacle.latitude, obstacle.longitude, area)
    along_track_ft = float(meters_to_feet(horizontal.along_track_m))

    height_difference_ft = None
    if check_area.der_elevation_ft is not None:
        height_difference_ft = obstacle.elevation_ft - check_area.der_elevation_ft

    profile_elevation_ft: float | None = None
    vertical_clearance_ft: float | None = None
    is_vertical_penetration: bool | None = None
    if horizontal.is_inside:
        if check_area.der_elevation_ft is None:
            vertical_reason = "DER 跑道端缺少英尺海拔高度，垂直剖面无法判定"
        else:
            profile_elevation_ft, vertical_clearance_ft, is_vertical_penetration, vertical_reason = (
                _assess_vertical_profile_ft(
                    check_area.der_elevation_ft,
                    obstacle.elevation_ft,
                    horizontal.along_track_m,
                    area.parameters,
                )
            )
    else:
        vertical_reason = "不适用：障碍物未进入水平保护区"

    return ManualFtObstacleCheckResult(
        obstacle=obstacle,
        runway_id=area.runway_id,
        der_runway_id=area.der_runway_id,
        scenario_id=area.scenario_id,
        scenario_name=area.scenario_name,
        runway_bearing_deg=_runway_bearing_for_result(area),
        effective_bearing_deg=area.bearing_deg,
        der_elevation_ft=check_area.der_elevation_ft,
        is_inside=horizontal.is_inside,
        reason=horizontal.reason,
        along_track_m=horizontal.along_track_m,
        along_track_ft=along_track_ft,
        protection_along_track_m=horizontal.protection_along_track_m,
        cross_track_m=horizontal.cross_track_m,
        allowed_half_width_m=horizontal.allowed_half_width_m,
        clearway_length_m=area.clearway_length_m,
        height_difference_ft=height_difference_ft,
        climb_gradient_percent=area.parameters.climb_gradient_percent,
        profile_elevation_ft=profile_elevation_ft,
        vertical_clearance_ft=vertical_clearance_ft,
        is_vertical_penetration=is_vertical_penetration,
        vertical_reason=vertical_reason,
        der_source=_area_der_source(area),
        explicit_der_identifier=_area_explicit_der_identifier(area),
        explicit_der_distance_m=_area_explicit_der_distance_m(area),
    )


def _assess_vertical_profile_ft(
    der_elevation_ft: float,
    obstacle_elevation_ft: float,
    along_track_m: float,
    parameters: PathAreaParameters,
) -> tuple[float, float, bool, str]:
    params = parameters.validate()
    der_elevation = _finite_number(der_elevation_ft, "DER 跑道端海拔（ft）")
    obstacle_elevation = _finite_number(obstacle_elevation_ft, "障碍物海拔高度（ft）")
    distance_m = _non_negative_finite(along_track_m, "沿中心线距离")
    distance_ft = float(meters_to_feet(distance_m))
    margin_ft = float(meters_to_feet(params.vertical_clearance_margin_m))

    profile_elevation_ft = der_elevation + distance_ft * (params.climb_gradient_percent / 100.0)
    clearance_ft = profile_elevation_ft - obstacle_elevation
    is_penetrating = clearance_ft <= margin_ft + float(meters_to_feet(BOUNDARY_TOLERANCE_M))

    if is_penetrating:
        shortfall_ft = margin_ft - clearance_ft
        reason = (
            f"达到或高于 {params.climb_gradient_percent:.3f}% 剖面，"
            f"净空不足 {shortfall_ft:.2f} ft"
        )
    else:
        reason = (
            f"满足 {params.climb_gradient_percent:.3f}% 剖面，"
            f"净空余量 {clearance_ft:.2f} ft"
        )
    return profile_elevation_ft, clearance_ft, is_penetrating, reason


def _assess_horizontal_position(
    latitude: float,
    longitude: float,
    area: ProtectionArea,
    *,
    boundary_inclusion_margin_m: float = 0.0,
) -> _HorizontalAreaAssessment:
    if isinstance(area, EosidRouteArea):
        projection = assess_point_against_eosid_area(latitude, longitude, area)
        return _HorizontalAreaAssessment(
            is_inside=projection.is_inside,
            reason=projection.reason,
            along_track_m=projection.along_track_m,
            protection_along_track_m=projection.protection_along_track_m,
            cross_track_m=projection.cross_track_m,
            allowed_half_width_m=projection.allowed_half_width_m,
        )

    projection = project_point_to_track(
        area.runway_start,
        area.bearing_deg,
        GeoPoint(latitude, longitude),
    )
    protection_along_track_m = projection.along_track_m
    along_track_m = protection_along_track_m + area.clearway_length_m
    allowed_half_width_m: float | None = None
    is_boundary_review = False
    boundary_margin = max(0.0, float(boundary_inclusion_margin_m))

    if along_track_m < -BOUNDARY_TOLERANCE_M:
        is_inside = False
        reason = "位于 DER 后方"
    elif protection_along_track_m < -BOUNDARY_TOLERANCE_M:
        is_inside = False
        reason = "位于净空道内/保护区起点前"
    elif protection_along_track_m > area.parameters.length_m + BOUNDARY_TOLERANCE_M:
        is_inside = False
        reason = "超过保护区长度"
    else:
        protection_along_track_m = max(
            0.0,
            min(area.parameters.length_m, protection_along_track_m),
        )
        along_track_m = protection_along_track_m + area.clearway_length_m
        allowed_half_width_m = half_width_at(protection_along_track_m, area.parameters)
        if abs(projection.cross_track_m) <= allowed_half_width_m + BOUNDARY_TOLERANCE_M:
            is_inside = True
            reason = "在保护区内"
        elif (
            boundary_margin > 0.0
            and abs(projection.cross_track_m)
            <= allowed_half_width_m + boundary_margin + BOUNDARY_TOLERANCE_M
        ):
            is_inside = True
            is_boundary_review = True
            outside_distance_m = abs(projection.cross_track_m) - allowed_half_width_m
            reason = f"边界外30m，需人工复核（超出边线 {outside_distance_m:.2f} m）"
        else:
            is_inside = False
            reason = "横向距离超过该处保护区半宽"

    return _HorizontalAreaAssessment(
        is_inside=is_inside,
        reason=reason,
        along_track_m=along_track_m,
        protection_along_track_m=protection_along_track_m,
        cross_track_m=projection.cross_track_m,
        allowed_half_width_m=allowed_half_width_m,
        is_boundary_review=is_boundary_review,
    )


def _finite_number(value: float, label: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}不是有效数字") from exc
    if not math.isfinite(number):
        raise ValueError(f"{label}不是有效数字")
    return number


def _non_negative_finite(value: float, label: str) -> float:
    number = _finite_number(value, label)
    if number < 0.0:
        raise ValueError(f"{label}不能小于 0")
    return number


def _normalize_offset_map(offsets: Mapping[str, float] | None) -> dict[str, float]:
    if not offsets:
        return {}
    return {
        normalize_runway_id(runway_id): float(offset_magnetic_bearing)
        for runway_id, offset_magnetic_bearing in offsets.items()
    }


def _normalize_clearway_map(clearways: Mapping[str, float] | None) -> dict[str, float]:
    if not clearways:
        return {}
    return {
        normalize_runway_id(runway_id): validate_clearway_length(clearway_length_m)
        for runway_id, clearway_length_m in clearways.items()
    }


def _normalize_der_elevation_ft_map(elevations: Mapping[str, float] | None) -> dict[str, float]:
    if not elevations:
        return {}
    return {
        normalize_runway_id(runway_id): _finite_number(elevation_ft, "DER 跑道端海拔（ft）")
        for runway_id, elevation_ft in elevations.items()
    }


def _normalize_runway_magnetic_bearing_map(bearings: Mapping[str, float] | None) -> dict[str, float]:
    if not bearings:
        return {}
    return {
        normalize_runway_id(runway_id): validate_bearing_input(
            float(runway_magnetic_bearing),
            "跑道磁方位",
        )
        for runway_id, runway_magnetic_bearing in bearings.items()
    }


def _normalize_runway_offset_mode_map(modes: Mapping[str, str] | None) -> dict[str, str]:
    if not modes:
        return {}
    return {
        normalize_runway_id(runway_id): _validate_offset_output_mode(mode)
        for runway_id, mode in modes.items()
    }


def _runway_ids_to_check(parser, airport: AirportRecord, runway_ids: Sequence[str] | None) -> list[str]:
    if runway_ids is None:
        return _unique_in_order([
            *(runway.runway_id for runway in parser.get_runways(airport.icao)),
            *parser.diagnostic_index().expected_runway_ids(airport.icao),
        ])

    normalized: list[str] = []
    seen: set[str] = set()
    for runway_id in runway_ids:
        value = normalize_runway_id(runway_id)
        if value not in seen:
            normalized.append(value)
            seen.add(value)
    if not normalized:
        raise ValueError("请至少选择一条需要校核的跑道")
    return normalized


def _airport_navigation_diagnostics(parser, airport_icao, runway_ids):
    dependencies = None
    if runway_ids is not None:
        selected = {normalize_runway_id(runway) for runway in runway_ids}
        dependencies = selected | {opposite_runway_id(runway) for runway in selected}
    result = []
    diagnostics = list(dict.fromkeys([
        *parser.diagnostic_index().diagnostics,
        *(diagnostic_from_issue(issue) for issue in parser.parse_issues()),
    ]))
    for issue in diagnostics:
        if issue.airport_icao != airport_icao:
            try:
                normalize_airport_icao(issue.airport_icao)
            except ValueError:
                pass  # An unidentifiable airport cannot exclude this dependency.
            else:
                continue
        if dependencies is not None and issue.runway_id:
            try:
                if normalize_runway_id(issue.runway_id) not in dependencies:
                    continue
            except ValueError:
                pass
        result.append(issue)
    return result


def _unresolved_context_diagnostics(parser, airport_icao, runway_id, context):
    """Successful fallback geometry cannot erase damaged required source rows."""
    result = []
    uses_explicit_der = bool(
        context.der_runway.threshold_displacement_m
        and context.der_runway.threshold_displacement_m > 0
    )
    for issue in _airport_navigation_diagnostics(parser, airport_icao, [runway_id]):
        if issue.is_explicit_der:
            if not uses_explicit_der:
                continue
            try:
                if normalize_runway_id(issue.runway_id) != normalize_runway_id(runway_id):
                    continue
            except ValueError:
                pass
            result.append(issue)
        elif issue.airport_icao == airport_icao:
            if issue.runway_id:
                try:
                    normalize_runway_id(issue.runway_id)
                except ValueError:
                    continue  # Already reported once before building contexts.
            if not parser.diagnostic_is_resolved(issue):
                result.append(issue)
    return result


def _effective_magnetic_variation(
    airport_magnetic_variation: float | None,
    override: float | None,
) -> float | None:
    if override is None:
        return airport_magnetic_variation
    return _finite_number(override, "机场磁差")


def _validate_offset_output_mode(mode: str) -> str:
    if mode not in OFFSET_OUTPUT_MODES:
        raise ValueError(f"偏置输出模式不正确: {mode}")
    return mode


def _check_areas_for_context(
    context,
    parameters: PathAreaParameters,
    magnetic_variation: float | None,
    offset_magnetic_bearing: float | None,
    offset_output_mode: str,
    clearway_length_m: float,
    der_elevation_override_ft: float | None = None,
    runway_true_bearing_override: float | None = None,
) -> list[_CheckArea]:
    areas: list[_CheckArea] = []
    if runway_true_bearing_override is not None:
        context = replace(
            context,
            departure_runway=replace(
                context.departure_runway,
                bearing=runway_true_bearing_override,
            ),
        )
    der_elevation_ft = (
        der_elevation_override_ft
        if der_elevation_override_ft is not None
        else context.der_runway.elevation_ft
    )
    der_elevation_m = (
        float(feet_to_meters(der_elevation_ft))
        if der_elevation_ft is not None
        else context.der_runway.elevation_m
    )
    include_original = (
        offset_magnetic_bearing is None
        or offset_output_mode in {OFFSET_OUTPUT_ORIGINAL_ONLY, OFFSET_OUTPUT_ORIGINAL_AND_OFFSET}
    )
    if include_original:
        areas.append(
            _CheckArea(
                area=build_departure_path_area(
                    context,
                    parameters,
                    clearway_length_m=clearway_length_m,
                    scenario_id="original",
                    scenario_name="原始",
                ),
                der_elevation_m=der_elevation_m,
                der_elevation_ft=der_elevation_ft,
            )
        )
    include_offset = (
        offset_magnetic_bearing is not None
        and offset_output_mode in {OFFSET_OUTPUT_OFFSET_ONLY, OFFSET_OUTPUT_ORIGINAL_AND_OFFSET}
    )
    if include_offset:
        areas.append(
            _CheckArea(
                area=build_departure_path_area(
                    context,
                    parameters,
                    offset_magnetic_bearing_deg=offset_magnetic_bearing,
                    magnetic_variation_deg=magnetic_variation,
                    clearway_length_m=clearway_length_m,
                    scenario_id="offset",
                    scenario_name="偏置",
                ),
                der_elevation_m=der_elevation_m,
                der_elevation_ft=der_elevation_ft,
            )
        )
    return areas


def _area_start_is_within_radius(
    area: ProtectionArea,
    obstacle,
    radius_m: float,
) -> bool:
    return (
        haversine_m(
            obstacle.latitude,
            obstacle.longitude,
            area.runway_start.lat,
            area.runway_start.lon,
        )
        <= radius_m
    )


def _unique_in_order(values) -> list[str]:
    seen: set[str] = set()
    unique: list[str] = []
    for value in values:
        if value not in seen:
            unique.append(value)
            seen.add(value)
    return unique


def _unique_warnings(values) -> list[EosidWarning]:
    seen: set[tuple[str, str, str, str]] = set()
    result: list[EosidWarning] = []
    for warning in values:
        key = (warning.route_name, warning.airport_icao, warning.runway_id, warning.message)
        if key not in seen:
            seen.add(key)
            result.append(warning)
    return result


def _raise_if_cancelled(cancel_check) -> None:
    if cancel_check is not None and cancel_check():
        raise InterruptedError("操作已取消")


def _report_progress(callback, value: int, text: str) -> None:
    if callback is not None:
        callback(max(0, min(100, int(value))), text)


def _normalize_nearby_search_databases(
    databases: Sequence[NearbySearchDatabase],
) -> list[NearbySearchDatabase]:
    """Validate sources and preserve their caller-supplied priority order."""
    sources: list[NearbySearchDatabase] = []
    seen_paths: set[Path] = set()
    for database in databases:
        path = Path(database.path).resolve()
        if path in seen_paths:
            continue
        seen_paths.add(path)
        sources.append(
            NearbySearchDatabase(
                path=path,
                display_name=database.display_name or path.name,
                database_id=database.database_id,
            )
        )
    if not sources:
        raise ValueError("请先导入至少一个可用导航数据库")
    return sources


def _source_runway_issues(successful) -> list[RunwaySearchIssue]:
    return list(dict.fromkeys(
        replace(
            issue,
            source_database_name=source.display_name,
            source_database_id=source.database_id,
        )
        for source, result in successful for issue in result.runway_issues
    ))


def retain_screening_diagnostics(
    final: NearbyAirportManualFtSearchResult,
    screening: NearbyAirportHorizontalSearchResult,
) -> NearbyAirportManualFtSearchResult:
    """A height-only recalculation cannot resolve omissions in its screening."""
    return replace(
        final,
        database_warnings=list(dict.fromkeys([*screening.database_warnings, *final.database_warnings])),
        runway_issues=list(dict.fromkeys([*screening.runway_issues, *final.runway_issues])),
        eosid_warnings=list(dict.fromkeys([*screening.eosid_warnings, *final.eosid_warnings])),
    )


def _nearby_match_key(airport_icao: str, runway_id: str, scenario_id: str) -> tuple[str, str, str]:
    return (
        normalize_airport_icao(airport_icao),
        normalize_runway_id(runway_id),
        str(scenario_id),
    )


def _sources_for_screening_result(
    databases: Sequence[NearbySearchDatabase],
    result: NearbyAirportHorizontalSearchResult,
) -> list[NearbySearchDatabase]:
    """Return the exact successful source set used by an earlier horizontal pass."""
    wanted_ids = set(result.searched_database_ids)
    wanted_names = set(result.searched_database_names)
    sources = [
        source
        for source in databases
        if source.database_id in wanted_ids or source.display_name in wanted_names
    ]
    return sources or list(databases[:1])
