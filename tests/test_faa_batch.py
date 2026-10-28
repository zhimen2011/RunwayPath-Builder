"""Offline checks for per-ASN batch state, geometry and cancellation."""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.parsers.faa_case import parse_faa_case_xml
from runway_path_builder.services.faa_batch import (
    FaaBatchResult,
    check_faa_batch,
    query_faa_batch,
    reset_faa_batch_screening,
    screen_faa_batch,
    set_faa_batch_height,
)
from runway_path_builder.services.geometry import destination_point
from runway_path_builder.services.obstacle_check import (
    EosidWarning,
    ManualObstaclePoint,
    NearbyAirportHorizontalSearchResult,
    NearbySearchDatabase,
    locate_manual_ft_obstacle_nearby_databases,
    locate_manual_point_nearby_databases,
)
from runway_path_builder.services.runway_path_area import PathAreaParameters
from runway_path_builder.storage.eosid_route_store import StoredEosidRoute


def record_for(asn, *, latitude=0.0, longitude=0.0, height=200.0):
    height_xml = "" if height is None else f"<amslOverallHeightProposed>{height}</amslOverallHeightProposed>"
    return parse_faa_case_xml(
        f"<caseData><NRACase><asn>{asn}</asn><latitude>{latitude}</latitude>"
        f"<longitude>{longitude}</longitude>{height_xml}</NRACase></caseData>", asn,
    )


class FaaBatchTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "nav.sqlite"
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                "CREATE TABLE airport (airport_id INTEGER PRIMARY KEY, identifier TEXT, latitude REAL,"
                "longitude REAL, elevation REAL, magnetic_variation REAL)"
            )
            connection.execute(
                "CREATE TABLE runway (runway_id INTEGER PRIMARY KEY, airport_id INTEGER, identifier TEXT,"
                "length REAL, bearing REAL, elevation REAL, latitude REAL, longitude REAL, width REAL,"
                "threshold_displacement_distance REAL)"
            )
            connection.execute("INSERT INTO airport VALUES (1, 'ZABC', 0, 0, 100, 0)")
            connection.execute("INSERT INTO runway VALUES (1, 1, 'RW09', 3000, 90, 100, 0, 0, 45, 0)")
            connection.execute("INSERT INTO runway VALUES (2, 1, 'RW27', 3000, 270, 100, 0, 0, 45, 0)")
        connection.close()
        self.database = NearbySearchDatabase(self.path, "Test NAV", "nav-one")
        self.parameters = PathAreaParameters(
            length_m=2000.0, initial_half_width_m=90.0, splay_ratio=0.0, max_half_width_m=90.0, step_m=500.0,
        )
        self.batch = FaaBatchResult.from_input("2026-AWP-1326 THRU 1330-NRA")
        self.inside = destination_point(0.0, 0.0, 90.0, 500.0)
        self.outside = destination_point(0.0, 0.0, 0.0, 500.0)

    def query(self, batch=None, *, missing_height=False):
        batch = batch or self.batch
        records = [
            record_for(item.asn, latitude=self.inside.lat if index < 2 else self.outside.lat,
                       longitude=self.inside.lon if index < 2 else self.outside.lon,
                       height=None if missing_height and index == 0 else 200.0 + index * 100)
            for index, item in enumerate(batch.items)
        ]
        with patch("runway_path_builder.services.faa_batch.fetch_faa_case", side_effect=records):
            return query_faa_batch(batch)

    def screened(self, *, missing_height=False):
        return screen_faa_batch(self.query(missing_height=missing_height), [self.database], self.parameters)

    def test_each_asn_queried_once_in_order_with_own_height(self):
        records = [record_for(item.asn, height=index * 100) for index, item in enumerate(self.batch.items)]
        progress = []
        with patch("runway_path_builder.services.faa_batch.fetch_faa_case", side_effect=records) as fetch:
            result = query_faa_batch(self.batch, progress_callback=lambda *args: progress.append(args))
        self.assertEqual([call.args for call in fetch.call_args_list], [(item.asn,) for item in self.batch.items])
        self.assertEqual([item.elevation_ft for item in result.items], [0, 100, 200, 300, 400])
        self.assertEqual(progress[-1][0], 100)
        self.assertIn("5 个待初筛", result.summary)

    def test_two_inside_two_outside_and_one_failure_preserve_all_asns(self):
        records = [record_for(item.asn, latitude=self.inside.lat if index < 2 else self.outside.lat,
                              longitude=self.inside.lon if index < 2 else self.outside.lon)
                   for index, item in enumerate(self.batch.items)]
        records[-1] = ValueError("FAA 维护页面")
        with patch("runway_path_builder.services.faa_batch.fetch_faa_case", side_effect=records):
            queried = query_faa_batch(self.batch)
        result = screen_faa_batch(queried, [self.database], self.parameters)
        self.assertEqual(len(result.items), 5)
        self.assertEqual(sum(bool(item.screening and item.screening.matches) for item in result.items), 2)
        self.assertIn("2 个命中，2 个未命中，1 个查询失败", result.summary)
        self.assertEqual(result.items[-1].screening_status, "待查询")
        checked = check_faa_batch(result)
        self.assertEqual(len(checked.matches), 2)
        self.assertEqual({match.check.obstacle.original_input for match in checked.matches},
                         {self.batch.items[0].asn, self.batch.items[1].asn})

    def test_retry_only_queries_failed_or_unqueried_and_keeps_screened_success(self):
        result = self.screened()
        failed = replace(result.items[-1], record=None, query_error="timeout", screening=None)
        result = replace(result, items=result.items[:-1] + (failed,))
        with patch("runway_path_builder.services.faa_batch.fetch_faa_case",
                   return_value=record_for(failed.asn)) as fetch:
            retried = query_faa_batch(result, retry_only=True)
        fetch.assert_called_once_with(failed.asn)
        self.assertIs(retried.snapshot, result.snapshot)
        self.assertIs(retried.items[0], result.items[0])
        self.assertIsNone(retried.items[-1].screening)
        self.assertEqual(retried.items[-1].query_status, "查询成功")

    def test_query_cancellation_keeps_completed_and_leaves_rest_unqueried(self):
        fetched = []
        def fetch(asn):
            fetched.append(asn)
            return record_for(asn)
        with patch("runway_path_builder.services.faa_batch.fetch_faa_case", side_effect=fetch):
            result = query_faa_batch(self.batch, cancel_check=lambda: len(fetched) == 2)
        self.assertTrue(result.cancelled)
        self.assertEqual([item.query_status for item in result.items],
                         ["查询成功", "查询成功", "未查询", "未查询", "未查询"])
        with patch("runway_path_builder.services.faa_batch.fetch_faa_case", side_effect=record_for) as fetch:
            retried = query_faa_batch(result, retry_only=True)
        self.assertEqual(fetch.call_count, 3)
        self.assertFalse(retried.cancelled)

    def test_query_rejects_mismatched_asn_and_continues(self):
        with patch("runway_path_builder.services.faa_batch.fetch_faa_case",
                   return_value=record_for(self.batch.items[0].asn)):
            result = query_faa_batch(self.batch)
        self.assertEqual(result.items[0].query_status, "查询成功")
        self.assertEqual(result.items[1].query_status, "查询失败")
        self.assertIn("ASN 与请求不一致", result.items[1].query_error)

    def test_query_cancel_during_last_fetch_preserves_record_and_cancelled_flag(self):
        cancelled = []
        batch = FaaBatchResult.from_input("2026-AWP-1326-NRA")
        def fetch(asn):
            cancelled.append(True)
            return record_for(asn)
        with patch("runway_path_builder.services.faa_batch.fetch_faa_case", side_effect=fetch):
            result = query_faa_batch(batch, cancel_check=lambda: bool(cancelled))
        self.assertTrue(result.cancelled)
        self.assertEqual(result.items[0].query_status, "查询成功")

    def test_missing_height_skips_only_that_item_and_override_is_local(self):
        screened = self.screened(missing_height=True)
        checked = check_faa_batch(screened)
        self.assertEqual(checked.items[0].height_status, "待补总高")
        self.assertIsNone(checked.items[0].final_result)
        self.assertEqual(checked.items[1].final_result.obstacle.elevation_ft, 300.0)
        self.assertIn("1 个待补总高", checked.summary)
        updated = set_faa_batch_height(checked, checked.items[0].asn, 750.0)
        self.assertIs(updated.items[1].final_result, checked.items[1].final_result)
        self.assertTrue(updated.items[0].height_overridden)
        completed = check_faa_batch(updated)
        self.assertEqual(completed.items[0].final_result.obstacle.elevation_ft, 750.0)
        self.assertEqual(completed.items[1].final_result.obstacle.elevation_ft, 300.0)
        self.assertEqual(completed.items[0].record.calculation_height_ft, None)

    def test_invalid_heights_rejected_without_modifying_batch(self):
        checked = check_faa_batch(self.screened())
        for value in (float("nan"), float("inf")):
            with self.assertRaisesRegex(ValueError, "有效数字"):
                set_faa_batch_height(checked, checked.items[0].asn, value)
        with self.assertRaisesRegex(ValueError, "没有编号"):
            set_faa_batch_height(checked, "2026-AWP-999-NRA", 100)
        cleared = set_faa_batch_height(checked, checked.items[0].asn, None)
        self.assertEqual(cleared.items[0].height_status, "待补总高")
        self.assertIsNotNone(checked.items[0].final_result)

    def test_final_uses_exact_screened_sources_and_each_asn_height(self):
        screened = self.screened()
        with patch("runway_path_builder.services.faa_batch.locate_manual_ft_obstacle_nearby_databases",
                   wraps=locate_manual_ft_obstacle_nearby_databases) as check:
            check_faa_batch(screened)
        self.assertEqual(check.call_count, 2)
        for call in check.call_args_list:
            self.assertEqual(call.args[0], (self.database,))
            self.assertTrue(call.kwargs["force_all_databases"])
        self.assertEqual([call.args[3] for call in check.call_args_list], [200.0, 300.0])

    def test_warning_without_hit_is_never_reported_as_clear_miss(self):
        queried = self.query()
        def warn(*args, **kwargs):
            return NearbyAirportHorizontalSearchResult(
                point=ManualObstaclePoint(args[1], args[2]), candidate_radius_m=100000.0,
                candidate_airport_icaos=[], matches=[], searched_database_ids=["nav-one"],
                searched_database_names=["Test NAV"], database_warnings=["备用库读取失败"],
                eosid_warnings=[EosidWarning("Route", "ZABC", "09", "无法读取")],
            )
        with patch("runway_path_builder.services.faa_batch.locate_manual_point_nearby_databases", side_effect=warn):
            result = screen_faa_batch(queried, [self.database], self.parameters)
        self.assertEqual(result.items[0].screening_status, "检索不完整，需复核")
        self.assertIn("5 个检索不完整需复核", result.summary)
        self.assertIn("0 个未命中", result.summary)
        self.assertIn("备用库读取失败", result.items[0].warnings)
        self.assertIn("Route", result.items[0].warnings)

    def test_unavailable_backup_database_is_visible_as_warning(self):
        missing = NearbySearchDatabase(self.path.parent / "missing.sqlite", "Missing backup", "missing")
        result = screen_faa_batch(self.query(), [self.database, missing], self.parameters)
        self.assertIn("Missing backup", result.items[-1].warnings)
        self.assertEqual(result.items[-1].screening_status, "检索不完整，需复核")

    def test_screening_failure_does_not_abort_other_points(self):
        queried = self.query()
        def screen(*args, **kwargs):
            if kwargs["original_input"] == queried.items[0].asn:
                raise ValueError("主导航库读取失败")
            return locate_manual_point_nearby_databases(*args, **kwargs)
        with patch("runway_path_builder.services.faa_batch.locate_manual_point_nearby_databases", side_effect=screen):
            result = screen_faa_batch(queried, [self.database], self.parameters)
        self.assertIsNone(result.items[0].screening)
        self.assertIn("主导航库读取失败", result.items[0].screening_error)
        self.assertTrue(result.items[1].screening.matches)

    def test_screen_and_calculation_cancel_without_committing_partial_batch(self):
        queried = self.query()
        progress = []
        with self.assertRaises(InterruptedError):
            screen_faa_batch(queried, [self.database], self.parameters,
                             progress_callback=lambda *_: progress.append(True), cancel_check=lambda: bool(progress))
        self.assertTrue(all(item.screening is None for item in queried.items))
        screened = self.screened()
        progress.clear()
        with self.assertRaises(InterruptedError):
            check_faa_batch(screened, progress_callback=lambda *_: progress.append(True),
                            cancel_check=lambda: bool(progress))
        self.assertTrue(all(item.final_result is None for item in screened.items))

    def test_final_failure_is_local_and_no_stale_success_remains(self):
        screened = self.screened()
        def check(*args, **kwargs):
            if kwargs["original_input"] == screened.items[0].asn:
                raise ValueError("database changed")
            return locate_manual_ft_obstacle_nearby_databases(*args, **kwargs)
        with patch("runway_path_builder.services.faa_batch.locate_manual_ft_obstacle_nearby_databases", side_effect=check):
            result = check_faa_batch(screened)
        self.assertEqual(result.items[0].height_status, "计算失败")
        self.assertIsNone(result.items[0].final_result)
        self.assertIsNotNone(result.items[1].final_result)
        self.assertIn("1 个计算失败", result.summary)

    def test_removed_screened_database_does_not_silently_use_another(self):
        screened = self.screened()
        self.path.unlink()
        result = check_faa_batch(screened)
        self.assertIn("已不可用", result.items[0].final_error)
        self.assertEqual(len(result.matches), 0)

    def test_snapshot_copies_mutable_eosid_points(self):
        route = StoredEosidRoute(
            "route", "ZABC", "09", "27", "Test route", "unused.kml", "source.kml", "",
            [{"lat": 0.0, "lon": 0.0}, {"lat": self.inside.lat, "lon": self.inside.lon}],
            0.0, "direct",
        )
        result = screen_faa_batch(self.query(), [self.database], self.parameters, eosid_routes=[route])
        route.points[0]["lat"] = 30
        self.assertEqual(result.snapshot.eosid_routes[0].points[0]["lat"], 0.0)

    def test_reset_preserves_query_and_overrides_only(self):
        checked = check_faa_batch(self.screened())
        checked = set_faa_batch_height(checked, checked.items[0].asn, 999.0)
        reset = reset_faa_batch_screening(checked)
        self.assertIsNone(reset.snapshot)
        self.assertEqual(reset.items[0].elevation_ft, 999.0)
        self.assertTrue(reset.items[0].height_overridden)
        self.assertIs(reset.items[0].record, checked.items[0].record)
        self.assertTrue(all(item.screening is None and item.final_result is None for item in reset.items))

    def test_selected_details_keep_full_audit_and_asn_identity(self):
        checked = check_faa_batch(self.screened())
        chosen = checked.items[1].asn
        selected = replace(checked, export_selection=((chosen, "matches", 0),))
        self.assertEqual(len(selected.items), 5)
        rows = list(selected.iter_final_results())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], 1)
        self.assertEqual(rows[0][1].asn, chosen)
        self.assertEqual(len(selected.matches), 1)
        self.assertEqual(len(checked.matches), 2)

    def test_empty_final_selection_yields_no_details(self):
        selected = replace(check_faa_batch(self.screened()), export_selection=())
        self.assertEqual(list(selected.iter_final_results()), [])
        self.assertEqual(len(selected.items), 5)


if __name__ == "__main__":
    unittest.main()
