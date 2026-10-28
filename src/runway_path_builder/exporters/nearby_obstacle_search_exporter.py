"""Exporters for automatic nearby-airport obstacle location results."""

from __future__ import annotations

from pathlib import Path
from xml.sax.saxutils import escape

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from runway_path_builder.exporters.kml_exporter import (
    build_eosid_route_area_folder_kml,
    build_path_area_folder_kml,
)
from runway_path_builder.services.eosid_route_area import EosidRouteArea
from runway_path_builder.services.obstacle_check import (
    ManualReferencePolarFtBatchResult,
    ManualRunwayPolarFtBatchResult,
    NearbyAirportManualFtSearchResult,
    NearbyAirportObstacleSearchResult,
)


HEADER_FILL = PatternFill(fill_type="solid", fgColor="DDEBF7")
MATCH_FILL = PatternFill(fill_type="solid", fgColor="E2F0D9")
REVIEW_FILL = PatternFill(fill_type="solid", fgColor="FCE5CD")
MANUAL_FT_REVIEW_NOTE = "跑道末端位置及高度使用导航数据库数据，且未考虑净空道或停止道，需进行人工复核，并请以航图数据为准。"


def export_nearby_obstacle_search_xlsx(
    result: NearbyAirportObstacleSearchResult,
    output_path: str | Path,
) -> Path:
    """Write a compact workbook containing nearby runway path-area hits."""
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    summary_sheet = workbook.active
    summary_sheet.title = "定位摘要"
    matches_sheet = workbook.create_sheet("命中航径区")
    reviews_sheet = workbook.create_sheet("人工复核")

    _write_summary(summary_sheet, result)
    _write_matches(matches_sheet, result)
    _write_manual_reviews(reviews_sheet, result)
    _write_search_diagnostics(workbook, result)
    workbook.save(output)
    workbook.close()
    return output


def export_nearby_obstacle_search_kml(
    result: NearbyAirportObstacleSearchResult,
    output_path: str | Path,
) -> Path:
    """Write one KML with the obstacle and nearby hit protection areas."""
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    obstacle = result.obstacle
    title = f"Nearby Runway Search - {obstacle.record.name or obstacle.record.identifier or 'Manual Obstacle'}"
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<kml xmlns="http://www.opengis.net/kml/2.2">',
        "  <Document>",
        f"    <name>{escape(title)}</name>",
        '    <Style id="manualObstacleIntrusion">',
        '      <IconStyle><color>ff0000ff</color><scale>1.2</scale></IconStyle>',
        '      <LabelStyle><scale>0.9</scale></LabelStyle>',
        "    </Style>",
        '    <Style id="manualObstacleOutside">',
        '      <IconStyle><color>ff888888</color><scale>0.9</scale></IconStyle>',
        '      <LabelStyle><scale>0.7</scale></LabelStyle>',
        "    </Style>",
        '    <Style id="manualObstacleReview">',
        '      <IconStyle><color>ff008cff</color><scale>1.1</scale></IconStyle>',
        '      <LabelStyle><scale>0.8</scale></LabelStyle>',
        "    </Style>",
        _manual_obstacle_placemark(result),
    ]
    seen_areas: set[tuple[str, str, str]] = set()
    for match in result.matches:
        key = (match.airport_icao, match.check.runway_id, match.check.scenario_id)
        if key not in seen_areas:
            lines.append(
                _build_area_folder(match, f"{match.airport_icao} RWY {match.check.runway_id}")
            )
            seen_areas.add(key)
    for review in result.manual_reviews:
        key = (review.airport_icao, review.check.runway_id, review.check.scenario_id)
        if key not in seen_areas:
            lines.append(
                _build_area_folder(
                    review,
                    f"{review.airport_icao} RWY {review.check.runway_id} - Manual Review",
                )
            )
            seen_areas.add(key)
    lines.extend(["  </Document>", "</kml>", ""])
    output.write_text("\n".join(lines), encoding="utf-8")
    return output


def export_manual_ft_obstacle_search_xlsx(
    result: NearbyAirportManualFtSearchResult,
    output_path: str | Path,
) -> Path:
    """Write a workbook for manual-coordinate checks assessed in feet."""
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    summary_sheet = workbook.active
    summary_sheet.title = "定位摘要"
    matches_sheet = workbook.create_sheet("命中航径区")
    reviews_sheet = workbook.create_sheet("人工复核")

    _write_ft_summary(summary_sheet, result)
    _write_ft_check_rows(matches_sheet, result.matches, result, "未找到航径区命中", MATCH_FILL)
    _write_ft_check_rows(reviews_sheet, result.manual_reviews, result, "无须人工复核", REVIEW_FILL)
    _write_search_diagnostics(workbook, result)
    workbook.save(output)
    workbook.close()
    return output


def export_manual_ft_obstacle_search_kml(
    result: NearbyAirportManualFtSearchResult,
    output_path: str | Path,
) -> Path:
    """Write one KML for a manual-coordinate check using feet for height text."""
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    obstacle = result.obstacle
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<kml xmlns="http://www.opengis.net/kml/2.2">',
        "  <Document>",
        "    <name>Manual Coordinate Runway Obstacle Check</name>",
        '    <Style id="manualObstacleIntrusion">',
        '      <IconStyle><color>ff0000ff</color><scale>1.2</scale></IconStyle>',
        '      <LabelStyle><scale>0.9</scale></LabelStyle>',
        "    </Style>",
        '    <Style id="manualObstacleOutside">',
        '      <IconStyle><color>ff888888</color><scale>0.9</scale></IconStyle>',
        '      <LabelStyle><scale>0.7</scale></LabelStyle>',
        "    </Style>",
        '    <Style id="manualObstacleReview">',
        '      <IconStyle><color>ff008cff</color><scale>1.1</scale></IconStyle>',
        '      <LabelStyle><scale>0.8</scale></LabelStyle>',
        "    </Style>",
        _manual_ft_obstacle_placemark(result),
    ]
    seen_areas: set[tuple[str, str, str]] = set()
    for match in [*result.matches, *result.manual_reviews]:
        key = (match.airport_icao, match.check.runway_id, match.check.scenario_id)
        if key not in seen_areas:
            lines.append(
                _build_area_folder(match, f"{match.airport_icao} RWY {match.check.runway_id}")
            )
            seen_areas.add(key)
    lines.extend(["  </Document>", "</kml>", ""])
    output.write_text("\n".join(lines), encoding="utf-8")
    return output


def export_manual_runway_polar_ft_obstacle_search_xlsx(
    result: ManualRunwayPolarFtBatchResult,
    output_path: str | Path,
) -> Path:
    """Write a workbook for runway-threshold polar manual obstacle checks."""
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    summary_sheet = workbook.active
    summary_sheet.title = "定位摘要"
    points_sheet = workbook.create_sheet("反算点")
    matches_sheet = workbook.create_sheet("命中航径区")
    reviews_sheet = workbook.create_sheet("人工复核")

    _write_runway_polar_summary(summary_sheet, result)
    _write_runway_polar_points(points_sheet, result)
    _write_runway_polar_ft_rows(matches_sheet, result, include_reviews=False)
    _write_runway_polar_ft_rows(reviews_sheet, result, include_reviews=True)
    _write_search_diagnostics(workbook, result)
    workbook.save(output)
    workbook.close()
    return output


def export_manual_runway_polar_ft_obstacle_search_kml(
    result: ManualRunwayPolarFtBatchResult,
    output_path: str | Path,
) -> Path:
    """Write one KML for runway-threshold polar manual obstacle checks."""
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<kml xmlns="http://www.opengis.net/kml/2.2">',
        "  <Document>",
        "    <name>Runway Threshold Polar Obstacle Check</name>",
        '    <Style id="manualObstacleIntrusion">',
        '      <IconStyle><color>ff0000ff</color><scale>1.2</scale></IconStyle>',
        '      <LabelStyle><scale>0.9</scale></LabelStyle>',
        "    </Style>",
        '    <Style id="manualObstacleOutside">',
        '      <IconStyle><color>ff888888</color><scale>0.9</scale></IconStyle>',
        '      <LabelStyle><scale>0.7</scale></LabelStyle>',
        "    </Style>",
        '    <Style id="manualObstacleReview">',
        '      <IconStyle><color>ff008cff</color><scale>1.1</scale></IconStyle>',
        '      <LabelStyle><scale>0.8</scale></LabelStyle>',
        "    </Style>",
    ]
    for point_result in result.point_results:
        lines.append(_manual_runway_polar_ft_placemark(point_result))

    seen_areas: set[tuple[str, str, str]] = set()
    for point_result in result.point_results:
        for match in [*point_result.search_result.matches, *point_result.search_result.manual_reviews]:
            key = (match.airport_icao, match.check.runway_id, match.check.scenario_id)
            if key not in seen_areas:
                lines.append(
                    _build_area_folder(match, f"{match.airport_icao} RWY {match.check.runway_id}")
                )
                seen_areas.add(key)
    lines.extend(["  </Document>", "</kml>", ""])
    output.write_text("\n".join(lines), encoding="utf-8")
    return output


def export_manual_reference_polar_ft_obstacle_search_xlsx(
    result: ManualReferencePolarFtBatchResult,
    output_path: str | Path,
) -> Path:
    """Write a workbook for reference-point polar manual obstacle checks."""
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    summary_sheet = workbook.active
    summary_sheet.title = "定位摘要"
    points_sheet = workbook.create_sheet("反算点")
    matches_sheet = workbook.create_sheet("命中航径区")
    reviews_sheet = workbook.create_sheet("人工复核")

    _write_reference_polar_summary(summary_sheet, result)
    _write_reference_polar_points(points_sheet, result)
    _write_reference_polar_ft_rows(matches_sheet, result, include_reviews=False)
    _write_reference_polar_ft_rows(reviews_sheet, result, include_reviews=True)
    _write_search_diagnostics(workbook, result)
    workbook.save(output)
    workbook.close()
    return output


def export_manual_reference_polar_ft_obstacle_search_kml(
    result: ManualReferencePolarFtBatchResult,
    output_path: str | Path,
) -> Path:
    """Write one KML for reference-point polar manual obstacle checks."""
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<kml xmlns="http://www.opengis.net/kml/2.2">',
        "  <Document>",
        "    <name>Reference Point Polar Obstacle Check</name>",
        '    <Style id="manualObstacleIntrusion">',
        '      <IconStyle><color>ff0000ff</color><scale>1.2</scale></IconStyle>',
        '      <LabelStyle><scale>0.9</scale></LabelStyle>',
        "    </Style>",
        '    <Style id="manualObstacleOutside">',
        '      <IconStyle><color>ff888888</color><scale>0.9</scale></IconStyle>',
        '      <LabelStyle><scale>0.7</scale></LabelStyle>',
        "    </Style>",
        '    <Style id="manualObstacleReview">',
        '      <IconStyle><color>ff008cff</color><scale>1.1</scale></IconStyle>',
        '      <LabelStyle><scale>0.8</scale></LabelStyle>',
        "    </Style>",
    ]
    for point_result in result.point_results:
        lines.append(_manual_reference_polar_ft_placemark(point_result))

    seen_areas: set[tuple[str, str, str]] = set()
    for point_result in result.point_results:
        for match in [*point_result.search_result.matches, *point_result.search_result.manual_reviews]:
            key = (match.airport_icao, match.check.runway_id, match.check.scenario_id)
            if key not in seen_areas:
                lines.append(
                    _build_area_folder(match, f"{match.airport_icao} RWY {match.check.runway_id}")
                )
                seen_areas.add(key)
    lines.extend(["  </Document>", "</kml>", ""])
    output.write_text("\n".join(lines), encoding="utf-8")
    return output


def _write_summary(sheet, result: NearbyAirportObstacleSearchResult) -> None:
    obstacle = result.obstacle
    rows = [
        ("项目", "数值"),
        ("障碍物名称", obstacle.record.name or obstacle.record.identifier or "手工障碍物"),
        ("障碍物纬度（WGS84）", round(obstacle.latitude, 8)),
        ("障碍物经度（WGS84）", round(obstacle.longitude, 8)),
        ("障碍物海拔高度（m）", obstacle.record.elevation_m),
        ("候选跑道端点搜索半径（m）", round(result.candidate_radius_m, 2)),
        ("候选机场数", len(result.candidate_airport_icaos)),
        ("命中航径区数", len(result.matches)),
        ("需人工复核航径区数", len(result.manual_reviews)),
        ("定位结论", result.search_status),
        *((("未完成校核", "；".join(result.search_warnings)),) if not result.search_complete else ()),
    ]
    for row in rows:
        sheet.append(row)
    _style_sheet(sheet)


def _build_area_folder(match, folder_name: str) -> str:
    if isinstance(match.area, EosidRouteArea):
        return build_eosid_route_area_folder_kml(
            match.area,
            f"{folder_name} {match.check.scenario_name}",
        )
    return build_path_area_folder_kml(match.area, folder_name)


def _write_ft_summary(sheet, result: NearbyAirportManualFtSearchResult) -> None:
    for row in _manual_ft_summary_rows(result):
        sheet.append(row)
    _style_sheet(sheet)


def _write_matches(sheet, result: NearbyAirportObstacleSearchResult) -> None:
    _write_check_rows(
        sheet,
        result.matches,
        result,
        "未找到航径区命中",
        MATCH_FILL,
    )


def _write_manual_reviews(sheet, result: NearbyAirportObstacleSearchResult) -> None:
    _write_check_rows(
        sheet,
        result.manual_reviews,
        result,
        "无须人工复核",
        REVIEW_FILL,
    )


def _write_check_rows(sheet, checks, result, empty_message: str, fill: PatternFill) -> None:
    headers = [
        "机场 ICAO",
        "跑道",
        "跑道末端",
        "航径区场景",
        "跑道真方位（度）",
        "有效离场真方位（度）",
        "障碍物纬度（WGS84）",
        "障碍物经度（WGS84）",
        "水平判定",
        "距跑道末端（m）",
        "距跑道中心线（m）",
        "相对侧",
        "该处允许半宽（m）",
        "相对跑道末端高差（m）",
        "相对跑道末端高差（ft，向上取整）",
        "爬升坡度（%）",
        "剖面允许海拔（m）",
        "净空余量（m）",
        "垂直判定",
        "最终判定",
        "导航数据库",
    ]
    sheet.append(headers)
    if not checks:
        _append_named_row(
            sheet,
            headers,
            {
                "障碍物纬度（WGS84）": result.obstacle.latitude,
                "障碍物经度（WGS84）": result.obstacle.longitude,
                "最终判定": empty_message if result.search_complete else result.search_status,
            },
        )
    for match in checks:
        check = match.check
        sheet.append(
            [
                match.airport_icao,
                check.runway_id,
                _manual_runway_end_label(check),
                check.scenario_name,
                round(check.runway_bearing_deg, 3),
                round(check.effective_bearing_deg, 3),
                round(check.obstacle.latitude, 8),
                round(check.obstacle.longitude, 8),
                check.horizontal_status,
                round(check.along_track_m, 2),
                round(check.cross_track_distance_m, 2),
                check.side,
                round(check.allowed_half_width_m or 0.0, 2),
                _optional_round(check.height_difference_m, 2),
                check.height_difference_ft if check.height_difference_ft is not None else "",
                round(check.climb_gradient_percent, 3),
                _optional_round(check.profile_elevation_m, 2),
                _optional_round(check.vertical_clearance_m, 2),
                check.vertical_status,
                check.final_status,
                getattr(match, "source_database_name", "") or "当前导航库",
            ]
        )
        for cell in sheet[sheet.max_row]:
            cell.fill = fill
    _style_sheet(sheet)


def _write_ft_check_rows(sheet, checks, result, empty_message: str, fill: PatternFill) -> None:
    headers = [
        "机场 ICAO",
        "跑道",
        "跑道末端",
        "航径区场景",
        "跑道真方位（度）",
        "有效离场真方位（度）",
        "障碍物纬度（WGS84）",
        "障碍物经度（WGS84）",
        "水平判定",
        "距跑道末端（m）",
        "距跑道末端（ft）",
        "距跑道中心线（m）",
        "相对侧",
        "该处允许半宽（m）",
        "跑道末端海拔（ft）",
        "障碍物海拔高度（ft）",
        "相对跑道末端高差（ft）",
        "爬升坡度（%）",
        "剖面允许海拔（ft）",
        "净空余量（ft）",
        "垂直判定",
        "最终判定",
        "导航数据库",
    ]
    sheet.append(headers)
    if not checks:
        _append_named_row(
            sheet,
            headers,
            {
                "障碍物纬度（WGS84）": result.obstacle.latitude,
                "障碍物经度（WGS84）": result.obstacle.longitude,
                "最终判定": empty_message if result.search_complete else result.search_status,
            },
        )
    for match in checks:
        check = match.check
        sheet.append(
            [
                match.airport_icao,
                check.runway_id,
                _manual_runway_end_label(check),
                check.scenario_name,
                round(check.runway_bearing_deg, 3),
                round(check.effective_bearing_deg, 3),
                round(check.obstacle.latitude, 8),
                round(check.obstacle.longitude, 8),
                check.horizontal_status,
                round(check.along_track_m, 2),
                round(check.along_track_ft, 2),
                round(check.cross_track_distance_m, 2),
                check.side,
                round(check.allowed_half_width_m or 0.0, 2),
                _optional_round(check.der_elevation_ft, 2),
                round(check.obstacle.elevation_ft, 2),
                _optional_round(check.height_difference_ft, 2),
                round(check.climb_gradient_percent, 3),
                _optional_round(check.profile_elevation_ft, 2),
                _optional_round(check.vertical_clearance_ft, 2),
                check.vertical_status,
                check.final_status,
                getattr(match, "source_database_name", "") or "当前导航库",
            ]
        )
        for cell in sheet[sheet.max_row]:
            cell.fill = fill
    _style_sheet(sheet)


def _write_runway_polar_summary(sheet, result: ManualRunwayPolarFtBatchResult) -> None:
    rows = [
        ("项目", "数值"),
        ("来源机场", result.source_airport_icao),
        ("来源跑道入口", f"RWY{result.source_runway_id} THR"),
        ("反算点数量", len(result.point_results)),
        ("候选机场数", len(result.candidate_airport_icaos)),
        ("命中航径区数", len(result.matches)),
        ("人工复核数", len(result.manual_reviews)),
        ("障碍物海拔高度（ft）", round(result.elevation_ft, 2)),
        ("重要提示", MANUAL_FT_REVIEW_NOTE),
    ]
    der_warning = _manual_ft_batch_der_warning_summary(result)
    if der_warning:
        rows.append(("DER提示", der_warning))
    search_warnings = _manual_ft_batch_search_warning_summary(result)
    if search_warnings:
        rows.append(("检索告警", search_warnings))
    for row in rows:
        sheet.append(row)
    _style_sheet(sheet)


def _write_runway_polar_points(sheet, result: ManualRunwayPolarFtBatchResult) -> None:
    sheet.append(
        [
            "点位",
            "来源机场",
            "来源跑道入口",
            "原始行号",
            "原始输入",
            "磁方位（度）",
            "距离（m）",
            "机场磁差（度）",
            "换算真方位（度）",
            "入口纬度",
            "入口经度",
            "反算纬度（WGS84）",
            "反算经度（WGS84）",
        ]
    )
    for point in result.points:
        sheet.append(
            [
                point.label,
                point.source_airport_icao,
                f"RWY{point.source_runway_id} THR",
                point.source_line,
                point.source_text,
                round(point.magnetic_bearing_deg, 3),
                round(point.distance_m, 2),
                round(point.magnetic_variation_deg, 3),
                round(point.true_bearing_deg, 3),
                round(point.threshold_latitude, 8),
                round(point.threshold_longitude, 8),
                round(point.latitude, 8),
                round(point.longitude, 8),
            ]
        )
    _style_sheet(sheet)


def _write_runway_polar_ft_rows(
    sheet,
    result: ManualRunwayPolarFtBatchResult,
    *,
    include_reviews: bool,
) -> None:
    headers = [
        "点位",
        "来源机场",
        "来源跑道入口",
        "磁方位（度）",
        "距离（m）",
        "换算真方位（度）",
        "反算纬度（WGS84）",
        "反算经度（WGS84）",
        "命中机场",
        "跑道",
        "跑道末端",
        "航径区场景",
        "水平判定",
        "距跑道末端（m）",
        "距跑道末端（ft）",
        "距跑道中心线（m）",
        "相对侧",
        "该处允许半宽（m）",
        "跑道末端海拔（ft）",
        "障碍物海拔高度（ft）",
        "相对跑道末端高差（ft）",
        "爬升坡度（%）",
        "剖面允许海拔（ft）",
        "净空余量（ft）",
        "垂直判定",
        "最终判定",
        "导航数据库",
        "原因",
    ]
    sheet.append(headers)
    wrote_any = False
    for point_result in result.point_results:
        point = point_result.source_point
        checks = (
            point_result.search_result.manual_reviews
            if include_reviews
            else point_result.search_result.matches
        )
        for match in checks:
            check = match.check
            sheet.append(
                [
                    point.label,
                    point.source_airport_icao,
                    f"RWY{point.source_runway_id} THR",
                    round(point.magnetic_bearing_deg, 3),
                    round(point.distance_m, 2),
                    round(point.true_bearing_deg, 3),
                    round(point.latitude, 8),
                    round(point.longitude, 8),
                    match.airport_icao,
                    check.runway_id,
                    _manual_runway_end_label(check),
                    check.scenario_name,
                    check.horizontal_status,
                    round(check.along_track_m, 2),
                    round(check.along_track_ft, 2),
                    round(check.cross_track_distance_m, 2),
                    check.side,
                    round(check.allowed_half_width_m or 0.0, 2),
                    _optional_round(check.der_elevation_ft, 2),
                    round(check.obstacle.elevation_ft, 2),
                    _optional_round(check.height_difference_ft, 2),
                    round(check.climb_gradient_percent, 3),
                    _optional_round(check.profile_elevation_ft, 2),
                    _optional_round(check.vertical_clearance_ft, 2),
                    check.vertical_status,
                    check.final_status,
                    getattr(match, "source_database_name", "") or "当前导航库",
                    check.final_reason,
                ]
            )
            wrote_any = True
            fill = REVIEW_FILL if include_reviews else MATCH_FILL
            for cell in sheet[sheet.max_row]:
                cell.fill = fill
    if not wrote_any:
        _append_named_row(sheet, headers, {"最终判定": "无记录"})
    _style_sheet(sheet)


def _write_reference_polar_summary(sheet, result: ManualReferencePolarFtBatchResult) -> None:
    rows = [
        ("项目", "数值"),
        ("机场", result.source_airport_icao),
        ("基准点纬度", round(result.reference_latitude, 8)),
        ("基准点经度", round(result.reference_longitude, 8)),
        ("采用磁差（度）", round(result.magnetic_variation_deg, 3)),
        ("反算点数量", len(result.point_results)),
        ("命中航径区数", len(result.matches)),
        ("人工复核数", len(result.manual_reviews)),
        ("障碍物海拔高度（ft）", round(result.elevation_ft, 2)),
        ("重要提示", MANUAL_FT_REVIEW_NOTE),
    ]
    der_warning = _manual_ft_batch_der_warning_summary(result)
    if der_warning:
        rows.append(("DER提示", der_warning))
    search_warnings = _manual_ft_batch_search_warning_summary(result)
    if search_warnings:
        rows.append(("检索告警", search_warnings))
    for row in rows:
        sheet.append(row)
    _style_sheet(sheet)


def _write_reference_polar_points(sheet, result: ManualReferencePolarFtBatchResult) -> None:
    sheet.append(
        [
            "点位",
            "机场",
            "原始行号",
            "原始输入",
            "基准点纬度",
            "基准点经度",
            "磁方位（度）",
            "距离（m）",
            "采用磁差（度）",
            "换算真方位（度）",
            "反算纬度（WGS84）",
            "反算经度（WGS84）",
        ]
    )
    for point in result.points:
        sheet.append(
            [
                point.label,
                point.source_airport_icao,
                point.source_line,
                point.source_text,
                round(point.reference_latitude, 8),
                round(point.reference_longitude, 8),
                round(point.magnetic_bearing_deg, 3),
                round(point.distance_m, 2),
                round(point.magnetic_variation_deg, 3),
                round(point.true_bearing_deg, 3),
                round(point.latitude, 8),
                round(point.longitude, 8),
            ]
        )
    _style_sheet(sheet)


def _write_reference_polar_ft_rows(
    sheet,
    result: ManualReferencePolarFtBatchResult,
    *,
    include_reviews: bool,
) -> None:
    headers = [
        "点位",
        "机场",
        "基准点纬度",
        "基准点经度",
        "磁方位（度）",
        "距离（m）",
        "采用磁差（度）",
        "换算真方位（度）",
        "反算纬度（WGS84）",
        "反算经度（WGS84）",
        "命中机场",
        "跑道",
        "跑道末端",
        "航径区场景",
        "水平判定",
        "距跑道末端（m）",
        "距跑道末端（ft）",
        "距跑道中心线（m）",
        "相对侧",
        "该处允许半宽（m）",
        "跑道末端海拔（ft）",
        "障碍物海拔高度（ft）",
        "相对跑道末端高差（ft）",
        "爬升坡度（%）",
        "剖面允许海拔（ft）",
        "净空余量（ft）",
        "垂直判定",
        "最终判定",
        "导航数据库",
        "原因",
    ]
    sheet.append(headers)
    wrote_any = False
    for point_result in result.point_results:
        point = point_result.source_point
        checks = (
            point_result.search_result.manual_reviews
            if include_reviews
            else point_result.search_result.matches
        )
        for match in checks:
            check = match.check
            sheet.append(
                [
                    point.label,
                    point.source_airport_icao,
                    round(point.reference_latitude, 8),
                    round(point.reference_longitude, 8),
                    round(point.magnetic_bearing_deg, 3),
                    round(point.distance_m, 2),
                    round(point.magnetic_variation_deg, 3),
                    round(point.true_bearing_deg, 3),
                    round(point.latitude, 8),
                    round(point.longitude, 8),
                    match.airport_icao,
                    check.runway_id,
                    _manual_runway_end_label(check),
                    check.scenario_name,
                    check.horizontal_status,
                    round(check.along_track_m, 2),
                    round(check.along_track_ft, 2),
                    round(check.cross_track_distance_m, 2),
                    check.side,
                    round(check.allowed_half_width_m or 0.0, 2),
                    _optional_round(check.der_elevation_ft, 2),
                    round(check.obstacle.elevation_ft, 2),
                    _optional_round(check.height_difference_ft, 2),
                    round(check.climb_gradient_percent, 3),
                    _optional_round(check.profile_elevation_ft, 2),
                    _optional_round(check.vertical_clearance_ft, 2),
                    check.vertical_status,
                    check.final_status,
                    getattr(match, "source_database_name", "") or "当前导航库",
                    check.final_reason,
                ]
            )
            wrote_any = True
            fill = REVIEW_FILL if include_reviews else MATCH_FILL
            for cell in sheet[sheet.max_row]:
                cell.fill = fill
    if not wrote_any:
        _append_named_row(sheet, headers, {"最终判定": "无记录"})
    _style_sheet(sheet)


def _manual_obstacle_placemark(result: NearbyAirportObstacleSearchResult) -> str:
    obstacle = result.obstacle
    lines = [
        f"名称: {obstacle.record.name or obstacle.record.identifier or '手工障碍物'}",
        f"WGS84: {obstacle.latitude:.8f}, {obstacle.longitude:.8f}",
        f"海拔高度: {obstacle.record.elevation_m:.2f} m",
        f"候选机场数: {len(result.candidate_airport_icaos)}",
        f"需人工复核航径区数: {len(result.manual_reviews)}",
        f"定位结论: {result.search_status}",
        *result.search_warnings,
    ]
    for match in result.matches:
        check = match.check
        lines.append(
            f"命中 {match.airport_icao} RWY{check.runway_id} {check.scenario_name}: "
            f"距跑道末端 {check.along_track_m:.1f} m, "
            f"距中心线 {check.cross_track_distance_m:.1f} m, "
            f"相对跑道末端高差 {_format_height_difference(check)}, "
            f"坡度 {check.climb_gradient_percent:.3f}%, "
            f"剖面允许海拔 {_format_optional_meters(check.profile_elevation_m)}, "
            f"净空余量 {_format_optional_meters(check.vertical_clearance_m)}, "
            f"最终判定 {check.final_status}"
        )
    for review in result.manual_reviews:
        check = review.check
        lines.append(
            f"人工复核 {review.airport_icao} RWY{check.runway_id} {check.scenario_name}: "
            f"距跑道末端 {check.along_track_m:.1f} m, "
            f"相对跑道末端高差 {_format_height_difference(check)}, "
            f"原因 {check.final_reason}"
        )
    name = obstacle.record.name or obstacle.record.identifier or "手工障碍物"
    return "\n".join(
        [
            "    <Placemark>",
            f"      <name>{escape(name)}</name>",
            f"      <description>{escape(chr(10).join(lines))}</description>",
            f"      <styleUrl>#{_manual_obstacle_style(result)}</styleUrl>",
            "      <Point>",
            "        <altitudeMode>absolute</altitudeMode>",
            f"        <coordinates>{obstacle.longitude:.8f},{obstacle.latitude:.8f},{obstacle.record.elevation_m:.2f}</coordinates>",
            "      </Point>",
            "    </Placemark>",
        ]
    )


def _manual_ft_obstacle_placemark(result: NearbyAirportManualFtSearchResult) -> str:
    obstacle = result.obstacle
    lines = _manual_ft_summary_lines(result)
    lines.append(f"定位结论: {result.search_status}")
    for match in result.matches:
        check = match.check
        lines.append(
            f"命中 {match.airport_icao} RWY{check.runway_id} {check.scenario_name}: "
            f"距跑道末端 {check.along_track_m:.1f} m / {check.along_track_ft:.1f} ft, "
            f"距中心线 {check.cross_track_distance_m:.1f} m, "
            f"相对跑道末端高差 {_format_optional_feet(check.height_difference_ft)}, "
            f"坡度 {check.climb_gradient_percent:.3f}%, "
            f"剖面允许海拔 {_format_optional_feet(check.profile_elevation_ft)}, "
            f"净空余量 {_format_optional_feet(check.vertical_clearance_ft)}, "
            f"最终判定 {check.final_status}"
        )
    for review in result.manual_reviews:
        check = review.check
        lines.append(
            f"人工复核 {review.airport_icao} RWY{check.runway_id} {check.scenario_name}: "
            f"距跑道末端 {check.along_track_m:.1f} m / {check.along_track_ft:.1f} ft, "
            f"原因 {check.final_reason}"
        )
    return "\n".join(
        [
            "    <Placemark>",
            f"      <name>{escape(result.obstacle.faa_case.asn if result.obstacle.faa_case else '障碍物手动筛选')}</name>",
            f"      <description>{escape(chr(10).join(lines))}</description>",
            f"      <styleUrl>#{_manual_ft_obstacle_style(result)}</styleUrl>",
            "      <Point>",
            "        <altitudeMode>absolute</altitudeMode>",
            f"        <coordinates>{obstacle.longitude:.8f},{obstacle.latitude:.8f},{obstacle.elevation_m:.2f}</coordinates>",
            "      </Point>",
            "    </Placemark>",
        ]
    )


def _manual_runway_polar_ft_placemark(point_result) -> str:
    point = point_result.source_point
    result = point_result.search_result
    obstacle = result.obstacle
    lines = [
        f"点位: {point.label}",
        f"来源: {point.source_airport_icao} RWY{point.source_runway_id} THR",
        f"原始输入: {point.source_text}",
        f"磁方位: {point.magnetic_bearing_deg:.3f} deg",
        f"距离: {point.distance_m:.2f} m",
        f"机场磁差: {point.magnetic_variation_deg:.3f} deg",
        f"换算真方位: {point.true_bearing_deg:.3f} deg",
        f"WGS84: {point.latitude:.8f}, {point.longitude:.8f}",
        f"障碍物海拔高度: {obstacle.elevation_ft:.2f} ft",
        f"定位结论: {result.search_status}",
        *result.search_warnings,
    ]
    for match in result.matches:
        check = match.check
        lines.append(
            f"命中 {match.airport_icao} RWY{check.runway_id} {check.scenario_name}: "
            f"距跑道末端 {check.along_track_m:.1f} m / {check.along_track_ft:.1f} ft, "
            f"距中心线 {check.cross_track_distance_m:.1f} m, "
            f"相对跑道末端高差 {_format_optional_feet(check.height_difference_ft)}, "
            f"剖面允许海拔 {_format_optional_feet(check.profile_elevation_ft)}, "
            f"净空余量 {_format_optional_feet(check.vertical_clearance_ft)}, "
            f"最终判定 {check.final_status}"
        )
    for review in result.manual_reviews:
        check = review.check
        lines.append(
            f"人工复核 {review.airport_icao} RWY{check.runway_id} {check.scenario_name}: "
            f"距跑道末端 {check.along_track_m:.1f} m / {check.along_track_ft:.1f} ft, "
            f"原因 {check.final_reason}"
        )
    return "\n".join(
        [
            "    <Placemark>",
            f"      <name>{escape(_runway_polar_point_name(point))}</name>",
            f"      <description>{escape(chr(10).join(lines))}</description>",
            f"      <styleUrl>#{_manual_ft_obstacle_style(result)}</styleUrl>",
            "      <Point>",
            "        <altitudeMode>absolute</altitudeMode>",
            f"        <coordinates>{obstacle.longitude:.8f},{obstacle.latitude:.8f},{obstacle.elevation_m:.2f}</coordinates>",
            "      </Point>",
            "    </Placemark>",
        ]
    )


def _manual_reference_polar_ft_placemark(point_result) -> str:
    point = point_result.source_point
    result = point_result.search_result
    obstacle = result.obstacle
    lines = [
        f"点位: {point.label}",
        f"机场: {point.source_airport_icao}",
        f"基准点: {point.reference_latitude:.8f}, {point.reference_longitude:.8f}",
        f"原始输入: {point.source_text}",
        f"磁方位: {point.magnetic_bearing_deg:.3f} deg",
        f"距离: {point.distance_m:.2f} m",
        f"采用磁差: {point.magnetic_variation_deg:.3f} deg",
        f"换算真方位: {point.true_bearing_deg:.3f} deg",
        f"WGS84: {point.latitude:.8f}, {point.longitude:.8f}",
        f"障碍物海拔高度: {obstacle.elevation_ft:.2f} ft",
        f"定位结论: {result.search_status}",
        *result.search_warnings,
    ]
    for match in result.matches:
        check = match.check
        lines.append(
            f"命中 {match.airport_icao} RWY{check.runway_id} {check.scenario_name}: "
            f"距跑道末端 {check.along_track_m:.1f} m / {check.along_track_ft:.1f} ft, "
            f"距中心线 {check.cross_track_distance_m:.1f} m, "
            f"相对跑道末端高差 {_format_optional_feet(check.height_difference_ft)}, "
            f"剖面允许海拔 {_format_optional_feet(check.profile_elevation_ft)}, "
            f"净空余量 {_format_optional_feet(check.vertical_clearance_ft)}, "
            f"最终判定 {check.final_status}"
        )
    for review in result.manual_reviews:
        check = review.check
        lines.append(
            f"人工复核 {review.airport_icao} RWY{check.runway_id} {check.scenario_name}: "
            f"距跑道末端 {check.along_track_m:.1f} m / {check.along_track_ft:.1f} ft, "
            f"原因 {check.final_reason}"
        )
    return "\n".join(
        [
            "    <Placemark>",
            f"      <name>{escape(_reference_polar_point_name(point))}</name>",
            f"      <description>{escape(chr(10).join(lines))}</description>",
            f"      <styleUrl>#{_manual_ft_obstacle_style(result)}</styleUrl>",
            "      <Point>",
            "        <altitudeMode>absolute</altitudeMode>",
            f"        <coordinates>{obstacle.longitude:.8f},{obstacle.latitude:.8f},{obstacle.elevation_m:.2f}</coordinates>",
            "      </Point>",
            "    </Placemark>",
        ]
    )


def _style_sheet(sheet) -> None:
    for cell in sheet[1]:
        cell.font = Font(bold=True)
        cell.fill = HEADER_FILL
    sheet.freeze_panes = "A2"


def _append_named_row(sheet, headers: list[str], values: dict[str, object]) -> None:
    """Append a complete row using header names so empty states cannot drift."""
    sheet.append([values.get(header, "") for header in headers])
    sheet.auto_filter.ref = sheet.dimensions
    for index, cells in enumerate(sheet.columns, start=1):
        width = max(
            (
                len(line)
                for cell in cells
                for line in str(cell.value or "").splitlines() or [""]
            ),
            default=10,
        )
        sheet.column_dimensions[get_column_letter(index)].width = min(max(width + 2, 12), 36)
    for row in sheet.iter_rows():
        for cell in row:
            if isinstance(cell.value, str) and "\n" in cell.value:
                cell.alignment = Alignment(wrap_text=True, vertical="top")


def _manual_ft_summary_rows(result: NearbyAirportManualFtSearchResult) -> list[tuple[str, str]]:
    rows = [
        ("项目", "数值"),
        *_manual_ft_faa_summary_rows(result),
        ("障碍物所在的机场", _manual_ft_airports_summary(result)),
        ("命中跑道及跑道末端高度", _manual_ft_runway_end_summary(result)),
        ("障碍物相对跑道末端高差", _manual_ft_height_difference_summary(result)),
        ("障碍物距跑道末端距离", _manual_ft_distance_summary(result)),
        ("导航数据库来源", " / ".join(result.searched_database_names) or "当前导航库"),
        ("重要提示", MANUAL_FT_REVIEW_NOTE),
    ]
    if result.database_warnings:
        rows.append(("导航库检索告警", "；".join(result.database_warnings)))
    if result.eosid_warnings:
        rows.append(("EOSID 告警", "；".join(str(warning) for warning in result.eosid_warnings)))
    if result.runway_issues:
        rows.append(("未完成校核", "；".join(str(issue) for issue in result.runway_issues)))
    if not result.search_complete:
        rows.append(("检索完整性", result.search_status))
    der_warning = _manual_ft_der_warning_summary(result)
    if der_warning:
        rows.append(("DER提示", der_warning))
    return rows


def _manual_ft_faa_summary_rows(result: NearbyAirportManualFtSearchResult) -> list[tuple[str, str]]:
    record = result.obstacle.faa_case
    if record is None:
        return []
    structure = " / ".join(value for value in (record.structure_type, record.structure_description) if value) or "未提供"
    nearest = " / ".join(value for value in (record.locator_id, record.nearest_airport_name) if value) or "未提供"
    used_height = f"{result.obstacle.elevation_ft:.2f} ft AMSL"
    if record.calculation_height_ft is not None and abs(result.obstacle.elevation_ft - record.calculation_height_ft) > 1e-9:
        used_height += "（人工覆盖 FAA 默认总高）"
    return [
        ("输入来源", "FAA OE/AAA 公开 ASN 查询"),
        ("FAA ASN", record.asn),
        ("FAA 状态", record.status_code or "未提供"),
        ("FAA 结构", structure),
        ("FAA 官网式坐标", record.website_coordinate),
        ("FAA API 原始坐标", f"{record.api_coordinate}；精度 {record.lat_long_accuracy or '未提供'}"),
        ("FAA 总高", _faa_total_height_summary(record)),
        ("实际采用障碍物总高", used_height),
        ("FAA 最近机场", nearest),
        ("FAA 查询时间(UTC)", record.queried_at_utc),
        ("FAA 数据接口", record.source_url),
    ]


def _faa_total_height_summary(record) -> str:
    selected = "未提供" if record.calculation_height_ft is None else f"{record.calculation_height_ft:.2f} ft AMSL"
    proposed = "未提供" if record.overall_height_proposed_ft is None else f"{record.overall_height_proposed_ft:.2f} ft AMSL"
    determined = "未提供" if record.overall_height_determined_ft is None else f"{record.overall_height_determined_ft:.2f} ft AMSL"
    return f"采用 {selected}（{record.calculation_height_source}）；申报 {proposed}；确认 {determined}"


def _manual_ft_summary_lines(result: NearbyAirportManualFtSearchResult) -> list[str]:
    return [f"{label}: {value}" for label, value in _manual_ft_summary_rows(result)[1:]]


def _manual_ft_all_hits(result: NearbyAirportManualFtSearchResult):
    return [*result.matches, *result.manual_reviews]


def _manual_ft_airports_summary(result: NearbyAirportManualFtSearchResult) -> str:
    hits = _manual_ft_all_hits(result)
    if not hits:
        return "未找到航径区命中" if result.search_complete else result.search_status
    return "\n".join(_unique_in_order(match.airport_icao for match in hits))


def _manual_ft_runway_end_summary(result: NearbyAirportManualFtSearchResult) -> str:
    hits = _manual_ft_all_hits(result)
    if not hits:
        return "未找到航径区命中" if result.search_complete else result.search_status
    return "\n".join(
        f"{_manual_ft_match_label(match)} 跑道末端: "
        f"{_format_optional_feet(match.check.der_elevation_ft)}"
        for match in hits
    )


def _manual_ft_height_difference_summary(result: NearbyAirportManualFtSearchResult) -> str:
    hits = _manual_ft_all_hits(result)
    if not hits:
        return "未找到航径区命中" if result.search_complete else result.search_status
    return "\n".join(
        f"{_manual_ft_match_label(match)}: {_format_optional_feet(match.check.height_difference_ft)}"
        for match in hits
    )


def _manual_ft_distance_summary(result: NearbyAirportManualFtSearchResult) -> str:
    hits = _manual_ft_all_hits(result)
    if not hits:
        return "未找到航径区命中" if result.search_complete else result.search_status
    return "\n".join(
        f"{_manual_ft_match_label(match)}: {match.check.along_track_m:.2f} m"
        for match in hits
    )


def _manual_ft_der_warning_summary(result: NearbyAirportManualFtSearchResult) -> str:
    warnings: list[str] = []
    seen: set[str] = set()
    for match in _manual_ft_all_hits(result):
        warning = match.check.der_warning_note
        if not warning:
            continue
        line = f"{_manual_ft_match_label(match)}: {warning}"
        if line not in seen:
            warnings.append(line)
            seen.add(line)
    return "\n".join(warnings)


def _manual_ft_batch_der_warning_summary(result) -> str:
    warnings: list[str] = []
    seen: set[str] = set()
    for point_result in result.point_results:
        point = point_result.source_point
        search_result = point_result.search_result
        for match in [*search_result.matches, *search_result.manual_reviews]:
            warning = match.check.der_warning_note
            if not warning:
                continue
            line = f"{point.label} {match.airport_icao} RWY{match.check.runway_id}: {warning}"
            if line not in seen:
                warnings.append(line)
                seen.add(line)
    return "\n".join(warnings)


def _manual_ft_batch_search_warning_summary(result) -> str:
    warnings: list[str] = []
    for point_result in result.point_results:
        search = point_result.search_result
        warnings.extend(f"{point_result.source_point.label}：{warning}" for warning in search.search_warnings)
    return "\n".join(_unique_in_order(warnings))


def _write_search_diagnostics(workbook, result) -> None:
    searches = (
        [(item.source_point.label, item.search_result) for item in result.point_results]
        if hasattr(result, "point_results") else [("", result)]
    )
    if all(search.search_complete for _, search in searches):
        return
    sheet = workbook.create_sheet("未完成校核")
    sheet.append(["点位", "检索完整性", "原因"])
    for label, search in searches:
        for warning in search.search_warnings:
            sheet.append([label, search.search_status, warning])
    _style_sheet(sheet)


def _manual_ft_match_label(match) -> str:
    return f"{match.airport_icao} RWY{match.check.runway_id}"


def _manual_runway_end_label(check) -> str:
    return f"RWY{check.der_runway_id}" if check.der_runway_id else ""


def _runway_polar_point_name(point) -> str:
    return f"{point.label} MAG {point.magnetic_bearing_deg:.3f} DIST {point.distance_m:.1f}m"


def _reference_polar_point_name(point) -> str:
    return f"{point.label} REF MAG {point.magnetic_bearing_deg:.3f} DIST {point.distance_m:.1f}m"


def _unique_in_order(values) -> list[str]:
    seen: set[str] = set()
    unique: list[str] = []
    for value in values:
        if value not in seen:
            unique.append(value)
            seen.add(value)
    return unique


def _optional_round(value: float | None, decimals: int) -> float | str:
    return "" if value is None else round(value, decimals)


def _format_optional_meters(value: float | None) -> str:
    return "缺失" if value is None else f"{value:.2f} m"


def _format_optional_feet(value: float | None) -> str:
    return "缺失" if value is None else f"{value:.2f} ft"


def _format_height_difference(check) -> str:
    if check.height_difference_m is None:
        return "缺失"
    if check.height_difference_ft is None:
        return f"{check.height_difference_m:.2f} m"
    return f"{check.height_difference_m:.2f} m / {check.height_difference_ft} ft"


def _manual_obstacle_style(result: NearbyAirportObstacleSearchResult) -> str:
    if result.has_matches:
        return "manualObstacleIntrusion"
    if result.has_manual_reviews or not result.search_complete:
        return "manualObstacleReview"
    return "manualObstacleOutside"


def _manual_ft_obstacle_style(result: NearbyAirportManualFtSearchResult) -> str:
    if result.has_matches:
        return "manualObstacleIntrusion"
    if result.has_manual_reviews or not result.search_complete:
        return "manualObstacleReview"
    return "manualObstacleOutside"
