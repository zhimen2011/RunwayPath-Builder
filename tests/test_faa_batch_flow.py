"""Exercise the FAA batch UI with real workers and geometry, without FAA I/O."""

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

from PySide6.QtCore import QCoreApplication, QElapsedTimer, QEvent, QMimeData, QSettings, QThread
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from runway_path_builder.parsers.faa_case import parse_faa_case_xml
from runway_path_builder.ui.main_window import MainWindow
from runway_path_builder.ui.faa_batch_controller import FaaBatchProgressDialog


def _record(asn):
    sequence = int(asn.split("-")[2])
    if sequence == 1330:
        raise ValueError("FAA 测试：查询超时")
    latitude, longitude = (0, 0.020) if sequence < 1328 else (10, 10)
    height = 150 if sequence == 1326 else 300
    return parse_faa_case_xml(
        f"<caseData><NRACase><asn>{asn}</asn>"
        f"<latitude>{latitude}</latitude><longitude>{longitude}</longitude>"
        f"<amslOverallHeightProposed>{height}</amslOverallHeightProposed>"
        "</NRACase></caseData>",
        asn,
    )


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


class FaaBatchFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        environment = patch.dict(os.environ, {"RUNWAY_PATH_BUILDER_DATA_DIR": str(self.root / "data")})
        environment.start()
        self.addCleanup(environment.stop)
        settings = QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat)
        settings_patch = patch("runway_path_builder.ui.main_window.QSettings", return_value=settings)
        settings_patch.start()
        self.addCleanup(settings_patch.stop)
        self.window = MainWindow()
        self.errors = []
        error_patch = patch.object(self.window, "_show_error", side_effect=self.errors.append)
        error_patch.start()
        self.addCleanup(error_patch.stop)
        self.addCleanup(self._close_window)
        self.window.manual_input_mode_combo.setCurrentIndex(
            self.window.manual_input_mode_combo.findData("faa_asn")
        )
        self.window.length_spin.setValue(5000)
        self.window.output_dir_edit.setText(str(self.root / "output"))
        self.database = self.root / "nav.sqlite"
        _navigation_database(self.database)
        imported = self.window.nav_store.import_database(self.database)
        self.window._refresh_database_list(imported.database_id)

    def _close_window(self):
        for worker in (self.window._faa_lookup_worker, self.window._manual_search_worker):
            cancel = getattr(worker, "cancel", None)
            if callable(cancel):
                cancel()
        self._wait_idle()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        # These tests poll events without app.exec(); explicitly flush teardown
        # deletions so old windows and their children cannot outlive a fixture.
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def _wait_idle(self):
        timer = QElapsedTimer()
        timer.start()
        while self.window._faa_lookup_thread is not None or self.window._manual_search_thread is not None:
            self.app.processEvents()
            if timer.elapsed() > 5000:
                self.fail(f"FAA test worker did not finish within 5 seconds; errors={self.errors}")
            # processEvents() replaces app.exec() in this fixture. Explicitly
            # release the GIL too, so Python workers can resume after file I/O.
            # QTest.qWait() alone can starve those workers on Windows.
            time.sleep(0.005)
        self.app.processEvents()
        self.assertEqual(self.errors, [])

    def _query(self):
        self.window.manual_faa_asn_edit.setText("(2026- AWP-1326 THRU 1330-NRA)")
        with patch("runway_path_builder.services.faa_batch.fetch_faa_case", side_effect=_record):
            self.window._lookup_manual_faa_case()
            self._wait_idle()
        return self.window.manual_faa_batch

    def _paste_faa_input(self, text):
        clipboard = self.app.clipboard()
        current = clipboard.mimeData()
        if current is not None and current.formats():
            saved = QMimeData()
            for format_name in current.formats():
                saved.setData(format_name, current.data(format_name))
            self.addCleanup(clipboard.setMimeData, saved)
        else:
            # Do not leave an empty Python-created MIME object owned by the
            # offscreen clipboard when QApplication is destroyed.
            self.addCleanup(clipboard.clear)
        clipboard.setText(text)
        self.window.manual_faa_asn_edit.clear()
        self.window.manual_faa_asn_edit.paste()

    def test_pasted_wrapped_notice_queries_all_eight_individual_asns(self):
        for text in (
            "2026-\nAWP-1340 THRU 1347-NRA",
            "（2026- \r\n AWP-1340\r\nTHRU\t1347-NRA）",
        ):
            with self.subTest(text=text):
                self._paste_faa_input(text)
                with patch("runway_path_builder.services.faa_batch.fetch_faa_case", side_effect=_record) as fetch:
                    self.window.ui.manual_obstacle.faa_lookup_button.click()
                    self._wait_idle()
                expected = [f"2026-AWP-{number}-NRA" for number in range(1340, 1348)]
                self.assertEqual([call.args[0] for call in fetch.call_args_list], expected)
                self.assertEqual([item.asn for item in self.window.manual_faa_batch.items], expected)
                self.assertEqual(self.window.ui.manual_obstacle.faa_batch_table.rowCount(), 8)

    def test_pasted_wrapped_single_asn_keeps_single_query_flow(self):
        self._paste_faa_input("(2026-\r\nAWP-1326-\nNRA)")
        with patch("runway_path_builder.ui.main_window.fetch_faa_case", side_effect=_record) as fetch:
            self.window.ui.manual_obstacle.faa_lookup_button.click()
            self._wait_idle()
        fetch.assert_called_once_with("2026-AWP-1326-NRA")
        self.assertIsNone(self.window.manual_faa_batch)
        self.assertEqual(self.window.manual_elevation_edit.text(), "150")

    def test_full_ui_flow_keeps_distinct_heights_and_partial_query(self):
        batch = self._query()
        self.assertEqual(len(batch.items), 5)
        self.assertEqual(sum(item.record is not None for item in batch.items), 4)
        self.assertIsNone(self.window.manual_faa_case)
        self.assertEqual(self.window.ui.manual_obstacle.faa_batch_table.rowCount(), 5)
        self.window._screen_manual_obstacle()
        self._wait_idle()
        self.assertEqual(sum(bool(item.screening and item.screening.matches) for item in self.window.manual_faa_batch.items), 2)
        self.assertTrue(self.window.manual_elevation_edit.isHidden())
        self.window._check_manual_obstacle()
        self._wait_idle()
        result = self.window.manual_final_result
        self.assertEqual(len(result.matches), 2)
        self.assertEqual([item.final_result.obstacle.elevation_ft for item in result.items[:2]], [150, 300])
        self.assertEqual(self.window.nearby_obstacle_table.rowCount(), 2)
        self.assertTrue(self.window.ui.manual_obstacle.export_all_button.isEnabled())
        xlsx, kml = self.window._export_manual_final_result(result, selected=False)
        self.assertTrue(xlsx.exists())
        self.assertTrue(kml.exists())
        self.assertIn("2026-AWP-1326-NRA", kml.read_text(encoding="utf-8"))
        self.assertIn("2026-AWP-1327-NRA", kml.read_text(encoding="utf-8"))

    def test_missing_height_continues_other_item_then_edit_invalidates_only_that_item(self):
        self._query()
        self.window._screen_manual_obstacle()
        self._wait_idle()
        self.window._handle_faa_batch_height("2026-AWP-1327-NRA", None)
        self.window._check_manual_obstacle()
        self._wait_idle()
        self.assertEqual(len(self.window.manual_final_result.matches), 1)
        self.assertIsNone(self.window.manual_faa_batch.items[1].final_result)
        self.window._handle_faa_batch_height("2026-AWP-1327-NRA", 400)
        self.assertIsNotNone(self.window.manual_faa_batch.items[0].final_result)
        self.window._check_manual_obstacle()
        self._wait_idle()
        self.assertEqual(self.window.manual_faa_batch.items[1].final_result.obstacle.elevation_ft, 400)
        self.window._handle_faa_batch_height("2026-AWP-1326-NRA", 180)
        self.assertIsNone(self.window.manual_faa_batch.items[0].final_result)
        self.assertIsNotNone(self.window.manual_faa_batch.items[1].final_result)
        self.assertEqual(self.window.nearby_obstacle_table.check_all_manual_result_rows(), 1)

    def test_reset_and_stale_callbacks_do_not_restore_old_results(self):
        batch = self._query()
        self.window._screen_manual_obstacle()
        self._wait_idle()
        screened = self.window.manual_faa_batch
        revision = self.window._faa_input_revision
        self.window._reset_manual_obstacle_screening()
        self.assertIsNone(self.window.manual_faa_batch.snapshot)
        # Even a still-valid query reply must not restore geometry invalidated
        # while the network operation was pending.
        self.window._handle_faa_batch_lookup_result(revision, screened)
        self.assertIsNone(self.window.manual_faa_batch.snapshot)
        self.window.manual_faa_asn_edit.setText("2026-AWP-1500-NRA")
        self.window._handle_faa_batch_lookup_result(revision, batch)
        self.assertIsNone(self.window.manual_faa_batch)
        self.assertIsNone(self.window.manual_final_result)

    def test_retry_only_requests_failed_item_and_leaves_other_records_intact(self):
        batch = self._query()
        record = _record("2026-AWP-1329-NRA")
        from dataclasses import replace
        record = replace(record, asn="2026-AWP-1330-NRA")
        with patch("runway_path_builder.services.faa_batch.fetch_faa_case", return_value=record) as fetch:
            self.window._retry_faa_batch()
            self._wait_idle()
        fetch.assert_called_once_with("2026-AWP-1330-NRA")
        self.assertIs(self.window.manual_faa_batch.items[0].record, batch.items[0].record)
        self.assertTrue(all(item.record is not None for item in self.window.manual_faa_batch.items))

    def test_all_failed_manifest_is_exportable_without_geometry(self):
        self.window.manual_faa_asn_edit.setText("2026-AWP-1326 THRU 1330-NRA")
        with patch("runway_path_builder.services.faa_batch.fetch_faa_case", side_effect=ValueError("maintenance")):
            self.window._lookup_manual_faa_case()
            self._wait_idle()
        self.assertFalse(self.window.ui.manual_obstacle.screen_button.isEnabled())
        self.assertTrue(self.window.ui.manual_obstacle.faa_manifest_button.isEnabled())
        self.window._export_faa_batch_manifest()
        self.assertEqual(len(list((self.root / "output").rglob("*_manifest.xlsx"))), 1)

    def test_single_asn_keeps_existing_lookup_and_height_input(self):
        self.window.manual_faa_asn_edit.setText("（2026- AWP-1326-NRA）")
        with patch("runway_path_builder.ui.main_window.fetch_faa_case", side_effect=_record):
            self.window._lookup_manual_faa_case()
            self._wait_idle()
        self.assertIsNone(self.window.manual_faa_batch)
        self.assertEqual(self.window.manual_faa_case.asn, "2026-AWP-1326-NRA")
        self.assertFalse(self.window.manual_elevation_edit.isHidden())
        self.assertEqual(self.window.manual_elevation_edit.text(), "150")
        self.assertTrue(self.window.ui.manual_obstacle.faa_batch_table.isHidden())

    def test_cancelled_rescreen_preserves_previous_complete_batch(self):
        self._query()
        self.window._screen_manual_obstacle()
        self._wait_idle()
        self.window._check_manual_obstacle()
        self._wait_idle()
        previous = self.window.manual_final_result
        with patch(
            "runway_path_builder.ui.main_window.screen_faa_batch",
            side_effect=InterruptedError("cancelled"),
        ):
            self.window._screen_manual_obstacle()
            self._wait_idle()
        self.assertIs(self.window.manual_final_result, previous)
        self.assertIs(self.window.manual_faa_batch, previous)
        self.assertTrue(self.window.ui.manual_obstacle.export_all_button.isEnabled())

    def test_close_during_request_cancels_remaining_queries_and_finishes_thread(self):
        started = threading.Event()
        release = threading.Event()

        def fetch(asn):
            started.set()
            if not release.wait(2):
                raise RuntimeError("test did not release the request")
            return _record(asn)

        self.window.manual_faa_asn_edit.setText("2026-AWP-1326 THRU 1330-NRA")
        with patch("runway_path_builder.services.faa_batch.fetch_faa_case", side_effect=fetch) as lookup:
            self.window._lookup_manual_faa_case()
            try:
                self.assertTrue(started.wait(2))
                self.window.close()
                self.assertTrue(self.window._close_when_idle)
            finally:
                release.set()
            self._wait_idle()
        lookup.assert_called_once_with("2026-AWP-1326-NRA")
        self.assertTrue(self.window.manual_faa_batch.cancelled)
        self.assertIsNotNone(self.window.manual_faa_batch.items[0].record)
        self.assertTrue(all(item.record is None for item in self.window.manual_faa_batch.items[1:]))

    def test_cancel_button_reaches_worker_while_request_is_blocked(self):
        started, release = threading.Event(), threading.Event()

        def fetch(asn):
            started.set()
            if not release.wait(2):
                raise RuntimeError("request was not released")
            return _record(asn)

        self.window.manual_faa_asn_edit.setText("2026-AWP-1326 THRU 1330-NRA")
        with patch("runway_path_builder.services.faa_batch.fetch_faa_case", side_effect=fetch) as lookup:
            self.window._lookup_manual_faa_case()
            try:
                self.assertTrue(started.wait(2))
                self.window._faa_lookup_progress.reject()
                self.assertTrue(self.window._faa_lookup_worker._cancel.is_set())
            finally:
                release.set()
            self._wait_idle()
        self.assertEqual(lookup.call_count, 1)
        self.assertTrue(self.window.manual_faa_batch.cancelled)

    def test_fast_retry_progress_and_disposal_always_run_on_gui_thread(self):
        gui_thread = self.window.thread()
        callbacks = []

        class GuardedProgress(FaaBatchProgressDialog):
            def setValue(dialog, value):
                correct_thread = QThread.currentThread() == gui_thread
                callbacks.append(("progress", correct_thread))
                if correct_thread:
                    super().setValue(value)

            def accept(dialog):
                correct_thread = QThread.currentThread() == gui_thread
                callbacks.append(("finish", correct_thread))
                if correct_thread:
                    super().accept()

        with patch("runway_path_builder.ui.faa_batch_controller.FaaBatchProgressDialog", GuardedProgress):
            self._query()
            for _ in range(5):
                with patch("runway_path_builder.services.faa_batch.fetch_faa_case", side_effect=_record):
                    self.window._retry_faa_batch()
                    self._wait_idle()
        self.assertTrue(callbacks)
        self.assertTrue(all(correct for _, correct in callbacks), callbacks)
        self.assertEqual(sum(kind == "finish" for kind, _ in callbacks), 6)

    def test_finish_waits_without_blocking_for_native_thread_cleanup(self):
        for attribute, finish in (
            ("_faa_lookup_thread", self.window._finish_faa_batch_lookup),
            ("_faa_lookup_thread", self.window._finish_single_faa_lookup),
            ("_manual_search_thread", self.window._finish_manual_search),
        ):
            with self.subTest(finish=finish.__name__):
                thread = Mock(spec=QThread)
                thread.wait.return_value = False
                previous = getattr(self.window, attribute)
                setattr(self.window, attribute, thread)
                try:
                    with patch("runway_path_builder.ui.faa_batch_controller.QTimer.singleShot") as schedule:
                        finish()
                    thread.wait.assert_called_once_with(0)
                    thread.deleteLater.assert_not_called()
                    self.assertIs(getattr(self.window, attribute), thread)
                    schedule.assert_called_once_with(10, self.window, finish)
                finally:
                    setattr(self.window, attribute, previous)


if __name__ == "__main__":
    unittest.main()
