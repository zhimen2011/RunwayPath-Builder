import re
import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.exporters.kml_exporter import (
    build_combined_path_areas_kml,
    build_path_area_kml,
)
from runway_path_builder.parsers.nav_records import RunwayRecord
from runway_path_builder.services.runway_path_area import (
    PathAreaParameters,
    build_runway_path_area,
)


class KmlExporterTest(unittest.TestCase):
    def test_kml_contains_centerline_boundaries_and_polygon(self):
        runway = RunwayRecord(
            airport_icao="ZGSZ",
            runway_id="15",
            latitude=22.6256,
            longitude=113.8181,
            bearing=156.0,
        )
        area = build_runway_path_area(
            runway,
            PathAreaParameters(length_m=500.0, step_m=500.0),
        )

        kml = build_path_area_kml(area)

        self.assertIn("<name>ZGSZ RWY 15 Takeoff Path Area</name>", kml)
        self.assertIn("<name>Centerline</name>", kml)
        self.assertIn("<name>Left Boundary</name>", kml)
        self.assertIn("<name>Right Boundary</name>", kml)
        self.assertIn("<name>Path Area</name>", kml)
        self.assertIn("<Polygon>", kml)
        self.assertIn("<fill>0</fill>", kml)
        self.assertIn("<color>00000000</color>", kml)

    def test_kml_coordinates_use_longitude_latitude_order(self):
        runway = RunwayRecord(
            airport_icao="ZGSZ",
            runway_id="15",
            latitude=22.6256,
            longitude=113.8181,
            bearing=156.0,
        )
        area = build_runway_path_area(
            runway,
            PathAreaParameters(length_m=500.0, step_m=500.0),
        )

        kml = build_path_area_kml(area)
        first_coordinate = re.search(r"<coordinates>\s*([^<\s]+)", kml).group(1)
        lon, lat, _alt = [float(part) for part in first_coordinate.split(",")]

        self.assertAlmostEqual(lon, runway.longitude)
        self.assertAlmostEqual(lat, runway.latitude)

    def test_combined_kml_groups_areas_by_runway_folder(self):
        runway = RunwayRecord(
            airport_icao="ZGSZ",
            runway_id="15",
            latitude=22.6256,
            longitude=113.8181,
            bearing=156.0,
        )
        area = build_runway_path_area(
            runway,
            PathAreaParameters(length_m=500.0, step_m=500.0),
        )

        kml = build_combined_path_areas_kml([area], "Combined")

        self.assertIn("<name>Combined</name>", kml)
        self.assertIn("<Folder><name>RWY 15</name>", kml)
        self.assertIn("<name>Centerline</name>", kml)


if __name__ == "__main__":
    unittest.main()
