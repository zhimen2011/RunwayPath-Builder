import math
import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.services.geometry import (
    GeoPoint,
    bearing_deg,
    destination_point,
    haversine_m,
    project_point_to_track,
    validate_lat_lon,
)


class GeometryTest(unittest.TestCase):
    def test_destination_point_keeps_requested_distance(self):
        start_lat = 22.6256
        start_lon = 113.8181

        end = destination_point(start_lat, start_lon, 156.0, 1_000.0)
        distance = haversine_m(start_lat, start_lon, end.lat, end.lon)

        self.assertAlmostEqual(distance, 1_000.0, delta=0.5)

    def test_bearing_round_trip_is_close(self):
        start_lat = 22.6256
        start_lon = 113.8181
        end = destination_point(start_lat, start_lon, 90.0, 500.0)

        self.assertAlmostEqual(bearing_deg(start_lat, start_lon, end.lat, end.lon), 90.0, delta=0.1)

    def test_invalid_coordinates_raise_clear_error(self):
        with self.assertRaises(ValueError):
            validate_lat_lon(math.inf, 113.0)

        with self.assertRaises(ValueError):
            validate_lat_lon(22.0, 181.0)

    def test_project_point_to_track_returns_along_and_right_side_offsets(self):
        start = GeoPoint(0.0, 0.0)
        centerline_point = destination_point(0.0, 0.0, 90.0, 1_000.0)
        right_side_point = destination_point(
            centerline_point.lat,
            centerline_point.lon,
            180.0,
            100.0,
        )

        projection = project_point_to_track(start, 90.0, right_side_point)

        self.assertAlmostEqual(projection.along_track_m, 1_000.0, delta=0.5)
        self.assertAlmostEqual(projection.cross_track_m, 100.0, delta=0.5)

    def test_haversine_handles_exact_antipodes(self):
        distance = haversine_m(0.0, 0.0, 0.0, 180.0)
        self.assertTrue(math.isfinite(distance))
        self.assertGreater(distance, 20_000_000.0)


if __name__ == "__main__":
    unittest.main()
