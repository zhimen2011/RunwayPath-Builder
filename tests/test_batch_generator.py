import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.services.batch_generator import (
    _length_label,
    generate_airport_runway_path_areas,
    generate_selected_runway_path_areas,
)
from runway_path_builder.services.runway_path_area import PathAreaParameters


CSV_SAMPLE = """Airports
-------------------------
Ident,RevCode,MagNorth,Latitude,Longitude,MagVar,Elevation,SpeedLimitCoded,SpeedLimit,SpeedLimitAltitude,TransAltitude,ProceduresExist,RunwaysExist,GatesExist,ICAO,MaxRunwayLength,SIDs,STARs,Approaches,EOSIDs
ZABC,B,M,N30-00-00.00,E120-00-00.00,E00.0,100,Y,250,10000,9800,Y,Y,N,,9843,Y,Y,Y,N

Runways
-------------------------
Airport,Ident,RevCode,BiDir,VFR,TrueNorth,MagBearing,Length,Latitude,Longitude,ThrDisp,Elevation,ILS Navaid,ILS Cat,ILS LBearing
ZABC,RW09,B, , ,M,90.00,9843,N30-00-00.00,E120-00-00.00, ,100,    ,,
ZABC,RW27,B, , ,M,270.00,9843,N30-00-00.00,E120-01-48.00, ,100,    ,,
"""


class BatchGeneratorTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.work_dir = Path(self.temp_dir.name)
        self.db_path = self.work_dir / "nav.sqlite"
        self.csv_path = self.work_dir / "nav.csv"
        self.output_dir = self.work_dir / "output"
        self.csv_path.write_text(CSV_SAMPLE, encoding="utf-8")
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
        conn.execute("INSERT INTO airport VALUES (1, 'ZABC', 30.0, 120.0, 100, 0.0)")
        conn.execute("INSERT INTO runway VALUES (1, 1, 'RW09', 3000, 90.0, 100, 30.0, 120.0, 45, 0)")
        conn.execute("INSERT INTO runway VALUES (2, 1, 'RW27', 3000, 270.0, 100, 30.0, 120.03, 45, 0)")
        conn.execute("INSERT INTO runway VALUES (3, 1, 'RW18', 2800, 180.0, 100, 30.02, 120.02, 45, 0)")
        conn.commit()
        conn.close()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_generates_paired_runways_and_skips_missing_der(self):
        result = generate_airport_runway_path_areas(
            self.db_path,
            "ZABC",
            self.output_dir,
            PathAreaParameters(length_m=1_000.0, step_m=500.0),
        )

        self.assertEqual(result.airport_icao, "ZABC")
        self.assertEqual(result.output_dir, self.output_dir / "ZABC")
        self.assertEqual([item.runway_id for item in result.generated], ["09", "27"])
        self.assertEqual([item.runway_id for item in result.skipped], ["18"])
        self.assertTrue(all(item.output_path and item.output_path.parent == result.output_dir for item in result.generated))
        self.assertTrue(all(item.output_path and item.output_path.exists() for item in result.generated))
        self.assertIsNotNone(result.combined_output_path)
        self.assertEqual(result.combined_output_path.parent, result.output_dir)
        self.assertTrue(result.combined_output_path.exists())
        self.assertIn("缺少相反跑道", result.skipped[0].error)

    def test_length_label_treats_near_integer_kilometers_as_km(self):
        self.assertEqual(_length_label(3000.0), "3km")
        self.assertEqual(_length_label(3000.0 + 1e-9), "3km")

    def test_combined_kml_contains_runway_folders(self):
        result = generate_airport_runway_path_areas(
            self.db_path,
            "ZABC",
            self.output_dir,
            PathAreaParameters(length_m=1_000.0, step_m=500.0),
        )

        combined_text = result.combined_output_path.read_text(encoding="utf-8")

        self.assertIn("<Folder><name>RWY 09</name>", combined_text)
        self.assertIn("<Folder><name>RWY 27</name>", combined_text)
        self.assertNotIn("<Folder><name>RWY 18</name>", combined_text)

    def test_reuses_existing_airport_output_dir_without_duplicate_folder(self):
        airport_output_dir = self.output_dir / "ZABC"

        result = generate_airport_runway_path_areas(
            self.db_path,
            "ZABC",
            airport_output_dir,
            PathAreaParameters(length_m=1_000.0, step_m=500.0),
        )

        self.assertEqual(result.output_dir, airport_output_dir)
        self.assertFalse((airport_output_dir / "ZABC").exists())
        self.assertTrue(all(item.output_path and item.output_path.parent == airport_output_dir for item in result.generated))

    def test_generates_from_csv_navigation_database(self):
        result = generate_airport_runway_path_areas(
            self.csv_path,
            "ZABC",
            self.output_dir,
            PathAreaParameters(length_m=1_000.0, step_m=500.0),
        )

        self.assertEqual([item.runway_id for item in result.generated], ["09", "27"])
        self.assertTrue(result.combined_output_path and result.combined_output_path.exists())

    def test_generates_offset_departure_area_for_configured_runway(self):
        result = generate_airport_runway_path_areas(
            self.db_path,
            "ZABC",
            self.output_dir,
            PathAreaParameters(length_m=1_000.0, step_m=500.0),
            offset_magnetic_bearings={"9": 100.0},
        )

        runway_9 = next(item for item in result.generated if item.runway_id == "09")
        runway_27 = next(item for item in result.generated if item.runway_id == "27")

        self.assertTrue(runway_9.area.uses_offset_bearing)
        self.assertAlmostEqual(runway_9.area.offset_magnetic_bearing_deg, 100.0)
        self.assertAlmostEqual(runway_9.area.bearing_deg, 100.0)
        self.assertFalse(runway_27.area.uses_offset_bearing)
        self.assertIn("Offset 100.000M", runway_9.output_path.read_text(encoding="utf-8"))

    def test_generates_clearway_departure_area_for_configured_runway(self):
        result = generate_airport_runway_path_areas(
            self.db_path,
            "ZABC",
            self.output_dir,
            PathAreaParameters(length_m=1_000.0, step_m=500.0),
            clearway_lengths_m={"9": 300.0},
        )

        runway_9 = next(item for item in result.generated if item.runway_id == "09")
        runway_27 = next(item for item in result.generated if item.runway_id == "27")

        self.assertAlmostEqual(runway_9.area.clearway_length_m, 300.0)
        self.assertAlmostEqual(runway_27.area.clearway_length_m, 0.0)
        self.assertIn("Clearway 300m", runway_9.output_path.read_text(encoding="utf-8"))

    def test_generates_only_selected_runways_as_combined_kml(self):
        result = generate_selected_runway_path_areas(
            self.db_path,
            "ZABC",
            ["09"],
            self.output_dir,
            PathAreaParameters(length_m=1_000.0, step_m=500.0),
            include_individual=False,
            include_combined=True,
        )

        self.assertEqual([item.runway_id for item in result.generated], ["09"])
        self.assertIsNone(result.generated[0].output_path)
        self.assertTrue(result.combined_output_path and result.combined_output_path.exists())
        combined_text = result.combined_output_path.read_text(encoding="utf-8")
        self.assertIn("<Folder><name>RWY 09</name>", combined_text)
        self.assertNotIn("<Folder><name>RWY 27</name>", combined_text)

    def test_generates_selected_single_runway_kml(self):
        result = generate_selected_runway_path_areas(
            self.db_path,
            "ZABC",
            ["27"],
            self.output_dir,
            PathAreaParameters(length_m=1_000.0, step_m=500.0),
            include_individual=True,
            include_combined=False,
        )

        self.assertEqual([item.runway_id for item in result.generated], ["27"])
        self.assertTrue(result.generated[0].output_path and result.generated[0].output_path.exists())
        self.assertIsNone(result.combined_output_path)


if __name__ == "__main__":
    unittest.main()
