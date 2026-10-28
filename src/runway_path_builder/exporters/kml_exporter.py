"""KML exporter for runway path areas."""

from __future__ import annotations

from pathlib import Path
from typing import Iterable
from xml.sax.saxutils import escape

from runway_path_builder.services.geometry import GeoPoint
from runway_path_builder.services.eosid_route_area import (
    EosidRouteArea,
    sampled_eosid_boundaries,
    sampled_eosid_centerline,
    sampled_eosid_polygons,
)
from runway_path_builder.services.runway_path_area import RunwayPathArea


CENTERLINE_COLOR = "ff0080ff"
BOUNDARY_COLOR = "ffff0000"
POLYGON_FILL_COLOR = "00000000"


def export_path_area_kml(area: RunwayPathArea, output_path: str | Path) -> Path:
    """Write a runway path area to a KML file."""
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(build_path_area_kml(area), encoding="utf-8")
    return output


def build_path_area_kml(area: RunwayPathArea) -> str:
    """Return a KML document for a runway path area."""
    title = f"{area.airport_icao} RWY {area.runway_id} Takeoff Path Area{_offset_suffix(area)}"
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<kml xmlns="http://www.opengis.net/kml/2.2">',
        "  <Document>",
        f"    <name>{escape(title)}</name>",
        *list(_area_placemarks(area, indent="    ")),
        "  </Document>",
        "</kml>",
        "",
    ]
    return "\n".join(lines)


def export_combined_path_areas_kml(
    areas: Iterable[RunwayPathArea],
    output_path: str | Path,
    title: str,
) -> Path:
    """Write multiple runway path areas into one KML document."""
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(build_combined_path_areas_kml(areas, title), encoding="utf-8")
    return output


def build_combined_path_areas_kml(areas: Iterable[RunwayPathArea], title: str) -> str:
    """Return a KML document containing one folder per runway path area."""
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<kml xmlns="http://www.opengis.net/kml/2.2">',
        "  <Document>",
        f"    <name>{escape(title)}</name>",
    ]
    for area in areas:
        lines.append(f"    <Folder><name>RWY {escape(area.runway_id)}{escape(_offset_suffix(area))}</name>")
        lines.extend(_area_placemarks(area, indent="      "))
        lines.append("    </Folder>")
    lines.extend(["  </Document>", "</kml>", ""])
    return "\n".join(lines)


def build_path_area_folder_kml(area: RunwayPathArea, folder_name: str) -> str:
    """Return one KML folder containing a runway protection area."""
    lines = [f"    <Folder><name>{escape(folder_name + _offset_suffix(area))}</name>"]
    lines.extend(_area_placemarks(area, indent="      "))
    lines.append("    </Folder>")
    return "\n".join(lines)


def build_eosid_route_area_folder_kml(area: EosidRouteArea, folder_name: str) -> str:
    """Return one KML folder containing a curved EOSID protection area."""
    lines = [f"    <Folder><name>{escape(folder_name)}</name>"]
    lines.extend(_eosid_area_placemarks(area, indent="      "))
    lines.append("    </Folder>")
    return "\n".join(lines)


def _offset_suffix(area: RunwayPathArea) -> str:
    parts: list[str] = []
    if area.uses_offset_bearing:
        parts.append(
            f" Offset {area.offset_magnetic_bearing_deg:.3f}M"
            f" / {area.effective_true_bearing_deg:.3f}T"
            f" ({area.offset_angle_deg:+.3f})"
        )
    if area.clearway_length_m > 0.0:
        parts.append(f" Clearway {_format_length(area.clearway_length_m)}")
    return "".join(parts)


def _area_placemarks(area: RunwayPathArea, indent: str) -> Iterable[str]:
    yield from _line_placemark("Centerline", area.centerline, CENTERLINE_COLOR, indent)
    yield from _line_placemark("Left Boundary", area.left_boundary, BOUNDARY_COLOR, indent)
    yield from _line_placemark("Right Boundary", area.right_boundary, BOUNDARY_COLOR, indent)
    yield from _polygon_placemark("Path Area", area.polygon, POLYGON_FILL_COLOR, indent)


def _eosid_area_placemarks(area: EosidRouteArea, indent: str) -> Iterable[str]:
    yield from _line_placemark("EOSID Centerline", sampled_eosid_centerline(area), CENTERLINE_COLOR, indent)
    if area.uses_kml_boundary:
        left_boundary, right_boundary = sampled_eosid_boundaries(area)
        yield from _line_placemark("EOSID Left Boundary", left_boundary, BOUNDARY_COLOR, indent)
        yield from _line_placemark("EOSID Right Boundary", right_boundary, BOUNDARY_COLOR, indent)
        yield from _polygon_placemark("EOSID Path Area", area.polygon, POLYGON_FILL_COLOR, indent)
        return
    polygons = sampled_eosid_polygons(area)
    if not polygons:
        return
    yield f"{indent}<Placemark><name>EOSID Path Area</name>"
    yield (
        f"{indent}  <description>中心线自动扩宽：有限航段及外侧圆角的并集，"
        "首尾平截；重叠处内部线不表示区外。显示边界误差不超过 0.1 m，"
        "障碍物判定使用解析几何。</description>"
    )
    yield f"{indent}  <Style>"
    yield f"{indent}    <LineStyle><color>{BOUNDARY_COLOR}</color><width>2</width></LineStyle>"
    yield f"{indent}    <PolyStyle><color>{POLYGON_FILL_COLOR}</color><fill>0</fill><outline>1</outline></PolyStyle>"
    yield f"{indent}  </Style>"
    yield f"{indent}  <MultiGeometry>"
    for polygon in polygons:
        yield f"{indent}    <Polygon><altitudeMode>clampToGround</altitudeMode>"
        yield f"{indent}      <outerBoundaryIs><LinearRing><coordinates>"
        for coordinate in _coordinates(polygon):
            yield f"{indent}        {coordinate}"
        yield f"{indent}      </coordinates></LinearRing></outerBoundaryIs>"
        yield f"{indent}    </Polygon>"
    yield f"{indent}  </MultiGeometry>"
    yield f"{indent}</Placemark>"


def _line_placemark(
    name: str,
    points: Iterable[GeoPoint],
    color: str,
    indent: str,
) -> Iterable[str]:
    escaped_name = escape(name)
    yield f"{indent}<Placemark><name>{escaped_name}</name>"
    yield f"{indent}  <Style>"
    yield f"{indent}    <LineStyle><color>{color}</color><width>3</width></LineStyle>"
    yield f"{indent}  </Style>"
    yield f"{indent}  <LineString>"
    yield f"{indent}    <altitudeMode>clampToGround</altitudeMode>"
    yield f"{indent}    <coordinates>"
    for coordinate in _coordinates(points):
        yield f"{indent}      {coordinate}"
    yield f"{indent}    </coordinates>"
    yield f"{indent}  </LineString>"
    yield f"{indent}</Placemark>"


def _polygon_placemark(
    name: str,
    points: Iterable[GeoPoint],
    color: str,
    indent: str,
) -> Iterable[str]:
    escaped_name = escape(name)
    yield f"{indent}<Placemark><name>{escaped_name}</name>"
    yield f"{indent}  <Style>"
    yield f"{indent}    <PolyStyle><color>{color}</color><fill>0</fill><outline>0</outline></PolyStyle>"
    yield f"{indent}  </Style>"
    yield f"{indent}  <Polygon>"
    yield f"{indent}    <altitudeMode>clampToGround</altitudeMode>"
    yield f"{indent}    <outerBoundaryIs><LinearRing><coordinates>"
    for coordinate in _coordinates(points):
        yield f"{indent}      {coordinate}"
    yield f"{indent}    </coordinates></LinearRing></outerBoundaryIs>"
    yield f"{indent}  </Polygon>"
    yield f"{indent}</Placemark>"


def _coordinates(points: Iterable[GeoPoint]) -> Iterable[str]:
    for point in points:
        yield f"{_format_number(point.lon)},{_format_number(point.lat)},{_format_number(point.alt_m)}"


def _format_number(value: float) -> str:
    text = f"{value:.12f}".rstrip("0").rstrip(".")
    return text if text else "0"


def _format_length(value: float) -> str:
    return f"{int(value)}m" if value == int(value) else f"{value:.1f}m"
