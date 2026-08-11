import sys
import tempfile
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.parsers.csv_nav_parser import (
    CsvNavParser,
    parse_dms_coordinate,
    true_bearing_from_magnetic,
)


CSV_SAMPLE = """*******************************************************************************
Database: TEST
Summary
-------------------------
Table Name,Record Count
Airports,2
Runways,4

Airports
-------------------------
Ident,RevCode,MagNorth,Latitude,Longitude,MagVar,Elevation,SpeedLimitCoded,SpeedLimit,SpeedLimitAltitude,TransAltitude,ProceduresExist,RunwaysExist,GatesExist,ICAO,MaxRunwayLength,SIDs,STARs,Approaches,EOSIDs
ZGSZ,B,M,N22-38-18.02,E113-48-41.99,W03.0,10,Y,250,10800,8860,Y,Y,N,,12467,Y,Y,Y,N
ZABC,B,M,S06-34-09.20,W146-43-41.00,E05.0,240,Y,250,10000,20000,Y,Y,N,,8002,N,N,Y,N

Runways
-------------------------
Airport,Ident,RevCode,BiDir,VFR,TrueNorth,MagBearing,Length,Latitude,Longitude,ThrDisp,Elevation,ILS Navaid,ILS Cat,ILS LBearing
ZGSZ,RW15,B, , ,M,156.01,11155,N22-39-10.70,E113-48-11.33, ,10,IQJ,1,156.01
ZGSZ,RW33,B, , ,M,336.01,11155,N22-37-32.13,E113-49-05.32,656,10,IMH,1,336.01
ZGSZ,RW05,1, , ,M,50.49,8202,N22-38-10.70,E113-48-21.33, ,11,    ,,
ZGSZ,RW05,2, , ,M,50.01,8202,N22-38-10.70,E113-48-21.33, ,12,    ,,
ZABC,RW09,B, , ,M,89.91,8002,S06-34-08.05,W146-42-54.88, ,240,    ,,
ZABC,RW27,B, , ,M,269.91,8002,S06-34-14.92,W146-44-14.06, ,220,    ,,

Procedures
-------------------------
Airport,Ident,RevCode,Custom,ViaType,Runway,TransAlt,Fix,FixType,FixLatitude,FixLongitude,TurnDir,PathTerm,OverFly,MissedApproach,Cs/Hd
ZGSZ,SID1,B, ,SIDCR,15,,DER15,WPT,N22-37-32.13,E113-49-05.32, ,CF,Y, ,153.01
ZGSZ,SID2,B, ,SIDCR,15,,DER15,WPT,N22-37-32.13,E113-49-05.32, ,CF,Y, ,153.01
ZGSZ,SID3,B, ,SIDCR,15,,DER33,WPT,N00-00-00.00,E000-00-00.00, ,CF,Y, ,153.01
ZGSZ,SID4,B, ,SIDCR,15,,DERBY,WPT,N01-00-00.00,E001-00-00.00, ,CF,Y, ,153.01
ZABC,SID1,B, ,SIDCR,09,,DER09,WPT,S06-34-14.92,W146-44-14.06, ,CF,Y, ,89.91
"""


class CsvNavParserTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.csv_path = Path(self.temp_dir.name) / "nav.csv"
        self.csv_path.write_text(CSV_SAMPLE, encoding="utf-8")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_parse_dms_coordinate_handles_hemispheres(self):
        self.assertAlmostEqual(parse_dms_coordinate("N22-37-32.13"), 22.6255916667)
        self.assertAlmostEqual(parse_dms_coordinate("W146-44-14.06"), -146.7372388889)

    def test_true_bearing_from_magnetic_applies_signed_variation(self):
        self.assertAlmostEqual(true_bearing_from_magnetic(156.01, -3.0), 153.01)
        self.assertAlmostEqual(true_bearing_from_magnetic(2.0, -3.0), 359.0)

    def test_list_airport_icaos_returns_csv_airports(self):
        with CsvNavParser(self.csv_path) as parser:
            airport_icaos = parser.list_airport_icaos()

        self.assertEqual(airport_icaos, ["ZABC", "ZGSZ"])

    def test_get_runway_reads_runway_section(self):
        with CsvNavParser(self.csv_path) as parser:
            runway = parser.get_runway("zgsz", "15")

        self.assertEqual(runway.airport_icao, "ZGSZ")
        self.assertEqual(runway.runway_id, "15")
        self.assertAlmostEqual(runway.latitude, 22.6529722222)
        self.assertAlmostEqual(runway.longitude, 113.8031472222)
        self.assertAlmostEqual(runway.bearing, 153.01)
        self.assertAlmostEqual(runway.length_m, 11155 * 0.3048)
        self.assertAlmostEqual(runway.elevation_ft, 10.0)
        self.assertAlmostEqual(runway.elevation_m, 10.0 * 0.3048)

    def test_get_runways_deduplicates_revision_rows(self):
        with CsvNavParser(self.csv_path) as parser:
            runways = parser.get_runways("ZGSZ")
            runway_5 = parser.get_runway("ZGSZ", "05")

        self.assertEqual([runway.runway_id for runway in runways], ["05", "15", "33"])
        self.assertAlmostEqual(runway_5.bearing, 47.01)
        self.assertAlmostEqual(runway_5.elevation_ft, 12.0)

    def test_get_departure_context_uses_opposite_runway_as_der(self):
        with CsvNavParser(self.csv_path) as parser:
            context = parser.get_departure_runway_context("ZGSZ", "15")

        self.assertEqual(context.departure_runway.runway_id, "15")
        self.assertEqual(context.der_runway.runway_id, "33")
        self.assertAlmostEqual(context.der_runway.latitude, 22.6255916667)
        self.assertAlmostEqual(context.der_runway.longitude, 113.8181444444)
        self.assertAlmostEqual(context.der_runway.bearing, 333.01)
        self.assertAlmostEqual(context.der_runway.threshold_displacement_m, 656 * 0.3048)

    def test_get_departure_context_reads_explicit_der_candidates_from_procedures(self):
        with CsvNavParser(self.csv_path) as parser:
            context = parser.get_departure_runway_context("ZGSZ", "15")

        self.assertEqual(len(context.explicit_der_candidates), 1)
        candidate = context.explicit_der_candidates[0]
        self.assertEqual(candidate.airport_icao, "ZGSZ")
        self.assertEqual(candidate.runway_id, "15")
        self.assertEqual(candidate.identifier, "DER15")
        self.assertAlmostEqual(candidate.latitude, 22.6255916667)
        self.assertAlmostEqual(candidate.longitude, 113.8181444444)

    def test_get_departure_context_ignores_explicit_der_without_displacement(self):
        with CsvNavParser(self.csv_path) as parser:
            context = parser.get_departure_runway_context("ZABC", "09")

        self.assertEqual(context.explicit_der_candidates, ())

    def test_finds_only_airports_with_nearby_runway_ends(self):
        with CsvNavParser(self.csv_path) as parser:
            airport_icaos = parser.find_airport_icaos_near_runway_ends(
                22.65297,
                113.80315,
                1_000.0,
            )

        self.assertEqual(airport_icaos, ["ZGSZ"])

    def test_records_invalid_airport_rows_as_parse_issues(self):
        self.csv_path.write_text(
            """Airports
-------------------------
Ident,Latitude,Longitude,MagVar,Elevation
BAD,N00-00-00.00,E000-00-00.00,E00.0,100
""",
            encoding="utf-8",
        )

        with CsvNavParser(self.csv_path) as parser:
            self.assertEqual(parser.list_airport_icaos(), [])
            issues = parser.parse_issues()

        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].table, "Airports")
        self.assertEqual(issues[0].line_number, 4)

    def test_loads_runways_when_runway_section_appears_before_airports(self):
        self.csv_path.write_text(
            """Runways
-------------------------
Airport,Ident,MagBearing,Length,Latitude,Longitude,ThrDisp,Elevation
ZABC,RW09,90.0,3000,N00-00-00.00,E000-00-00.00,,100
Airports
-------------------------
Ident,Latitude,Longitude,MagVar,Elevation
ZABC,N00-00-00.00,E000-00-00.00,E00.0,100
""",
            encoding="utf-8",
        )

        with CsvNavParser(self.csv_path) as parser:
            runways = parser.get_runways("ZABC")
            issues = parser.parse_issues()

            self.assertEqual([runway.runway_id for runway in runways], ["09"])
        self.assertEqual(issues, [])

    def test_rejects_dms_minutes_seconds_and_axis_range(self):
        from runway_path_builder.parsers.csv_nav_parser import parse_dms_coordinate

        for value in ("N22-60-00", "N22-39-60.0", "N91-00-00", "E180-00-00.1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_dms_coordinate(value)


if __name__ == "__main__":
    unittest.main()
