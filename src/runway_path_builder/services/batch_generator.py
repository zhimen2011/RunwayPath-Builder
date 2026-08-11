"""Batch generation service for airport runway path areas."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from runway_path_builder.exporters.kml_exporter import (
    export_combined_path_areas_kml,
    export_path_area_kml,
)
from runway_path_builder.exporters.output_transaction import write_output_group
from runway_path_builder.parsers.nav_database import create_nav_parser
from runway_path_builder.services.runway_path_area import (
    PathAreaParameters,
    RunwayPathArea,
    build_departure_path_area,
    validate_clearway_length,
)
from runway_path_builder.utils.validation import normalize_airport_icao, normalize_runway_id


@dataclass(frozen=True)
class RunwayGenerationResult:
    """Generation result for one departure runway."""

    runway_id: str
    der_runway_id: str | None = None
    output_path: Path | None = None
    area: RunwayPathArea | None = None
    error: str | None = None

    @property
    def success(self) -> bool:
        return self.error is None and self.area is not None


@dataclass(frozen=True)
class AirportGenerationResult:
    """Batch generation result for one airport."""

    airport_icao: str
    output_dir: Path
    runway_results: list[RunwayGenerationResult]
    combined_output_path: Path | None = None

    @property
    def generated(self) -> list[RunwayGenerationResult]:
        return [result for result in self.runway_results if result.success]

    @property
    def skipped(self) -> list[RunwayGenerationResult]:
        return [result for result in self.runway_results if not result.success]


def generate_airport_runway_path_areas(
    nav_db_path: str | Path,
    airport_icao: str,
    output_dir: str | Path,
    parameters: PathAreaParameters | None = None,
    include_combined: bool = True,
    offset_magnetic_bearings: Mapping[str, float] | None = None,
    clearway_lengths_m: Mapping[str, float] | None = None,
    confirm_callback=None,
) -> AirportGenerationResult:
    """Generate KML files for every runway end at an airport."""
    return generate_selected_runway_path_areas(
        nav_db_path,
        airport_icao,
        None,
        output_dir,
        parameters,
        include_individual=True,
        include_combined=include_combined,
        offset_magnetic_bearings=offset_magnetic_bearings,
        clearway_lengths_m=clearway_lengths_m,
        confirm_callback=confirm_callback,
    )


def generate_selected_runway_path_areas(
    nav_db_path: str | Path,
    airport_icao: str,
    runway_ids: list[str] | None,
    output_dir: str | Path,
    parameters: PathAreaParameters | None = None,
    *,
    include_individual: bool = True,
    include_combined: bool = True,
    offset_magnetic_bearings: Mapping[str, float] | None = None,
    clearway_lengths_m: Mapping[str, float] | None = None,
    confirm_callback=None,
) -> AirportGenerationResult:
    """Generate individual and/or combined KML files for selected runway ends."""
    normalized_icao = normalize_airport_icao(airport_icao)
    params = (parameters or PathAreaParameters()).validate()
    selected_ids = None
    if runway_ids is not None:
        selected_ids = [normalize_runway_id(runway_id) for runway_id in runway_ids]
        if not selected_ids:
            raise ValueError("请至少选择一条跑道")
    if not include_individual and not include_combined:
        raise ValueError("至少需要选择一种 KML 输出方式")
    offset_map = _normalize_offset_map(offset_magnetic_bearings)
    clearway_map = _normalize_clearway_map(clearway_lengths_m)
    target_dir = _airport_output_dir(Path(output_dir), normalized_icao)
    target_dir.mkdir(parents=True, exist_ok=True)

    runway_results: list[RunwayGenerationResult] = []
    with create_nav_parser(nav_db_path) as parser:
        airport = parser.get_airport(normalized_icao)
        all_runways = parser.get_runways(normalized_icao)
        if selected_ids is None:
            runways = all_runways
        else:
            runway_by_id = {runway.runway_id: runway for runway in all_runways}
            runways = []
            for runway_id in selected_ids:
                runway = runway_by_id.get(runway_id)
                if runway is None:
                    runway_results.append(
                        RunwayGenerationResult(
                            runway_id=runway_id,
                            error=f"{normalized_icao} 未找到跑道 {runway_id}",
                        )
                    )
                else:
                    runways.append(runway)
        for runway in runways:
            try:
                context = parser.get_departure_runway_context(normalized_icao, runway.runway_id)
                area = build_departure_path_area(
                    context,
                    params,
                    offset_magnetic_bearing_deg=offset_map.get(runway.runway_id),
                    magnetic_variation_deg=airport.magnetic_variation,
                    clearway_length_m=clearway_map.get(runway.runway_id, 0.0),
                )
                output_path = None
                if include_individual:
                    output_path = target_dir / f"{normalized_icao}_RWY{runway.runway_id}_path_area_{_length_label(params.length_m)}.kml"
                runway_results.append(
                    RunwayGenerationResult(
                        runway_id=runway.runway_id,
                        der_runway_id=context.der_runway.runway_id,
                        output_path=output_path,
                        area=area,
                    )
                )
            except (LookupError, ValueError) as exc:
                runway_results.append(
                    RunwayGenerationResult(
                        runway_id=runway.runway_id,
                        error=str(exc),
                    )
                )

    generated_areas = [result.area for result in runway_results if result.area is not None]
    combined_path: Path | None = None
    if include_combined and generated_areas:
        combined_label = "selected_runways" if selected_ids is not None else "all_runways"
        combined_path = target_dir / f"{normalized_icao}_{combined_label}_path_area_{_length_label(params.length_m)}.kml"
    outputs = [
        (result.output_path, lambda path, area=result.area: export_path_area_kml(area, path))
        for result in runway_results
        if result.output_path is not None and result.area is not None
    ]
    if combined_path is not None:
        outputs.append(
            (
                combined_path,
                lambda path: export_combined_path_areas_kml(
                    generated_areas,
                    path,
                    f"{normalized_icao} All Runways Takeoff Path Areas {_length_label(params.length_m)}",
                ),
            )
        )
    output_paths = [path for path, _writer in outputs]
    if output_paths and confirm_callback is not None and not confirm_callback(output_paths):
        raise InterruptedError("已取消 KML 生成")
    write_output_group(outputs)

    return AirportGenerationResult(
        airport_icao=normalized_icao,
        output_dir=target_dir,
        runway_results=runway_results,
        combined_output_path=combined_path,
    )


def _length_label(length_m: float) -> str:
    kilometer_count = round(length_m / 1000.0)
    if math.isclose(length_m, kilometer_count * 1000.0, rel_tol=0.0, abs_tol=1e-6):
        return f"{kilometer_count}km"
    return f"{int(length_m)}m"


def _airport_output_dir(base_output_dir: Path, airport_icao: str) -> Path:
    if base_output_dir.name.upper() == airport_icao:
        return base_output_dir
    return base_output_dir / airport_icao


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
