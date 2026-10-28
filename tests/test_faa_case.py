"""Tests for FAA OE/AAA ASN parsing and total-height selection."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import load_workbook

from runway_path_builder.exporters.nearby_obstacle_search_exporter import (
    export_manual_ft_obstacle_search_xlsx,
)
from runway_path_builder.parsers.faa_case import (
    faa_case_url,
    format_faa_dms,
    normalize_faa_asn,
    parse_faa_asn_input,
    parse_faa_case_xml,
)
from runway_path_builder.services.obstacle_check import (
    ManualFtObstacle,
    NearbyAirportManualFtSearchResult,
)


SAMPLE_XML = b"""<?xml version=\"1.0\" encoding=\"UTF-8\"?>
<caseData><OECase>
<asn>2026-AWP-13311-OE</asn><caseType>OE</caseType><statusCode>WRK-Part77</statusCode>
<siteElevationProposed>2212</siteElevationProposed><aglStructureHeight>70</aglStructureHeight>
<structureDescription>Linkbelt HTC86100</structureDescription><structureType>CRANE$FIXED</structureType>
<locatorId>LAS</locatorId><nearestAirportName>HARRY REID INTL</nearestAirportName>
<latitude>36.07014853</latitude><longitude>-115.17350706</longitude><latLongAccuracy>4D</latLongAccuracy>
<amslOverallHeightProposed>2282</amslOverallHeightProposed>
</OECase></caseData>"""


class FaaCaseTests(unittest.TestCase):
    def test_expands_inclusive_thru_examples(self):
        first = parse_faa_asn_input("(2026-AWP-1326 THRU 1330-NRA)")
        second = parse_faa_asn_input("（2026- AWP-1961 THRU 1978-NRA）")
        self.assertEqual(len(first.asns), 5)
        self.assertEqual(first.asns[0], "2026-AWP-1326-NRA")
        self.assertEqual(first.asns[-1], "2026-AWP-1330-NRA")
        self.assertEqual(len(second.asns), 18)
        self.assertEqual(second.normalized_input, "2026-AWP-1961 THRU 1978-NRA")

    def test_range_accepts_prefix_case_and_hyphen_spaces(self):
        parsed = parse_faa_asn_input(" ASN： （2026 - awp - 1326 thru 1330 - nra） ")
        self.assertEqual(len(parsed.asns), 5)
        self.assertEqual(parsed.normalized_input, "2026-AWP-1326 THRU 1330-NRA")
        single = parse_faa_asn_input("(asn: 2026 - awp - 1326 - nra)")
        self.assertEqual(single.asns, ("2026-AWP-1326-NRA",))

    def test_range_preserves_original_input_and_supports_single_member(self):
        original = " （2026-AWP-1326 THRU 1326-NRA） "
        parsed = parse_faa_asn_input(original)
        self.assertEqual(parsed.original_input, original)
        self.assertEqual(parsed.asns, ("2026-AWP-1326-NRA",))

    def test_notice_layout_whitespace_does_not_split_one_range(self):
        expected = tuple(f"2026-AWP-{number}-NRA" for number in range(1340, 1348))
        for whitespace in ("\n", "\r\n", "\r", "\t", "  ", "\u00a0", "\u3000", "\u2028", "\u2029"):
            for value in (
                f"2026-{whitespace}AWP-1340 THRU 1347-NRA",
                f"（{whitespace}2026-{whitespace}AWP-1340{whitespace}THRU{whitespace}1347-NRA{whitespace}）",
                f" ASN:{whitespace}(2026 -{whitespace}awp - 1340 thru 1347 - nra) ",
            ):
                with self.subTest(value=value):
                    parsed = parse_faa_asn_input(value)
                    self.assertEqual(parsed.asns, expected)
                    self.assertEqual(parsed.normalized_input, "2026-AWP-1340 THRU 1347-NRA")
                    self.assertEqual(parsed.original_input, value)

    def test_single_asn_accepts_notice_line_wrapping(self):
        original = "(ASN:\r\n2026-\n AWP -\t1340-\r\nNRA)"
        parsed = parse_faa_asn_input(original)
        self.assertEqual(parsed.asns, ("2026-AWP-1340-NRA",))
        self.assertEqual(parsed.original_input, original)

    def test_notice_whitespace_does_not_join_number_or_letter_fragments(self):
        for value in (
            "20\n26-AWP-1340 THRU 1347-NRA",
            "2026-A\nWP-1340 THRU 1347-NRA",
            "2026-AWP-13\n40 THRU 1347-NRA",
            "2026-AWP-1340 TH\nRU 1347-NRA",
            "(2026-\nAWP-1340 THRU 1347-NRA",
            "NOTAM OBST\n2026-AWP-1340 THRU 1347-NRA",
        ):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "格式"):
                parse_faa_asn_input(value)

    def test_multiple_entries_remain_rejected_after_whitespace_normalization(self):
        for value in (
            "2026-AWP-1340-NRA\r\n2026-AWP-1347-NRA",
            "2026-AWP-1340 THRU 1347-NRA\n2026-AWP-1350 THRU 1352-NRA",
            "2026-AWP-1340 THRU 1347\nTHRU 1352-NRA",
        ):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "多个编号或范围"):
                parse_faa_asn_input(value)

    def test_range_rejects_reverse_and_over_limit(self):
        with self.assertRaisesRegex(ValueError, "不能倒序"):
            parse_faa_asn_input("2026-AWP-1330 THRU 1326-NRA")
        with self.assertRaisesRegex(ValueError, "最多 100.*101"):
            parse_faa_asn_input("2026-AWP-1326 THRU 1426-NRA")
        self.assertEqual(len(parse_faa_asn_input("2026-AWP-1326 THRU 1425-NRA").asns), 100)

    def test_range_does_not_guess_partial_or_multiple_inputs(self):
        for value in (
            "2026-AWP-1326 THRU 1330",
            "2026-AWP-1326 THRU 1330-NRA and 2026-AWP-1331-NRA",
            "2026-AWP-1326 THRU 1330 THRU 1333-NRA",
            "(2026-AWP-1326 THRU 1330-NRA",
            "2026-AWP-1326-NRA\n2026-AWP-1330-NRA",
            "2026-AWP-1326 THRU 2026-AWP-1330-NRA",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_faa_asn_input(value)
        with self.assertRaises(ValueError):
            normalize_faa_asn("2026-AWP-1326 THRU 1330-NRA")

    def test_normalizes_asn_prefix_and_builds_official_url(self):
        asn = normalize_faa_asn("  asn: 2026-awp-13311-oe ")
        self.assertEqual(asn, "2026-AWP-13311-OE")
        self.assertEqual(faa_case_url(asn), "https://oeaaa.faa.gov/oeaaa/services/case/2026-AWP-13311-OE")

    def test_rejects_invalid_asn(self):
        with self.assertRaisesRegex(ValueError, "FAA ASN 格式"):
            normalize_faa_asn("AWP-13311")

    def test_uses_total_amsl_height_not_site_elevation_or_agl(self):
        record = parse_faa_case_xml(SAMPLE_XML, "2026-AWP-13311-OE")
        self.assertEqual(record.site_elevation_proposed_ft, 2212.0)
        self.assertEqual(record.agl_structure_height_ft, 70.0)
        self.assertEqual(record.calculation_height_ft, 2282.0)
        self.assertIn("amslOverallHeightProposed", record.calculation_height_source)
        self.assertEqual(record.api_coordinate, "36.07014853, -115.17350706")
        self.assertEqual(record.website_coordinate, "36°04′12.53″N 115°10′24.63″W")

    def test_rejects_multiple_case_records_without_selecting_one(self):
        payload = SAMPLE_XML.replace(b"</caseData>", SAMPLE_XML.split(b"<caseData>", 1)[1])
        with self.assertRaisesRegex(ValueError, "返回 2 条记录.*停止处理"):
            parse_faa_case_xml(payload, "2026-AWP-13311-OE")

    def test_rejects_duplicate_obstacle_fields_without_overwriting(self):
        payload = SAMPLE_XML.replace(
            b"<latitude>36.07014853</latitude>",
            b"<latitude>36.07014853</latitude><latitude>36.07014854</latitude>",
        )
        with self.assertRaisesRegex(ValueError, "重复障碍物关键字段.*latitude"):
            parse_faa_case_xml(payload, "2026-AWP-13311-OE")

    def test_faa_dms_rounds_and_carries_seconds(self):
        self.assertEqual(format_faa_dms(36.07014853, "latitude"), "36°04′12.53″N")
        self.assertEqual(format_faa_dms(-115.17350706, "longitude"), "115°10′24.63″W")
        self.assertEqual(format_faa_dms(12 + 59 / 60 + 59.999 / 3600, "latitude"), "13°00′00.00″N")

    def test_prefers_determined_total_height(self):
        payload = SAMPLE_XML.replace(
            b"<amslOverallHeightProposed>2282</amslOverallHeightProposed>",
            b"<amslOverallHeightProposed>2282</amslOverallHeightProposed><amslOverallHeightDet>2275</amslOverallHeightDet>",
        )
        record = parse_faa_case_xml(payload, "2026-AWP-13311-OE")
        self.assertEqual(record.calculation_height_ft, 2275.0)
        self.assertIn("amslOverallHeightDet", record.calculation_height_source)

    def test_empty_case_data_is_not_found(self):
        with self.assertRaisesRegex(ValueError, "未找到"):
            parse_faa_case_xml(b"<caseData/>", "2026-AWP-13311-OE")

    def test_nra_created_date_is_used_as_date_entered_fallback(self):
        payload = b"""<caseData><NRACase><asn>2021-AWP-3291-NRA</asn>
        <latitude>36.1</latitude><longitude>-115.1</longitude>
        <amslOverallHeightProposed>100</amslOverallHeightProposed>
        <createdDate>2021-09-01</createdDate></NRACase></caseData>"""
        record = parse_faa_case_xml(payload, "2021-AWP-3291-NRA")
        self.assertEqual(record.date_entered, "2021-09-01")

    def test_export_keeps_faa_total_height_trace(self):
        record = parse_faa_case_xml(SAMPLE_XML, "2026-AWP-13311-OE")
        obstacle = ManualFtObstacle(
            latitude=record.latitude,
            longitude=record.longitude,
            elevation_ft=record.calculation_height_ft or 0.0,
            elevation_m=0.0,
            original_input=record.asn,
            faa_case=record,
        )
        result = NearbyAirportManualFtSearchResult(
            obstacle=obstacle,
            candidate_radius_m=100_000.0,
            candidate_airport_icaos=[],
            matches=[],
            manual_reviews=[],
        )
        with TemporaryDirectory() as directory:
            output = export_manual_ft_obstacle_search_xlsx(result, Path(directory) / "faa.xlsx")
            workbook = load_workbook(output, data_only=True)
            try:
                summary = {
                    worksheet_row[0]: worksheet_row[1]
                    for worksheet_row in workbook["定位摘要"].iter_rows(values_only=True)
                    if worksheet_row[0]
                }
            finally:
                workbook.close()
        self.assertEqual(summary["FAA ASN"], "2026-AWP-13311-OE")
        self.assertEqual(summary["FAA 官网式坐标"], "36°04′12.53″N 115°10′24.63″W")
        self.assertIn("36.07014853, -115.17350706", summary["FAA API 原始坐标"])
        self.assertIn("2282.00 ft AMSL", summary["FAA 总高"])
        self.assertIn("2282.00 ft AMSL", summary["实际采用障碍物总高"])


if __name__ == "__main__":
    unittest.main()
