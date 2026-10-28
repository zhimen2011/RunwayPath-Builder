"""FAA batch table editing and stable per-ASN detail selection."""

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QCheckBox

from runway_path_builder.parsers.faa_case import parse_faa_case_xml
from runway_path_builder.services.faa_batch import FaaBatchItem, FaaBatchResult
from runway_path_builder.services.manual_result_selection import (
    FAA_BATCH_FT_KIND,
    MANUAL_REVIEWS_COLLECTION,
    MATCHES_COLLECTION,
    filter_manual_final_result,
)
from runway_path_builder.services.obstacle_check import (
    ManualFtObstacle,
    NearbyAirportHorizontalSearchResult,
    NearbyAirportManualFtSearchResult,
)
from runway_path_builder.ui.faa_batch_table import (
    ASN_ROLE,
    HEIGHT_COLUMN,
    HEIGHT_ROLE,
    FaaBatchTable,
    parse_batch_height,
)
from runway_path_builder.ui.result_tables import ObstacleResultTable


def _record(sequence):
    asn = f"2026-AWP-{sequence}-NRA"
    xml = (
        f"<caseData><NRACase><asn>{asn}</asn><statusCode>WRK</statusCode>"
        "<latitude>35.001234</latitude><longitude>-115.123456</longitude>"
        f"<amslOverallHeightDet>{sequence}</amslOverallHeightDet>"
        "</NRACase></caseData>"
    )
    return parse_faa_case_xml(xml, asn)


def _match(*, review=False):
    check = SimpleNamespace(
        runway_id="09", der_runway_id="27", scenario_name="正常",
        horizontal_status="水平保护区内", vertical_status="无法判定" if review else "未侵入剖面",
        final_status="需人工复核" if review else "水平命中，未侵入剖面",
        height_difference_ft=None if review else 100.0, along_track_m=1000.0,
        cross_track_distance_m=20.0, side="右侧", profile_elevation_ft=300.0,
        vertical_clearance_ft=None if review else 100.0, final_reason="缺少 DER 高度" if review else "低于剖面",
        is_intruding=False, needs_manual_review=review, is_inside=True, reason="水平命中",
    )
    return SimpleNamespace(airport_icao="KABC", check=check, source_database_name="测试导航库")


def _screen(record, matches=(), warnings=()):
    return NearbyAirportHorizontalSearchResult(
        point=SimpleNamespace(latitude=record.latitude, longitude=record.longitude, faa_case=record),
        candidate_radius_m=100000.0, candidate_airport_icaos=["KABC"],
        matches=list(matches), database_warnings=list(warnings),
    )


def _final(record, matches=(), reviews=()):
    return NearbyAirportManualFtSearchResult(
        obstacle=ManualFtObstacle(record.latitude, record.longitude, 200.0, 60.96, faa_case=record),
        candidate_radius_m=100000.0, candidate_airport_icaos=["KABC"],
        matches=list(matches), manual_reviews=list(reviews),
    )


def _batch(items):
    return FaaBatchResult("sample", "sample", tuple(items))


class FaaBatchWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_height_units_zero_and_invalid_numbers(self):
        self.assertEqual(parse_batch_height("0"), 0.0)
        self.assertEqual(parse_batch_height("-25ft"), -25.0)
        self.assertEqual(parse_batch_height("394 FT"), 394.0)
        self.assertAlmostEqual(parse_batch_height("120m"), 120 / 0.3048)
        self.assertIsNone(parse_batch_height(" "))
        for text in ["nan", "inf", "1e999", "12x", "1,200", "120m123"]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_batch_height(text)

    def test_overview_preserves_all_items_and_edit_identity_after_sorting(self):
        first, second = _record(1326), _record(1327)
        table = FaaBatchTable()
        updates = []
        table.height_changed.connect(lambda asn, height: updates.append((asn, height)))
        batch = _batch([
            FaaBatchItem(first.asn, record=first, elevation_ft=1326.0),
            FaaBatchItem(second.asn, record=second, elevation_ft=1327.0),
            FaaBatchItem("2026-AWP-1328-NRA", query_error="FAA 维护中"),
        ])
        table.show_batch(batch)
        self.assertEqual(table.rowCount(), 3)
        self.assertEqual(updates, [])
        table.sortItems(0, Qt.SortOrder.DescendingOrder)
        second_row = next(row for row in range(table.rowCount()) if table.item(row, 0).text() == second.asn)
        height = table.item(second_row, HEIGHT_COLUMN)
        self.assertEqual(height.data(ASN_ROLE), second.asn)
        self.assertIn(second.api_coordinate, table.item(second_row, 1).toolTip())
        height.setText("120m")
        self.assertEqual(updates[-1][0], second.asn)
        self.assertAlmostEqual(updates[-1][1], 120 / 0.3048)
        self.assertAlmostEqual(height.data(HEIGHT_ROLE), 120 / 0.3048)
        self.assertEqual(len(updates), 1)
        height.setText("0")
        self.assertEqual(updates[-1], (second.asn, 0.0))
        height.setText("")
        self.assertEqual(updates[-1], (second.asn, None))
        failed_row = next(row for row in range(table.rowCount()) if table.item(row, 0).text().endswith("1328-NRA"))
        self.assertFalse(table.item(failed_row, HEIGHT_COLUMN).flags() & Qt.ItemFlag.ItemIsEditable)
        self.assertIn("FAA 维护中", table.item(failed_row, 7).text())

    def test_invalid_edit_and_busy_state_preserve_previous_height(self):
        record = _record(1326)
        table = FaaBatchTable()
        updates = []
        table.height_changed.connect(lambda *args: updates.append(args))
        table.show_batch(_batch([FaaBatchItem(record.asn, record=record, elevation_ft=125.0)]))
        cell = table.item(0, HEIGHT_COLUMN)
        cell.setText("NaN")
        self.assertEqual(cell.text(), "125")
        self.assertEqual(cell.data(HEIGHT_ROLE), 125.0)
        self.assertIn("已恢复原值", cell.toolTip())
        self.assertEqual(updates, [])
        table.set_busy(True)
        self.assertFalse(cell.flags() & Qt.ItemFlag.ItemIsEditable)
        cell.setText("999")
        self.assertEqual(cell.text(), "125")
        self.assertEqual(updates, [])
        table.set_busy(False)
        self.assertTrue(cell.flags() & Qt.ItemFlag.ItemIsEditable)
        cell.setText("126ft")
        self.assertEqual(updates, [(record.asn, 126.0)])
        self.assertEqual(table.last_validation_error, "")

    def test_overview_contains_all_100_asns_without_increasing_height(self):
        table = FaaBatchTable()
        batch = FaaBatchResult.from_input("2026-AWP-1 THRU 100-NRA")
        table.show_batch(batch)
        self.assertEqual(table.rowCount(), 100)
        self.assertLessEqual(table.maximumHeight(), 330)

    def test_horizontal_details_keep_hits_and_reviews_but_not_query_failures_or_clear_misses(self):
        records = [_record(sequence) for sequence in range(1326, 1330)]
        items = [
            FaaBatchItem(records[0].asn, record=records[0], screening=_screen(records[0], [_match()])),
            FaaBatchItem(records[1].asn, record=records[1], screening=_screen(records[1], [_match()])),
            FaaBatchItem(records[2].asn, record=records[2], screening=_screen(records[2])),
            FaaBatchItem(records[3].asn, record=records[3], screening=_screen(records[3], warnings=["备用库读取失败"])),
            FaaBatchItem("2026-AWP-1330-NRA", query_error="FAA 维护中"),
        ]
        table = ObstacleResultTable()
        table.show_faa_batch_horizontal_result(_batch(items))
        self.assertEqual(table.rowCount(), 3)
        self.assertEqual({table.item(row, 1).text() for row in range(3)}, {records[0].asn, records[1].asn, records[3].asn})
        self.assertEqual(table.item(2, table.columnCount() - 1).text(), "备用库读取失败")
        self.assertEqual(table.check_all_manual_result_rows(), 0)

    def test_final_selection_keeps_original_asn_index_when_sorted(self):
        first, second, third = _record(1326), _record(1327), _record(1328)
        batch = _batch([
            FaaBatchItem(first.asn, record=first, screening=_screen(first, [_match()])),
            FaaBatchItem(second.asn, record=second, final_result=_final(second, [_match(), _match()])),
            FaaBatchItem(third.asn, record=third, final_result=_final(third, reviews=[_match(review=True)])),
        ])
        table = ObstacleResultTable()
        table.setSortingEnabled(True)
        table.show_faa_batch_ft_result(batch)
        self.assertEqual(table.rowCount(), 4)
        table.sortItems(1, Qt.SortOrder.DescendingOrder)
        self.assertEqual(table.item(0, 1).text(), third.asn)
        table.cellWidget(0, 0).findChild(QCheckBox).setChecked(True)
        refs = table.selected_manual_result_refs()
        self.assertEqual(len(refs), 1)
        self.assertEqual((refs[0].result_kind, refs[0].point_index, refs[0].collection),
                         (FAA_BATCH_FT_KIND, 2, MANUAL_REVIEWS_COLLECTION))
        selected = filter_manual_final_result(batch, refs)
        selected_results = list(selected.iter_final_results())
        self.assertEqual([item.asn for _, item, _ in selected_results], [third.asn])
        self.assertEqual(len(selected.items), 3)
        self.assertEqual(table.check_all_manual_result_rows(), 3)
        refs = table.selected_manual_result_refs()
        self.assertEqual({(ref.point_index, ref.collection, ref.index) for ref in refs},
                         {(1, MATCHES_COLLECTION, 0), (1, MATCHES_COLLECTION, 1),
                          (2, MANUAL_REVIEWS_COLLECTION, 0)})


if __name__ == "__main__":
    unittest.main()
