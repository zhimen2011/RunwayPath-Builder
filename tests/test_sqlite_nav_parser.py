import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.parsers.sqlite_nav_parser import SQLiteNavParser
from runway_path_builder.services.geometry import destination_point, haversine_m


class SQLiteNavParserTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "nav.sqlite"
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
        conn.execute(
            """
            CREATE TABLE waypoint (
                waypoint_id INTEGER PRIMARY KEY,
                identifier TEXT NOT NULL,
                latitude REAL NOT NULL,
                longitude REAL NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE v_sid_legs (
                airport_identifier TEXT NOT NULL,
                route_identifier TEXT,
                fix_identifier TEXT,
                fix_id INTEGER
            )
            """
        )
        conn.execute(
            "INSERT INTO airport VALUES (1, 'ZGSZ', 22.6393, 113.8107, 13, -3.0)"
        )
        conn.execute(
            "INSERT INTO airport VALUES (2, 'ZABC', 30.0, 120.0, 100, 0.0)"
        )
        conn.execute(
            "INSERT INTO runway VALUES (1, 1, 'RW15', 3400, 156.0, 13, 22.6256, 113.8181, 45, 0)"
        )
        conn.execute(
            "INSERT INTO runway VALUES (2, 1, 'RW33', 3400, 336.0, 13, 22.6529, 113.8031, 45, 656)"
        )
        conn.execute(
            "INSERT INTO runway VALUES (3, 2, 'RW09', 3000, 90.0, 100, 30.0, 120.0, 45, 0)"
        )
        conn.execute(
            "INSERT INTO runway VALUES (4, 2, 'RW27', 3000, 270.0, 100, 30.0, 120.03, 45, 0)"
        )
        conn.commit()
        conn.close()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_get_runway_normalizes_rw_prefix(self):
        with SQLiteNavParser(self.db_path) as parser:
            runway = parser.get_runway("zgsz", "15")

        self.assertEqual(runway.airport_icao, "ZGSZ")
        self.assertEqual(runway.runway_id, "15")
        self.assertAlmostEqual(runway.latitude, 22.6256)
        self.assertAlmostEqual(runway.longitude, 113.8181)
        self.assertAlmostEqual(runway.bearing, 156.0)

    def test_missing_runway_reports_lookup_error(self):
        with SQLiteNavParser(self.db_path) as parser:
            with self.assertRaises(LookupError):
                parser.get_runway("ZGSZ", "34")

    def test_get_departure_runway_context_uses_opposite_runway_as_der(self):
        with SQLiteNavParser(self.db_path) as parser:
            context = parser.get_departure_runway_context("ZGSZ", "15")

        self.assertEqual(context.departure_runway.runway_id, "15")
        self.assertEqual(context.der_runway.runway_id, "33")
        self.assertAlmostEqual(context.departure_runway.bearing, 156.0)
        self.assertAlmostEqual(context.der_runway.latitude, 22.6529)
        self.assertAlmostEqual(context.der_runway.longitude, 113.8031)
        self.assertAlmostEqual(context.der_runway.threshold_displacement_m, 656 * 0.3048)

    def test_get_departure_runway_context_reads_exact_explicit_der_candidates(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute("INSERT INTO waypoint VALUES (10, 'DER15', 22.65, 113.80)")
        conn.execute("INSERT INTO waypoint VALUES (11, 'DERBY', 31.0, 121.0)")
        conn.execute("INSERT INTO waypoint VALUES (12, 'DER33', 32.0, 122.0)")
        conn.execute("INSERT INTO v_sid_legs VALUES ('ZGSZ', 'RW15', 'DER15', 10)")
        conn.execute("INSERT INTO v_sid_legs VALUES ('ZGSZ', 'RW15', 'DERBY', 11)")
        conn.execute("INSERT INTO v_sid_legs VALUES ('ZGSZ', 'RW33', 'DER33', 12)")
        conn.commit()
        conn.close()

        with SQLiteNavParser(self.db_path) as parser:
            context = parser.get_departure_runway_context("ZGSZ", "15")

        self.assertEqual(len(context.explicit_der_candidates), 1)
        candidate = context.explicit_der_candidates[0]
        self.assertEqual(candidate.airport_icao, "ZGSZ")
        self.assertEqual(candidate.runway_id, "15")
        self.assertEqual(candidate.identifier, "DER15")
        self.assertAlmostEqual(candidate.latitude, 22.65)
        self.assertAlmostEqual(candidate.longitude, 113.80)

    def test_get_departure_runway_context_ignores_explicit_der_without_displacement(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute("INSERT INTO waypoint VALUES (20, 'DER09', 30.0, 120.03)")
        conn.execute("INSERT INTO v_sid_legs VALUES ('ZABC', 'RW09', 'DER09', 20)")
        conn.commit()
        conn.close()

        with SQLiteNavParser(self.db_path) as parser:
            context = parser.get_departure_runway_context("ZABC", "09")

        self.assertEqual(context.explicit_der_candidates, ())

    def test_parser_reads_any_airport_present_in_database(self):
        with SQLiteNavParser(self.db_path) as parser:
            airport = parser.get_airport("zabc")
            runways = parser.get_runways("ZABC")
            context = parser.get_departure_runway_context("ZABC", "09")

        self.assertEqual(airport.icao, "ZABC")
        self.assertEqual([runway.runway_id for runway in runways], ["09", "27"])
        self.assertEqual(context.departure_runway.runway_id, "09")
        self.assertEqual(context.der_runway.runway_id, "27")
        self.assertAlmostEqual(context.departure_runway.bearing, 90.0)

    def test_list_airport_icaos_returns_available_airports(self):
        with SQLiteNavParser(self.db_path) as parser:
            airport_icaos = parser.list_airport_icaos()

        self.assertEqual(airport_icaos, ["ZABC", "ZGSZ"])

    def test_finds_only_airports_with_nearby_runway_ends(self):
        with SQLiteNavParser(self.db_path) as parser:
            airport_icaos = parser.find_airport_icaos_near_runway_ends(
                30.0,
                120.0,
                1_000.0,
            )

        self.assertEqual(airport_icaos, ["ZABC"])

    def test_parser_converts_jeppesen_elevations_from_feet_to_meters(self):
        with SQLiteNavParser(self.db_path) as parser:
            airport = parser.get_airport("ZABC")
            runway = parser.get_runway("ZABC", "09")

        self.assertAlmostEqual(airport.elevation, 30.48)
        self.assertAlmostEqual(runway.elevation_m, 30.48)
        self.assertAlmostEqual(runway.elevation_ft, 100.0)

    def test_invalid_runway_row_is_skipped_and_reported(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute("UPDATE runway SET identifier = 'INVALID' WHERE runway_id = 3")
        conn.commit()
        conn.close()

        with SQLiteNavParser(self.db_path) as parser:
            runways = parser.get_runways("ZABC")
            issues = parser.parse_issues()

        self.assertEqual([runway.runway_id for runway in runways], ["27"])
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].airport_icao, "ZABC")
        self.assertEqual(issues[0].error_code, "RUNWAY_INVALID")

    def test_high_latitude_bbox_keeps_point_inside_radius(self):
        north = destination_point(60.0, 0.0, 0.0, 4_000.0)
        runway_point = destination_point(north.lat, north.lon, 90.0, 99_900.0)
        self.assertLess(haversine_m(60.0, 0.0, runway_point.lat, runway_point.lon), 100_000.0)
        conn = sqlite3.connect(self.db_path)
        conn.execute("INSERT INTO airport VALUES (99, 'ZHIL', 60, 0, 100, 0)")
        conn.execute(
            "INSERT INTO runway VALUES (99, 99, 'RW09', 3000, 90, 100, ?, ?, 45, 0)",
            (runway_point.lat, runway_point.lon),
        )
        conn.commit()
        conn.close()

        with SQLiteNavParser(self.db_path) as parser:
            airports = parser.find_airport_icaos_near_runway_ends(60.0, 0.0, 100_000.0)

        self.assertIn("ZHIL", airports)


if __name__ == "__main__":
    unittest.main()
