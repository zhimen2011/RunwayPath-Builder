import shutil
import sqlite3
import sys
import unittest
from dataclasses import replace
from pathlib import Path

from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import test_obstacle_check as fixtures
from runway_path_builder.services.obstacle_check import (
    NearbySearchDatabase, RunwayCheckIssue, check_obstacles_for_airport,
    locate_manual_point_nearby_airports, locate_manual_point_nearby_databases,
    locate_manual_ft_obstacle_nearby_databases,
    locate_manual_point_for_airport, locate_manual_ft_obstacle_for_airport,
)
from runway_path_builder.parsers.obstacle_records import ObstacleRecord, ObstacleInputIssue
from runway_path_builder.exporters.obstacle_excel_exporter import export_obstacle_check_results_xlsx
from runway_path_builder.exporters.nearby_obstacle_search_exporter import (
    export_manual_ft_obstacle_search_xlsx, export_manual_ft_obstacle_search_kml,
)


class CheckCompletenessTest(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ObstacleCheckTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.db = self.fixture.db_path
        self.params = self.fixture.parameters

    def sql(self, statement):
        connection = sqlite3.connect(self.db)
        try:
            with connection:
                connection.execute(statement)
        finally:
            connection.close()

    def report(self, *, height=200.0):
        return check_obstacles_for_airport(
            self.db, "ZABC",
            [ObstacleRecord(identifier="obs", name="test obstacle",
                            elevation_m=height, latitude=0, longitude=0.009)],
            self.params, runway_ids=["09"],
        )

    def workbook_text(self, result):
        output = self.fixture.work_dir / "report.xlsx"
        export_obstacle_check_results_xlsx(result, output)
        workbook = load_workbook(output)
        self.addCleanup(workbook.close)
        first = "\n".join(str(value) for row in workbook.worksheets[0].values for value in row if value)
        return first, workbook

    def test_missing_opposite_runway_is_incomplete_not_clear(self):
        self.sql("DELETE FROM runway WHERE identifier='RW27'")
        for result in (
            locate_manual_point_nearby_airports(self.db, 0, .009, self.params),
            locate_manual_point_for_airport(self.db, "ZABC", 0, .009, self.params),
            locate_manual_ft_obstacle_for_airport(self.db, "ZABC", 0, .009, 500, self.params),
        ):
            self.assertFalse(result.matches)
            self.assertFalse(result.search_complete)
            self.assertEqual(result.runway_issues[0].airport_icao, "ZABC")
            self.assertEqual(result.runway_issues[0].runway_id, "09")
            self.assertIn("不能", result.search_status)

    def test_fallback_retains_primary_issue_with_source(self):
        backup = self.fixture.work_dir / "backup.sqlite"
        shutil.copyfile(self.db, backup)
        self.sql("DELETE FROM runway WHERE identifier='RW27'")
        sources = [NearbySearchDatabase(self.db, "primary", "p"),
                   NearbySearchDatabase(backup, "backup", "b")]
        for result in (
            locate_manual_point_nearby_databases(sources, 0, .009, self.params),
            locate_manual_ft_obstacle_nearby_databases(sources, 0, .009, 500, self.params),
        ):
            self.assertTrue(result.matches)
            self.assertFalse(result.search_complete)
            self.assertEqual(result.runway_issues[0].source_database_id, "p")
            self.assertEqual(result.matches[0].source_database_id, "b")

    def test_missing_primary_does_not_silently_switch(self):
        sources = [NearbySearchDatabase(self.db.with_name("missing.sqlite"), "missing"),
                   NearbySearchDatabase(self.db, "available")]
        with self.assertRaises((FileNotFoundError, ValueError)):
            locate_manual_point_nearby_databases(sources, 0, .009, self.params)

    def test_missing_backup_reported(self):
        sources = [NearbySearchDatabase(self.db, "primary"),
                   NearbySearchDatabase(self.db.with_name("missing.sqlite"), "missing")]
        result = locate_manual_point_nearby_databases(sources, 0, .5, self.params)
        self.assertFalse(result.search_complete)
        self.assertIn("missing", result.database_warnings[0])

    def test_manual_diagnostics_survive_excel_and_kml(self):
        self.sql("DELETE FROM runway WHERE identifier='RW27'")
        result = locate_manual_ft_obstacle_nearby_databases(
            [NearbySearchDatabase(self.db, "primary", "p")], 0, .009, 500, self.params)
        xlsx = self.fixture.work_dir / "manual.xlsx"
        kml = self.fixture.work_dir / "manual.kml"
        export_manual_ft_obstacle_search_xlsx(result, xlsx)
        export_manual_ft_obstacle_search_kml(result, kml)
        workbook = load_workbook(xlsx)
        self.addCleanup(workbook.close)
        text = "\n".join(str(v) for sheet in workbook for row in sheet.values for v in row if v)
        self.assertIn("未完成校核", text)
        self.assertIn("RWY09", text)
        self.assertIn("未完成校核", kml.read_text(encoding="utf-8"))

    def test_missing_der_height_is_visible_on_first_sheet(self):
        self.sql("UPDATE runway SET elevation=NULL WHERE identifier='RW27'")
        result = self.report()
        self.assertEqual(result.manual_review_count, 1)
        text, _ = self.workbook_text(result)
        self.assertIn("test obstacle", text)
        self.assertIn("需人工复核", text)
        self.assertNotIn("无控制障碍物", text)

    def test_skipped_runway_present_even_with_valid_blocks(self):
        result = replace(self.report(height=0), skipped_runways=[RunwayCheckIssue("18", "missing DER")])
        text, _ = self.workbook_text(result)
        self.assertIn("18跑道", text)
        self.assertIn("未完成校核", text)
        self.assertIn("missing DER", text)

    def test_invalid_input_prevents_clear_conclusion(self):
        result = replace(self.report(height=0), input_issues=[
            ObstacleInputIssue(source_row=7, identifier="bad", name="bad", message="bad coordinates", source_values={})
        ])
        text, _ = self.workbook_text(result)
        self.assertIn("输入", text)
        self.assertNotIn("无控制障碍物", text)

    def test_empty_input_cannot_conclude_clear(self):
        result = replace(self.report(height=0), valid_obstacle_count=0, checks=[], resolved_obstacles=[])
        text, _ = self.workbook_text(result)
        self.assertIn("无有效障碍物数据", text)
        self.assertNotIn("无控制障碍物", text)

    def test_complete_report_retains_normal_layout(self):
        text, workbook = self.workbook_text(self.report(height=0))
        self.assertIn("无控制障碍物", text)
        self.assertEqual(workbook.worksheets[0].cell(4, 2).value, "无控制障碍物")
        self.assertEqual(workbook.worksheets[0].max_column, 5)

    def test_intrusions_and_pending_reviews_both_remain_visible(self):
        result = self.report()
        known = result.checks[0]
        self.assertTrue(known.is_intruding)
        pending = replace(
            known, obstacle=replace(known.obstacle, record=replace(known.obstacle.record, name="pending obstacle")),
            is_vertical_penetration=None, vertical_reason="missing DER height", height_difference_m=None,
        )
        result = replace(result, checks=[known, pending])
        text, workbook = self.workbook_text(result)
        self.assertIn("test obstacle", text)
        self.assertIn("pending obstacle", text)
        self.assertIn("missing DER height", text)
        self.assertNotIn("无控制障碍物", text)
        summary = dict(workbook["校核摘要"].values)
        self.assertIn("校核不完整", summary["校核完整性"])

    def test_all_runways_skipped_are_listed_on_first_sheet(self):
        self.sql("DELETE FROM runway WHERE identifier='RW27'")
        result = self.report()
        self.assertFalse(result.areas)
        text, _ = self.workbook_text(result)
        self.assertIn("09跑道", text)
        self.assertIn("未完成校核", text)
        self.assertNotIn("无控制障碍物", text)
        self.assertNotIn("未选择跑道", text)

    def test_height_only_recalculation_cannot_erase_failed_screening_sources(self):
        from runway_path_builder.services.obstacle_check import retain_screening_diagnostics
        screening = locate_manual_point_nearby_airports(self.db, 0, .009, self.params)
        screening = replace(screening, database_warnings=["backup unavailable"])
        final = locate_manual_ft_obstacle_for_airport(self.db, "ZABC", 0, .009, 500, self.params)
        merged = retain_screening_diagnostics(final, screening)
        self.assertTrue(merged.matches)
        self.assertFalse(merged.search_complete)
        self.assertIn("backup unavailable", merged.search_warnings)

    def test_eosid_control_explanation_survives_final_height_result(self):
        from runway_path_builder.services.obstacle_check import _CheckArea, _check_manual_ft_obstacle_against_area, ManualFtObstacle
        from test_eosid_safety_fixes import make_area, point_xy
        area = make_area(
            [point_xy(0, 0), point_xy(10000, 0), point_xy(10000, 1000), point_xy(0, 1000)],
            width=700, splay=.02, maximum=900,
        )
        point = point_xy(500, 600)
        result = _check_manual_ft_obstacle_against_area(
            ManualFtObstacle(point.lat, point.lon, 400, 121.92), _CheckArea(area, 0, 0)
        )
        self.assertTrue(result.is_intruding)
        self.assertIn("最严格", result.final_reason)


if __name__ == "__main__":
    unittest.main()
