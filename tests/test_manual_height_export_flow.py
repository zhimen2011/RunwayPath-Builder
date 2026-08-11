import sys
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.services.obstacle_check import (
    ManualFtObstacle,
    ManualReferencePolarFtBatchResult,
    ManualReferencePolarFtPointResult,
    ManualRunwayPolarFtBatchResult,
    ManualRunwayPolarFtPointResult,
    locate_manual_point_nearby_databases,
    NearbyAirportManualFtSearchResult,
    NearbySearchDatabase,
)
from runway_path_builder.services.runway_path_area import PathAreaParameters
from runway_path_builder.ui.main_window import MainWindow, _ManualSearchWorker


class ManualHeightExportFlowTest(unittest.TestCase):
    def test_direct_coordinate_height_check_does_not_export(self):
        result = _manual_result(matches=["m0"], reviews=[])
        window = _WindowHarness()

        with patch(
            "runway_path_builder.ui.main_window.locate_manual_ft_obstacle_nearby_databases",
            return_value=result,
        ) as locate:
            MainWindow._run_manual_ft_obstacle_search(
                window,
                SimpleNamespace(latitude=35.0, longitude=139.0, original_input="test"),
                200.0,
            )

        locate.assert_called_once()
        self.assertIs(locate.call_args.args[0], window.search_databases)
        self.assertIs(window.manual_final_result, result)
        self.assertTrue(window.export_controls_enabled)
        self.assertIsNone(window.last_generated_output_dir)
        self.assertIs(window.nearby_obstacle_table.manual_result, result)
        self.assertIn("可选择并导出结果", window.status_bar.messages[-1])
        self.assertFalse(any("Excel:" in item or "KML:" in item for item in window.logs))

    def test_direct_coordinate_height_check_uses_real_nearby_database_sequence(self):
        """Exercise the H1 UI-to-service boundary without mocking the search."""
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "nav.sqlite"
            _create_minimal_navigation_database(database_path)
            window = _RealWindowHarness(database_path)

            MainWindow._run_manual_ft_obstacle_search(
                window,
                SimpleNamespace(latitude=0.0, longitude=0.020, original_input="0.0,0.020"),
                200.0,
            )

        self.assertIsNotNone(window.manual_final_result)
        self.assertEqual(len(window.manual_final_result.matches), 1)
        self.assertEqual(window.manual_final_result.matches[0].airport_icao, "ZABC")
        self.assertTrue(window.export_controls_enabled)

    def test_manual_final_worker_uses_real_job_snapshot_without_mocking_search(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "nav.sqlite"
            _create_minimal_navigation_database(database_path)
            window = _RealWindowHarness(database_path)
            window.manual_screening_result = locate_manual_point_nearby_databases(
                window.search_databases,
                0.0,
                0.020,
                window._parameters(),
            )
            job = MainWindow._manual_final_job(window, 200.0)
            worker = _ManualSearchWorker(job)
            results = []
            worker.succeeded.connect(results.append)

            worker.run()

        self.assertEqual(len(results), 1)
        self.assertEqual(len(results[0].matches), 1)
        self.assertEqual(results[0].matches[0].source_database_id, "test")

    def test_runway_polar_height_check_does_not_export(self):
        result = ManualRunwayPolarFtBatchResult(
            source_airport_icao="RJTT",
            source_runway_id="34R",
            elevation_ft=200.0,
            point_results=[
                ManualRunwayPolarFtPointResult(
                    source_point=object(),
                    search_result=_manual_result(matches=["m0"], reviews=[]),
                )
            ],
        )
        window = _WindowHarness()

        with patch(
            "runway_path_builder.ui.main_window.locate_manual_runway_polar_ft_points_nearby_databases",
            return_value=result,
        ) as locate:
            MainWindow._run_manual_runway_polar_ft_obstacle_search(
                window,
                SimpleNamespace(points=[object()]),
                200.0,
            )

        locate.assert_called_once()
        self.assertIs(window.manual_final_result, result)
        self.assertTrue(window.export_controls_enabled)
        self.assertIsNone(window.last_generated_output_dir)
        self.assertIs(window.nearby_obstacle_table.runway_polar_result, result)
        self.assertIn("可选择并导出结果", window.status_bar.messages[-1])
        self.assertFalse(any("Excel:" in item or "KML:" in item for item in window.logs))

    def test_reference_polar_height_check_does_not_export(self):
        result = ManualReferencePolarFtBatchResult(
            source_airport_icao="RJTT",
            reference_latitude=35.0,
            reference_longitude=139.0,
            magnetic_variation_deg=-7.0,
            elevation_ft=200.0,
            point_results=[
                ManualReferencePolarFtPointResult(
                    source_point=object(),
                    search_result=_manual_result(matches=["m0"], reviews=[]),
                )
            ],
        )
        window = _WindowHarness()

        with patch(
            "runway_path_builder.ui.main_window.locate_manual_reference_polar_ft_points_for_airport",
            return_value=result,
        ) as locate:
            MainWindow._run_manual_reference_polar_ft_obstacle_search(
                window,
                SimpleNamespace(points=[object()]),
                200.0,
            )

        locate.assert_called_once()
        self.assertIs(window.manual_final_result, result)
        self.assertTrue(window.export_controls_enabled)
        self.assertIsNone(window.last_generated_output_dir)
        self.assertIs(window.nearby_obstacle_table.reference_polar_result, result)
        self.assertIn("可选择并导出结果", window.status_bar.messages[-1])
        self.assertFalse(any("Excel:" in item or "KML:" in item for item in window.logs))


class _WindowHarness:
    def __init__(self):
        self.logs = []
        self.status_bar = _StatusBar()
        self.nearby_obstacle_table = _ResultTable()
        self.manual_final_result = None
        self.last_generated_output_dir = None
        self.export_controls_enabled = None
        self.search_databases = [object()]

    def _active_nav_db_path(self):
        return Path("nav.sqlite")

    def _nearby_search_databases(self):
        return self.search_databases

    def _nearby_search_databases_for_result(self, _result):
        return self.search_databases

    def _parameters(self):
        return object()

    def _stored_eosid_routes(self):
        return []

    def _output_dir(self):
        raise AssertionError("height check must not request an output directory")

    def _export_manual_ft_result(self, *args, **kwargs):
        raise AssertionError("height check must not export direct-coordinate results")

    def _export_manual_runway_polar_ft_result(self, *args, **kwargs):
        raise AssertionError("height check must not export runway-polar results")

    def _export_manual_reference_polar_ft_result(self, *args, **kwargs):
        raise AssertionError("height check must not export reference-polar results")

    def _set_manual_result_export_controls(self, enabled):
        self.export_controls_enabled = enabled

    def _log(self, message):
        self.logs.append(message)

    def statusBar(self):
        return self.status_bar


class _RealWindowHarness(_WindowHarness):
    def __init__(self, database_path: Path):
        super().__init__()
        self.search_databases = [NearbySearchDatabase(database_path, "测试导航库", "test")]

    def _parameters(self):
        return PathAreaParameters(length_m=5_000.0, step_m=250.0)


def _create_minimal_navigation_database(path: Path) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            """
            CREATE TABLE airport (
                airport_id INTEGER PRIMARY KEY,
                identifier TEXT NOT NULL,
                latitude REAL NOT NULL,
                longitude REAL NOT NULL,
                elevation REAL,
                magnetic_variation REAL
            );
            CREATE TABLE runway (
                runway_id INTEGER PRIMARY KEY,
                airport_id INTEGER NOT NULL,
                identifier TEXT NOT NULL,
                latitude REAL NOT NULL,
                longitude REAL NOT NULL,
                bearing REAL NOT NULL,
                elevation REAL,
                length REAL,
                width REAL,
                threshold_displacement_distance REAL
            );
            """
        )
        connection.execute(
            "INSERT INTO airport VALUES (?, ?, ?, ?, ?, ?)",
            (1, "ZABC", 0.0, 0.0, 100.0, 0.0),
        )
        connection.executemany(
            "INSERT INTO runway VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (1, 1, "09", 0.0, 0.0, 90.0, 100.0, 2_000.0, 45.0, 0.0),
                (2, 1, "27", 0.0, 0.010, 270.0, 100.0, 2_000.0, 45.0, 0.0),
            ],
        )
        connection.commit()
    finally:
        connection.close()


class _StatusBar:
    def __init__(self):
        self.messages = []

    def showMessage(self, message):
        self.messages.append(message)


class _ResultTable:
    def __init__(self):
        self.manual_result = None
        self.runway_polar_result = None
        self.reference_polar_result = None

    def show_manual_ft_nearby_result(self, result):
        self.manual_result = result

    def show_runway_polar_ft_result(self, result):
        self.runway_polar_result = result

    def show_reference_polar_ft_result(self, result):
        self.reference_polar_result = result


def _manual_result(matches, reviews):
    return NearbyAirportManualFtSearchResult(
        obstacle=ManualFtObstacle(
            latitude=35.0,
            longitude=139.0,
            elevation_ft=200.0,
            elevation_m=60.96,
            original_input="test",
        ),
        candidate_radius_m=100_000.0,
        candidate_airport_icaos=["RJTT"],
        matches=list(matches),
        manual_reviews=list(reviews),
    )


if __name__ == "__main__":
    unittest.main()
