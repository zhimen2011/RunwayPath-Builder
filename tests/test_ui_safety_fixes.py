"""Real Qt regressions for stale height results and worker/UI thread safety."""

from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from openpyxl import Workbook, load_workbook
from PySide6.QtCore import QCoreApplication, QElapsedTimer, QEvent, QSettings, QThread, Slot
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from runway_path_builder.parsers.arp_reference import parse_arp_reference_line
from runway_path_builder.parsers.faa_case import parse_faa_case_xml
from runway_path_builder.ui import main_window as window_module
from runway_path_builder.ui.main_window import MainWindow
from runway_path_builder.ui.task_progress import TaskProgressDialog


def _navigation_database(path):
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript("""
            CREATE TABLE airport (
                airport_id INTEGER PRIMARY KEY, identifier TEXT, latitude REAL,
                longitude REAL, elevation REAL, magnetic_variation REAL);
            CREATE TABLE runway (
                runway_id INTEGER PRIMARY KEY, airport_id INTEGER, identifier TEXT,
                latitude REAL, longitude REAL, bearing REAL, elevation REAL,
                length REAL, width REAL, threshold_displacement_distance REAL);
            INSERT INTO airport VALUES (1, 'ZABC', 0, 0, 100, 0);
            INSERT INTO runway VALUES (1, 1, '09', 0, 0, 90, 100, 2000, 45, 0);
            INSERT INTO runway VALUES (2, 1, '27', 0, 0.010, 270, 100, 2000, 45, 0);
        """)
        connection.commit()


def _faa_record(asn):
    return parse_faa_case_xml(
        f"<caseData><NRACase><asn>{asn}</asn>"
        "<latitude>0</latitude><longitude>0.020</longitude>"
        "<amslOverallHeightProposed>100</amslOverallHeightProposed>"
        "</NRACase></caseData>",
        asn,
    )


class _CheckedProgress(TaskProgressDialog):
    def _observe(self, kind):
        parent = self.parent()
        parent.callback_threads.append((kind, QThread.currentThread() == parent.thread()))

    def setValue(self, value):
        self._observe("dialog_value")
        parent = self.parent()
        kind = "nav" if parent._nav_import_progress is self else "aip"
        self._observe(kind + "_progress")
        super().setValue(value)

    def setLabelText(self, text):
        self._observe("dialog_label")
        super().setLabelText(text)

    def accept(self):
        self._observe("dialog_dispose")
        parent = self.parent()
        kind = "nav" if parent._nav_import_progress is self else "aip"
        self._observe(kind + "_finished")
        super().accept()


class UiSafetyFixTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self._patch(patch.dict(os.environ, {"RUNWAY_PATH_BUILDER_DATA_DIR": str(self.root / "data")}))
        self._patch(patch.object(
            window_module, "QSettings",
            return_value=QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat),
        ))
        self._patch(patch.object(window_module.QMessageBox, "information", side_effect=self._information))
        self.warnings = self._patch(patch.object(window_module.QMessageBox, "warning"))
        self._patch(patch.object(window_module, "TaskProgressDialog", _CheckedProgress))
        self.window = MainWindow()
        self.window.callback_threads = []
        self.errors = []
        self._patch(patch.object(self.window, "_show_error", side_effect=self._error))
        present = self.window._present_aip_result
        def observed_present(*args, **kwargs):
            self._observe("aip_success")
            return present(*args, **kwargs)
        self._patch(patch.object(self.window, "_present_aip_result", side_effect=observed_present))
        status = self.window.statusBar()
        show_message = status.showMessage
        def observed_status(message, *args):
            if "已取消" in message:
                kind = "nav" if self.window._nav_import_thread is not None else "aip"
                self._observe(kind + "_cancelled")
            return show_message(message, *args)
        self._patch(patch.object(status, "showMessage", side_effect=observed_status))
        self.addCleanup(self._close_window)
        self.window.length_spin.setValue(5000)
        self.window.output_dir_edit.setText(str(self.root / "output"))
        self.database = self.root / "nav.sqlite"
        _navigation_database(self.database)
        imported = self.window.nav_store.import_database(self.database)
        self.window._refresh_database_list(imported.database_id)
        self.window._load_airports_from_active_database(show_errors=True)
        self.xlsx = self.root / "obstacles.xlsx"
        workbook = Workbook()
        workbook.active.append(["原始编号", "障碍物名称", "磁方位", "ARP距离m", "海拔高度m"])
        workbook.active.append(["001", "Test obstacle", 90, 2224, 300])
        workbook.save(self.xlsx)
        workbook.close()

    def _patch(self, patcher):
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def _observe(self, kind):
        self.window.callback_threads.append((kind, QThread.currentThread() == self.window.thread()))

    def _information(self, _parent, title, *_args):
        if title == "导入完成":
            self._observe("nav_success")

    def _error(self, message):
        self._observe("nav_error" if self.window._nav_import_thread is not None else "aip_error")
        self.errors.append(message)

    def _active_threads(self):
        return [
            getattr(self.window, name) for name in
            ("_nav_import_thread", "_aip_check_thread", "_manual_search_thread", "_faa_lookup_thread")
            if getattr(self.window, name) is not None
        ]

    def _wait_idle(self):
        timer = QElapsedTimer()
        timer.start()
        while self._active_threads():
            self.app.processEvents()
            if timer.elapsed() > 8000:
                self.fail(f"Workers did not finish; errors={self.errors}")
            time.sleep(0.002)
        self.app.processEvents()

    def _close_window(self):
        for name in ("_nav_import_worker", "_aip_check_worker", "_manual_search_worker", "_faa_lookup_worker"):
            cancel = getattr(getattr(self.window, name), "cancel", None)
            if callable(cancel):
                cancel()
        self._wait_idle()
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def _aip_job(self):
        return {
            "db_path": self.window._active_nav_db_path(),
            "airport_icao": "ZABC",
            "excel_path": self.xlsx,
            "parameters": self.window._parameters(),
            "arp_reference": parse_arp_reference_line("0, 0"),
            "runway_ids": ["09"],
            "runway_magnetic_bearings": {},
            "runway_offset_output_modes": {},
            "offset_magnetic_bearings": {},
            "clearway_lengths_m": {},
            "der_elevation_overrides_ft": {},
            "magnetic_variation": 0.0,
            "xlsx_path": self.root / "output" / "aip.xlsx",
            "kml_path": self.root / "output" / "aip.kml",
        }

    def _import_navigation(self):
        with patch.object(window_module.QFileDialog, "getOpenFileName", return_value=(str(self.database), "")):
            self.window._import_nav_database()

    def _prepare_screening(self, mode="coordinate"):
        window = self.window
        window.manual_input_mode_combo.setCurrentIndex(window.manual_input_mode_combo.findData(mode))
        if mode == "coordinate":
            window.manual_coordinate_edit.setText("0, 0.020")
        elif mode == "faa_asn":
            window.manual_faa_asn_edit.setText("2026-AWP-1326-NRA")
            with patch.object(window_module, "fetch_faa_case", side_effect=_faa_record):
                window._lookup_manual_faa_case()
                self._wait_idle()
        elif mode == "runway_polar":
            window.manual_polar_airport_combo.setCurrentText("ZABC")
            window.manual_polar_runway_combo.setCurrentIndex(0)
            window.manual_polar_bearing_edit.setPlainText("90")
            window.manual_polar_distance_edit.setPlainText("2224")
        else:
            window.manual_reference_polar_airport_combo.setCurrentText("ZABC")
            window.manual_reference_polar_coordinate_edit.setText("0, 0")
            window.manual_reference_polar_magnetic_variation_edit.setText("0")
            window.manual_reference_polar_bearing_edit.setPlainText("90")
            window.manual_reference_polar_distance_edit.setPlainText("2224")
        window._screen_manual_obstacle()
        self._wait_idle()
        self.assertEqual(self.errors, [])
        self.assertIsNotNone(window.manual_screening_result)
        self.assertTrue(window.manual_screening_result.has_matches)
        return window.manual_screening_result

    def _calculate_height(self, text):
        self.window.manual_elevation_edit.setText(text)
        self.window._check_manual_obstacle()
        self._wait_idle()
        self.assertEqual(self.errors, [])
        self.assertIsNotNone(self.window.manual_final_result)
        return self.window.manual_final_result

    def _assert_gui_threads(self, *kinds):
        self.assertTrue(self.window.callback_threads)
        self.assertTrue(all(valid for _, valid in self.window.callback_threads), self.window.callback_threads)
        actual = {kind for kind, _ in self.window.callback_threads}
        self.assertTrue(set(kinds) <= actual, (kinds, actual))

    def test_height_edit_invalidates_all_shared_modes_but_keeps_screening(self):
        for mode in ("coordinate", "faa_asn", "runway_polar", "reference_polar"):
            with self.subTest(mode=mode):
                screening = self._prepare_screening(mode)
                self._calculate_height("100")
                self.assertTrue(self.window.ui.manual_obstacle.export_all_button.isEnabled())
                self.window.manual_elevation_edit.setText("1000")
                self.assertIs(self.window.manual_screening_result, screening)
                self.assertIsNone(self.window.manual_final_result)
                self.assertFalse(self.window.ui.manual_obstacle.export_all_button.isEnabled())
                self.assertFalse(self.window.ui.manual_obstacle.export_selected_button.isEnabled())
                self.assertTrue(self.window.ui.manual_obstacle.final_check_button.isEnabled())
                self.assertEqual(self.window.nearby_obstacle_table.selected_manual_result_refs(), [])
                self.assertIn("重新计算", self.window.statusBar().currentMessage())

    def test_height_recalculation_and_export_use_new_height(self):
        self._prepare_screening()
        low = self._calculate_height("100")
        self.assertFalse(any(match.check.is_intruding for match in low.matches))
        self.window.manual_elevation_edit.setText("1000")
        with patch.object(self.window, "_export_manual_final_result") as export:
            self.window._export_all_manual_results()
            export.assert_not_called()
        self.assertEqual(self.errors, ["请先完成高度校核"])
        self.errors.clear()
        high = self._calculate_height("1000")
        self.assertTrue(any(match.check.is_intruding for match in high.matches))
        self.assertEqual(high.obstacle.elevation_ft, 1000)
        paths = self.window._export_manual_final_result(high, selected=False)
        workbook = load_workbook(paths[0], read_only=True, data_only=True)
        try:
            values = [cell.value for sheet in workbook for row in sheet for cell in row]
            self.assertIn(1000, values)
        finally:
            workbook.close()

    def test_unit_change_and_empty_or_invalid_height_disable_export(self):
        screening = self._prepare_screening()
        self._calculate_height("100")
        self.window.manual_elevation_unit_combo.setCurrentIndex(
            self.window.manual_elevation_unit_combo.findData("m")
        )
        self.assertIsNone(self.window.manual_final_result)
        result = self._calculate_height("100")
        self.assertAlmostEqual(result.obstacle.elevation_ft, 328.08399, places=4)
        for text in ("", "bad", "100 ft"):
            with self.subTest(text=text):
                self._calculate_height("100")
                self.window.manual_elevation_edit.setText(text)
                self.assertIsNone(self.window.manual_final_result)
                self.assertIs(self.window.manual_screening_result, screening)
                self.assertFalse(self.window.ui.manual_obstacle.export_all_button.isEnabled())

    def test_late_old_height_result_is_rejected(self):
        screening = self._prepare_screening()
        self.window.manual_elevation_edit.setText("100")
        started, release = threading.Event(), threading.Event()
        original = window_module.locate_manual_ft_obstacle_nearby_databases

        def blocked(*args, **kwargs):
            started.set()
            if not release.wait(3):
                raise RuntimeError("test did not release calculation")
            return original(*args, **kwargs)

        with patch.object(window_module, "locate_manual_ft_obstacle_nearby_databases", side_effect=blocked):
            self.window._check_manual_obstacle()
            try:
                self.assertTrue(started.wait(2))
                self.window.manual_elevation_edit.setText("1000")
            finally:
                release.set()
            self._wait_idle()
        self.assertEqual(self.errors, [])
        self.assertIsNone(self.window.manual_final_result)
        self.assertIs(self.window.manual_screening_result, screening)
        self.assertFalse(self.window.ui.manual_obstacle.export_all_button.isEnabled())
        self.assertEqual(self._calculate_height("1000").obstacle.elevation_ft, 1000)

    def test_height_edit_does_not_discard_inflight_horizontal_screen(self):
        self.window.manual_coordinate_edit.setText("0, 0.020")
        started, release = threading.Event(), threading.Event()
        original = window_module.locate_manual_point_nearby_databases

        def blocked(*args, **kwargs):
            started.set()
            if not release.wait(3):
                raise RuntimeError("test did not release screening")
            return original(*args, **kwargs)

        with patch.object(window_module, "locate_manual_point_nearby_databases", side_effect=blocked):
            self.window._screen_manual_obstacle()
            try:
                self.assertTrue(started.wait(2))
                self.window.manual_elevation_edit.setText("1000")
            finally:
                release.set()
            self._wait_idle()
        self.assertEqual(self.errors, [])
        self.assertTrue(self.window.manual_screening_result.has_matches)

    def test_hidden_global_height_does_not_invalidate_faa_batch(self):
        self.window.manual_input_mode_combo.setCurrentIndex(
            self.window.manual_input_mode_combo.findData("faa_asn")
        )
        self.window.manual_faa_asn_edit.setText("2026-AWP-1326 THRU 1327-NRA")
        with patch("runway_path_builder.services.faa_batch.fetch_faa_case", side_effect=_faa_record):
            self.window._lookup_manual_faa_case()
            self._wait_idle()
        self.window._screen_manual_obstacle()
        self._wait_idle()
        self.window._check_manual_obstacle()
        self._wait_idle()
        batch = self.window.manual_final_result
        self.assertIsNotNone(batch)
        self.window.manual_elevation_edit.setText("9999")
        self.window.manual_elevation_unit_combo.setCurrentIndex(
            self.window.manual_elevation_unit_combo.findData("m")
        )
        self.assertIs(self.window.manual_final_result, batch)
        self.assertTrue(self.window.ui.manual_obstacle.export_all_button.isEnabled())

    def test_aip_and_navigation_twenty_success_cycles_stay_on_gui_thread(self):
        for _ in range(20):
            self._import_navigation()
            self._wait_idle()
            self.window._start_aip_check(self._aip_job())
            self._wait_idle()
        self.assertEqual(self.errors, [])
        self.assertTrue(self.window.ui.aip_obstacle.check_button.isEnabled())
        self.assertEqual(self.window.airport_obstacle_table.rowCount(), 1)
        self._assert_gui_threads(
            "nav_progress", "nav_success", "nav_finished",
            "aip_progress", "aip_success", "aip_finished",
            "dialog_value", "dialog_label", "dialog_dispose",
        )
        self.assertEqual(sum(kind == "aip_success" for kind, _ in self.window.callback_threads), 20)
        self.assertEqual(sum(kind == "nav_success" for kind, _ in self.window.callback_threads), 20)

    def test_worker_failures_are_reported_on_gui_and_controls_recover(self):
        with patch.object(self.window.nav_store, "import_database", side_effect=ValueError("nav failed")):
            self._import_navigation()
            self._wait_idle()
        with patch.object(window_module, "parse_obstacle_excel", side_effect=ValueError("aip failed")):
            self.window._start_aip_check(self._aip_job())
            self._wait_idle()
        self.assertEqual(self.errors, ["nav failed", "aip failed"])
        self.assertTrue(self.window.ui.aip_obstacle.check_button.isEnabled())
        self.assertIsNone(self.window._nav_import_progress)
        self.assertIsNone(self.window._aip_check_progress)
        self._assert_gui_threads("nav_error", "aip_error", "nav_finished", "aip_finished")

    def test_cancel_button_reaches_blocked_workers_without_queued_delay(self):
        for kind in ("nav", "aip"):
            with self.subTest(kind=kind):
                started, release = threading.Event(), threading.Event()

                def blocked(*args, **kwargs):
                    started.set()
                    if not release.wait(3):
                        raise RuntimeError("test did not release worker")
                    raise InterruptedError("cancelled")

                target = patch.object(
                    self.window.nav_store if kind == "nav" else window_module,
                    "import_database" if kind == "nav" else "parse_obstacle_excel",
                    side_effect=blocked,
                )
                with target:
                    if kind == "nav":
                        self._import_navigation()
                        worker = self.window._nav_import_worker
                        progress = self.window._nav_import_progress
                    else:
                        self.window._start_aip_check(self._aip_job())
                        worker = self.window._aip_check_worker
                        progress = self.window._aip_check_progress
                    try:
                        self.assertTrue(started.wait(2))
                        progress._cancel_button.click()
                        self.assertTrue(worker._cancel.is_set())
                        self.assertFalse(progress._cancel_button.isEnabled())
                        self.assertTrue(progress.isVisible())
                    finally:
                        release.set()
                    self._wait_idle()
        self.assertEqual(self.errors, [])
        self._assert_gui_threads("nav_cancelled", "aip_cancelled", "dialog_dispose")

    def test_closing_window_waits_for_both_worker_types(self):
        for kind in ("nav", "aip"):
            with self.subTest(kind=kind):
                self.window.show()
                started, release = threading.Event(), threading.Event()

                def blocked(*args, **kwargs):
                    started.set()
                    if not release.wait(3):
                        raise RuntimeError("test did not release worker")
                    raise InterruptedError("cancelled")

                with patch.object(
                    self.window.nav_store if kind == "nav" else window_module,
                    "import_database" if kind == "nav" else "parse_obstacle_excel",
                    side_effect=blocked,
                ):
                    if kind == "nav":
                        self._import_navigation()
                        worker = self.window._nav_import_worker
                    else:
                        self.window._start_aip_check(self._aip_job())
                        worker = self.window._aip_check_worker
                    try:
                        self.assertTrue(started.wait(2))
                        self.window.close()
                        self.assertTrue(worker._cancel.is_set())
                        self.assertTrue(self.window._close_when_idle)
                        self.assertTrue(self.window.isVisible())
                    finally:
                        release.set()
                    self._wait_idle()
                    self.app.processEvents()
                self.assertFalse(self.window.isVisible())
        self.assertEqual(self.errors, [])

    def test_aip_uses_task_snapshot_and_cancel_before_output_commit(self):
        job = self._aip_job()
        started, release = threading.Event(), threading.Event()
        original = window_module.export_obstacle_check_results_xlsx

        def blocked(result, path):
            started.set()
            if not release.wait(3):
                raise RuntimeError("test did not release export")
            return original(result, path)

        job["xlsx_path"].parent.mkdir()
        job["xlsx_path"].write_bytes(b"previous xlsx")
        job["kml_path"].write_bytes(b"previous kml")
        with patch.object(window_module, "export_obstacle_check_results_xlsx", side_effect=blocked):
            self.window._start_aip_check(job)
            try:
                self.assertTrue(started.wait(2))
                job["runway_ids"].append("27")
                job["magnetic_variation"] = 12
                self.assertEqual(self.window._aip_check_job["runway_ids"], ["09"])
                self.assertEqual(self.window._aip_check_job["magnetic_variation"], 0)
                self.window._aip_check_progress.reject()
                self.assertTrue(self.window._aip_check_worker._cancel.is_set())
            finally:
                release.set()
            self._wait_idle()
        self.assertEqual(job["xlsx_path"].read_bytes(), b"previous xlsx")
        self.assertEqual(job["kml_path"].read_bytes(), b"previous kml")
        self.assertEqual(self.window.airport_obstacle_table.rowCount(), 0)
        self.assertEqual(self.errors, [])

    def test_reimport_same_id_clears_all_calculated_views(self):
        self._prepare_screening()
        self._calculate_height("1000")
        self.window._start_aip_check(self._aip_job())
        self._wait_idle()
        self.window.runway_table.setRowCount(1)
        self.window.aip_loaded_airport_icao = "ZABC"
        original_id = self.window.active_database.database_id
        original_path = self.window.active_database.path
        with closing(sqlite3.connect(self.database)) as connection:
            connection.execute("UPDATE runway SET elevation = 999 WHERE identifier = '27'")
            connection.commit()
        self._import_navigation()
        self._wait_idle()
        self.assertEqual(self.errors, [])
        self.assertEqual(self.window.active_database.database_id, original_id)
        self.assertNotEqual(self.window.active_database.path, original_path)
        self.assertIsNone(self.window.manual_screening_result)
        self.assertIsNone(self.window.manual_final_result)
        self.assertIsNone(self.window.aip_loaded_airport_icao)
        self.assertEqual(self.window.runway_table.rowCount(), 0)
        self.assertEqual(self.window.airport_obstacle_table.rowCount(), 0)
        self.assertEqual(self.window.aip_runway_table.rowCount(), 0)
        self.assertFalse(self.window.ui.manual_obstacle.export_all_button.isEnabled())

    def test_finish_waits_for_native_cleanup_before_disposing_thread(self):
        for attribute, finish in (
            ("_nav_import_thread", self.window._finish_nav_import),
            ("_aip_check_thread", self.window._finish_aip_check),
        ):
            with self.subTest(attribute=attribute):
                thread = Mock(spec=QThread)
                thread.wait.return_value = False
                setattr(self.window, attribute, thread)
                try:
                    with patch.object(window_module.QTimer, "singleShot") as schedule:
                        finish()
                    thread.wait.assert_called_once_with(0)
                    thread.deleteLater.assert_not_called()
                    self.assertIs(getattr(self.window, attribute), thread)
                    schedule.assert_called_once_with(10, self.window, finish)
                finally:
                    setattr(self.window, attribute, None)


if __name__ == "__main__":
    unittest.main()
