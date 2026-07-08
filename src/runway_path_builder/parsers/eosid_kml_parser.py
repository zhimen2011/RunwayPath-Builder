"""Parser for imported EOSID KML route and protection-area files."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

from runway_path_builder.services.geometry import GeoPoint, haversine_m, validate_lat_lon
from runway_path_builder.utils.validation import require_existing_file


DUPLICATE_POINT_TOLERANCE_M = 0.01
GEOMETRY_MODE_CENTERLINE = "centerline_generated"
GEOMETRY_MODE_KML_BOUNDARY = "kml_boundary"
_XML_VERSION_100_RE = re.compile(r'(<\?xml\s+version=)(["\'])1\.00\2', re.IGNORECASE)


@dataclass(frozen=True)
class ParsedEosidKml:
    """Parsed EOSID KML geometry."""

    name: str
    points: list[GeoPoint]
    left_boundary: list[GeoPoint] | None = None
    right_boundary: list[GeoPoint] | None = None
    geometry_mode: str = GEOMETRY_MODE_CENTERLINE

    @property
    def has_kml_boundary(self) -> bool:
        """Return whether the KML supplied its own left/right protection boundary."""
        return bool(self.left_boundary and self.right_boundary)


@dataclass(frozen=True)
class _KmlLineString:
    name: str
    description: str
    points: list[GeoPoint]


def parse_eosid_kml(path: str | Path) -> ParsedEosidKml:
    """Parse an EOSID KML file.

    Supported inputs are either one LineString centerline, or three LineStrings
    where the first is the centerline and the other two are Left/Right Splay
    protection boundaries.
    """
    kml_path = require_existing_file(path, "EOSID KML")
    root = _parse_kml_root(kml_path)
    line_strings = _extract_line_strings(root)
    if not line_strings:
        raise ValueError("EOSID KML 中未找到 LineString 轨迹或保护区")

    if len(line_strings) == 1:
        centerline = line_strings[0].points
        _require_minimum_points(centerline, "EOSID KML 中心线")
        return ParsedEosidKml(
            name=_extract_name(root, kml_path.stem),
            points=centerline,
        )

    boundary_lines = _classify_boundary_lines(line_strings)
    if boundary_lines is None:
        raise ValueError(
            "EOSID KML 中包含多个 LineString；请保留单条中心线，"
            "或提供中心线、Left Splay、Right Splay 三条线"
        )

    centerline, left_boundary, right_boundary = boundary_lines
    _require_minimum_points(centerline, "EOSID KML 中心线")
    _require_minimum_points(left_boundary, "EOSID KML 左边界")
    _require_minimum_points(right_boundary, "EOSID KML 右边界")
    return ParsedEosidKml(
        name=_extract_name(root, kml_path.stem),
        points=centerline,
        left_boundary=left_boundary,
        right_boundary=right_boundary,
        geometry_mode=GEOMETRY_MODE_KML_BOUNDARY,
    )


def _parse_kml_root(kml_path: Path) -> ElementTree.Element:
    try:
        text = kml_path.read_text(encoding="utf-8-sig")
        text = _XML_VERSION_100_RE.sub(r'\g<1>"1.0"', text, count=1)
        return ElementTree.fromstring(text)
    except ElementTree.ParseError as exc:
        raise ValueError(f"EOSID KML XML 格式不正确: {exc}") from exc
    except UnicodeError as exc:
        raise ValueError(f"EOSID KML 文件编码不是有效 UTF-8: {kml_path}") from exc
    except OSError as exc:
        raise ValueError(f"无法读取 EOSID KML: {kml_path}") from exc


def _extract_line_strings(root: ElementTree.Element) -> list[_KmlLineString]:
    result: list[_KmlLineString] = []
    for placemark in _iter_descendants_named(root, "Placemark"):
        name = _text_of_direct_child(placemark, "name")
        description = _text_of_direct_child(placemark, "description")
        for line_string in _iter_descendants_named(placemark, "LineString"):
            coordinates = _find_first_descendant_named(line_string, "coordinates")
            coordinate_text = (coordinates.text or "").strip() if coordinates is not None else ""
            if not coordinate_text:
                raise ValueError("EOSID KML LineString 缺少 coordinates 坐标")
            points = _parse_coordinates(coordinate_text)
            result.append(_KmlLineString(name=name, description=description, points=points))
    return result


def _classify_boundary_lines(
    line_strings: list[_KmlLineString],
) -> tuple[list[GeoPoint], list[GeoPoint], list[GeoPoint]] | None:
    if len(line_strings) != 3:
        return None

    centerline: _KmlLineString | None = None
    left_boundary: _KmlLineString | None = None
    right_boundary: _KmlLineString | None = None
    left_matches: list[_KmlLineString] = []
    right_matches: list[_KmlLineString] = []

    for line_string in line_strings:
        label = f"{line_string.name} {line_string.description}".lower()
        if "left" in label and "splay" in label:
            left_matches.append(line_string)
        elif "right" in label and "splay" in label:
            right_matches.append(line_string)

    if left_matches or right_matches:
        if len(left_matches) != 1 or len(right_matches) != 1:
            return None
        left_boundary = left_matches[0]
        right_boundary = right_matches[0]
        center_candidates = [
            line_string
            for line_string in line_strings
            if line_string is not left_boundary and line_string is not right_boundary
        ]
        if len(center_candidates) != 1:
            return None
        centerline = center_candidates[0] if center_candidates else None
    else:
        centerline, left_boundary, right_boundary = line_strings

    if centerline is None or left_boundary is None or right_boundary is None:
        return None
    return centerline.points, left_boundary.points, right_boundary.points


def _parse_coordinates(text: str) -> list[GeoPoint]:
    points: list[GeoPoint] = []
    for index, token in enumerate(text.split(), start=1):
        parts = token.split(",")
        if len(parts) < 2:
            raise ValueError(f"EOSID KML 第 {index} 个坐标不是 lon,lat[,alt] 格式")
        try:
            lon = float(parts[0])
            lat = float(parts[1])
            alt_m = float(parts[2]) if len(parts) >= 3 and parts[2] else 0.0
        except ValueError as exc:
            raise ValueError(f"EOSID KML 第 {index} 个坐标不是有效数字") from exc
        validate_lat_lon(lat, lon)
        point = GeoPoint(lat=lat, lon=lon, alt_m=alt_m)
        if points and haversine_m(points[-1].lat, points[-1].lon, point.lat, point.lon) <= DUPLICATE_POINT_TOLERANCE_M:
            continue
        points.append(point)
    return points


def _require_minimum_points(points: list[GeoPoint], label: str) -> None:
    if len(points) < 2:
        raise ValueError(f"{label} 至少需要两个不同的坐标点")


def _extract_name(root: ElementTree.Element, fallback: str) -> str:
    document = _find_first_descendant_named(root, "Document")
    name = _text_of_direct_child(document, "name") if document is not None else ""
    if not name:
        placemark = _find_first_descendant_named(root, "Placemark")
        name = _text_of_direct_child(placemark, "name") if placemark is not None else ""
    return name or fallback


def _iter_descendants_named(element: ElementTree.Element, name: str):
    for item in element.iter():
        if _local_name(item.tag) == name:
            yield item


def _find_first_descendant_named(element: ElementTree.Element, name: str) -> ElementTree.Element | None:
    for item in _iter_descendants_named(element, name):
        return item
    return None


def _text_of_direct_child(element: ElementTree.Element | None, name: str) -> str:
    if element is None:
        return ""
    for child in list(element):
        if _local_name(child.tag) == name:
            return (child.text or "").strip()
    return ""


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag
