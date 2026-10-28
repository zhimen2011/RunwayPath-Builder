"""FAA exports retain per-ASN identity and the complete processing audit."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest
from xml.etree import ElementTree

from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.exporters.faa_batch_exporter import (
    export_faa_batch_kml,
    export_faa_batch_manifest_xlsx,
    export_faa_batch_xlsx,
)
from runway_path_builder.parsers.faa_case import parse_faa_case_xml
from runway_path_builder.parsers.nav_records import RunwayRecord
from runway_path_builder.services.faa_batch import (
    FaaBatchItem,
    FaaBatchResult,
    FaaBatchSnapshot,
)
from runway_path_builder.services.manual_result_selection import (
    FAA_BATCH_FT_KIND,
    MANUAL_REVIEWS_COLLECTION,
    MATCHES_COLLECTION,
    ManualResultSelectionRef,
    filter_manual_final_result,
    manual_final_result_row_count,
)
from runway_path_builder.services.obstacle_check import (
    ManualFtObstacle,
    ManualObstaclePoint,
    NearbyAirportHorizontalMatch,
    NearbyAirportHorizontalSearchResult,
    NearbyAirportManualFtMatch,
    NearbyAirportManualFtSearchResult,
    NearbySearchDatabase,
    _CheckArea,
    _check_manual_ft_obstacle_against_area,
    _check_point_against_area,
)
from runway_path_builder.services.runway_path_area import (
    PathAreaParameters,
    build_runway_path_area,
)
from runway_path_builder.storage.eosid_route_store import StoredEosidRoute


NAMESPACES = {"k": "http://www.opengis.net/kml/2.2"}


class FaaBatchSelectionTests(unittest.TestCase):
    def test_selection_keeps_full_manifest_and_uses_original_asn_identity(self):
        batch = _batch()
        # These references may arrive in any order after table sorting.
        selected = filter_manual_final_result(batch, [
            ManualResultSelectionRef(FAA_BATCH_FT_KIND, MANUAL_REVIEWS_COLLECTION, 0, 1),
            ManualResultSelectionRef(FAA_BATCH_FT_KIND, MATCHES_COLLECTION, 0, 0),
            ManualResultSelectionRef(FAA_BATCH_FT_KIND, MATCHES_COLLECTION, 0, 0),
        ])
        self.assertIs(selected.items, batch.items)
        self.assertEqual(selected.export_selection, (
            (batch.items[0].asn, MATCHES_COLLECTION, 0),
            (batch.items[1].asn, MANUAL_REVIEWS_COLLECTION, 0),
        ))
        self.assertEqual(manual_final_result_row_count(selected), 2)
        yielded = list(selected.iter_final_results())
        self.assertEqual([row[0] for row in yielded], [0, 1])
        self.assertEqual(yielded[0][2].obstacle.elevation_ft, 200)
        self.assertEqual(yielded[1][2].obstacle.elevation_ft, 320)
        self.assertEqual(len(batch.items[1].final_result.matches), 1)

    def test_invalid_references_cannot_select_other_items_or_expand_selection(self):
        batch = _batch()
        selected = filter_manual_final_result(batch, [
            ManualResultSelectionRef("other_kind", MATCHES_COLLECTION, 0, 0),
            ManualResultSelectionRef(FAA_BATCH_FT_KIND, MATCHES_COLLECTION, 0, -1),
            ManualResultSelectionRef(FAA_BATCH_FT_KIND, MATCHES_COLLECTION, 0, 3),
            ManualResultSelectionRef(FAA_BATCH_FT_KIND, MATCHES_COLLECTION, -1, 0),
            ManualResultSelectionRef(FAA_BATCH_FT_KIND, MATCHES_COLLECTION, 20, 0),
            ManualResultSelectionRef(FAA_BATCH_FT_KIND, MATCHES_COLLECTION, 0, 2),
            ManualResultSelectionRef(FAA_BATCH_FT_KIND, "unknown", 0, 0),
        ])
        self.assertEqual(selected.export_selection, ())
        self.assertEqual(manual_final_result_row_count(selected), 0)
        self.assertEqual(len(selected.items), 3)
        selected_again = filter_manual_final_result(selected, [
            ManualResultSelectionRef(FAA_BATCH_FT_KIND, MATCHES_COLLECTION, 0, 0)
        ])
        self.assertEqual(manual_final_result_row_count(selected_again), 0)


class FaaBatchExportTests(unittest.TestCase):
    def test_excel_keeps_distinct_asn_heights_and_full_manifest_when_selected(self):
        batch = _batch()
        selected = filter_manual_final_result(batch, [
            ManualResultSelectionRef(FAA_BATCH_FT_KIND, MANUAL_REVIEWS_COLLECTION, 0, 1),
            ManualResultSelectionRef(FAA_BATCH_FT_KIND, MATCHES_COLLECTION, 0, 0),
        ])
        with TemporaryDirectory() as directory:
            output = export_faa_batch_xlsx(selected, Path(directory) / "batch.xlsx")
            workbook = load_workbook(output, data_only=True)
            try:
                manifest = _dict_rows(workbook["编号处理清单"])
                matches = _dict_rows(workbook["命中航径区"])
                reviews = _dict_rows(workbook["人工复核"])
                summary = dict(workbook["批次摘要"].values)
                snapshot = dict(workbook["参数与来源"].values)
            finally:
                workbook.close()
        self.assertEqual([row["FAA ASN"] for row in manifest], [item.asn for item in batch.items])
        self.assertEqual([row["本次导出详细行数"] for row in manifest], [1, 1, 0])
        self.assertEqual([row["已计算详细行数"] for row in manifest], [1, 2, 0])
        self.assertEqual(matches[0]["采用总高（ft AMSL）"], 200)
        self.assertEqual(reviews[0]["采用总高（ft AMSL）"], 320)
        self.assertEqual(matches[0]["跑道"], reviews[0]["跑道"])
        self.assertNotEqual(matches[0]["FAA ASN"], reviews[0]["FAA ASN"])
        self.assertEqual(reviews[0]["人工覆盖高度"], "是")
        self.assertEqual(manifest[1]["FAA 申报总高（ft AMSL）"], 300)
        self.assertEqual(manifest[2]["查询状态"], "查询失败")
        self.assertIsNone(manifest[2]["纬度（WGS84）"])
        self.assertIsNone(manifest[2]["经度（WGS84）"])
        self.assertEqual(manifest[2]["查询错误"], "FAA 超时")
        self.assertIn("仅勾选", summary["详细结果范围"])
        self.assertEqual(summary["导出命中航径区行数"], 1)
        self.assertEqual(summary["导出人工复核行数"], 1)
        self.assertEqual(snapshot["parameters.length_m"], 5000)
        self.assertEqual(snapshot["databases[0].database_id"], "primary")
        self.assertEqual(snapshot["eosid_routes[0].route_id"], "route-one")
        self.assertEqual(snapshot["eosid_routes[0].points[1].lon"], 0.04)
        self.assertEqual(manifest[0]["FAA API 原始经度"], "0.02")
        self.assertIn("′", manifest[0]["FAA 官网式坐标"])
        self.assertEqual(matches[0]["FAA 数据接口"], batch.items[0].record.source_url)

    def test_full_excel_does_not_merge_two_asns_on_the_same_runway(self):
        with TemporaryDirectory() as directory:
            output = export_faa_batch_xlsx(_batch(), Path(directory) / "batch.xlsx")
            workbook = load_workbook(output, data_only=True)
            try:
                rows = _dict_rows(workbook["命中航径区"])
            finally:
                workbook.close()
        self.assertEqual(len(rows), 2)
        self.assertEqual([row["采用总高（ft AMSL）"] for row in rows], [200, 320])
        self.assertEqual(len({row["FAA ASN"] for row in rows}), 2)

    def test_manifest_handles_all_failure_pending_and_zero_hit_without_fake_coordinates(self):
        successful = _item(1326, 200)
        zero_hits = replace(
            successful,
            screening=replace(successful.screening, matches=[]),
            final_result=None,
        )
        batches = [
            FaaBatchResult("test", "test", (
                FaaBatchItem("2026-AWP-1327-NRA", query_error="维护页面"),
                FaaBatchItem("2026-AWP-1328-NRA"),
            ), cancelled=True),
            FaaBatchResult("test", "test", (zero_hits,)),
        ]
        for batch in batches:
            with self.subTest(batch=batch), TemporaryDirectory() as directory:
                output = export_faa_batch_manifest_xlsx(batch, Path(directory) / "manifest.xlsx")
                workbook = load_workbook(output, data_only=True)
                try:
                    rows = _dict_rows(workbook["编号处理清单"])
                    self.assertEqual(len(rows), len(batch.items))
                    self.assertNotIn("命中航径区", workbook.sheetnames)
                    for row, item in zip(rows, batch.items):
                        if item.record is None:
                            self.assertIsNone(row["纬度（WGS84）"])
                            self.assertIsNone(row["经度（WGS84）"])
                            self.assertNotIn("未命中", row["初筛状态"])
                        else:
                            self.assertEqual(row["初筛状态"], "当前检索范围内未命中")
                        self.assertEqual(row["本次导出详细行数"], 0)
                finally:
                    workbook.close()

    def test_faa_text_is_preserved_as_data_not_excel_formula(self):
        batch = _batch()
        item = batch.items[0]
        record = replace(item.record, structure_description="=1+1")
        batch = replace(batch, items=(replace(item, record=record),))
        with TemporaryDirectory() as directory:
            output = export_faa_batch_manifest_xlsx(batch, Path(directory) / "manifest.xlsx")
            workbook = load_workbook(output)
            try:
                sheet = workbook["编号处理清单"]
                headers = [cell.value for cell in sheet[1]]
                cell = sheet.cell(2, headers.index("结构说明") + 1)
                self.assertEqual(cell.value, "=1+1")
                self.assertEqual(cell.data_type, "s")
            finally:
                workbook.close()

    def test_kml_has_per_asn_points_and_does_not_merge_distinct_database_geometries(self):
        batch = _batch()
        with TemporaryDirectory() as directory:
            output = export_faa_batch_kml(batch, Path(directory) / "batch.kml")
            root = ElementTree.parse(output).getroot()
            text = output.read_text(encoding="utf-8")
        points = root.findall(".//k:Placemark[k:Point]", NAMESPACES)
        self.assertEqual(len(points), 2)
        self.assertEqual(
            [point.findtext("k:name", namespaces=NAMESPACES) for point in points],
            [batch.items[0].asn, batch.items[1].asn],
        )
        heights = [
            float(point.findtext("k:Point/k:coordinates", namespaces=NAMESPACES).split(",")[2])
            for point in points
        ]
        self.assertEqual(heights, [60.96, 97.54])
        self.assertEqual(len(root.findall(".//k:Polygon", NAMESPACES)), 3)
        self.assertIn("primary", text)
        self.assertIn("backup", text)
        self.assertIn(batch.items[0].record.source_url, text)
        self.assertIn("人工覆盖高度: 是", text)
        self.assertIn("parameters.length_m: 5000", text)
        self.assertIn("eosid_routes[0].route_id: route-one", text)
        self.assertIn("databases[0].path: nav.sqlite", text)

    def test_selected_kml_excludes_unselected_points_and_areas(self):
        batch = _batch()
        selected = filter_manual_final_result(batch, [
            ManualResultSelectionRef(FAA_BATCH_FT_KIND, MANUAL_REVIEWS_COLLECTION, 0, 1)
        ])
        with TemporaryDirectory() as directory:
            output = export_faa_batch_kml(selected, Path(directory) / "selected.kml")
            root = ElementTree.parse(output).getroot()
        points = root.findall(".//k:Placemark[k:Point]", NAMESPACES)
        self.assertEqual(len(points), 1)
        self.assertEqual(points[0].findtext("k:name", namespaces=NAMESPACES), batch.items[1].asn)
        self.assertEqual(len(root.findall(".//k:Polygon", NAMESPACES)), 1)


def _dict_rows(sheet):
    rows = list(sheet.values)
    return [dict(zip(rows[0], row)) for row in rows[1:]]


def _record(sequence, height):
    asn = f"2026-AWP-{sequence}-NRA"
    xml = (
        f"<caseData><NRACase><asn>{asn}</asn>"
        "<latitude>0.0</latitude><longitude>0.02</longitude>"
        f"<amslOverallHeightProposed>{height}</amslOverallHeightProposed>"
        "<structureDescription>Crane &amp; fixture</structureDescription>"
        "</NRACase></caseData>"
    )
    return parse_faa_case_xml(xml, asn)


def _item(sequence, height, *, include_review=False):
    record = _record(sequence, height)
    used_height = height + 20 if include_review else height
    obstacle = ManualFtObstacle(
        record.latitude, record.longitude, used_height, used_height * 0.3048,
        record.asn, record,
    )
    point = ManualObstaclePoint(record.latitude, record.longitude, record.asn, record)
    area = build_runway_path_area(
        RunwayRecord("TEST", "09", 0.0, 0.0, 90.0),
        PathAreaParameters(length_m=5000, step_m=500),
    )
    check_area = _CheckArea(area=area, der_elevation_m=30.48, der_elevation_ft=100)
    match = NearbyAirportManualFtMatch(
        "TEST", _check_manual_ft_obstacle_against_area(obstacle, check_area),
        area, "主导航库", "primary",
    )
    horizontal = NearbyAirportHorizontalMatch(
        "TEST", _check_point_against_area(point, check_area), area, "主导航库", "primary",
    )
    reviews = []
    if include_review:
        # Equal airport/runway/scenario names in a distinct database and geometry.
        backup_area = build_runway_path_area(
            RunwayRecord("TEST", "09", 0.0, 0.001, 90.0),
            PathAreaParameters(length_m=5000, step_m=500),
        )
        reviews.append(NearbyAirportManualFtMatch(
            "TEST", _check_manual_ft_obstacle_against_area(
                obstacle, _CheckArea(backup_area, None, None)
            ),
            backup_area, "备用导航库", "backup",
        ))
    screening = NearbyAirportHorizontalSearchResult(
        point, 5000, ["TEST"], [horizontal],
        searched_database_names=["主导航库"], searched_database_ids=["primary"],
    )
    result = NearbyAirportManualFtSearchResult(
        obstacle, 5000, ["TEST"], [match], reviews,
        searched_database_names=["主导航库"], searched_database_ids=["primary"],
    )
    return FaaBatchItem(
        asn=record.asn, record=record, screening=screening, elevation_ft=used_height,
        height_overridden=include_review, final_result=result,
    )


def _batch():
    route = StoredEosidRoute(
        "route-one", "TEST", "09", "27", "Test route", "eosid.kml",
        "source.kml", "2026-10-20T00:00:00Z",
        [{"lat": 0.0, "lon": 0.01}, {"lat": 0.0, "lon": 0.04}],
        0.0, "connected",
    )
    return FaaBatchResult(
        "(2026-AWP-1326 THRU 1328-NRA)",
        "2026-AWP-1326 THRU 1328-NRA",
        (_item(1326, 200), _item(1327, 300, include_review=True),
         FaaBatchItem("2026-AWP-1328-NRA", query_error="FAA 超时")),
        FaaBatchSnapshot(
            (NearbySearchDatabase(Path("nav.sqlite"), "主导航库", "primary"),),
            PathAreaParameters(length_m=5000, step_m=500), (route,),
        ),
    )


if __name__ == "__main__":
    unittest.main()
