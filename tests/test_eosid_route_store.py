import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.parsers.eosid_kml_parser import GEOMETRY_MODE_KML_BOUNDARY
from runway_path_builder.storage.eosid_route_store import EosidRouteStore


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

    def test_delete_route_removes_metadata_and_copied_kml(self):
        store = EosidRouteStore(self.store_dir)
        imported = store.import_route(self.kml_path, "ZABC", "09", "EOSID-1", self.db_path)

        self.assertTrue(store.delete_route(imported.route_id))

        self.assertEqual(store.list_routes(), [])
        self.assertFalse(imported.path.exists())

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
