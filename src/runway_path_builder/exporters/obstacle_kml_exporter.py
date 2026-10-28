"""KML exporter for obstacle protection-area check results."""

from __future__ import annotations

from pathlib import Path
from typing import Hashable
from xml.sax.saxutils import escape

from runway_path_builder.exporters.kml_exporter import build_combined_path_areas_kml
from runway_path_builder.services.obstacle_check import (
    AirportObstacleCheckResult,
    ObstacleCheckResult,
    ResolvedObstacle,
)


def export_obstacle_check_kml(
    result: AirportObstacleCheckResult,
    output_path: str | Path,
) -> Path:
    """Write protection areas and four-dimensional-assessment obstacle layers."""
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    title = f"{result.airport_icao} Runway Protection Areas and Obstacles"
    base_kml = build_combined_path_areas_kml(result.areas, title)
    diagnostics = [
        result.completeness_status,
        *(f"未完成校核 RWY{issue.runway_id or '未知'}：{issue.message}"
          for issue in result.skipped_runways),
        *(f"障碍物输入第 {issue.source_row} 行：{issue.message}" for issue in result.input_issues),
        *(f"导航数据提示：{message}" for message in result.data_warnings),
    ]
    base_kml = base_kml.replace(
        f"    <name>{escape(title)}</name>",
        f"    <name>{escape(title)}</name>\n"
        f"    <description>{escape(chr(10).join(diagnostics))}</description>",
        1,
    )
    closing = "  </Document>\n</kml>\n"
    if closing not in base_kml:
        raise RuntimeError("无法向保护区 KML 写入障碍物图层")

    result_by_obstacle = _checks_by_obstacle(result.checks)
    intrusion_placemarks: list[str] = []
    horizontal_clear_placemarks: list[str] = []
    manual_review_placemarks: list[str] = []
    outside_placemarks: list[str] = []
    for obstacle in result.resolved_obstacles:
        checks = result_by_obstacle.get(_obstacle_group_key(obstacle), [])
        placemark, classification = _obstacle_placemark(obstacle, checks, result)
        {
            "intrusion": intrusion_placemarks,
            "horizontal_clear": horizontal_clear_placemarks,
            "manual_review": manual_review_placemarks,
            "outside": outside_placemarks,
        }[classification].append(placemark)

    appended = "\n".join(
        [
            _styles(),
            _arp_placemark(result),
            _folder("Obstacles Intruding Departure Profiles", intrusion_placemarks),
            _folder("Horizontal Inside, Below Profiles", horizontal_clear_placemarks),
            _folder("Manual Review Required", manual_review_placemarks),
            _folder("Obstacles Outside Horizontal Protection Areas", outside_placemarks),
        ]
    )
    output.write_text(base_kml.replace(closing, f"{appended}\n{closing}"), encoding="utf-8")
    return output


def _styles() -> str:
    return "\n".join(
        [
            '    <Style id="arpReference">',
            '      <IconStyle><color>ff00ffff</color><scale>1.2</scale></IconStyle>',
            '      <LabelStyle><scale>0.9</scale></LabelStyle>',
            "    </Style>",
            '    <Style id="intrudingObstacle">',
            '      <IconStyle><color>ff0000ff</color><scale>1.15</scale></IconStyle>',
            '      <LabelStyle><scale>0.8</scale></LabelStyle>',
            "    </Style>",
            '    <Style id="horizontalClearObstacle">',
            '      <IconStyle><color>ff00ffff</color><scale>1.0</scale></IconStyle>',
            '      <LabelStyle><scale>0.75</scale></LabelStyle>',
            "    </Style>",
            '    <Style id="manualReviewObstacle">',
            '      <IconStyle><color>ff008cff</color><scale>1.1</scale></IconStyle>',
            '      <LabelStyle><scale>0.8</scale></LabelStyle>',
            "    </Style>",
            '    <Style id="outsideObstacle">',
            '      <IconStyle><color>ff888888</color><scale>0.8</scale></IconStyle>',
            '      <LabelStyle><scale>0.6</scale></LabelStyle>',
            "    </Style>",
        ]
    )


def _arp_placemark(result: AirportObstacleCheckResult) -> str:
    if result.arp_reference is None:
        return ""
    arp = result.arp_reference
    magnetic_variation = _format_magnetic_variation(result.magnetic_variation)
    description = "\n".join(
        [
            f"输入纬度: {arp.latitude_input}",
            f"输入经度: {arp.longitude_input}",
            f"WGS84: {arp.latitude:.8f}, {arp.longitude:.8f}",
            f"磁差（{result.magnetic_variation_source}）: {magnetic_variation}",
        ]
    )
    return "\n".join(
        [
            "    <Folder><name>Manual Reference Point</name>",
            "      <Placemark>",
            "        <name>Manual Reference Point</name>",
            f"        <description>{escape(description)}</description>",
            "        <styleUrl>#arpReference</styleUrl>",
            "        <Point>",
            "          <altitudeMode>clampToGround</altitudeMode>",
            f"          <coordinates>{arp.longitude:.8f},{arp.latitude:.8f},0</coordinates>",
            "        </Point>",
            "      </Placemark>",
            "    </Folder>",
        ]
    )


def _checks_by_obstacle(checks: list[ObstacleCheckResult]) -> dict[Hashable, list[ObstacleCheckResult]]:
    grouped: dict[Hashable, list[ObstacleCheckResult]] = {}
    for check in checks:
        grouped.setdefault(_obstacle_group_key(check.obstacle), []).append(check)
    return grouped


def _obstacle_group_key(obstacle: ResolvedObstacle) -> tuple[Hashable, ...]:
    record = obstacle.record
    return (
        record.source_row,
        record.identifier,
        record.name,
        round(obstacle.latitude, 8),
        round(obstacle.longitude, 8),
        round(record.elevation_m, 3),
    )


def _obstacle_placemark(
    obstacle,
    checks: list[ObstacleCheckResult],
    result: AirportObstacleCheckResult,
) -> tuple[str, str]:
    horizontal_checks = [check for check in checks if check.is_inside]
    intrusion_checks = [check for check in horizontal_checks if check.is_intruding]
    review_checks = [check for check in horizontal_checks if check.needs_manual_review]
    record = obstacle.record
    lines = [
        f"编号: {record.identifier}",
        f"名称: {record.name}",
        f"海拔高度: {record.elevation_m:.2f} m",
        f"WGS84: {obstacle.latitude:.8f}, {obstacle.longitude:.8f}",
    ]
    incomplete_geometry = bool(result.skipped_runways) or not result.areas
    if not result.check_complete:
        lines.append(result.completeness_status)
    if incomplete_geometry:
        lines.append("存在未完成校核的跑道，不能据此排除其影响")
    if result.arp_reference is not None:
        lines.append(
            "手工基准点: "
            f"{result.arp_reference.latitude:.8f}, {result.arp_reference.longitude:.8f}"
        )
    lines.append(
        f"磁差（{result.magnetic_variation_source}）: "
        f"{_format_magnetic_variation(result.magnetic_variation)}"
    )
    if intrusion_checks:
        classification = "intrusion"
        style = "#intrudingObstacle"
    elif review_checks or incomplete_geometry:
        classification = "manual_review"
        style = "#manualReviewObstacle"
    elif horizontal_checks:
        classification = "horizontal_clear"
        style = "#horizontalClearObstacle"
    else:
        classification = "outside"
        style = "#outsideObstacle"

    if horizontal_checks:
        for check in horizontal_checks:
            lines.append(
                f"RWY{check.runway_id} / DER{check.der_runway_id} / {check.scenario_name}: "
                f"{_format_departure_bearing(check)}, "
                f"距DER {check.along_track_m:.1f} m, "
                f"距中心线 {check.cross_track_distance_m:.1f} m, "
                f"爬升坡度 {check.climb_gradient_percent:.3f}%, "
                f"剖面允许海拔 {_format_optional_meters(check.profile_elevation_m)}, "
                f"净空余量 {_format_optional_meters(check.vertical_clearance_m)}, "
                f"垂直判定 {check.vertical_status}, "
                f"最终判定 {check.final_status}"
                f"{_format_review_note(check)}"
            )
    elif not incomplete_geometry:
        lines.append("当前保护区参数下未进入任何跑道的水平保护区")

    name = (f"{record.identifier} {record.name}").strip() or "未命名障碍物"
    placemark = "\n".join(
        [
            "      <Placemark>",
            f"        <name>{escape(name)}</name>",
            f"        <description>{escape(chr(10).join(lines))}</description>",
            f"        <styleUrl>{style}</styleUrl>",
            "        <Point>",
            "          <altitudeMode>absolute</altitudeMode>",
            f"          <coordinates>{obstacle.longitude:.8f},{obstacle.latitude:.8f},{record.elevation_m:.2f}</coordinates>",
            "        </Point>",
            "      </Placemark>",
        ]
    )
    return placemark, classification


def _folder(name: str, placemarks: list[str]) -> str:
    return "\n".join(
        [
            f"    <Folder><name>{escape(f'{name} ({len(placemarks)})')}</name>",
            *placemarks,
            "    </Folder>",
        ]
    )


def _format_magnetic_variation(value: float | None) -> str:
    if value is None:
        return "缺失"
    if abs(value) < 0.005:
        return "0.00"
    direction = "E" if value >= 0.0 else "W"
    return f"{direction}{abs(value):.2f}"


def _format_departure_bearing(check: ObstacleCheckResult) -> str:
    if not check.uses_offset_bearing:
        text = f"跑道真方位 {check.runway_bearing_deg:.3f}°"
    else:
        text = (
            f"跑道真方位 {check.runway_bearing_deg:.3f}°, "
            f"偏置磁方位 {check.offset_magnetic_bearing_deg:.3f}°, "
            f"有效真方位 {check.effective_bearing_deg:.3f}°, "
            f"偏置差 {check.offset_angle_deg:+.3f}°"
        )
    if check.clearway_length_m > 0.0:
        text = f"{text}, 净空道 {check.clearway_length_m:.1f} m"
    return text


def _format_optional_height_ft(value: int | None) -> str:
    return "缺失" if value is None else str(value)


def _format_optional_meters(value: float | None) -> str:
    return "缺失" if value is None else f"{value:.2f} m"


def _format_review_note(check: ObstacleCheckResult) -> str:
    return "" if not check.review_note else f", 备注 {check.review_note}"
