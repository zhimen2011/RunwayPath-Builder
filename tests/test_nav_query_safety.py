"""Regression cases for navigation omissions, search limits and task snapshots."""

import sqlite3
import sys
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import test_obstacle_check as fixtures

from runway_path_builder.parsers.csv_nav_parser import CsvNavParser
from runway_path_builder.parsers.nav_database import (
    create_nav_parser, NavQueryContext, NavDatabaseChangedError,
)
from runway_path_builder.parsers.obstacle_records import ObstacleRecord
from runway_path_builder.parsers.sqlite_nav_parser import SQLiteNavParser
from runway_path_builder.services.geometry import destination_point
from runway_path_builder.services.obstacle_check import (
    NearbySearchDatabase, check_obstacles_for_airport,
    locate_manual_point_nearby_airports, locate_manual_point_nearby_databases,
    locate_manual_ft_obstacle_nearby_airports,
)
from runway_path_builder.services import obstacle_check
from runway_path_builder.exporters.obstacle_excel_exporter import export_obstacle_check_results_xlsx


def dms(value, latitude):
    hemi = ("N" if value >= 0 else "S") if latitude else ("E" if value >= 0 else "W")
    degrees = int(abs(value))
    minutes = int((abs(value) - degrees) * 60)
    seconds = (abs(value) - degrees - minutes / 60) * 3600
    return f"{hemi}{degrees:03d}-{minutes:02d}-{seconds:011.8f}"


def csv_text(runways, *, magvar="E00.0"):
    return (
        "Airports\n---\nIdent,Latitude,Longitude,MagVar,Elevation\n"
        f"ZABC,N00-00-00.00,E000-00-00.00,{magvar},100\n"
        "Runways\n---\nAirport,Ident,MagBearing,Length,Latitude,Longitude,ThrDisp,Elevation\n"
        + "\n".join(
            f"ZABC,RW{rid},{bearing},3000,{lat},{lon},0,{height}"
            for rid, bearing, lat, lon, height in runways
        ) + "\n"
    )


class NavigationSafetyTest(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ObstacleCheckTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.db = self.fixture.db_path
        self.params = self.fixture.parameters
        self.csv = self.fixture.work_dir / "nav.csv"

    def sql(self, statement, values=()):
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute(statement, values)

    def report(self, path=None, **kwargs):
        return check_obstacles_for_airport(
            path or self.db, "ZABC",
            [ObstacleRecord(identifier="obs", name="test", elevation_m=50,
                            latitude=0, longitude=.009)],
            self.params, **kwargs,
        )

    def test_bbox_matches_csv_at_equator_poles_and_dateline(self):
        for lat, lon, bearing in (
            (0, 0, 90), (70, 179.8, 90), (-70, -179.8, 270),
            (89.8, 0, 0), (-89.8, 0, 180),
        ):
            with self.subTest(latitude=lat, longitude=lon):
                inside = destination_point(lat, lon, bearing, 99_950)
                outside = destination_point(lat, lon, bearing, 100_050)
                self.sql("UPDATE runway SET latitude=?,longitude=? WHERE identifier='RW09'",
                         (inside.lat, inside.lon))
                self.sql("UPDATE runway SET latitude=?,longitude=? WHERE identifier='RW27'",
                         (outside.lat, outside.lon))
                self.csv.write_text(csv_text([
                    ("09", 90, dms(inside.lat, True), dms(inside.lon, False), 100),
                    ("27", 270, dms(outside.lat, True), dms(outside.lon, False), 100),
                ]), encoding="utf-8")
                with SQLiteNavParser(self.db) as sqlite, CsvNavParser(self.csv) as csv:
                    self.assertEqual(sqlite.query_nearby_airports(lat, lon, 100_000).airport_icaos, ("ZABC",))
                    self.assertEqual(
                        sqlite.query_nearby_airports(lat, lon, 100_000),
                        csv.query_nearby_airports(lat, lon, 100_000),
                    )
                    self.assertEqual(sqlite.query_nearby_airports(lat, lon, 99_900).airport_icaos, ())

    def test_all_bad_runway_coordinates_cannot_report_complete_no_hit(self):
        self.sql("UPDATE runway SET latitude=100")
        for result in (
            locate_manual_point_nearby_airports(self.db, 0, .009, self.params),
            locate_manual_ft_obstacle_nearby_airports(self.db, 0, .009, 500, self.params),
        ):
            self.assertFalse(result.matches)
            self.assertFalse(result.search_complete)
            self.assertIn("范围无法确认", " ".join(result.search_warnings))
            self.assertIn("runway 第", " ".join(result.search_warnings))

    def test_distant_locatable_errors_do_not_pollute_nearby_search(self):
        self.sql("UPDATE runway SET latitude=45, longitude=80, bearing='bad'")
        result = locate_manual_point_nearby_airports(self.db, 0, .009, self.params)
        self.assertTrue(result.search_complete)
        self.assertEqual(result.candidate_airport_icaos, [])

    def test_far_airport_reference_does_not_exclude_unknown_runway_location(self):
        self.sql("UPDATE airport SET latitude=45,longitude=80")
        self.sql("UPDATE runway SET latitude='bad',longitude=80")
        result = locate_manual_point_nearby_airports(self.db, 0, .009, self.params)
        self.assertFalse(result.search_complete)
        self.assertIn("范围无法确认", " ".join(result.search_warnings))

    def test_far_bad_runway_cannot_exclude_unknown_reciprocal_der(self):
        self.sql("UPDATE runway SET latitude=45,longitude=80,bearing='bad' WHERE identifier='RW09'")
        self.sql("UPDATE runway SET latitude='bad',longitude=80 WHERE identifier='RW27'")
        with SQLiteNavParser(self.db) as parser:
            query = parser.query_nearby_airports(0, 0, 100_000)
        self.assertEqual(len(query.diagnostics), 2)
        self.assertTrue(all(issue.range_unknown for issue in query.diagnostics))

    def test_far_bad_pair_at_a_nearby_airport_does_not_pollute_other_directions(self):
        self.sql("INSERT INTO runway VALUES (3,1,'RW18',3000,'bad',100,45,80,45,0)")
        self.sql("INSERT INTO runway VALUES (4,1,'RW36',3000,0,100,45,80,45,0)")
        result = locate_manual_point_nearby_airports(self.db, 0, .009, self.params)
        self.assertTrue(result.matches)
        self.assertTrue(result.search_complete)

    def test_other_field_error_keeps_original_coordinates(self):
        self.sql("UPDATE runway SET elevation='bad' WHERE identifier='RW09'")
        with SQLiteNavParser(self.db) as parser:
            query = parser.query_nearby_airports(0, 0, 100_000)
            self.assertEqual(query.airport_icaos, ("ZABC",))
            self.assertEqual(query.diagnostics[0].latitude, 0)
            self.assertFalse(query.diagnostics[0].range_unknown)

    def test_airport_error_uses_runway_location_instead_of_arp(self):
        self.sql("UPDATE airport SET latitude=45,longitude=80,elevation='bad'")
        result = locate_manual_point_nearby_airports(self.db, 0, .009, self.params)
        self.assertFalse(result.search_complete)
        self.assertIn("airport 第", " ".join(result.search_warnings))

    def test_selected_aip_ignores_unrelated_bad_runway_but_full_airport_reports_it(self):
        self.sql("INSERT INTO runway VALUES (3,1,'RW18',3000,'bad',100,0,0,45,0)")
        selected = self.report(runway_ids=["09"])
        self.assertTrue(selected.check_complete)
        self.assertFalse(selected.skipped_runways)
        full = self.report()
        self.assertFalse(full.check_complete)
        self.assertIn("18", [issue.runway_id for issue in full.skipped_runways])
        self.assertIn("runway 第 3 行", " ".join(issue.message for issue in full.skipped_runways))

    def test_selected_aip_keeps_broken_opposite_der(self):
        self.sql("UPDATE runway SET latitude=100 WHERE identifier='RW27'")
        result = self.report(runway_ids=["09"])
        self.assertFalse(result.check_complete)
        self.assertEqual([issue.runway_id for issue in result.skipped_runways], ["09"])
        self.assertIn("runway 第 2 行", result.skipped_runways[0].message)

    def test_valid_same_name_runway_cannot_hide_a_broken_duplicate_source_row(self):
        self.sql("INSERT INTO runway VALUES (3,1,'RW09',3000,90,100,100,0,45,0)")
        result = self.report(runway_ids=["09"])
        self.assertTrue(result.areas)
        self.assertFalse(result.check_complete)
        self.assertIn("runway 第 3 行", " ".join(issue.message for issue in result.skipped_runways))
        overridden = self.report(
            runway_ids=["09"], magnetic_variation_override=0,
            runway_magnetic_bearings={"09": 90},
        )
        self.assertFalse(overridden.check_complete)  # Bearing does not repair coordinates.

    def test_only_actual_repair_of_broken_duplicate_row_clears_incompleteness(self):
        self.sql("INSERT INTO runway VALUES (3,1,'RW09',3000,'bad',100,0,0,45,0)")
        self.assertFalse(self.report(runway_ids=["09"]).check_complete)
        repaired = self.report(
            runway_ids=["09"], magnetic_variation_override=0,
            runway_magnetic_bearings={"09": 90},
        )
        self.assertTrue(repaired.check_complete)
        self.assertTrue(any("runway 第 3 行" in warning for warning in repaired.data_warnings))

    def test_valid_same_name_airport_cannot_hide_broken_duplicate_source_row(self):
        self.sql("INSERT INTO airport VALUES (2,'ZABC',100,0,100,0)")
        result = self.report(runway_ids=["09"])
        self.assertTrue(result.areas)
        self.assertFalse(result.check_complete)
        self.assertIn("airport 第 2 行", " ".join(issue.message for issue in result.skipped_runways))

    def test_orphan_airport_row_cannot_be_hidden_by_a_valid_selected_context(self):
        self.sql("INSERT INTO runway VALUES (3,999,'RW09',3000,90,100,0,0,45,0)")
        result = self.report(runway_ids=["09"])
        self.assertTrue(result.areas)
        self.assertFalse(result.check_complete)
        self.assertIn("无法确定关联机场", " ".join(issue.message for issue in result.skipped_runways))

    def test_unrelated_orphan_runway_is_ignored_only_for_explicit_selection(self):
        self.sql("INSERT INTO runway VALUES (3,999,'RW18',3000,180,100,0,0,45,0)")
        self.assertTrue(self.report(runway_ids=["09"]).check_complete)
        full = self.report()
        self.assertFalse(full.check_complete)
        self.assertIn("18", [issue.runway_id for issue in full.skipped_runways])

    def add_bad_explicit_der(self, *, point_exists=True):
        self.sql("CREATE TABLE waypoint (waypoint_id INTEGER,latitude REAL,longitude REAL)")
        self.sql("CREATE TABLE v_sid_legs (airport_identifier TEXT,route_identifier TEXT,fix_identifier TEXT,fix_id INTEGER)")
        if point_exists:
            self.sql("INSERT INTO waypoint VALUES (1,'bad',0)")
        self.sql("INSERT INTO v_sid_legs VALUES ('ZABC','RW09','DER09',1)")

    def test_bad_explicit_der_marks_incomplete_only_when_displacement_needs_it(self):
        self.add_bad_explicit_der()
        self.assertTrue(self.report(runway_ids=["09"]).check_complete)
        self.sql("UPDATE runway SET threshold_displacement_distance=100 WHERE identifier='RW27'")
        affected = self.report(runway_ids=["09"])
        self.assertTrue(affected.areas)
        self.assertFalse(affected.check_complete)
        self.assertIn("v_sid_legs/waypoint", affected.skipped_runways[0].message)
        self.assertTrue(self.report(runway_ids=["27"]).check_complete)
        nearby = locate_manual_point_nearby_airports(self.db, 0, .009, self.params)
        self.assertFalse(nearby.search_complete)
        self.assertIn("v_sid_legs/waypoint", " ".join(nearby.search_warnings))

    def test_missing_explicit_der_waypoint_is_not_dropped_by_join(self):
        self.add_bad_explicit_der(point_exists=False)
        self.sql("UPDATE runway SET threshold_displacement_distance=100 WHERE identifier='RW27'")
        result = self.report(runway_ids=["09"])
        self.assertFalse(result.check_complete)
        self.assertIn("DER 纬度不能为空", result.skipped_runways[0].message)

    def test_csv_bad_der_coordinates_are_only_relevant_when_used(self):
        content = csv_text([
            ("09", 90, "N00-00-00.00", "E000-00-00.00", 100),
            ("27", 270, "N00-00-00.00", "E000-00-00.00", 100),
        ])
        content += (
            "Procedures\n---\nAirport,Runway,Fix,FixLatitude,FixLongitude\n"
            "ZABC,09,DER09,bad,E000-00-00.00\n"
        )
        self.csv.write_text(content, encoding="utf-8")
        self.assertTrue(self.report(self.csv, runway_ids=["09"]).check_complete)
        self.csv.write_text(content.replace(
            "RW27,270,3000,N00-00-00.00,E000-00-00.00,0,100",
            "RW27,270,3000,N00-00-00.00,E000-00-00.00,100,100",
        ), encoding="utf-8")
        result = self.report(self.csv, runway_ids=["09"])
        self.assertTrue(result.areas)
        self.assertFalse(result.check_complete)
        self.assertIn("Procedures 第", result.skipped_runways[0].message)

    def test_explicit_aip_overrides_restore_only_supplied_broken_fields(self):
        self.sql("UPDATE airport SET magnetic_variation='bad'")
        self.sql("UPDATE runway SET elevation='bad' WHERE identifier='RW27'")
        self.sql("UPDATE runway SET bearing='bad' WHERE identifier='RW09'")
        result = self.report(
            runway_ids=["09"], magnetic_variation_override=0,
            runway_magnetic_bearings={"09": 90}, der_elevation_overrides_ft={"09": 100},
        )
        self.assertTrue(result.check_complete)
        self.assertFalse(result.skipped_runways)
        self.assertEqual(len(result.data_warnings), 3)
        output = self.fixture.work_dir / "recovered.xlsx"
        export_obstacle_check_results_xlsx(result, output)
        workbook = load_workbook(output)
        self.addCleanup(workbook.close)
        self.assertEqual(workbook["导航数据提示"].max_row, 4)
        self.assertEqual(dict(workbook["校核摘要"].values)["校核完整性"], "校核完整")

    def test_csv_missing_magvar_retains_raw_coordinates_and_override_recovers(self):
        self.csv.write_text(csv_text([
            ("09", 90, "N00-00-00.00", "E000-00-00.00", 100),
            ("27", 270, "N00-00-00.00", "E000-00-00.00", 100),
        ], magvar=""), encoding="utf-8")
        with CsvNavParser(self.csv) as parser:
            query = parser.query_nearby_airports(0, 0, 100_000)
            self.assertEqual(query.airport_icaos, ("ZABC",))
            self.assertEqual(len(query.diagnostics), 2)
            self.assertTrue(all(issue.latitude == 0 for issue in query.diagnostics))
        broken = self.report(self.csv)
        self.assertFalse(broken.check_complete)
        self.assertEqual({issue.runway_id for issue in broken.skipped_runways}, {"09", "27"})
        recovered = self.report(self.csv, runway_ids=["09"], magnetic_variation_override=0)
        self.assertTrue(recovered.check_complete)
        self.assertTrue(recovered.data_warnings)

    def test_csv_bad_latest_revision_cannot_silently_use_previous_revision(self):
        self.csv.write_text(csv_text([
            ("09", 90, "N00-00-00.00", "E000-00-00.00", 100),
            ("27", 270, "N00-00-00.00", "E000-00-00.00", 100),
            ("09", "bad", "N00-00-00.00", "E000-00-00.00", 100),
        ]), encoding="utf-8")
        result = self.report(self.csv, runway_ids=["09"])
        self.assertFalse(result.check_complete)
        self.assertFalse(result.areas)

    def test_diagnostic_index_is_built_once_per_task_with_separate_connections(self):
        context = NavQueryContext()
        original = SQLiteNavParser._build_diagnostic_index
        built = []
        def build(parser):
            built.append(parser.conn)
            return original(parser)
        connections = []
        with patch.object(SQLiteNavParser, "_build_diagnostic_index", build):
            for _ in range(3):
                with create_nav_parser(self.db, query_context=context) as parser:
                    connections.append(parser.conn)
                    parser.query_nearby_airports(0, 0, 100_000)
        self.assertEqual(len(built), 1)
        self.assertEqual(len({id(conn) for conn in connections}), 3)

    def test_csv_parsing_is_reused_without_mutable_records_or_open_handles(self):
        self.csv.write_text(csv_text([
            ("09", 90, "N00-00-00.00", "E000-00-00.00", 100),
            ("27", 270, "N00-00-00.00", "E000-00-00.00", 100),
        ]), encoding="utf-8")
        context = NavQueryContext()
        original = CsvNavParser._load
        loads = []
        def load(parser):
            loads.append(parser)
            return original(parser)
        with patch.object(CsvNavParser, "_load", load):
            for _ in range(3):
                with create_nav_parser(self.csv, query_context=context) as parser:
                    returned = parser.get_runways("ZABC")
                    returned.clear()
                    self.assertEqual(len(parser.get_runways("ZABC")), 2)
        self.assertEqual(len(loads), 1)

    def test_database_change_aborts_task_instead_of_reusing_index(self):
        context = NavQueryContext()
        sources = [NearbySearchDatabase(self.db, "primary")]
        locate_manual_point_nearby_databases(sources, 0, 0, self.params, query_context=context)
        self.sql("UPDATE runway SET elevation=101")
        with self.assertRaisesRegex(NavDatabaseChangedError, "重新初筛"):
            locate_manual_point_nearby_databases(sources, 0, 0, self.params, query_context=context)

    def test_single_point_checks_file_again_before_returning_result(self):
        original = obstacle_check._check_point_against_area
        changed = False
        def check(point, area):
            nonlocal changed
            if not changed:
                self.sql("UPDATE runway SET elevation=102")
                changed = True
            return original(point, area)
        with patch.object(obstacle_check, "_check_point_against_area", check):
            with self.assertRaisesRegex(NavDatabaseChangedError, "重新初筛"):
                locate_manual_point_nearby_airports(self.db, 0, .009, self.params)

    def test_missing_backups_stay_visible_on_each_batch_item(self):
        context = NavQueryContext()
        sources = [
            NearbySearchDatabase(self.db, "primary"),
            NearbySearchDatabase(self.db.with_name("missing.sqlite"), "missing"),
        ]
        for _ in range(2):
            result = locate_manual_point_nearby_databases(
                sources, 0, .5, self.params, query_context=context,
            )
            self.assertFalse(result.search_complete)
            self.assertIn("missing", result.database_warnings[0])


if __name__ == "__main__":
    unittest.main()
