import sys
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
    NearbyAirportManualFtSearchResult,
)
from runway_path_builder.ui.main_window import MainWindow


class ManualHeightExportFlowTest(unittest.TestCase):
    def test_direct_coordinate_height_check_does_not_export(self):
        result = _manual_result(matches=["m0"], reviews=[])
        window = _WindowHarness()

        with patch(
            "runway_path_builder.ui.main_window.locate_manual_ft_obstacle_nearby_airports",
            return_value=result,
        ) as locate:
            MainWindow._run_manual_ft_obstacle_search(
                window,
                SimpleNamespace(latitude=35.0, longitude=139.0, original_input="test"),
                200.0,
            )

        locate.assert_called_once()
        self.assertIs(window.manual_final_result, result)
        self.assertTrue(window.export_controls_enabled)
        self.assertIsNone(window.last_generated_output_dir)
        self.assertIs(window.nearby_obstacle_table.manual_result, result)
        self.assertIn("可选择并导出结果", window.status_bar.messages[-1])
        self.assertFalse(any("Excel:" in item or "KML:" in item for item in window.logs))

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
            "runway_path_builder.ui.main_window.locate_manual_runway_polar_ft_points_nearby_airports",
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

    def _active_nav_db_path(self):
        return Path("nav.sqlite")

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
