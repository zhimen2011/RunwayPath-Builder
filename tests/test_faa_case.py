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
    normalize_faa_asn,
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
        self.assertIn("2282.00 ft AMSL", summary["FAA 总高"])
        self.assertIn("2282.00 ft AMSL", summary["实际采用障碍物总高"])


if __name__ == "__main__":
    unittest.main()
