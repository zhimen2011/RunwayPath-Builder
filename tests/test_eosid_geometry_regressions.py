import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.services.eosid_route_area import _point_in_polygon, _sample_centerline
from runway_path_builder.services.geometry import GeoPoint, haversine_m


class EosidGeometryRegressionTest(unittest.TestCase):
    def test_polygon_crossing_antimeridian_contains_nearby_point_only(self):
        polygon = [
            GeoPoint(1.0, 179.8),
            GeoPoint(1.0, -179.8),
            GeoPoint(-1.0, -179.8),
            GeoPoint(-1.0, 179.8),
        ]
        self.assertTrue(_point_in_polygon(GeoPoint(0.0, 179.95), polygon))
        self.assertFalse(_point_in_polygon(GeoPoint(0.0, 0.0), polygon))

    def test_sampled_centerline_interpolates_altitude_with_distance(self):
        start = GeoPoint(0.0, 0.0, 0.0, 0.0)
        end = GeoPoint(0.0, 0.0044966, 500.0, haversine_m(0.0, 0.0, 0.0, 0.0044966))
        samples = _sample_centerline([start, end], 200.0)
        self.assertGreater(len(samples), 2)
        self.assertGreater(samples[1].alt_m, 0.0)
        self.assertLess(samples[1].alt_m, 500.0)
        self.assertAlmostEqual(samples[-1].alt_m, 500.0)


if __name__ == "__main__":
    unittest.main()
