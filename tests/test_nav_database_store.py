import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.services.airport_detection import find_nearest_airports
import runway_path_builder.storage.nav_database_store as nav_store_module
from runway_path_builder.storage.nav_database_store import (
    STORE_ENV_VAR,
    NavDatabaseStore,
    default_data_dir,
)


class NavDatabaseStoreTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.work_dir = Path(self.temp_dir.name)
        self.db_path = self.work_dir / "nav.sqlite"
        self.store_dir = self.work_dir / "store"
        self._create_nav_database(self.db_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_import_copies_database_and_marks_it_active(self):
        store = NavDatabaseStore(self.store_dir)

        imported = store.import_database(self.db_path)

        self.assertTrue(imported.path.exists())
        self.assertNotEqual(imported.path, self.db_path)
        self.assertEqual(imported.airport_count, 2)
        self.assertEqual(store.active_database().database_id, imported.database_id)

    def test_reimport_same_database_activates_existing_record_without_duplicate(self):
        store = NavDatabaseStore(self.store_dir)

        first = store.import_database(self.db_path)
        second = store.import_database(self.db_path)

        self.assertEqual(second.database_id, first.database_id)
        self.assertEqual(len(store.list_databases()), 1)
        self.assertEqual(store.active_database().database_id, first.database_id)

    def test_delete_database_removes_internal_copy_and_activates_remaining_database(self):
        second_db_path = self.work_dir / "nav_second.sqlite"
        self._create_nav_database(second_db_path)
        conn = sqlite3.connect(second_db_path)
        conn.execute("INSERT INTO airport VALUES (3, 'ZCCC', 31.0, 121.0, 100, 0.0)")
        conn.commit()
        conn.close()
        store = NavDatabaseStore(self.store_dir)
        first = store.import_database(self.db_path)
        second = store.import_database(second_db_path)

        deleted = store.delete_database(second.database_id)

        self.assertEqual(deleted.database_id, second.database_id)
        self.assertFalse(second.path.exists())
        self.assertEqual(len(store.list_databases()), 1)
        self.assertEqual(store.active_database().database_id, first.database_id)

    def test_list_databases_repairs_old_internal_path_when_file_exists_in_current_store(self):
        store = NavDatabaseStore(self.store_dir)
        imported = store.import_database(self.db_path)
        payload = json.loads(store.metadata_path.read_text(encoding="utf-8"))
        payload["databases"][0]["internal_path"] = str(
            self.work_dir / "old-exe" / "database" / "nav_databases" / imported.path.name
        )
        store.metadata_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        repaired = store.list_databases()[0]

        self.assertEqual(repaired.path, imported.path)
        self.assertEqual(store.active_database().path, imported.path)

    def test_default_data_dir_uses_project_database_folder(self):
        with patch.dict(os.environ, {}, clear=True):
            expected = Path(__file__).resolve().parents[1] / "database"

            self.assertEqual(default_data_dir(), expected)

    def test_default_data_dir_allows_environment_override(self):
        override = self.work_dir / "custom-data"

        with patch.dict(os.environ, {STORE_ENV_VAR: str(override)}, clear=True):
            self.assertEqual(default_data_dir(), override)

    def test_default_store_migrates_legacy_appdata_database(self):
        legacy_parent = self.work_dir / "legacy-appdata"
        legacy_root = legacy_parent / "RunwayPathBuilder"
        legacy_database_dir = legacy_root / "nav_databases"
        legacy_database_dir.mkdir(parents=True)
        legacy_database_path = legacy_database_dir / "legacy.sqlite"
        shutil.copy2(self.db_path, legacy_database_path)
        legacy_payload = {
            "databases": [
                {
                    "database_id": "legacy-id",
                    "display_name": "legacy.sqlite",
                    "internal_path": str(legacy_database_path),
                    "original_path": str(self.db_path),
                    "imported_at": "2026-01-01T00:00:00+00:00",
                    "file_type": "sqlite",
                    "airport_count": 2,
                    "active": True,
                }
            ]
        }
        (legacy_root / "nav_databases.json").write_text(
            json.dumps(legacy_payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        with (
            patch.dict(os.environ, {"LOCALAPPDATA": str(legacy_parent)}, clear=True),
            patch.object(nav_store_module, "application_root_dir", return_value=self.work_dir),
        ):
            store = NavDatabaseStore()
            active = store.active_database()

        self.assertIsNotNone(active)
        assert active is not None
        self.assertEqual(store.root_dir, self.work_dir / "database")
        self.assertEqual(active.database_id, "legacy-id")
        self.assertTrue(active.path.exists())
        self.assertEqual(active.path.parent, self.work_dir / "database" / "nav_databases")
        self.assertNotEqual(active.path, legacy_database_path)

    def test_imported_database_survives_source_file_removal(self):
        store = NavDatabaseStore(self.store_dir)
        imported = store.import_database(self.db_path)
        self.db_path.unlink()

        self.assertTrue(imported.path.exists())
        self.assertEqual(store.active_database().path, imported.path)

    def test_find_nearest_airports_returns_candidates_sorted_by_distance(self):
        candidates = find_nearest_airports(self.db_path, 30.0, 120.0, radius_m=50_000.0)

        self.assertEqual([candidate.airport_icao for candidate in candidates], ["ZAAA", "ZBBB"])
        self.assertLess(candidates[0].distance_m, candidates[1].distance_m)

    def test_corrupt_metadata_restores_valid_backup_and_reports_notice(self):
        store = NavDatabaseStore(self.store_dir)
        imported = store.import_database(self.db_path)
        store.set_active(imported.database_id)
        self.assertTrue(store.metadata_path.with_name("nav_databases.json.bak").exists())
        store.metadata_path.write_text("{broken", encoding="utf-8")

        databases = store.list_databases()

        self.assertEqual([item.database_id for item in databases], [imported.database_id])
        self.assertTrue(store.pop_recovery_notices())

    def test_corrupt_metadata_without_backup_is_quarantined(self):
        store = NavDatabaseStore(self.store_dir)
        store.root_dir.mkdir(parents=True, exist_ok=True)
        store.metadata_path.write_text("not-json", encoding="utf-8")

        self.assertEqual(store.list_databases(), [])
        self.assertTrue(list(store.root_dir.glob("nav_databases.json.corrupt-*")))

    def test_cancelled_import_leaves_no_database_or_metadata_commit(self):
        store = NavDatabaseStore(self.store_dir)
        cancelled = False

        def progress(value, _text):
            nonlocal cancelled
            if value >= 10:
                cancelled = True

        with self.assertRaises(InterruptedError):
            store.import_database(
                self.db_path,
                progress_callback=progress,
                cancel_check=lambda: cancelled,
            )

        self.assertEqual(store.list_databases(), [])
        self.assertFalse(list(store.database_dir.glob("*.sqlite")))
        self.assertFalse(list(store.database_dir.glob("*.part")))

    def _create_nav_database(self, db_path: Path) -> None:
        conn = sqlite3.connect(db_path)
        conn.execute(
            """
            CREATE TABLE airport (
                airport_id INTEGER PRIMARY KEY,
                identifier TEXT NOT NULL,
                latitude REAL NOT NULL,
                longitude REAL NOT NULL,
                elevation REAL,
                magnetic_variation REAL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE runway (
                runway_id INTEGER PRIMARY KEY,
                airport_id INTEGER NOT NULL,
                identifier TEXT NOT NULL,
                length REAL,
                bearing REAL NOT NULL,
                elevation REAL,
                latitude REAL NOT NULL,
                longitude REAL NOT NULL,
                width REAL,
                threshold_displacement_distance REAL
            )
            """
        )
        conn.execute("INSERT INTO airport VALUES (1, 'ZAAA', 30.0, 120.0, 100, 0.0)")
        conn.execute("INSERT INTO airport VALUES (2, 'ZBBB', 30.1, 120.1, 100, 0.0)")
        conn.execute("INSERT INTO runway VALUES (1, 1, 'RW09', 3000, 90, 100, 30.0, 120.0, 45, 0)")
        conn.execute("INSERT INTO runway VALUES (2, 1, 'RW27', 3000, 270, 100, 30.0, 120.03, 45, 0)")
        conn.execute("INSERT INTO runway VALUES (3, 2, 'RW09', 3000, 90, 100, 30.1, 120.1, 45, 0)")
        conn.execute("INSERT INTO runway VALUES (4, 2, 'RW27', 3000, 270, 100, 30.1, 120.13, 45, 0)")
        conn.commit()
        conn.close()


if __name__ == "__main__":
    unittest.main()
