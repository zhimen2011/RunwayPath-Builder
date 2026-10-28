import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from dataclasses import asdict
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.parsers.eosid_kml_parser import GEOMETRY_MODE_KML_BOUNDARY
from runway_path_builder.storage.eosid_route_store import EosidRouteStore
import runway_path_builder.storage.eosid_route_store as eosid_store_module


class EosidRouteStoreTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.work_dir = Path(self.temp_dir.name)
        self.db_path = self.work_dir / "nav.sqlite"
        self.store_dir = self.work_dir / "store"
        self.kml_path = self.work_dir / "route.kml"
        self._create_nav_database()
        self.kml_path.write_text(
            """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <name>TEST-EOSID</name>
    <Placemark>
      <LineString><coordinates>0.010000,0.000000,0 0.020000,0.000000,0</coordinates></LineString>
    </Placemark>
  </Document>
</kml>
""",
            encoding="utf-8",
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_import_route_copies_kml_and_prepends_der(self):
        store = EosidRouteStore(self.store_dir)

        imported = store.import_route(
            self.kml_path,
            "ZABC",
            "09",
            "EOSID-1",
            self.db_path,
        )

        self.assertTrue(imported.path.exists())
        self.assertNotEqual(imported.path, self.kml_path)
        self.assertEqual(imported.airport_icao, "ZABC")
        self.assertEqual(imported.runway_id, "09")
        self.assertEqual(imported.der_runway_id, "27")
        self.assertEqual(imported.der_connection_mode, "prepended_der")
        self.assertAlmostEqual(imported.geo_points[0].lat, 0.0)
        self.assertAlmostEqual(imported.geo_points[0].lon, 0.0)
        self.assertFalse(imported.has_kml_boundary)
        self.assertEqual(len(store.list_routes()), 1)

    def test_import_route_stores_kml_protection_boundaries(self):
        boundary_kml_path = self.work_dir / "boundary_route.kml"
        boundary_kml_path.write_text(
            """<?xml version="1.00" encoding="UTF-8"?>
<kml xmlns="http://earth.google.com/kml/2.0">
  <Document>
    <name>TEST-BOUNDARY</name>
    <Placemark>
      <description>Weight = 79015 Temperature = 0</description>
      <LineString><coordinates>0.000000,0.000000,0 0.020000,0.000000,0</coordinates></LineString>
    </Placemark>
    <Placemark>
      <description>Left Splay</description>
      <LineString><coordinates>0.000000,0.002000,0 0.020000,0.002000,0</coordinates></LineString>
    </Placemark>
    <Placemark>
      <description>Right Splay</description>
      <LineString><coordinates>0.000000,-0.002000,0 0.020000,-0.002000,0</coordinates></LineString>
    </Placemark>
  </Document>
</kml>
""",
            encoding="utf-8",
        )
        store = EosidRouteStore(self.store_dir)

        imported = store.import_route(
            boundary_kml_path,
            "ZABC",
            "09",
            "EOSID-KML",
            self.db_path,
        )
        reloaded = store.list_routes()[0]

        self.assertEqual(imported.geometry_mode, GEOMETRY_MODE_KML_BOUNDARY)
        self.assertTrue(imported.has_kml_boundary)
        self.assertTrue(reloaded.has_kml_boundary)
        self.assertEqual(len(reloaded.left_boundary_points), 2)
        self.assertEqual(len(reloaded.right_boundary_points), 2)
        self.assertIn("KML", reloaded.import_note)

    def test_import_metadata_failure_before_commit_discards_only_unreferenced_candidate(self):
        store = EosidRouteStore(self.store_dir)
        first = store.import_route(self.kml_path, "ZABC", "09", "EOSID-1", self.db_path)
        original_digest = hashlib.sha256(self.kml_path.read_bytes()).hexdigest()
        with (
            patch.object(store, "_write_metadata", side_effect=OSError("metadata blocked")),
            self.assertRaisesRegex(OSError, "metadata blocked"),
        ):
            store.import_route(self.kml_path, "ZABC", "09", "EOSID-2", self.db_path)

        self.assertEqual(store.list_routes(), [first])
        self.assertEqual(list(store.route_dir.glob("*.kml")), [first.path])
        self.assertEqual(hashlib.sha256(first.path.read_bytes()).hexdigest(), original_digest)
        self.assertEqual(hashlib.sha256(self.kml_path.read_bytes()).hexdigest(), original_digest)

    def test_import_post_commit_failure_keeps_registered_candidate_and_reports_path(self):
        store = EosidRouteStore(self.store_dir)
        first = store.import_route(self.kml_path, "ZABC", "09", "EOSID-1", self.db_path)
        original_digest = hashlib.sha256(self.kml_path.read_bytes()).hexdigest()
        real_write = store._write_metadata

        def commit_then_fail(records):
            real_write(records)
            raise OSError("post-commit failure")

        with (
            patch.object(store, "_write_metadata", side_effect=commit_then_fail),
            self.assertRaisesRegex(OSError, "已保留") as caught,
        ):
            store.import_route(self.kml_path, "ZABC", "09", "EOSID-2", self.db_path)

        records = store.list_routes()
        self.assertEqual(records[0], first)
        self.assertEqual(len(records), 2)
        self.assertEqual(records[1].route_name, "EOSID-2")
        self.assertIn(str(records[1].path.resolve()), str(caught.exception))
        self.assertIn(str(store.metadata_path.resolve()), str(caught.exception))
        for record in records:
            self.assertEqual(hashlib.sha256(record.path.read_bytes()).hexdigest(), original_digest)
        self.assertEqual(hashlib.sha256(self.kml_path.read_bytes()).hexdigest(), original_digest)

    def test_import_failure_keeps_candidate_referenced_only_by_metadata_backup(self):
        store = EosidRouteStore(self.store_dir)
        first = store.import_route(self.kml_path, "ZABC", "09", "EOSID-1", self.db_path)
        real_write = store._write_metadata

        def commit_then_remove_then_fail(records):
            real_write(records)
            real_write([first])
            raise OSError("post-backup failure")

        with (
            patch.object(store, "_write_metadata", side_effect=commit_then_remove_then_fail),
            self.assertRaisesRegex(OSError, "已保留"),
        ):
            store.import_route(self.kml_path, "ZABC", "09", "EOSID-2", self.db_path)

        self.assertEqual(store.list_routes(), [first])
        self.assertEqual(len(list(store.route_dir.glob("*.kml"))), 2)
        store.metadata_path.write_text("{broken", encoding="utf-8")
        restored = store.list_routes()
        self.assertEqual(len(restored), 2)
        self.assertTrue(all(route.path.is_file() for route in restored))

    def test_import_failure_keeps_candidate_when_backup_reference_cannot_be_read(self):
        store = EosidRouteStore(self.store_dir)
        first = store.import_route(self.kml_path, "ZABC", "09", "EOSID-1", self.db_path)
        backup_path = store.metadata_path.with_name("eosid_routes.json.bak")
        backup_path.write_text("{broken", encoding="utf-8")
        with (
            patch.object(store, "_write_metadata", side_effect=OSError("metadata blocked")),
            self.assertRaisesRegex(OSError, "已保留"),
        ):
            store.import_route(self.kml_path, "ZABC", "09", "EOSID-2", self.db_path)

        self.assertEqual(store.list_routes(), [first])
        self.assertEqual(len(list(store.route_dir.glob("*.kml"))), 2)
        self.assertEqual(backup_path.read_text(encoding="utf-8"), "{broken")

    def test_delete_route_removes_metadata_and_retains_copied_kml(self):
        store = EosidRouteStore(self.store_dir)
        imported = store.import_route(self.kml_path, "ZABC", "09", "EOSID-1", self.db_path)

        self.assertTrue(store.delete_route(imported.route_id))

        self.assertEqual(store.list_routes(), [])
        self.assertTrue(imported.path.exists())
        manifest = json.loads(next(store.backup_dir.glob("*-remove-*.json")).read_text(encoding="utf-8"))
        self.assertEqual(manifest["operation"], "remove_registration")
        self.assertEqual(manifest["records"][0]["route"], asdict(imported))
        self.assertEqual(manifest["metadata_before"]["routes"], [asdict(imported)])
        self.assertEqual(
            manifest["records"][0]["sha256"], hashlib.sha256(imported.path.read_bytes()).hexdigest(),
        )
        self.assertIn("保留在原路径", store.last_delete_message)

    def test_delete_manifest_failure_preserves_registration_and_files(self):
        store = EosidRouteStore(self.store_dir)
        imported = store.import_route(self.kml_path, "ZABC", "09", "EOSID-1", self.db_path)
        metadata_before = store.metadata_path.read_bytes()
        original_bytes = self.kml_path.read_bytes()
        real_write = eosid_store_module.atomic_write_json

        def fail_manifest(path, payload, **kwargs):
            if path.parent == store.backup_dir:
                raise OSError("manifest blocked")
            return real_write(path, payload, **kwargs)

        with (
            patch.object(eosid_store_module, "atomic_write_json", side_effect=fail_manifest),
            self.assertRaisesRegex(OSError, "manifest blocked"),
        ):
            store.delete_route(imported.route_id)

        self.assertEqual(store.metadata_path.read_bytes(), metadata_before)
        self.assertEqual(imported.path.read_bytes(), original_bytes)
        self.assertEqual(self.kml_path.read_bytes(), original_bytes)
        self.assertEqual(store.last_delete_message, "")

    def test_delete_metadata_failure_before_commit_preserves_registration_and_files(self):
        store = EosidRouteStore(self.store_dir)
        imported = store.import_route(self.kml_path, "ZABC", "09", "EOSID-1", self.db_path)
        original_digest = hashlib.sha256(self.kml_path.read_bytes()).hexdigest()
        with (
            patch.object(store, "_write_metadata", side_effect=OSError("metadata blocked")),
            self.assertRaisesRegex(OSError, "原登记已保留或恢复"),
        ):
            store.delete_route(imported.route_id)

        self.assertEqual(store.list_routes(), [imported])
        self.assertEqual(hashlib.sha256(imported.path.read_bytes()).hexdigest(), original_digest)
        self.assertEqual(hashlib.sha256(self.kml_path.read_bytes()).hexdigest(), original_digest)

    def test_delete_post_commit_failure_restores_exact_metadata_without_changing_backup(self):
        store = EosidRouteStore(self.store_dir)
        imported = store.import_route(self.kml_path, "ZABC", "09", "EOSID-1", self.db_path)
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
            store.delete_route(imported.route_id)

        self.assertEqual(json.loads(store.metadata_path.read_text(encoding="utf-8")), payload)
        backup = store.metadata_path.with_name("eosid_routes.json.bak")
        self.assertEqual(json.loads(backup.read_text(encoding="utf-8")), payload)
        self.assertTrue(imported.path.is_file())
        manifest = json.loads(next(store.backup_dir.glob("*-remove-*.json")).read_text(encoding="utf-8"))
        self.assertEqual(manifest["metadata_before"], payload)

    def test_delete_failed_automatic_restore_reports_paths_and_keeps_all_files(self):
        store = EosidRouteStore(self.store_dir)
        imported = store.import_route(self.kml_path, "ZABC", "09", "EOSID-1", self.db_path)
        original_digest = hashlib.sha256(self.kml_path.read_bytes()).hexdigest()
        real_write_metadata = store._write_metadata
        real_atomic_write = eosid_store_module.atomic_write_json

        def commit_then_fail(records):
            real_write_metadata(records)
            raise OSError("post-commit failure")

        def fail_only_recovery(path, payload, **kwargs):
            if path == store.metadata_path and kwargs.get("preserve_backup") is False:
                raise OSError("restore blocked")
            return real_atomic_write(path, payload, **kwargs)

        with (
            patch.object(store, "_write_metadata", side_effect=commit_then_fail),
            patch.object(eosid_store_module, "atomic_write_json", side_effect=fail_only_recovery),
            self.assertRaisesRegex(OSError, "自动恢复失败") as caught,
        ):
            store.delete_route(imported.route_id)

        manifest_path = next(store.backup_dir.glob("*-remove-*.json"))
        for path in (manifest_path, imported.path, store.metadata_path):
            self.assertIn(str(path.resolve()), str(caught.exception))
        self.assertEqual(hashlib.sha256(imported.path.read_bytes()).hexdigest(), original_digest)
        self.assertEqual(hashlib.sha256(self.kml_path.read_bytes()).hexdigest(), original_digest)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        real_atomic_write(store.metadata_path, manifest["metadata_before"], preserve_backup=False)
        self.assertEqual(store.list_routes(), [imported])

    def test_delete_keeps_kml_for_json_backup_recovery(self):
        store = EosidRouteStore(self.store_dir)
        imported = store.import_route(self.kml_path, "ZABC", "09", "EOSID-1", self.db_path)
        original_digest = hashlib.sha256(self.kml_path.read_bytes()).hexdigest()

        store.delete_route(imported.route_id)
        self.assertEqual(store.list_routes(), [])
        store.metadata_path.write_text("{broken", encoding="utf-8")
        self.assertEqual(store.list_routes(), [imported])
        self.assertEqual(hashlib.sha256(imported.path.read_bytes()).hexdigest(), original_digest)
        self.assertEqual(hashlib.sha256(self.kml_path.read_bytes()).hexdigest(), original_digest)

    def test_delete_missing_kml_records_unavailable_file_and_unknown_route_returns_false(self):
        store = EosidRouteStore(self.store_dir)
        imported = store.import_route(self.kml_path, "ZABC", "09", "EOSID-1", self.db_path)
        imported.path.unlink()

        self.assertTrue(store.delete_route(imported.route_id))

        self.assertEqual(store.list_routes(), [])
        self.assertIn("不能恢复该文件", store.last_delete_message)
        manifest = json.loads(next(store.backup_dir.glob("*-remove-*.json")).read_text(encoding="utf-8"))
        self.assertFalse(manifest["records"][0]["file_available"])
        self.assertEqual(manifest["records"][0]["file_status"], "missing")
        self.assertFalse(store.delete_route("unknown-route"))
        self.assertEqual(store.last_delete_message, "")

    def _create_nav_database(self) -> None:
        conn = sqlite3.connect(self.db_path)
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
        conn.execute("INSERT INTO airport VALUES (1, 'ZABC', 0, 0, 100, 0)")
        conn.execute("INSERT INTO runway VALUES (1, 1, 'RW09', 3000, 90, 100, 0, 0, 45, 0)")
        conn.execute("INSERT INTO runway VALUES (2, 1, 'RW27', 3000, 270, 100, 0, 0, 45, 0)")
        conn.commit()
        conn.close()


if __name__ == "__main__":
    unittest.main()
