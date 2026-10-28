import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from dataclasses import asdict, replace
from contextlib import closing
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

    def test_changed_source_updates_registered_id_and_keeps_independent_recovery_record(self):
        store = NavDatabaseStore(self.store_dir)
        first = store.import_database(self.db_path)
        old_bytes = first.path.read_bytes()
        self._set_elevation(self.db_path, 999)

        updated = store.import_database(self.db_path)

        self.assertEqual(updated.database_id, first.database_id)
        self.assertNotEqual(updated.path, first.path)
        self.assertEqual(self._elevation(updated.path), 999)
        self.assertEqual(first.path.read_bytes(), old_bytes)
        self.assertEqual(len(store.list_databases()), 1)
        self.assertEqual(store.active_database(), updated)
        backups = list(store.backup_dir.glob("*.json"))
        self.assertEqual(len(backups), 1)
        backup = json.loads(backups[0].read_text(encoding="utf-8"))
        self.assertEqual(backup["records"][0]["database"], asdict(first))
        self.assertEqual(
            backup["records"][0]["sha256"], nav_store_module._file_sha256(first.path),
        )
        self.assertEqual(backup["metadata_before"]["databases"], [asdict(first)])
        # Normal metadata writes overwrite .bak, but not the recovery record.
        store.set_active(updated.database_id)
        store.set_active(updated.database_id)
        self.assertEqual(json.loads(backups[0].read_text(encoding="utf-8")), backup)
        self.assertIn(str(backups[0]), store.last_import_message)
        self.assertEqual(
            set(json.loads(store.metadata_path.read_text(encoding="utf-8"))["databases"][0]),
            set(asdict(first)),
        )

    def test_same_content_from_different_source_reuses_existing_record(self):
        store = NavDatabaseStore(self.store_dir)
        first = store.import_database(self.db_path)
        duplicate = self.work_dir / "same-copy.sqlite"
        shutil.copy2(self.db_path, duplicate)

        second = store.import_database(duplicate)

        self.assertEqual(second.database_id, first.database_id)
        self.assertEqual(second.path, first.path)
        self.assertEqual(len(store.list_databases()), 1)

    def test_same_size_and_timestamp_do_not_hide_changed_content(self):
        store = NavDatabaseStore(self.store_dir)
        first = store.import_database(self.db_path)
        before = self.db_path.stat()
        self.assertTrue(nav_store_module._same_file_content(self.db_path, first.path))
        self._set_elevation(self.db_path, 999)
        os.utime(self.db_path, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(self.db_path.stat().st_size, before.st_size)

        updated = store.import_database(self.db_path)

        self.assertEqual(self._elevation(updated.path), 999)
        self.assertEqual(self._elevation(first.path), 100)
        self.assertNotEqual(updated.path, first.path)

    def test_source_change_during_copy_rejects_update_even_when_metadata_is_preserved(self):
        store = NavDatabaseStore(self.store_dir)
        first = store.import_database(self.db_path)
        real_copy = nav_store_module._copy_file_with_progress
        original_stat = self.db_path.stat()

        def changing_copy(source, target, **kwargs):
            real_copy(source, target, **kwargs)
            self._set_elevation(source, 999)
            os.utime(source, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))

        with patch.object(nav_store_module, "_copy_file_with_progress", side_effect=changing_copy):
            with self.assertRaisesRegex(OSError, "源文件"):
                store.import_database(self.db_path)

        self.assertEqual(store.active_database(), first)
        self.assertEqual(list(store.database_dir.iterdir()), [first.path])

    def test_validation_uses_staged_file_and_failure_preserves_old_database(self):
        store = NavDatabaseStore(self.store_dir)
        first = store.import_database(self.db_path)
        self._set_elevation(self.db_path, 999)
        validated = []

        def reject_staged(path):
            validated.append(path)
            raise ValueError("invalid staged navigation data")

        with patch.object(nav_store_module, "_validate_nav_database", side_effect=reject_staged):
            with self.assertRaises(ValueError):
                store.import_database(self.db_path)

        self.assertNotEqual(validated, [self.db_path])
        self.assertEqual(validated[0].suffix, ".sqlite")
        self.assertEqual(store.active_database(), first)
        self.assertEqual(list(store.database_dir.iterdir()), [first.path])

    def test_cancellation_before_commit_preserves_registered_version(self):
        store = NavDatabaseStore(self.store_dir)
        first = store.import_database(self.db_path)
        self._set_elevation(self.db_path, 999)
        cancelled = False

        def progress(value, _text):
            nonlocal cancelled
            if value == 95:
                cancelled = True

        with self.assertRaises(InterruptedError):
            store.import_database(
                self.db_path, progress_callback=progress, cancel_check=lambda: cancelled,
            )

        self.assertEqual(store.active_database(), first)
        self.assertEqual(list(store.database_dir.iterdir()), [first.path])

    def test_metadata_failure_before_commit_preserves_registered_version(self):
        store = NavDatabaseStore(self.store_dir)
        first = store.import_database(self.db_path)
        self._set_elevation(self.db_path, 999)
        with patch.object(store, "_write_metadata", side_effect=OSError("metadata blocked")):
            with self.assertRaisesRegex(OSError, "metadata blocked"):
                store.import_database(self.db_path)
        self.assertEqual(store.active_database(), first)
        self.assertEqual(list(store.database_dir.iterdir()), [first.path])

    def test_metadata_error_after_replace_restores_old_pointer_without_deleting_old_data(self):
        store = NavDatabaseStore(self.store_dir)
        first = store.import_database(self.db_path)
        self._set_elevation(self.db_path, 999)
        real_write = store._write_metadata

        def commit_then_fail(records):
            real_write(records)
            raise OSError("post-commit failure")

        with patch.object(store, "_write_metadata", side_effect=commit_then_fail):
            with self.assertRaisesRegex(OSError, "post-commit failure"):
                store.import_database(self.db_path)

        self.assertEqual(store.active_database(), first)
        self.assertEqual(first.path.is_file(), True)
        self.assertEqual(list(store.database_dir.iterdir()), [first.path])

    def test_failed_metadata_recovery_keeps_both_versions_and_reports_backup(self):
        store = NavDatabaseStore(self.store_dir)
        first = store.import_database(self.db_path)
        self._set_elevation(self.db_path, 999)
        real_write = store._write_metadata
        real_atomic_write = nav_store_module.atomic_write_json

        def commit_then_fail(records):
            real_write(records)
            raise OSError("post-commit failure")

        def fail_only_recovery(path, payload, **kwargs):
            if path == store.metadata_path and kwargs.get("preserve_backup") is False:
                raise OSError("cannot restore metadata")
            return real_atomic_write(path, payload, **kwargs)

        with (
            patch.object(store, "_write_metadata", side_effect=commit_then_fail),
            patch.object(nav_store_module, "atomic_write_json", side_effect=fail_only_recovery),
            self.assertRaisesRegex(OSError, "自动恢复失败") as caught,
        ):
            store.import_database(self.db_path)

        current = store.active_database()
        self.assertNotEqual(current.path, first.path)
        self.assertEqual(self._elevation(current.path), 999)
        self.assertEqual(self._elevation(first.path), 100)
        backup = next(store.backup_dir.glob("*.json"))
        self.assertIn(str(backup), str(caught.exception))
        self.assertEqual(len(list(store.database_dir.glob("*.sqlite"))), 2)

    def test_recovery_manifest_failure_stops_update(self):
        store = NavDatabaseStore(self.store_dir)
        first = store.import_database(self.db_path)
        self._set_elevation(self.db_path, 999)
        real_write = nav_store_module.atomic_write_json

        def deny_backup(path, payload, **kwargs):
            if path.parent == store.backup_dir:
                raise OSError("backup directory blocked")
            return real_write(path, payload, **kwargs)

        with patch.object(nav_store_module, "atomic_write_json", side_effect=deny_backup):
            with self.assertRaisesRegex(OSError, "backup directory blocked"):
                store.import_database(self.db_path)
        self.assertEqual(store.active_database(), first)
        self.assertEqual(list(store.database_dir.iterdir()), [first.path])

    def test_same_source_precedes_identical_content_in_an_unrelated_library(self):
        store = NavDatabaseStore(self.store_dir)
        first = store.import_database(self.db_path)
        other_source = self.work_dir / "unrelated.sqlite"
        shutil.copy2(self.db_path, other_source)
        self._set_elevation(other_source, 999)
        unrelated = store.import_database(other_source)
        self._set_elevation(self.db_path, 999)

        updated = store.import_database(self.db_path)

        self.assertEqual(updated.database_id, first.database_id)
        self.assertNotEqual(updated.path, unrelated.path)
        records = {record.database_id: record for record in store.list_databases()}
        self.assertEqual(len(records), 2)
        self.assertEqual(records[unrelated.database_id].path, unrelated.path)
        self.assertEqual(self._elevation(records[unrelated.database_id].path), 999)

    def test_legacy_duplicate_source_records_are_archived_without_becoming_fallbacks(self):
        store = NavDatabaseStore(self.store_dir)
        first = store.import_database(self.db_path)
        duplicate_path = store.database_dir / "historical-duplicate.sqlite"
        shutil.copy2(first.path, duplicate_path)
        duplicate = replace(
            first, database_id="historical-duplicate", internal_path=str(duplicate_path),
            imported_at="2099-01-01T00:00:00+00:00", active=False,
        )
        store._write_metadata([first, duplicate])
        self._set_elevation(self.db_path, 999)

        updated = store.import_database(self.db_path)

        self.assertEqual(updated.database_id, first.database_id)
        self.assertEqual(store.list_databases(), [updated])
        self.assertTrue(first.path.is_file())
        self.assertTrue(duplicate_path.is_file())
        backup = json.loads(next(store.backup_dir.glob("*.json")).read_text(encoding="utf-8"))
        self.assertEqual(
            {item["database"]["database_id"] for item in backup["records"]},
            {first.database_id, duplicate.database_id},
        )

    def test_finished_progress_callback_failure_does_not_remove_committed_data(self):
        store = NavDatabaseStore(self.store_dir)

        def progress(value, _text):
            if value == 100:
                raise RuntimeError("UI callback failed")

        imported = store.import_database(self.db_path, progress_callback=progress)

        self.assertEqual(store.active_database(), imported)
        self.assertTrue(imported.path.is_file())
        self.assertTrue(store.pop_recovery_notices())

    def test_hash_comparison_does_not_swallow_cancellation(self):
        with self.assertRaises(InterruptedError):
            nav_store_module._same_file_content(
                self.db_path, self.db_path, cancel_check=lambda: True,
            )

    def test_delete_database_retains_internal_copy_and_activates_remaining_database(self):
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
        self.assertTrue(second.path.exists())
        self.assertEqual(len(store.list_databases()), 1)
        self.assertEqual(store.active_database().database_id, first.database_id)
        self.assertIn("保留在原路径", store.last_delete_message)
        manifest = json.loads(next(store.backup_dir.glob("*-remove-*.json")).read_text(encoding="utf-8"))
        self.assertEqual(manifest["operation"], "remove_registration")
        self.assertEqual(manifest["records"][0]["database"], asdict(second))
        self.assertEqual(
            manifest["records"][0]["sha256"], hashlib.sha256(second.path.read_bytes()).hexdigest(),
        )
        self.assertEqual(
            [record["database_id"] for record in manifest["metadata_before"]["databases"]],
            [first.database_id, second.database_id],
        )

    def test_delete_manifest_failure_leaves_registration_and_both_files_unchanged(self):
        store = NavDatabaseStore(self.store_dir)
        imported = store.import_database(self.db_path)
        metadata_before = store.metadata_path.read_bytes()
        original_bytes = self.db_path.read_bytes()
        real_write = nav_store_module.atomic_write_json

        def fail_manifest(path, payload, **kwargs):
            if path.parent == store.backup_dir:
                raise OSError("manifest blocked")
            return real_write(path, payload, **kwargs)

        with (
            patch.object(nav_store_module, "atomic_write_json", side_effect=fail_manifest),
            self.assertRaisesRegex(OSError, "manifest blocked"),
        ):
            store.delete_database(imported.database_id)

        self.assertEqual(store.metadata_path.read_bytes(), metadata_before)
        self.assertEqual(imported.path.read_bytes(), original_bytes)
        self.assertEqual(self.db_path.read_bytes(), original_bytes)
        self.assertEqual(store.last_delete_message, "")

    def test_delete_metadata_failure_before_commit_preserves_registration_and_files(self):
        store = NavDatabaseStore(self.store_dir)
        imported = store.import_database(self.db_path)
        original_digest = hashlib.sha256(self.db_path.read_bytes()).hexdigest()
        metadata_before = store.metadata_path.read_bytes()
        with (
            patch.object(store, "_write_metadata", side_effect=OSError("metadata blocked")),
            self.assertRaisesRegex(OSError, "原登记已保留或恢复"),
        ):
            store.delete_database(imported.database_id)

        self.assertEqual(store.metadata_path.read_bytes(), metadata_before)
        self.assertEqual(store.active_database(), imported)
        self.assertEqual(hashlib.sha256(self.db_path.read_bytes()).hexdigest(), original_digest)
        self.assertEqual(hashlib.sha256(imported.path.read_bytes()).hexdigest(), original_digest)

    def test_delete_post_commit_failure_restores_exact_previous_metadata_without_changing_backup(self):
        store = NavDatabaseStore(self.store_dir)
        imported = store.import_database(self.db_path)
        payload = json.loads(store.metadata_path.read_text(encoding="utf-8"))
        payload["future_setting"] = {"retain": True}
        store.metadata_path.write_text(json.dumps(payload), encoding="utf-8")
        real_write = store._write_metadata

        def commit_then_fail(records):
            real_write(records)
            raise OSError("post-commit failure")

        with (
            patch.object(store, "_write_metadata", side_effect=commit_then_fail),
            self.assertRaisesRegex(OSError, "原登记已保留或恢复"),
        ):
            store.delete_database(imported.database_id)

        self.assertEqual(json.loads(store.metadata_path.read_text(encoding="utf-8")), payload)
        backup = store.metadata_path.with_name("nav_databases.json.bak")
        self.assertEqual(json.loads(backup.read_text(encoding="utf-8")), payload)
        self.assertTrue(imported.path.is_file())
        manifest = json.loads(next(store.backup_dir.glob("*-remove-*.json")).read_text(encoding="utf-8"))
        self.assertEqual(manifest["metadata_before"], payload)

    def test_delete_failed_automatic_restore_reports_all_paths_and_keeps_data(self):
        store = NavDatabaseStore(self.store_dir)
        imported = store.import_database(self.db_path)
        original_digest = hashlib.sha256(self.db_path.read_bytes()).hexdigest()
        real_write_metadata = store._write_metadata
        real_atomic_write = nav_store_module.atomic_write_json

        def commit_then_fail(records):
            real_write_metadata(records)
            raise OSError("post-commit failure")

        def fail_only_recovery(path, payload, **kwargs):
            if path == store.metadata_path and kwargs.get("preserve_backup") is False:
                raise OSError("restore blocked")
            return real_atomic_write(path, payload, **kwargs)

        with (
            patch.object(store, "_write_metadata", side_effect=commit_then_fail),
            patch.object(nav_store_module, "atomic_write_json", side_effect=fail_only_recovery),
            self.assertRaisesRegex(OSError, "自动恢复失败") as caught,
        ):
            store.delete_database(imported.database_id)

        manifest_path = next(store.backup_dir.glob("*-remove-*.json"))
        for path in (manifest_path, imported.path, store.metadata_path):
            self.assertIn(str(path.resolve()), str(caught.exception))
        self.assertEqual(hashlib.sha256(imported.path.read_bytes()).hexdigest(), original_digest)
        self.assertEqual(hashlib.sha256(self.db_path.read_bytes()).hexdigest(), original_digest)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        real_atomic_write(store.metadata_path, manifest["metadata_before"], preserve_backup=False)
        self.assertEqual(store.active_database(), imported)

    def test_delete_keeps_internal_copy_for_json_backup_recovery(self):
        store = NavDatabaseStore(self.store_dir)
        imported = store.import_database(self.db_path)
        original_digest = hashlib.sha256(self.db_path.read_bytes()).hexdigest()

        store.delete_database(imported.database_id)
        self.assertEqual(store.list_databases(), [])
        store.metadata_path.write_text("{broken", encoding="utf-8")
        self.assertEqual(store.list_databases(), [imported])
        self.assertEqual(hashlib.sha256(imported.path.read_bytes()).hexdigest(), original_digest)
        self.assertEqual(hashlib.sha256(self.db_path.read_bytes()).hexdigest(), original_digest)

    def test_delete_already_missing_file_removes_registration_without_claiming_recovery(self):
        store = NavDatabaseStore(self.store_dir)
        imported = store.import_database(self.db_path)
        imported.path.unlink()

        self.assertEqual(store.delete_database(imported.database_id), imported)

        self.assertEqual(store.list_databases(), [])
        self.assertIn("不能恢复该文件", store.last_delete_message)
        manifest = json.loads(next(store.backup_dir.glob("*-remove-*.json")).read_text(encoding="utf-8"))
        self.assertFalse(manifest["records"][0]["file_available"])
        self.assertEqual(manifest["records"][0]["file_status"], "missing")

    def test_delete_selects_next_available_library_and_does_not_mark_missing_library_active(self):
        store = NavDatabaseStore(self.store_dir)
        imported = store.import_database(self.db_path)
        missing = replace(imported, database_id="missing", internal_path=str(self.work_dir / "missing.sqlite"))
        available = replace(imported, database_id="available", active=False)
        selected = replace(imported, database_id="selected", active=True)
        store._write_metadata([missing, available, selected])

        store.delete_database(selected.database_id)

        records = store.list_databases()
        self.assertFalse(records[0].active)
        self.assertTrue(records[1].active)
        self.assertEqual(store.active_database().database_id, available.database_id)

    def test_delete_leaves_no_active_library_when_all_remaining_files_are_missing(self):
        store = NavDatabaseStore(self.store_dir)
        imported = store.import_database(self.db_path)
        missing = replace(imported, database_id="missing", internal_path=str(self.work_dir / "missing.sqlite"))
        store._write_metadata([missing, imported])

        store.delete_database(imported.database_id)

        self.assertIsNone(store.active_database())
        self.assertFalse(store.list_databases()[0].active)

    def test_delete_backup_preserves_missing_primary_registration_without_switching_libraries(self):
        store = NavDatabaseStore(self.store_dir)
        imported = store.import_database(self.db_path)
        missing_primary = replace(
            imported, database_id="missing-primary", internal_path=str(self.work_dir / "missing.sqlite"),
        )
        available_backup = replace(imported, database_id="available-backup", active=False)
        removed_backup = replace(imported, database_id="removed-backup", active=False)
        store._write_metadata([missing_primary, available_backup, removed_backup])

        store.delete_database(removed_backup.database_id)

        self.assertEqual(store.list_databases(), [missing_primary, available_backup])
        self.assertIsNone(store.active_database())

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

    def test_default_store_requires_manual_import_of_legacy_appdata_database(self):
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
            self.assertIsNone(store.active_database())
            self.assertEqual(store.list_databases(), [])
            self.assertFalse(store.database_dir.exists())
            self.assertTrue(legacy_database_path.is_file())
            imported = store.import_database(legacy_database_path)
            self.assertEqual(store.active_database(), imported)
            self.assertNotEqual(imported.path, legacy_database_path)
            self.assertEqual(NavDatabaseStore().active_database(), imported)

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

    @staticmethod
    def _set_elevation(path, elevation):
        with closing(sqlite3.connect(path)) as connection:
            with connection:
                connection.execute("UPDATE airport SET elevation = ?", (elevation,))
                connection.execute("UPDATE runway SET elevation = ?", (elevation,))

    @staticmethod
    def _elevation(path):
        with closing(sqlite3.connect(path)) as connection:
            return connection.execute("SELECT elevation FROM airport LIMIT 1").fetchone()[0]


if __name__ == "__main__":
    unittest.main()
