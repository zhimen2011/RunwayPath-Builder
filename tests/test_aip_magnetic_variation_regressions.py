"""CSV magnetic variation: source bearings, AIP loading and final geometry."""

import os
from contextlib import closing
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from openpyxl import load_workbook
from PySide6.QtCore import QSignalBlocker
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

import test_ui_safety_fixes as ui_fixtures
from runway_path_builder.exporters.obstacle_excel_exporter import export_obstacle_check_results_xlsx
from runway_path_builder.exporters.obstacle_kml_exporter import export_obstacle_check_kml
from runway_path_builder.parsers.csv_nav_parser import CsvNavParser
from runway_path_builder.parsers.nav_database import create_nav_parser, NavQueryContext
from runway_path_builder.parsers.obstacle_records import ObstacleRecord
from runway_path_builder.services.geometry import destination_point
from runway_path_builder.services.obstacle_check import (
    check_obstacles_for_airport, OFFSET_OUTPUT_ORIGINAL_AND_OFFSET,
)
from runway_path_builder.services.runway_path_area import PathAreaParameters
from runway_path_builder.ui.aip_runway_table import (
    AipRunwayTable, COL_RUNWAY_MAG, COL_RUNWAY_TRUE, COL_DER_LAT, COL_DER_LON,
)


def navigation_csv(magvar="E00.0", bearing=90.0, displacement=0, height="100"):
    return (
        "Airports\n---\nIdent,Latitude,Longitude,MagVar,Elevation\n"
        f"ZABC,N00-00-00.00,E000-00-00.00,{magvar},100\n"
        "Runways\n---\nAirport,Ident,MagBearing,Length,Latitude,Longitude,ThrDisp,Elevation\n"
        f"ZABC,RW09,{bearing},10000,N00-00-00.00,E000-00-00.00,0,100\n"
        f"ZABC,RW27,{(bearing + 180) % 360},10000,N00-00-00.00,E000-00-36.00,{displacement},{height}\n"
    )


class CsvMagneticVariationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.csv = self.root / "nav.csv"
        self.csv.write_text(navigation_csv(), encoding="utf-8")
        center = destination_point(0, .01, 90, 10_000)
        obstacle = destination_point(center.lat, center.lon, 180, 700)
        self.obstacles = [ObstacleRecord(
            identifier="edge", name="edge", elevation_m=300,
            latitude=obstacle.lat, longitude=obstacle.lon,
        )]

    def report(self, **kwargs):
        return check_obstacles_for_airport(
            self.csv, "ZABC", self.obstacles, PathAreaParameters(),
            runway_ids=["09"], **kwargs,
        )

    def test_auto_table_to_service_preserves_intrusion_and_exported_geometry(self):
        table = AipRunwayTable()
        table.reset_rows(0)
        table.append_runway_row("09", "27", 90, 30.48, 100, 0, .01, "可分析")
        baseline = self.report()
        table.set_magnetic_variation(-3)
        result = self.report(
            magnetic_variation_override=table.magnetic_variation,
            runway_magnetic_bearings=table.runway_magnetic_bearing_overrides(),
        )
        self.assertTrue(result.check_complete)
        self.assertTrue(baseline.checks[0].is_intruding)
        self.assertTrue(result.checks[0].is_intruding)
        self.assertEqual(result.areas[0].bearing_deg, float(table.item(0, COL_RUNWAY_TRUE).text()))
        self.assertEqual(result.areas[0].polygon, baseline.areas[0].polygon)
        self.assertEqual(result.checks, baseline.checks)

        polygons = []
        for name, report in (("before", baseline), ("after", result)):
            path = self.root / f"{name}.kml"
            export_obstacle_check_kml(report, path)
            polygons.append([
                element.text for element in ET.parse(path).findall(
                    ".//{*}Polygon//{*}coordinates"
                )
            ])
        self.assertTrue(polygons[0])
        self.assertEqual(polygons[0], polygons[1])
        path = self.root / "after.xlsx"
        export_obstacle_check_results_xlsx(result, path)
        with closing(load_workbook(path)) as workbook:
            cells = [value for sheet in workbook for row in sheet.values for value in row]
            self.assertIn("侵入起飞保护区", cells)

    def test_repeated_overrides_preserve_source_and_manual_bearings_independently(self):
        self.csv.write_text(navigation_csv("W03.0", 93.123456), encoding="utf-8")
        with CsvNavParser(self.csv) as parser:
            for variation in (-6.25, 0, 2.75, -3):
                parser.configure_overrides("ZABC", magnetic_variation=variation)
                self.assertAlmostEqual(parser.get_runway("ZABC", "09").bearing, 90.123456)
                self.assertEqual(parser.get_airport("ZABC").magnetic_variation, variation)
            for variation in (-6.25, 0, 2.75):
                parser.configure_overrides(
                    "ZABC", magnetic_variation=variation, runway_magnetic_bearings={"09": 359.875432},
                )
                self.assertAlmostEqual(parser.get_runway("ZABC", "09").bearing, (359.875432 + variation) % 360)
                self.assertAlmostEqual(parser.get_runway("ZABC", "27").bearing, 270.123456)

    def test_height_recovery_does_not_change_the_source_bearing(self):
        self.csv.write_text(navigation_csv("W03.0", 93.123456, height="bad"), encoding="utf-8")
        result = self.report(magnetic_variation_override=-6, der_elevation_overrides_ft={"09": 100})
        self.assertTrue(result.check_complete)
        self.assertTrue(result.data_warnings)
        self.assertAlmostEqual(result.areas[0].bearing_deg, 90.123456)
        with CsvNavParser(self.csv) as parser:
            parser.configure_overrides("ZABC", magnetic_variation=-6, der_elevations={"09": 100})
            self.assertAlmostEqual(parser.get_runway("ZABC", "27").bearing, 270.123456)

    def test_missing_or_invalid_source_variation_uses_current_override(self):
        for source in ("", "bad"):
            with self.subTest(source=source):
                self.csv.write_text(navigation_csv(source, 359.123456), encoding="utf-8")
                for variation in (0, -3.25, 2.75):
                    result = self.report(magnetic_variation_override=variation)
                    self.assertTrue(result.check_complete)
                    self.assertTrue(result.data_warnings)
                    self.assertAlmostEqual(result.areas[0].bearing_deg, (359.123456 + variation) % 360)

    def test_magnetic_override_does_not_hide_unrepaired_coordinates(self):
        content = navigation_csv("", 90).replace("E000-00-36.00", "bad")
        self.csv.write_text(content, encoding="utf-8")
        result = self.report(magnetic_variation_override=-3)
        self.assertFalse(result.check_complete)
        self.assertTrue(result.skipped_runways)

    def test_shared_snapshot_is_not_contaminated_by_overrides(self):
        context = NavQueryContext()
        with create_nav_parser(self.csv, query_context=context) as parser:
            parser.configure_overrides("ZABC", magnetic_variation=-3, runway_magnetic_bearings={"09": 100})
            self.assertEqual(parser.get_runway("ZABC", "09").bearing, 97)
        with create_nav_parser(self.csv, query_context=context) as parser:
            self.assertEqual(parser.get_airport("ZABC").magnetic_variation, 0)
            self.assertEqual(parser.get_runway("ZABC", "09").bearing, 90)

    def test_repairing_a_duplicate_airport_does_not_replace_the_source_bearing(self):
        content = navigation_csv("W03.0", 93.123456).replace(
            "Runways\n", "ZABC,N00-00-00.00,E000-00-00.00,bad,100\nRunways\n",
        )
        self.csv.write_text(content, encoding="utf-8")
        with CsvNavParser(self.csv) as parser:
            self.assertAlmostEqual(parser.get_runway("ZABC", "09").bearing, 90.123456)
        result = self.report(magnetic_variation_override=-6)
        self.assertTrue(result.check_complete)
        self.assertTrue(result.data_warnings)
        self.assertAlmostEqual(result.areas[0].bearing_deg, 90.123456)

    def test_displaced_der_and_offset_use_the_correct_independent_bearings(self):
        self.csv.write_text(navigation_csv("W03.0", 93.123456, displacement=1000), encoding="utf-8")
        expected_der = destination_point(0, .01, 90.123456, 304.8)
        result = self.report(
            magnetic_variation_override=-6, offset_magnetic_bearings={"09": 110.123456},
            offset_output_mode=OFFSET_OUTPUT_ORIGINAL_AND_OFFSET,
        )
        self.assertEqual(len(result.areas), 2)
        self.assertAlmostEqual(result.areas[0].bearing_deg, 90.123456)
        self.assertAlmostEqual(result.areas[1].bearing_deg, 104.123456)
        for area in result.areas:
            self.assertAlmostEqual(area.runway_true_bearing_deg, 90.123456)
            self.assertAlmostEqual(area.der_start.lat, expected_der.lat)
            self.assertAlmostEqual(area.der_start.lon, expected_der.lon)


class AipMagneticLoadingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ui_fixtures.UiSafetyFixTests.setUpClass()

    def setUp(self):
        self.fixture = ui_fixtures.UiSafetyFixTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.window = self.fixture.window
        self.csv = self.fixture.root / "magnetic.csv"
        self.csv.write_text(navigation_csv("", 90.123456, 1000), encoding="utf-8")
        patcher = patch.object(self.window, "_active_nav_db_path", return_value=self.csv)
        patcher.start()
        self.addCleanup(patcher.stop)
        question = patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes)
        question.start()
        self.addCleanup(question.stop)
        issue_prompt = patch.object(self.window, "_show_nav_parse_issue_prompt")
        issue_prompt.start()
        self.addCleanup(issue_prompt.stop)
        self.window.aip_airport_combo.setCurrentText("ZABC")

    def accept_variation(self, value):
        def accept():
            self.window.aip_magnetic_variation_spin.setValue(value)
            return QDialog.DialogCode.Accepted
        return patch.object(self.window.aip_magnetic_variation_dialog, "exec", side_effect=accept)

    def load_missing(self, variation=-3):
        with self.accept_variation(variation) as dialog:
            self.window._load_aip_runways()
            self.assertEqual(dialog.call_count, 1)
        self.assertFalse(self.fixture.errors)
        self.assertEqual(self.window.aip_runway_table.rowCount(), 2)

    def calculate(self):
        self.window.obstacle_excel_path_edit.setText(str(self.fixture.xlsx))
        self.window.arp_coordinate_edit.setText("0, 0")
        with patch.object(self.window, "_present_aip_result", wraps=self.window._present_aip_result) as present:
            self.window._check_aip_obstacles()
            self.fixture._wait_idle()
            self.assertFalse(self.fixture.errors)
            self.assertEqual(present.call_count, 1)
            return present.call_args.args[0]

    def assert_row_matches(self, result, expected_bearing):
        table = self.window.aip_runway_table
        area = next(area for area in result.areas if area.runway_id == "09")
        self.assertAlmostEqual(area.bearing_deg, expected_bearing)
        self.assertEqual(table.item(0, COL_RUNWAY_TRUE).text(), f"{expected_bearing:.3f}")
        self.assertAlmostEqual(float(table.item(0, COL_DER_LAT).text()), area.der_start.lat, places=9)
        self.assertAlmostEqual(float(table.item(0, COL_DER_LON).text()), area.der_start.lon, places=9)

    def test_missing_variation_can_load_then_change_and_complete_real_check(self):
        original = self.csv.read_bytes()
        self.load_missing()
        self.assertIsNone(self.window.aip_nav_magnetic_variation)
        self.assertIn("人工输入", self.window.aip_magnetic_variation_summary_label.text())
        self.assertIn("未提供", self.window.aip_magnetic_variation_summary_label.text())
        self.assert_row_matches(self.calculate(), 87.123456)
        with self.accept_variation(2.25):
            self.window._open_aip_magnetic_variation_settings()
        self.assertEqual(self.window.airport_obstacle_table.rowCount(), 0)
        self.assertEqual(self.window.aip_runway_table.runway_magnetic_bearing_overrides(), {})
        self.assert_row_matches(self.calculate(), 92.373456)
        self.assertEqual(self.csv.read_bytes(), original)

    def test_recovered_auto_row_manual_edit_and_clear_restore_current_variation(self):
        self.load_missing()
        table = self.window.aip_runway_table
        table.item(0, COL_RUNWAY_MAG).setText("100.123456")
        with self.accept_variation(2):
            self.window._open_aip_magnetic_variation_settings()
        self.assert_row_matches(self.calculate(), 102.123456)
        table.item(0, COL_RUNWAY_MAG).setText("")
        self.assertFalse(table.has_manual_bearing_overrides())
        self.assertEqual(table.runway_magnetic_bearing_overrides(), {})
        self.assert_row_matches(self.calculate(), 92.123456)

    def test_missing_reload_requires_confirmation_and_zero_is_valid(self):
        self.load_missing(-3)
        self.window.aip_runway_table.item(0, COL_RUNWAY_MAG).setText("100")
        self.load_missing(0)
        self.assertEqual(self.window.aip_magnetic_variation, 0)
        self.assertFalse(self.window.aip_runway_table.has_manual_bearing_overrides())
        self.assert_row_matches(self.calculate(), 90.123456)

    def test_cancel_reload_and_failed_load_clear_stale_runways(self):
        self.load_missing()
        with patch.object(self.window.aip_magnetic_variation_dialog, "exec", return_value=QDialog.DialogCode.Rejected):
            self.window._load_aip_runways()
        self.assertEqual(self.window.aip_runway_table.rowCount(), 0)
        self.assertIsNone(self.window.aip_loaded_airport_icao)
        self.assertIsNone(self.window.aip_magnetic_variation)
        self.assertFalse(self.fixture.errors)
        self.load_missing()
        self.csv.write_text("invalid database", encoding="utf-8")
        self.window._load_aip_runways()
        self.assertEqual(self.window.aip_runway_table.rowCount(), 0)
        self.assertIsNone(self.window.aip_loaded_airport_icao)
        self.assertTrue(self.fixture.errors)

    def test_airport_change_clears_loaded_variation_and_runways(self):
        self.load_missing()
        self.window.aip_airport_combo.setCurrentText("ZXYZ")
        self.assertIsNone(self.window.aip_loaded_airport_icao)
        self.assertIsNone(self.window.aip_magnetic_variation)
        self.assertEqual(self.window.aip_runway_table.rowCount(), 0)

    def test_normal_reload_resets_overrides_and_keeps_full_precision_der(self):
        self.csv.write_text(navigation_csv("W03.0", 93.123456, 1000), encoding="utf-8")
        with patch.object(self.window.aip_magnetic_variation_dialog, "exec") as dialog:
            self.window._load_aip_runways()
            dialog.assert_not_called()
        table = self.window.aip_runway_table
        spy = QSignalSpy(table.inputs_changed)
        with QSignalBlocker(table):
            table.set_magnetic_variation(-6)
            self.assertTrue(table.signalsBlocked())
        self.assertEqual(spy.count(), 0)
        with self.accept_variation(-6):
            self.window._open_aip_magnetic_variation_settings()
        self.assert_row_matches(self.calculate(), 90.123456)
        table.item(0, COL_RUNWAY_MAG).setText("100")
        self.window._load_aip_runways()
        self.assertEqual(self.window.aip_magnetic_variation, -3)
        self.assertFalse(table.has_manual_bearing_overrides())
        self.assert_row_matches(self.calculate(), 90.123456)


if __name__ == "__main__":
    unittest.main()
