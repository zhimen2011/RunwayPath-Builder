import math
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.exporters.kml_exporter import build_path_area_kml
from runway_path_builder.parsers.manual_polar_parser import (
    parse_manual_runway_polar_columns,
    parse_manual_runway_polar_entries,
)
from runway_path_builder.parsers.nav_records import RunwayRecord
from runway_path_builder.services.geometry import (
    EARTH_RADIUS_M, GeoPoint, bearing_deg, destination_point, haversine_m,
    project_point_to_track, track_bearing_at,
)
from runway_path_builder.services.obstacle_check import _assess_horizontal_position
from runway_path_builder.services.runway_path_area import (
    PathAreaParameters, build_runway_path_area, half_width_at,
)


class PolarInputSafetyTest(unittest.TestCase):
    def test_decimal_forms_and_units_in_all_three_inputs(self):
        for number, expected in ((".5", 0.5), ("5.", 5.0), ("+1", 1.0)):
            with self.subTest(number=number):
                for entry in (
                    parse_manual_runway_polar_columns(f"{number} DEG", f"{number} M")[0],
                    parse_manual_runway_polar_entries(f"{number} DEG, {number} METRES")[0],
                    parse_manual_runway_polar_entries(
                        f"DIST {number}METERS, MAG BRG {number} DEGREES"
                    )[0],
                ):
                    self.assertEqual(entry.magnetic_bearing_deg, expected)
                    self.assertEqual(entry.distance_m, expected)
        entry = parse_manual_runway_polar_columns("90度", "1米")[0]
        self.assertEqual((entry.magnetic_bearing_deg, entry.distance_m), (90, 1))

    def test_non_metre_units_are_never_reinterpreted_as_metres(self):
        for distance in ("1.5KM", "1 NM", "100 FT", ".5 km", "1.5 KILOMETRES", "1 FEET"):
            for text in (f"90 {distance}", f"DIST {distance}, MAG BRG 90 DEG"):
                with self.subTest(text=text), self.assertRaisesRegex(ValueError, "换算"):
                    parse_manual_runway_polar_entries(text)
            with self.subTest(column=distance), self.assertRaisesRegex(ValueError, "换算"):
                parse_manual_runway_polar_columns("90", distance)

    def test_invalid_quantities_are_rejected_by_every_entry_point(self):
        for distance in ("1e3", "1,000", "1..5", "-1", "NaN", "inf", "xx1", "1x", ".", "1/2"):
            for text in (f"90 {distance}", f"DIST {distance}, MAG BRG 90 DEG"):
                with self.subTest(text=text), self.assertRaises(ValueError):
                    parse_manual_runway_polar_entries(text)
            with self.subTest(column=distance), self.assertRaises(ValueError):
                parse_manual_runway_polar_columns("90", distance)
        for bearing in ("-1", "361", "1e2", "90x", "NaN", "90 M"):
            with self.subTest(bearing=bearing), self.assertRaises(ValueError):
                parse_manual_runway_polar_columns(bearing, "100")

    def test_partial_keyword_lines_fail_as_a_whole(self):
        good = "DIST 527M, MAG BRG 92 DEG"
        for bad in (
            "DIST xM, MAG BRG 67 DEG", "DIST 1KM, MAG BRG 67 DEG",
            "DIST 606M", "MAG BRG 67 DEG", "DIST 1e3M, MAG BRG 67 DEG",
        ):
            for line in (f"{good} AND {bad}", f"{bad} AND {good}"):
                with self.subTest(line=line), self.assertRaisesRegex(ValueError, "第 1 行"):
                    parse_manual_runway_polar_entries(line)
        for line in (good + " AND", good + " stray content", "unrecognized " + good):
            with self.subTest(line=line), self.assertRaises(ValueError):
                parse_manual_runway_polar_entries(line)

    def test_notam_pair_order_and_runway_tail_are_preserved(self):
        line = (
            "DIST 527M, MAG BRG 92 DEG AND MAGNETIC BEARING 67 DEGS, "
            "DISTANCE 606METRES FROM RWY 30R THR."
        )
        entries = parse_manual_runway_polar_entries(line)
        self.assertEqual([(e.magnetic_bearing_deg, e.distance_m) for e in entries],
                         [(92, 527), (67, 606)])
        self.assertTrue(all(e.source_text == line for e in entries))
        for separator in (" ", ",", ", ", ";", "/"):
            self.assertEqual(
                parse_manual_runway_polar_entries(f"92{separator}527")[0].distance_m,
                527,
            )

    def test_columns_keep_nonempty_pairing_and_report_original_error_lines(self):
        entries = parse_manual_runway_polar_columns("\n92\n\n67", "527\n\n606")
        self.assertEqual([(e.magnetic_bearing_deg, e.distance_m) for e in entries],
                         [(92, 527), (67, 606)])
        with self.assertRaisesRegex(ValueError, "距离第 4 行"):
            parse_manual_runway_polar_columns("92\n67", "527\n\n\n-1")
        with self.assertRaisesRegex(ValueError, "磁方位第 3 行"):
            parse_manual_runway_polar_columns("92\n\n361", "527\n606")


class RunwayBoundarySafetyTest(unittest.TestCase):
    def make_area(self, latitude=70.0, longitude=0.0, bearing=90.0, **kwargs):
        params = kwargs.pop("parameters", PathAreaParameters(step_m=100_000.0))
        runway = RunwayRecord("ZABC", "09", latitude, longitude, bearing)
        return build_runway_path_area(runway, params, **kwargs)

    def assert_boundary_projections(self, area):
        for side, sign in ((area.left_boundary, -1), (area.right_boundary, 1)):
            for point in side:
                projection = project_point_to_track(area.runway_start, area.bearing_deg, point)
                self.assertAlmostEqual(projection.along_track_m, point.distance_m, delta=0.0001)
                self.assertAlmostEqual(projection.cross_track_m, sign * point.width_m, delta=0.0001)
                self.assertTrue(_assess_horizontal_position(point.lat, point.lon, area).is_inside)

    def assert_sampled_edge_deviations(self, area, boundary):
        for left, right in zip(boundary, boundary[1:]):
            length = haversine_m(left.lat, left.lon, right.lat, right.lon)
            bearing = bearing_deg(left.lat, left.lon, right.lat, right.lon)
            for index in range(1, 20):
                point = destination_point(left.lat, left.lon, bearing, length * index / 20)
                projection = project_point_to_track(area.runway_start, area.bearing_deg, point)
                width = half_width_at(max(0.0, projection.along_track_m), area.parameters)
                self.assertLessEqual(abs(abs(projection.cross_track_m) - width), 0.1)

    def test_high_latitude_endcaps_match_analytic_extent(self):
        area = self.make_area()
        self.assert_boundary_projections(area)
        self.assertNotAlmostEqual(track_bearing_at(area.runway_start, 90, 100_000), 90, places=1)
        for index in (0, -1):
            left, right = area.left_boundary[index], area.right_boundary[index]
            direction = bearing_deg(left.lat, left.lon, right.lat, right.lon)
            length = haversine_m(left.lat, left.lon, right.lat, right.lon)
            for fraction in (0.1, 0.5, 0.9):
                point = destination_point(left.lat, left.lon, direction, length * fraction)
                projection = project_point_to_track(area.runway_start, area.bearing_deg, point)
                self.assertAlmostEqual(projection.along_track_m, left.distance_m, delta=0.0001)
        end = area.centerline[-1]
        outside = destination_point(end.lat, end.lon, track_bearing_at(area.runway_start, 90, 100_000), 0.01)
        self.assertFalse(_assess_horizontal_position(outside.lat, outside.lon, area).is_inside)

    def test_adaptive_boundaries_cover_high_latitudes_dateline_and_width_transition(self):
        for latitude, longitude, bearing in (
            (70, 0, 90), (-75, 10, 240), (65, 179.9, 90), (89.7, 140, 80), (0, 0, 90),
        ):
            with self.subTest(latitude=latitude, longitude=longitude, bearing=bearing):
                area = self.make_area(latitude, longitude, bearing)
                self.assert_boundary_projections(area)
                self.assertIn(6480.0, [p.distance_m for p in area.centerline])
                for side in (area.left_boundary, area.right_boundary):
                    self.assert_sampled_edge_deviations(area, side)
                self.assertTrue(all(
                    b.distance_m - a.distance_m <= area.parameters.step_m
                    for a, b in zip(area.centerline, area.centerline[1:])
                ))

    def test_adaptive_sampling_refines_large_splay_and_preserves_requested_step_upper_bound(self):
        params = PathAreaParameters(
            length_m=100_000, step_m=100_000, initial_half_width_m=90,
            splay_ratio=0.5, max_half_width_m=50_000,
        )
        area = self.make_area(parameters=params)
        self.assertGreater(len(area.centerline), 6)
        self.assert_sampled_edge_deviations(area, area.left_boundary)
        self.assert_sampled_edge_deviations(area, area.right_boundary)
        fine = self.make_area(parameters=replace(params, length_m=1.0, step_m=0.1))
        self.assertEqual(len(fine.centerline), 11)

    def test_exact_pole_crossing_keeps_a_continuous_boundary(self):
        to_pole = EARTH_RADIUS_M * math.radians(0.1)
        for latitude, bearing in ((89.9, 0), (-89.9, 180)):
            with self.subTest(latitude=latitude):
                area = self.make_area(
                    latitude=latitude, bearing=bearing,
                    parameters=PathAreaParameters(
                        length_m=to_pole * 2, step_m=to_pole, splay_ratio=0,
                    ),
                )
                self.assert_boundary_projections(area)
                self.assert_sampled_edge_deviations(area, area.left_boundary)
                self.assert_sampled_edge_deviations(area, area.right_boundary)

    def test_offset_and_clearway_keep_distance_from_der(self):
        area = self.make_area(
            offset_magnetic_bearing_deg=110.0, magnetic_variation_deg=-5.0,
            clearway_length_m=300.0,
        )
        self.assertEqual(area.bearing_deg, 105.0)
        self.assert_boundary_projections(area)
        self.assertAlmostEqual(
            haversine_m(area.der_start.lat, area.der_start.lon, area.runway_start.lat, area.runway_start.lon),
            300, delta=0.0001,
        )
        end = area.centerline[-1]
        result = _assess_horizontal_position(end.lat, end.lon, area)
        self.assertAlmostEqual(result.protection_along_track_m, 100_000, delta=0.0001)
        self.assertAlmostEqual(result.along_track_m, 100_300, delta=0.0001)

    def test_serialized_kml_matches_analytic_boundary(self):
        area = self.make_area(latitude=70, longitude=179.8)
        root = ElementTree.fromstring(build_path_area_kml(area))
        ns = {"k": "http://www.opengis.net/kml/2.2"}
        for placemark in root.findall(".//k:Placemark", ns):
            if placemark.findtext("k:name", namespaces=ns) not in ("Left Boundary", "Right Boundary"):
                continue
            points = []
            for coordinate in placemark.findtext(".//k:coordinates", namespaces=ns).split():
                lon, lat, alt = map(float, coordinate.split(","))
                point = GeoPoint(lat, lon, alt)
                projection = project_point_to_track(area.runway_start, area.bearing_deg, point)
                self.assertAlmostEqual(
                    abs(projection.cross_track_m),
                    half_width_at(max(0, projection.along_track_m), area.parameters),
                    delta=0.0001,
                )
                points.append(point)
            self.assert_sampled_edge_deviations(area, points)

    def test_nonfinite_parameters_fail_before_sampling(self):
        for field in PathAreaParameters.__dataclass_fields__:
            for value in (math.inf, math.nan):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    replace(PathAreaParameters(), **{field: value}).validate()


if __name__ == "__main__":
    unittest.main()
