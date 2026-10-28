"""Cross-module regressions for task snapshots and AIP KML diagnostics."""

from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import test_faa_batch as faa_fixtures
import test_obstacle_check as obstacle_fixtures
from runway_path_builder.parsers.nav_database import NavDatabaseChangedError
from runway_path_builder.parsers.sqlite_nav_parser import SQLiteNavParser
from runway_path_builder.parsers.obstacle_records import ObstacleRecord
from runway_path_builder.services.faa_batch import screen_faa_batch, check_faa_batch
from runway_path_builder.services.obstacle_check import check_obstacles_for_airport
from runway_path_builder.exporters.obstacle_kml_exporter import export_obstacle_check_kml


class FaaTaskContextTests(unittest.TestCase):
    def setUp(self):
        self.fixture = faa_fixtures.FaaBatchTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_batch_builds_one_diagnostic_index_per_database_per_task(self):
        fixture = self.fixture
        queried = fixture.query()
        original = SQLiteNavParser._build_diagnostic_index
        builds = []
        def build(parser):
            builds.append(parser.db_path)
            return original(parser)
        with patch.object(SQLiteNavParser, "_build_diagnostic_index", build):
            screened = screen_faa_batch(queried, [fixture.database], fixture.parameters)
            self.assertEqual(len(builds), 1)
            final = check_faa_batch(screened)
            self.assertEqual(len(builds), 2)
        self.assertEqual(len(final.matches), 2)

    def test_changed_database_aborts_whole_batch_including_last_point(self):
        fixture = self.fixture
        queried = fixture.query()
        for phase, percent in (("screen", 20), ("screen", 100), ("final", 20), ("final", 100)):
            with self.subTest(phase=phase, percent=percent):
                screened = screen_faa_batch(queried, [fixture.database], fixture.parameters)
                changed = []
                def progress(value, message):
                    if value == percent and not changed:
                        with closing(sqlite3.connect(fixture.path)) as connection, connection:
                            connection.execute("UPDATE runway SET elevation=elevation+1")
                        changed.append(True)
                with self.assertRaises(NavDatabaseChangedError):
                    if phase == "screen":
                        screen_faa_batch(queried, [fixture.database], fixture.parameters, progress_callback=progress)
                    else:
                        check_faa_batch(screened, progress_callback=progress)
                self.assertTrue(changed)
                self.assertTrue(all(item.final_result is None for item in screened.items))

    def test_unused_missing_backup_does_not_mark_primary_hit_incomplete(self):
        fixture = self.fixture
        missing = replace(fixture.database, path=fixture.path.parent / "missing.sqlite", database_id="missing")
        screened = screen_faa_batch(fixture.query(), [fixture.database, missing], fixture.parameters)
        self.assertTrue(screened.items[0].screening.search_complete)
        self.assertFalse(screened.items[-1].screening.search_complete)


class AipKmlDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.fixture = obstacle_fixtures.ObstacleCheckTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)

    def test_missing_runway_is_review_layer_not_outside_layer(self):
        fixture = self.fixture
        with closing(sqlite3.connect(fixture.db_path)) as connection, connection:
            connection.execute("DELETE FROM runway WHERE identifier='RW27'")
        result = check_obstacles_for_airport(
            fixture.db_path, "ZABC",
            [ObstacleRecord(identifier="unknown-impact", name="obstacle", elevation_m=100,
                            latitude=0, longitude=.009)],
            fixture.parameters, runway_ids=["09"],
        )
        result = replace(result, data_warnings=["source warning"])
        export_obstacle_check_kml(result, fixture.kml_path)
        root = ElementTree.parse(fixture.kml_path).getroot()
        ns = {"k": "http://www.opengis.net/kml/2.2"}
        description = root.find("k:Document/k:description", ns).text
        self.assertIn("未完成校核", description)
        self.assertIn("source warning", description)
        review = next(folder for folder in root.findall(".//k:Folder", ns)
                      if folder.findtext("k:name", namespaces=ns).startswith("Manual Review Required"))
        self.assertEqual(len(review.findall("k:Placemark", ns)), 1)
        self.assertNotIn("当前保护区参数下未进入任何跑道", fixture.kml_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
