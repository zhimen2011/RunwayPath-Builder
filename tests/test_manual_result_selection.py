import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.services.manual_result_selection import (
    MANUAL_REVIEWS_COLLECTION,
    MATCHES_COLLECTION,
    NEARBY_MANUAL_FT_KIND,
    REFERENCE_POLAR_FT_KIND,
    RUNWAY_POLAR_FT_KIND,
    ManualResultSelectionRef,
    filter_manual_final_result,
    manual_final_result_row_count,
)
from runway_path_builder.services.obstacle_check import (
    ManualFtObstacle,
    ManualReferencePolarFtBatchResult,
    ManualReferencePolarFtPointResult,
    ManualRunwayPolarFtBatchResult,
    ManualRunwayPolarFtPointResult,
    NearbyAirportManualFtSearchResult,
)


class ManualResultSelectionTest(unittest.TestCase):
    def test_filters_direct_manual_ft_result_by_selected_rows(self):
        result = _manual_result(matches=["m0", "m1"], reviews=["r0", "r1"])

        filtered = filter_manual_final_result(
            result,
            [
                ManualResultSelectionRef(NEARBY_MANUAL_FT_KIND, MATCHES_COLLECTION, 1),
                ManualResultSelectionRef(NEARBY_MANUAL_FT_KIND, MANUAL_REVIEWS_COLLECTION, 0),
            ],
        )

        self.assertEqual(filtered.matches, ["m1"])
        self.assertEqual(filtered.manual_reviews, ["r0"])
        self.assertEqual(manual_final_result_row_count(filtered), 2)

    def test_filters_runway_polar_result_by_point_and_row(self):
        first = ManualRunwayPolarFtPointResult(
            source_point=object(),
            search_result=_manual_result(matches=["p0m0"], reviews=["p0r0"]),
        )
        second = ManualRunwayPolarFtPointResult(
            source_point=object(),
            search_result=_manual_result(matches=["p1m0", "p1m1"], reviews=[]),
        )
        result = ManualRunwayPolarFtBatchResult(
            source_airport_icao="RJTT",
            source_runway_id="34R",
            elevation_ft=200.0,
            point_results=[first, second],
        )

        filtered = filter_manual_final_result(
            result,
            [
                ManualResultSelectionRef(
                    RUNWAY_POLAR_FT_KIND,
                    MANUAL_REVIEWS_COLLECTION,
                    0,
                    point_index=0,
                ),
                ManualResultSelectionRef(
                    RUNWAY_POLAR_FT_KIND,
                    MATCHES_COLLECTION,
                    1,
                    point_index=1,
                ),
            ],
        )

        self.assertEqual(len(filtered.point_results), 2)
        self.assertEqual(filtered.point_results[0].search_result.matches, [])
        self.assertEqual(filtered.point_results[0].search_result.manual_reviews, ["p0r0"])
        self.assertEqual(filtered.point_results[1].search_result.matches, ["p1m1"])
        self.assertEqual(filtered.point_results[1].search_result.manual_reviews, [])
        self.assertEqual(manual_final_result_row_count(filtered), 2)

    def test_filters_reference_polar_result_by_point_and_row(self):
        first = ManualReferencePolarFtPointResult(
            source_point=object(),
            search_result=_manual_result(matches=["p0m0"], reviews=[]),
        )
        second = ManualReferencePolarFtPointResult(
            source_point=object(),
            search_result=_manual_result(matches=["p1m0"], reviews=["p1r0"]),
        )
        result = ManualReferencePolarFtBatchResult(
            source_airport_icao="RJTT",
            reference_latitude=35.0,
            reference_longitude=139.0,
            magnetic_variation_deg=-7.0,
            elevation_ft=200.0,
            point_results=[first, second],
        )

        filtered = filter_manual_final_result(
            result,
            [
                ManualResultSelectionRef(
                    REFERENCE_POLAR_FT_KIND,
                    MANUAL_REVIEWS_COLLECTION,
                    0,
                    point_index=1,
                )
            ],
        )

        self.assertEqual(len(filtered.point_results), 1)
        self.assertEqual(filtered.point_results[0].search_result.matches, [])
        self.assertEqual(filtered.point_results[0].search_result.manual_reviews, ["p1r0"])
        self.assertEqual(manual_final_result_row_count(filtered), 1)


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
