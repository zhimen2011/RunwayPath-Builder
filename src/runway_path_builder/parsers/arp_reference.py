"""Parsing for manually entered airport reference point coordinates."""

from __future__ import annotations

import re
from dataclasses import dataclass

from runway_path_builder.services.geometry import validate_lat_lon


@dataclass(frozen=True)
class ArpReference:
    """A user-supplied airport reference point in WGS84 decimal degrees."""

    latitude: float
    longitude: float
    latitude_input: str = ""
    longitude_input: str = ""


@dataclass(frozen=True)
class CoordinatePair:
    """A parsed WGS84 coordinate pair from one pasted line."""

    latitude: float
    longitude: float
    original_input: str = ""


def parse_arp_reference(latitude_text: str, longitude_text: str) -> ArpReference:
    """Parse manual reference point coordinates in compact DMS or decimal-degree form."""
    latitude_input = str(latitude_text).strip()
    longitude_input = str(longitude_text).strip()
    if not latitude_input or not longitude_input:
        raise ValueError("请输入基准点纬度和经度")

    latitude = parse_arp_coordinate(latitude_input, "latitude")
    longitude = parse_arp_coordinate(longitude_input, "longitude")
    validate_lat_lon(latitude, longitude)
    return ArpReference(
        latitude=latitude,
        longitude=longitude,
        latitude_input=latitude_input,
        longitude_input=longitude_input,
    )


def parse_arp_reference_line(value: str) -> ArpReference:
    """Parse a reference point coordinate pair from one pasted line."""
    pair = parse_coordinate_pair(value, "基准点坐标")
    return ArpReference(
        latitude=pair.latitude,
        longitude=pair.longitude,
        latitude_input=pair.original_input,
        longitude_input=pair.original_input,
    )


def parse_coordinate_pair(value: str, label: str = "坐标") -> CoordinatePair:
    """Parse one pasted coordinate line into latitude and longitude."""
    original = str(value).strip()
    if not original:
        raise ValueError(f"{label}不能为空")
    tokens = _coordinate_tokens(original)
    if len(tokens) != 2:
        raise ValueError(f"{label}需要包含一组纬度和经度")

    first_axis = _token_axis(tokens[0])
    second_axis = _token_axis(tokens[1])
    if first_axis and second_axis:
        if first_axis == second_axis:
            raise ValueError(f"{label}中经纬度方向重复")
        latitude_token = tokens[0] if first_axis == "latitude" else tokens[1]
        longitude_token = tokens[0] if first_axis == "longitude" else tokens[1]
    elif first_axis or second_axis:
        known_axis = first_axis or second_axis
        known_token = tokens[0] if first_axis else tokens[1]
        other_token = tokens[1] if first_axis else tokens[0]
        if known_axis == "latitude":
            latitude_token = known_token
            longitude_token = other_token
        else:
            latitude_token = other_token
            longitude_token = known_token
    else:
        latitude_token, longitude_token = tokens

    latitude = parse_coordinate(latitude_token, "latitude", f"{label}纬度")
    longitude = parse_coordinate(longitude_token, "longitude", f"{label}经度")
    validate_lat_lon(latitude, longitude)
    return CoordinatePair(latitude=latitude, longitude=longitude, original_input=original)


def parse_arp_coordinate(value: str, axis: str) -> float:
    """Parse one reference point coordinate in compact DMS or signed decimal degrees."""
    label = "基准点纬度" if axis == "latitude" else "基准点经度"
    return parse_coordinate(value, axis, label)


def parse_obstacle_coordinate(value: str, axis: str) -> float:
    """Parse one manual obstacle coordinate in DMS or decimal-degree form."""
    label = "障碍物纬度" if axis == "latitude" else "障碍物经度"
    return parse_coordinate(value, axis, label)


def parse_coordinate(value: str, axis: str, label: str) -> float:
    """Parse one coordinate with an explicit user-facing field label."""
    if axis not in {"latitude", "longitude"}:
        raise ValueError(f"不支持的坐标轴: {axis}")

    text = _normalize_dms_decimal_commas(str(value).strip().upper())
    if not text:
        raise ValueError(f"{label}不能为空")

    dms_value = _parse_dms(text, axis, label)
    if dms_value is not None:
        _validate_axis(dms_value, axis, label)
        return dms_value

    decimal_match = re.fullmatch(
        r"(?:(?P<prefix>[NSEW]))?(?P<number>[+-]?\d+(?:\.\d+)?)(?:(?P<suffix>[NSEW]))?",
        text,
    )
    if decimal_match is None:
        raise ValueError(
            f"{label}格式不正确；请使用 N362836.7、520757.9N 或十进制度"
        )

    prefix = decimal_match.group("prefix")
    suffix = decimal_match.group("suffix")
    if prefix and suffix and prefix != suffix:
        raise ValueError(f"{label}方向字母不一致")
    hemisphere = prefix or suffix
    number_text = decimal_match.group("number")
    if hemisphere and not _hemisphere_matches_axis(hemisphere, axis):
        raise ValueError(f"{label}方向字母不正确: {hemisphere}")
    number = float(number_text)
    if hemisphere:
        if number < 0.0:
            raise ValueError(f"带方向字母的{label}不能使用负数")
        number = _apply_hemisphere(number, hemisphere)
    _validate_axis(number, axis, label)
    return number


def _parse_dms(text: str, axis: str, label: str) -> float | None:
    if text.startswith(("+", "-")) and re.search(r"[NSEW]", text):
        raise ValueError(f"带方向字母的{label}不能使用正负号")
    compact = re.sub(r"[\s°º'\"′″:\-]+", "", text)
    degrees_pattern = r"\d{2}" if axis == "latitude" else r"\d{3}"
    hemispheres = "NS" if axis == "latitude" else "EW"
    prefix_match = re.fullmatch(
        rf"([{hemispheres}])({degrees_pattern})(\d{{2}})(\d{{2}}(?:\.\d+)?)",
        compact,
    )
    suffix_match = re.fullmatch(
        rf"({degrees_pattern})(\d{{2}})(\d{{2}}(?:\.\d+)?)([{hemispheres}])",
        compact,
    )
    if prefix_match is not None:
        hemisphere, degrees_text, minutes_text, seconds_text = prefix_match.groups()
    elif suffix_match is not None:
        degrees_text, minutes_text, seconds_text, hemisphere = suffix_match.groups()
    else:
        return None

    degrees = int(degrees_text)
    minutes = int(minutes_text)
    seconds = float(seconds_text)
    if minutes >= 60 or seconds >= 60:
        raise ValueError(f"{label}的分和秒必须小于 60")

    value = degrees + minutes / 60.0 + seconds / 3600.0
    return _apply_hemisphere(value, hemisphere)


def _coordinate_tokens(value: str) -> list[str]:
    normalized = _normalize_dms_decimal_commas(value.strip().upper())
    if re.search(r"[,;/，；、]", normalized):
        return [token for token in re.split(r"[,;/，；、]+", normalized) if token.strip()]
    tokens = [token for token in normalized.split() if token.strip()]
    if len(tokens) == 1:
        compact_tokens = _compact_dms_pair_tokens(tokens[0])
        if compact_tokens is not None:
            return compact_tokens
    return tokens


def _compact_dms_pair_tokens(value: str) -> list[str] | None:
    latitude_suffix = r"\d{6}(?:\.\d+)?[NS]"
    longitude_suffix = r"\d{7}(?:\.\d+)?[EW]"
    latitude_prefix = r"[NS]\d{6}(?:\.\d+)?"
    longitude_prefix = r"[EW]\d{7}(?:\.\d+)?"
    patterns = (
        rf"({latitude_suffix})({longitude_suffix})",
        rf"({longitude_suffix})({latitude_suffix})",
        rf"({latitude_prefix})({longitude_prefix})",
        rf"({longitude_prefix})({latitude_prefix})",
    )
    for pattern in patterns:
        match = re.fullmatch(pattern, value)
        if match is not None:
            return [match.group(1), match.group(2)]
    return None


def _normalize_dms_decimal_commas(value: str) -> str:
    """Treat commas inside compact DMS seconds as decimal separators."""
    text = re.sub(r"([NS]\d{6}|[EW]\d{7}),(?=\d)", r"\1.", value)
    text = re.sub(r"(\d{6}),(\d+[NS])", r"\1.\2", text)
    return re.sub(r"(\d{7}),(\d+[EW])", r"\1.\2", text)


def _token_axis(token: str) -> str | None:
    text = token.strip().upper()
    if re.fullmatch(r"(?:[NS][+-]?\d.*|[+-]?\d.*[NS])", text):
        return "latitude"
    if re.fullmatch(r"(?:[EW][+-]?\d.*|[+-]?\d.*[EW])", text):
        return "longitude"
    return None


def _hemisphere_matches_axis(hemisphere: str, axis: str) -> bool:
    return hemisphere in ({"N", "S"} if axis == "latitude" else {"E", "W"})


def _apply_hemisphere(value: float, hemisphere: str) -> float:
    return -value if hemisphere in {"S", "W"} else value


def _validate_axis(value: float, axis: str, _label: str) -> None:
    if axis == "latitude":
        validate_lat_lon(value, 0.0)
    else:
        validate_lat_lon(0.0, value)
