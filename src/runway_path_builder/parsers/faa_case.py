"""FAA OE/AAA public ASN record parsing helpers."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.error import URLError
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from runway_path_builder.services.geometry import validate_lat_lon


FAA_CASE_ENDPOINT = "https://oeaaa.faa.gov/oeaaa/services/case/{asn}"
_ASN_PATTERN = re.compile(r"^(?P<year>\d{4})-(?P<region>[A-Z]{3})-(?P<sequence>\d+)-(?P<case_type>OE|NRA)$")
_ASN_RANGE_PATTERN = re.compile(
    r"^(?P<year>[0-9]{4})-(?P<region>[A-Z]{3})-"
    r"(?P<start>[0-9]+)\s+THRU\s+(?P<end>[0-9]+)-(?P<case_type>OE|NRA)$"
)
MAX_FAA_BATCH_SIZE = 100


@dataclass(frozen=True)
class FaaAsnInput:
    """A validated single ASN or one inclusive range of independent ASNs."""

    original_input: str
    normalized_input: str
    asns: tuple[str, ...]


def parse_faa_asn_input(value: str) -> FaaAsnInput:
    """Expand an FAA THRU range without relaxing the existing single ASN API."""
    original = str(value)
    # Notices often wrap a single ASN/range across lines. Treat layout
    # whitespace uniformly, without joining separate number/letter fragments.
    normalized = re.sub(r"\s+", " ", original).strip().upper()
    # Permit either ASN: (range) or (ASN: range); reject unbalanced wrappers.
    normalized = re.sub(r"^ASN\s*[:：-]?\s*", "", normalized)
    for opening, closing in (("(", ")"), ("（", "）")):
        if normalized.startswith(opening) and normalized.endswith(closing):
            normalized = normalized[1:-1].strip()
            break
    normalized = re.sub(r"^ASN\s*[:：-]?\s*", "", normalized)
    normalized = re.sub(r"\s*-\s*", "-", normalized)
    normalized = re.sub(r"\s+", " ", normalized)
    match = _ASN_RANGE_PATTERN.fullmatch(normalized)
    if match is None:
        if (
            len(re.findall(r"(?<![A-Z0-9])[0-9]{4}-[A-Z]{3}-[0-9]+", normalized)) > 1
            or len(re.findall(r"\bTHRU\b", normalized)) > 1
        ):
            raise ValueError("检测到多个编号或范围，请一次输入一个 ASN 或一段 THRU 范围；同一范围可以换行")
        try:
            asn = normalize_faa_asn(normalized)
        except ValueError as exc:
            raise ValueError(
                "FAA ASN 格式应为 YYYY-区域-序号-OE/NRA，"
                "或 YYYY-区域-起号 THRU 止号-OE/NRA；请检查编号是否完整、括号是否成对"
            ) from exc
        return FaaAsnInput(original, asn, (asn,))
    start, end = int(match["start"]), int(match["end"])
    if end < start:
        raise ValueError("FAA THRU 范围不能倒序：止号必须大于或等于起号")
    count = end - start + 1
    if count > MAX_FAA_BATCH_SIZE:
        raise ValueError(f"FAA 单批最多 {MAX_FAA_BATCH_SIZE} 个编号，本次为 {count} 个，请拆分查询")
    # Preserve explicit leading zeroes when a notice uses fixed-width numbering.
    width = len(match["start"]) if match["start"].startswith("0") else 0
    prefix = f'{match["year"]}-{match["region"]}-'
    suffix = f'-{match["case_type"]}'
    asns = tuple(f"{prefix}{sequence:0{width}d}{suffix}" for sequence in range(start, end + 1))
    normalized = f'{prefix}{match["start"]} THRU {match["end"]}{suffix}'
    return FaaAsnInput(original, normalized, asns)


@dataclass(frozen=True)
class FaaCaseRecord:
    """The FAA public case fields needed for obstacle screening and traceability."""

    asn: str
    case_type: str
    status_code: str
    latitude: float
    longitude: float
    raw_latitude: str
    raw_longitude: str
    overall_height_proposed_ft: float | None
    overall_height_determined_ft: float | None
    site_elevation_proposed_ft: float | None
    agl_structure_height_ft: float | None
    agl_structure_height_determined_ft: float | None
    structure_type: str
    structure_description: str
    nearest_airport_name: str
    locator_id: str
    nearest_city: str
    nearest_state: str
    lat_long_accuracy: str
    date_entered: str
    date_completed: str
    queried_at_utc: str

    @property
    def calculation_height_ft(self) -> float | None:
        """Return the total obstacle elevation used by the vertical profile."""
        if self.overall_height_determined_ft is not None:
            return self.overall_height_determined_ft
        return self.overall_height_proposed_ft

    @property
    def calculation_height_source(self) -> str:
        if self.overall_height_determined_ft is not None:
            return "FAA 确认总高 amslOverallHeightDet"
        if self.overall_height_proposed_ft is not None:
            return "FAA 申报总高 amslOverallHeightProposed"
        return "FAA 未提供总高"

    @property
    def source_url(self) -> str:
        return faa_case_url(self.asn)

    @property
    def website_coordinate(self) -> str:
        """Return the FAA website-style DMS rendering of the API coordinate."""
        return f"{format_faa_dms(self.latitude, 'latitude')} {format_faa_dms(self.longitude, 'longitude')}"

    @property
    def api_coordinate(self) -> str:
        """Return the unmodified decimal-degree text delivered by FAA."""
        return f"{self.raw_latitude}, {self.raw_longitude}"


def normalize_faa_asn(value: str) -> str:
    """Normalize and validate an OE/AAA public case ASN."""
    normalized = str(value).strip().upper()
    normalized = re.sub(r"^ASN\s*[:：-]?\s*", "", normalized)
    if _ASN_PATTERN.fullmatch(normalized) is None:
        raise ValueError("FAA ASN 格式应为 YYYY-区域-序号-OE 或 YYYY-区域-序号-NRA")
    return normalized


def faa_case_url(asn: str) -> str:
    """Build the official public FAA endpoint URL for one normalized ASN."""
    return FAA_CASE_ENDPOINT.format(asn=normalize_faa_asn(asn))


def fetch_faa_case(asn: str, *, timeout_s: float = 15.0) -> FaaCaseRecord:
    """Fetch one public FAA case record over HTTPS and parse its XML response."""
    normalized_asn = normalize_faa_asn(asn)
    request = Request(
        faa_case_url(normalized_asn),
        headers={"Accept": "application/xml", "User-Agent": "RunwayPathBuilder/1.0"},
    )
    try:
        with urlopen(request, timeout=timeout_s) as response:
            payload = response.read()
    except (OSError, URLError) as exc:
        raise ValueError(f"FAA 查询失败：{exc.reason if isinstance(exc, URLError) else exc}") from exc
    return parse_faa_case_xml(payload, normalized_asn)


def parse_faa_case_xml(payload: bytes | str, requested_asn: str) -> FaaCaseRecord:
    """Parse one FAA public-case XML response without performing network I/O."""
    asn = normalize_faa_asn(requested_asn)
    try:
        root = ElementTree.fromstring(payload)
    except ElementTree.ParseError as exc:
        raise ValueError("FAA 返回的数据不是有效 XML") from exc

    case_elements = [element for element in root.iter() if _local_name(element.tag) in {"OECase", "NRACase"}]
    if not case_elements:
        raise ValueError(f"FAA 未找到 ASN {asn} 对应的记录")
    if len(case_elements) != 1:
        raise ValueError(
            f"FAA ASN {asn} 返回 {len(case_elements)} 条记录，软件已停止处理；请到 FAA 官网核实后再查询"
        )
    case_element = case_elements[0]

    values = _case_values(case_element)
    returned_asn = normalize_faa_asn(values.get("asn", asn))
    if returned_asn != asn:
        raise ValueError("FAA 返回记录的 ASN 与请求不一致")
    raw_latitude = values.get("latitude", "")
    raw_longitude = values.get("longitude", "")
    latitude = _required_number(values, "latitude", "FAA 纬度")
    longitude = _required_number(values, "longitude", "FAA 经度")
    validate_lat_lon(latitude, longitude)

    return FaaCaseRecord(
        asn=returned_asn,
        case_type=values.get("caseType", ""),
        status_code=values.get("statusCode", ""),
        latitude=latitude,
        longitude=longitude,
        raw_latitude=raw_latitude,
        raw_longitude=raw_longitude,
        overall_height_proposed_ft=_optional_number(values, "amslOverallHeightProposed"),
        overall_height_determined_ft=_optional_number(values, "amslOverallHeightDet"),
        site_elevation_proposed_ft=_optional_number(values, "siteElevationProposed"),
        agl_structure_height_ft=_optional_number(values, "aglStructureHeight"),
        agl_structure_height_determined_ft=_optional_number(values, "aglStructureHeightDet"),
        structure_type=values.get("structureType", ""),
        structure_description=values.get("structureDescription", ""),
        nearest_airport_name=values.get("nearestAirportName", ""),
        locator_id=values.get("locatorId", ""),
        nearest_city=values.get("nearestCity", ""),
        nearest_state=values.get("nearestState", ""),
        lat_long_accuracy=values.get("latLongAccuracy", ""),
        date_entered=values.get("dateEntered") or values.get("createdDate", ""),
        date_completed=values.get("dateCompleted", ""),
        queried_at_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


_SINGLE_VALUE_CASE_FIELDS = {
    "asn", "latitude", "longitude", "structureType", "structureDescription",
    "amslOverallHeightProposed", "amslOverallHeightDet", "siteElevationProposed",
    "aglStructureHeight", "aglStructureHeightDet",
}


def _case_values(case_element: ElementTree.Element) -> dict[str, str]:
    """Read a case without silently overwriting duplicate obstacle fields."""
    values: dict[str, str] = {}
    repeated: set[str] = set()
    for element in case_element:
        key = _local_name(element.tag)
        value = (element.text or "").strip()
        if key in _SINGLE_VALUE_CASE_FIELDS and key in values:
            repeated.add(key)
        values[key] = value
    if repeated:
        fields = "、".join(sorted(repeated))
        raise ValueError(
            f"FAA 返回记录含重复障碍物关键字段（{fields}），软件已停止处理；请到 FAA 官网核实"
        )
    return values


def format_faa_dms(value: float, axis: str) -> str:
    """Format decimal degrees as FAA website-style DMS with centisecond precision."""
    if axis == "latitude":
        hemisphere = "N" if value >= 0.0 else "S"
        width, maximum = 2, 90
    elif axis == "longitude":
        hemisphere = "E" if value >= 0.0 else "W"
        width, maximum = 3, 180
    else:
        raise ValueError(f"未知坐标轴：{axis}")
    total_centiseconds = int(round(abs(float(value)) * 3600.0 * 100))
    total_centiseconds = min(total_centiseconds, maximum * 3600 * 100)
    degrees, remainder = divmod(total_centiseconds, 3600 * 100)
    minutes, centiseconds = divmod(remainder, 60 * 100)
    seconds = centiseconds / 100.0
    return f"{degrees:0{width}d}°{minutes:02d}′{seconds:05.2f}″{hemisphere}"


def _required_number(values: dict[str, str], key: str, label: str) -> float:
    value = _optional_number(values, key)
    if value is None:
        raise ValueError(f"FAA 记录缺少{label}")
    return value


def _optional_number(values: dict[str, str], key: str) -> float | None:
    text = values.get(key, "")
    if not text:
        return None
    try:
        value = float(text)
    except ValueError as exc:
        raise ValueError(f"FAA 字段 {key} 不是有效数字") from exc
    if not math.isfinite(value):
        raise ValueError(f"FAA 字段 {key} 不是有效数字")
    return value
