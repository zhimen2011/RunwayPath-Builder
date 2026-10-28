"""Real-window regressions for AIP edits and unavailable navigation sources."""

import os
from pathlib import Path
import sys
import threading
import unittest
from dataclasses import replace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_ui_safety_fixes as fixtures
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QCheckBox, QDialog, QMessageBox, QTableWidgetItem

from runway_path_builder.ui import main_window as window_module
from runway_path_builder.ui.aip_runway_table import (
    COL_CLEARWAY, COL_DER_ELEVATION, COL_DER_ELEVATION_UNIT, COL_OFFSET_MAG,
    COL_RUNWAY_MAG, COL_RUNWAY_TRUE, COL_SCENARIO, COL_SELECT,
)
from runway_path_builder.services.obstacle_check import locate_manual_point_nearby_databases
from runway_path_builder.exporters.output_transaction import OutputRecoveryError


class UiRevisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.UiSafetyFixTests.setUpClass()

    def setUp(self):
        self.fixture = fixtures.UiSafetyFixTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.window = self.fixture.window
        self.window.aip_airport_combo.setCurrentText("ZABC")
        self.window._load_aip_runways()
        self.window.obstacle_excel_path_edit.setText(str(self.fixture.xlsx))
        self.window.arp_coordinate_edit.setText("0, 0")
        self.question = patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes)
        self.question.start()
        self.addCleanup(self.question.stop)

    def calculate(self):
        self.window._check_aip_obstacles()
        self.fixture._wait_idle()
        self.assertFalse(self.fixture.errors, self.fixture.errors)
        self.assertGreater(self.window.airport_obstacle_table.rowCount(), 0)

    def test_all_aip_edit_controls_invalidate_actual_result(self):
        table = self.window.aip_runway_table
        edits = [
            ("height", lambda: table.item(0, COL_DER_ELEVATION).setText("10000")),
            ("height unit", lambda: table.cellWidget(0, COL_DER_ELEVATION_UNIT).setCurrentIndex(1)),
            ("bearing", lambda: table.item(0, COL_RUNWAY_MAG).setText("95")),
            ("offset", lambda: table.item(0, COL_OFFSET_MAG).setText("100")),
            ("clearway", lambda: table.item(0, COL_CLEARWAY).setText("100")),
            ("scenario", lambda: table.cellWidget(0, COL_SCENARIO).setCurrentIndex(2)),
            ("selection", lambda: table.cellWidget(0, COL_SELECT).findChild(QCheckBox).setChecked(False)),
            ("ARP", lambda: self.window.arp_coordinate_edit.setText("0, 0.1")),
            ("file", lambda: self.window.obstacle_excel_path_edit.setText("changed.xlsx")),
            ("airport", lambda: self.window.aip_airport_combo.setCurrentText("ZXYZ")),
        ]
        for name, edit in edits:
            with self.subTest(name=name):
                self.window.aip_airport_combo.setCurrentText("ZABC")
                self.window._load_aip_runways()
                self.window.obstacle_excel_path_edit.setText(str(self.fixture.xlsx))
                self.window.arp_coordinate_edit.setText("0, 0")
                self.calculate()
                revision = self.window._aip_result_revision
                edit()
                self.assertGreater(self.window._aip_result_revision, revision)
                self.assertEqual(self.window.airport_obstacle_table.rowCount(), 0)
                self.assertIn("重新校核", self.window.statusBar().currentMessage())

    def test_recalculate_uses_new_der_height(self):
        self.calculate()
        table = self.window.aip_runway_table
        table.item(0, COL_DER_ELEVATION).setText("10000")
        with patch.object(self.window, "_present_aip_result", wraps=self.window._present_aip_result) as present:
            self.calculate()
            result = present.call_args.args[0]
        checks = [check for check in result.checks if check.runway_id == "09"]
        self.assertTrue(checks)
        self.assertTrue(all(not check.is_intruding for check in checks))

    def test_programmatic_refresh_is_silent_and_preserves_nested_blocking(self):
        table = self.window.aip_runway_table
        spy = QSignalSpy(table.inputs_changed)
        with QSignalBlocker(table):
            table.set_magnetic_variation(1.0)
            self.assertTrue(table.signalsBlocked())
        self.assertFalse(table.signalsBlocked())
        self.assertEqual(spy.count(), 0)
        self.assertFalse(table.has_manual_bearing_overrides())
        table.item(0, COL_RUNWAY_TRUE).setText("90.001")
        self.assertEqual(spy.count(), 0)
        table.item(0, COL_RUNWAY_MAG).setText("100")
        self.assertEqual(spy.count(), 1)
        self.assertEqual(table.runway_magnetic_bearing_overrides(), {"09": 100.0})

    def test_magnetic_dialog_cancel_and_same_value_keep_result(self):
        self.calculate()
        revision = self.window._aip_result_revision
        def cancel():
            self.window.aip_magnetic_variation_spin.setValue(5)
            return QDialog.DialogCode.Rejected
        with patch.object(self.window.aip_magnetic_variation_dialog, "exec", side_effect=cancel):
            self.window._open_aip_magnetic_variation_settings()
        self.assertEqual(self.window._aip_result_revision, revision)
        with patch.object(self.window.aip_magnetic_variation_dialog, "exec", return_value=QDialog.DialogCode.Accepted):
            self.window._open_aip_magnetic_variation_settings()
        self.assertEqual(self.window._aip_result_revision, revision)
        def change():
            self.window.aip_magnetic_variation_spin.setValue(5)
            return QDialog.DialogCode.Accepted
        with patch.object(self.window.aip_magnetic_variation_dialog, "exec", side_effect=change):
            self.window._open_aip_magnetic_variation_settings()
        self.assertGreater(self.window._aip_result_revision, revision)
        self.assertEqual(self.window.airport_obstacle_table.rowCount(), 0)

    def test_reselect_same_file_and_reload_runways_invalidate(self):
        self.calculate()
        with patch.object(window_module.QFileDialog, "getOpenFileName", return_value=(str(self.fixture.xlsx), "")):
            self.window._browse_obstacle_excel()
        self.assertEqual(self.window.airport_obstacle_table.rowCount(), 0)
        self.calculate()
        self.window._load_aip_runways()
        self.assertEqual(self.window.airport_obstacle_table.rowCount(), 0)

    def test_late_aip_result_cannot_restore_old_conditions_or_replace_outputs(self):
        self.calculate()
        outputs = sorted((self.fixture.root / "output" / "ZABC").glob("*"))
        before = {path: path.read_bytes() for path in outputs}
        started, release = threading.Event(), threading.Event()
        original = window_module.check_obstacles_for_airport
        def blocked(*args, **kwargs):
            started.set()
            if not release.wait(3):
                raise RuntimeError("test did not release worker")
            return original(*args, **kwargs)
        with patch.object(window_module, "check_obstacles_for_airport", side_effect=blocked):
            self.window._check_aip_obstacles()
            try:
                self.assertTrue(started.wait(2))
                self.window.arp_coordinate_edit.setText("0, 0.1")
            finally:
                release.set()
            self.fixture._wait_idle()
        self.assertEqual(self.window.airport_obstacle_table.rowCount(), 0)
        self.assertEqual({path: path.read_bytes() for path in outputs}, before)
        self.assertFalse(self.fixture.errors)

    def test_missing_backup_is_passed_from_ui_to_service(self):
        active = self.window.active_database
        missing = replace(active, database_id="missing", display_name="missing backup",
                          internal_path=str(self.fixture.root / "missing.sqlite"), active=False)
        with patch.object(self.window.nav_store, "list_databases", return_value=[active, missing]):
            sources = self.window._nearby_search_databases()
        self.assertEqual([source.database_id for source in sources], [active.database_id, "missing"])
        result = locate_manual_point_nearby_databases(sources, 20, 20)
        self.assertFalse(result.search_complete)
        self.assertTrue(any("missing backup" in value for value in result.search_warnings))

    def test_stale_worker_still_reports_output_recovery_failure(self):
        started, release = threading.Event(), threading.Event()
        recovery = OutputRecoveryError(
            InterruptedError("cancelled"), [str(self.fixture.root / "retained.rollback")]
        )
        def blocked_write(*args, **kwargs):
            started.set()
            if not release.wait(3):
                raise RuntimeError("test did not release output worker")
            raise recovery
        with patch.object(window_module, "write_output_group", side_effect=blocked_write):
            self.window._check_aip_obstacles()
            try:
                self.assertTrue(started.wait(2))
                self.window.arp_coordinate_edit.setText("0, 0.1")
            finally:
                release.set()
            self.fixture._wait_idle()
        self.assertEqual(self.window.airport_obstacle_table.rowCount(), 0)
        self.assertEqual(self.fixture.errors, [str(recovery)])

    def test_missing_primary_is_not_replaced_with_backup_in_ui(self):
        active = self.window.active_database
        missing = replace(active, database_id="missing", internal_path=str(self.fixture.root / "missing.sqlite"))
        self.window.active_database = missing
        with patch.object(self.window.nav_store, "list_databases", return_value=[active, missing]):
            sources = self.window._nearby_search_databases()
        self.assertEqual(sources[0].database_id, "missing")
        with self.assertRaises(FileNotFoundError):
            locate_manual_point_nearby_databases(sources, 0, .02)

    def test_refresh_preserves_missing_active_database_after_available_backup(self):
        backup = replace(self.window.active_database, active=False)
        missing = replace(
            backup, database_id="missing-active", display_name="missing primary",
            internal_path=str(self.fixture.root / "missing-active.sqlite"), active=True,
        )
        with patch.object(self.window.nav_store, "list_databases", return_value=[backup, missing]), \
             patch.object(self.window.nav_store, "set_active") as activate:
            self.window._refresh_database_list()
            self.assertEqual(self.window.active_database, missing)
            self.assertEqual(self.window.database_combo.currentData(), missing.database_id)
            self.assertEqual(self.window.database_manage_combo.currentData(), missing.database_id)
            self.assertIn("文件缺失", self.window.database_status_label.text())
            activate.assert_not_called()
            sources = self.window._nearby_search_databases()
        self.assertEqual(sources[0].database_id, missing.database_id)
        with self.assertRaises(FileNotFoundError):
            locate_manual_point_nearby_databases(sources, 0, .02)

    def test_eosid_removal_failure_keeps_row_and_reports_error(self):
        table = self.window.eosid_table
        table.setRowCount(1)
        item = QTableWidgetItem("ZABC")
        item.setData(Qt.ItemDataRole.UserRole, "route-1")
        table.setItem(0, 0, item)
        table.setCurrentCell(0, 0)
        with patch.object(self.window.eosid_route_store, "delete_route", side_effect=OSError("metadata unavailable")):
            self.window._delete_selected_eosid_route()
        self.assertEqual(table.rowCount(), 1)
        self.assertEqual(self.fixture.errors, ["metadata unavailable"])


if __name__ == "__main__":
    unittest.main()
