"""Regression coverage for WAL readers, safe imports and deliberate clearing."""

from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import test_obstacle_check as fixtures
from runway_path_builder.parsers.nav_database import create_nav_parser
from runway_path_builder.parsers.nav_diagnostics import (
    NavDatabaseChangedError, NavQueryContext, file_signature,
)
from runway_path_builder.storage import nav_database_store as storage


class DatabaseLifecycleTest(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ObstacleCheckTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.db = self.fixture.db_path
        self.root = self.fixture.work_dir
        self.store = storage.NavDatabaseStore(self.root / "store")

    def enable_wal(self):
        with closing(sqlite3.connect(self.db)) as connection:
            self.assertEqual(connection.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")

    def test_repeated_wal_reads_are_read_only_and_keep_task_cache(self):
        self.enable_wal()
        original = self.db.read_bytes()
        context = NavQueryContext()
        index = None
        for _ in range(5):
            with create_nav_parser(self.db, query_context=context) as parser:
                self.assertIn("ZABC", parser.list_airport_icaos())
                parser.query_nearby_airports(0, .009, 100_000)
                current = parser.diagnostic_index()
                if index is not None:
                    self.assertIs(current, index)
                index = current
                with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                    parser.conn.execute("UPDATE airport SET elevation=1000")
            context.validate_all()
        self.assertEqual(self.db.read_bytes(), original)

    def test_read_only_uri_preserves_unicode_spaces_and_fragment_characters(self):
        path = self.root / "导航 # 100%.sqlite"
        shutil.copy2(self.db, path)
        with create_nav_parser(path) as parser:
            self.assertIn("ZABC", parser.list_airport_icaos())

    def test_absent_empty_and_header_only_wal_and_shm_are_equivalent(self):
        context = NavQueryContext()
        context.validate(self.db)
        wal = Path(str(self.db) + "-wal")
        shm = Path(str(self.db) + "-shm")
        for payload in (b"", b"\x37\x7f\x06\x82" + bytes(28), b""):
            wal.write_bytes(payload)
            shm.write_bytes(os.urandom(128))
            context.validate_all()
        wal.unlink()
        shm.unlink()
        context.validate_all()

    def test_new_and_existing_wal_commits_abort_tasks(self):
        self.enable_wal()
        with closing(sqlite3.connect(self.db)) as writer:
            writer.execute("PRAGMA wal_autocheckpoint=0")
            for value in (101, 102):
                context = NavQueryContext()
                context.validate(self.db)
                writer.execute("UPDATE runway SET elevation=?", (value,))
                writer.commit()
                with self.assertRaises(NavDatabaseChangedError):
                    context.validate_all()

    def test_read_existing_committed_wal_without_modifying_or_ignoring_it(self):
        self.enable_wal()
        with closing(sqlite3.connect(self.db)) as writer:
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("UPDATE airport SET elevation=321")
            writer.commit()
            wal = Path(str(self.db) + "-wal")
            before = self.db.read_bytes(), wal.read_bytes()
            context = NavQueryContext()
            with create_nav_parser(self.db, query_context=context) as parser:
                self.assertEqual(parser.conn.execute("SELECT elevation FROM airport").fetchone()[0], 321)
                parser.diagnostic_index()
            context.validate_all()
            self.assertEqual((self.db.read_bytes(), wal.read_bytes()), before)

    def test_replacement_and_deletion_abort_task(self):
        context = NavQueryContext()
        context.validate(self.db)
        replacement = self.root / "replacement.sqlite"
        shutil.copy2(self.db, replacement)
        replacement.replace(self.db)
        with self.assertRaises(NavDatabaseChangedError):
            context.validate_all()
        context = NavQueryContext()
        context.validate(self.db)
        self.db.unlink()
        with self.assertRaises(NavDatabaseChangedError):
            context.validate_all()

    def test_disappearing_wal_during_capture_reports_change_not_file_error(self):
        wal = Path(str(self.db) + "-wal")
        wal.write_bytes(bytes(256))
        context = NavQueryContext()
        context.validate(self.db)
        original_open = Path.open
        removed = False
        def open_with_race(path, *args, **kwargs):
            nonlocal removed
            if path == wal and not removed:
                removed = True
                wal.unlink()
            return original_open(path, *args, **kwargs)
        with patch.object(Path, "open", open_with_race):
            with self.assertRaises(NavDatabaseChangedError):
                context.validate_all()
        self.assertTrue(removed)

    def test_unstable_file_sampling_stops_after_three_attempts(self):
        original_open = Path.open
        attempts = []
        def open_with_race(path, *args, **kwargs):
            if path == self.db:
                attempts.append(path)
                raise FileNotFoundError("replaced between stat and open")
            return original_open(path, *args, **kwargs)
        with patch.object(Path, "open", open_with_race):
            with self.assertRaisesRegex(NavDatabaseChangedError, "状态不稳定"):
                file_signature(self.db)
        self.assertEqual(len(attempts), 3)

    def test_closed_wal_database_imports_and_leaves_no_staging_sidecars(self):
        self.enable_wal()
        before = self.db.read_bytes()
        imported = self.store.import_database(self.db)
        self.assertEqual(imported.airport_count, 1)
        self.assertEqual(imported.path.read_bytes(), before)
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual(list(self.store.database_dir.iterdir()), [imported.path])
        self.assertEqual(self.store.import_database(self.db).database_id, imported.database_id)
        self.assertEqual(list(self.store.database_dir.iterdir()), [imported.path])

    def test_import_rejects_real_wal_pages_and_retains_old_registration(self):
        self.enable_wal()
        imported = self.store.import_database(self.db)
        metadata = self.store.metadata_path.read_bytes()
        old = imported.path.read_bytes()
        with closing(sqlite3.connect(self.db)) as writer:
            writer.execute("UPDATE airport SET elevation=432")
            writer.commit()
            wal = Path(str(self.db) + "-wal")
            wal_before = wal.read_bytes()
            self.assertGreater(len(wal_before), 32)
            with self.assertRaisesRegex(OSError, "日志"):
                self.store.import_database(self.db)
            self.assertEqual(wal.read_bytes(), wal_before)
            self.assertEqual(self.store.metadata_path.read_bytes(), metadata)
            self.assertEqual(imported.path.read_bytes(), old)
        updated = self.store.import_database(self.db)
        self.assertEqual(updated.database_id, imported.database_id)
        with create_nav_parser(updated.path) as parser:
            self.assertEqual(parser.conn.execute("SELECT elevation FROM airport").fetchone()[0], 432)

    def test_import_rejects_nonempty_journal_without_deleting_it(self):
        imported = self.store.import_database(self.db)
        metadata = self.store.metadata_path.read_bytes()
        journal = Path(str(self.db) + "-journal")
        journal.write_bytes(b"transaction in progress")
        with self.assertRaisesRegex(OSError, "日志"):
            self.store.import_database(self.db)
        self.assertEqual(journal.read_bytes(), b"transaction in progress")
        self.assertEqual(self.store.metadata_path.read_bytes(), metadata)
        self.assertEqual(self.store.active_database(), imported)

    def test_wal_commit_after_copy_or_before_registration_is_rejected(self):
        self.enable_wal()
        imported = self.store.import_database(self.db)
        metadata = self.store.metadata_path.read_bytes()
        for phase in (90, 95):
            with self.subTest(phase=phase), closing(sqlite3.connect(self.db)) as writer:
                changed = False
                def progress(value, text):
                    nonlocal changed
                    if value >= phase and not changed:
                        changed = True
                        writer.execute("UPDATE airport SET elevation=?", (phase,))
                        writer.commit()
                with self.assertRaisesRegex(OSError, "日志"):
                    self.store.import_database(self.db, progress_callback=progress)
                self.assertTrue(changed)
                self.assertEqual(self.store.metadata_path.read_bytes(), metadata)
                self.assertEqual(self.store.active_database(), imported)
                self.assertFalse(any(p.name.startswith(".") for p in self.store.database_dir.iterdir()))

    def test_wal_import_cancellation_and_commit_failure_clean_only_candidates(self):
        self.enable_wal()
        imported = self.store.import_database(self.db)
        metadata = self.store.metadata_path.read_bytes()
        with closing(sqlite3.connect(self.db)) as writer:
            writer.execute("UPDATE airport SET elevation=999")
            writer.commit()
        cancelled = False
        def progress(value, text):
            nonlocal cancelled
            if value >= 95:
                cancelled = True
        with self.assertRaises(InterruptedError):
            self.store.import_database(
                self.db, progress_callback=progress, cancel_check=lambda: cancelled,
            )
        with patch.object(self.store, "_write_metadata", side_effect=OSError("write failure")):
            with self.assertRaises(OSError):
                self.store.import_database(self.db)
        self.assertEqual(self.store.metadata_path.read_bytes(), metadata)
        self.assertEqual(list(self.store.database_dir.iterdir()), [imported.path])

    def test_empty_local_store_never_repops_from_appdata_or_backup(self):
        legacy_parent = self.root / "appdata"
        legacy_store = storage.NavDatabaseStore(legacy_parent / "RunwayPathBuilder")
        legacy = legacy_store.import_database(self.db)
        legacy_metadata = legacy_store.metadata_path.read_bytes()
        app_root = self.root / "app"
        with patch.dict(os.environ, {"LOCALAPPDATA": str(legacy_parent)}, clear=True), \
             patch.object(storage, "application_root_dir", return_value=app_root):
            local = storage.NavDatabaseStore()
            for _ in range(2):
                self.assertEqual(storage.NavDatabaseStore().list_databases(), [])
            imported = local.import_database(legacy.path)
            local.set_active(imported.database_id)  # Produce a valid .bak.
            local.metadata_path.unlink()
            self.assertEqual(storage.NavDatabaseStore().list_databases(), [])
            # Model a closed application whose data directory was removed,
            # moving this test-owned directory aside instead of deleting it.
            local.root_dir.rename(app_root / "removed-database")
            self.assertEqual(storage.NavDatabaseStore().list_databases(), [])
            restored = local.import_database(legacy.path)
            local.delete_database(restored.database_id)
            self.assertEqual(storage.NavDatabaseStore().list_databases(), [])
        self.assertEqual(legacy_store.metadata_path.read_bytes(), legacy_metadata)
        self.assertTrue(legacy.path.is_file())

    def test_csv_fallback_to_wal_sqlite_supports_screening_and_height(self):
        from test_nav_query_safety import csv_text
        from runway_path_builder.services.obstacle_check import (
            NearbySearchDatabase, locate_manual_point_nearby_databases,
            locate_manual_ft_obstacle_nearby_databases,
        )
        self.enable_wal()
        csv = self.root / "far.csv"
        csv.write_text(csv_text([
            ("09", 90, "N45-00-00.00", "E080-00-00.00", 100),
            ("27", 270, "N45-00-00.00", "E080-00-00.00", 100),
        ]), encoding="utf-8")
        sources = [NearbySearchDatabase(csv, "CSV", "csv"),
                   NearbySearchDatabase(self.db, "WAL SQLite", "sqlite")]
        for _ in range(3):
            screened = locate_manual_point_nearby_databases(sources, 0, .009, self.fixture.parameters)
            self.assertTrue(screened.matches)
            self.assertEqual(screened.searched_database_ids, ["csv", "sqlite"])
            self.assertTrue(screened.search_complete)
            result = locate_manual_ft_obstacle_nearby_databases(
                sources, 0, .009, 1000, self.fixture.parameters,
            )
            self.assertTrue(result.matches)
            self.assertTrue(result.search_complete)


class WalUiFlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import test_ui_safety_fixes as ui_fixtures
        ui_fixtures.UiSafetyFixTests.setUpClass()

    def setUp(self):
        import test_ui_safety_fixes as ui_fixtures
        self.fixture = ui_fixtures.UiSafetyFixTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.window = self.fixture.window
        with closing(sqlite3.connect(self.fixture.database)) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
        self.fixture._import_navigation()
        self.fixture._wait_idle()
        self.assertEqual(self.fixture.errors, [])

    def test_import_repeat_screen_height_and_export_through_real_workers(self):
        for _ in range(3):
            self.fixture._prepare_screening()
            result = self.fixture._calculate_height("1000")
            self.assertTrue(result.matches)
        xlsx, kml = self.window._export_manual_final_result(result, selected=False)
        self.assertTrue(xlsx.is_file())
        self.assertTrue(kml.is_file())
        self.fixture._prepare_screening("faa_asn")
        self.assertTrue(self.fixture._calculate_height("1000").matches)

    def test_wrapped_faa_batch_uses_wal_library_for_all_items(self):
        import test_ui_safety_fixes as ui_fixtures
        self.window.manual_input_mode_combo.setCurrentIndex(
            self.window.manual_input_mode_combo.findData("faa_asn")
        )
        self.window.manual_faa_asn_edit.setText("2026-\nAWP-1340 THRU 1347-NRA")
        with patch("runway_path_builder.services.faa_batch.fetch_faa_case",
                   side_effect=ui_fixtures._faa_record):
            self.window._lookup_manual_faa_case()
            self.fixture._wait_idle()
        for _ in range(2):
            self.window._screen_manual_obstacle()
            self.fixture._wait_idle()
            self.window._check_manual_obstacle()
            self.fixture._wait_idle()
            self.assertEqual(self.fixture.errors, [])
            self.assertEqual(len(self.window.manual_final_result.matches), 8)
            self.assertTrue(all(
                item.final_result is not None and not item.final_error
                for item in self.window.manual_final_result.items
            ))


if __name__ == "__main__":
    unittest.main()
