import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.exporters.kml_exporter import build_eosid_route_area_folder_kml
from runway_path_builder.services.eosid_route_area import (
    BOUNDARY_TOLERANCE_M,
    KML_MAX_DEVIATION_M,
    EosidSegmentComponent,
    EosidTurnComponent,
    _distance_to_segment_m,
    _point_in_polygon,
    assess_point_against_eosid_area,
    build_eosid_route_area,
    sampled_eosid_polygons,
)
from runway_path_builder.services.geometry import (
    GeoPoint, bearing_deg, destination_point, haversine_m,
)
from runway_path_builder.services.runway_path_area import PathAreaParameters
from runway_path_builder.services.vertical_profile import assess_vertical_profile


def point_xy(x, y):
    north = destination_point(0.0, 0.0, 0.0 if y >= 0 else 180.0, abs(y))
    return destination_point(north.lat, north.lon, 90.0 if x >= 0 else 270.0, abs(x))


def make_area(points, *, width=100.0, splay=0.0, maximum=None, step=250.0, boundaries=None):
    route = SimpleNamespace(
        route_id="test-route", airport_icao="ZABC", runway_id="09",
        der_runway_id="27", route_name="TEST", geo_points=points,
        has_kml_boundary=bool(boundaries),
        left_boundary_points=boundaries[0] if boundaries else [],
        right_boundary_points=boundaries[1] if boundaries else [],
    )
    return build_eosid_route_area(
        route,
        PathAreaParameters(
            initial_half_width_m=width,
            splay_ratio=splay,
            max_half_width_m=width if maximum is None else maximum,
            step_m=step,
        ),
    )


def check(area, point):
    return assess_point_against_eosid_area(point.lat, point.lon, area)


class EosidSafetyFixesTest(unittest.TestCase):
    def test_elbow_extension_does_not_count_as_finite_segment(self):
        area = make_area([point_xy(0, 0), point_xy(1000, 0), point_xy(1000, 1000)])
        self.assertFalse(check(area, point_xy(1500, 0)).is_inside)
        self.assertFalse(check(area, point_xy(1500, -10)).is_inside)

    def test_later_wider_strip_is_checked_even_if_nearest_strip_misses(self):
        area = make_area(
            [point_xy(0, 0), point_xy(10000, 0), point_xy(10000, 1000), point_xy(0, 1000)],
            width=90, splay=0.125, maximum=900,
        )
        result = check(area, point_xy(500, 400))
        self.assertTrue(result.is_inside)
        self.assertEqual(result.segment_index, 2)
        self.assertAlmostEqual(result.allowed_half_width_m, 900)
        self.assertAlmostEqual(result.along_track_m, 20500, delta=0.1)

    def test_overlap_uses_lowest_profile_not_nearest_strip(self):
        area = make_area(
            [point_xy(0, 0), point_xy(10000, 0), point_xy(10000, 1000), point_xy(0, 1000)],
            width=700, splay=0.02, maximum=900,
        )
        result = check(area, point_xy(500, 600))
        self.assertTrue(result.is_inside)
        self.assertEqual(result.matched_segment_indices, (0, 2))
        self.assertEqual(result.segment_index, 0)
        self.assertAlmostEqual(result.along_track_m, 500, delta=0.1)
        self.assertAlmostEqual(result.cross_track_m, -600, delta=0.1)
        self.assertIn("最严格", result.reason)
        actual = assess_vertical_profile(0.0, 100.0, result.along_track_m, area.parameters)
        later = assess_vertical_profile(0.0, 100.0, 20500.0, area.parameters)
        self.assertTrue(actual.is_penetrating)
        self.assertFalse(later.is_penetrating)

    def test_outside_round_join_left_and_right_turns(self):
        for end_y, azimuth, cross_sign in ((1000, 135, 1), (-1000, 45, -1)):
            with self.subTest(end_y=end_y):
                vertex = point_xy(1000, 0)
                area = make_area([point_xy(0, 0), vertex, point_xy(1000, end_y)])
                result = check(area, destination_point(vertex.lat, vertex.lon, azimuth, 99))
                self.assertTrue(result.is_inside)
                self.assertEqual(result.controlling_component, "圆角")
                self.assertAlmostEqual(result.along_track_m, 1000, delta=0.01)
                self.assertAlmostEqual(result.cross_track_m, cross_sign * 99, delta=0.001)
                self.assertFalse(check(area, destination_point(vertex.lat, vertex.lon, azimuth, 101)).is_inside)

    def test_acute_and_obtuse_turns_use_outside_sector_only(self):
        vertex = point_xy(1000, 0)
        for turn in (-150, -120, -60, -30, 30, 60, 120, 150):
            with self.subTest(turn=turn):
                end = destination_point(vertex.lat, vertex.lon, 90 + turn, 1000)
                area = make_area([point_xy(0, 0), vertex, end])
                outer_start = 0 if turn > 0 else 180
                middle = outer_start + turn / 2
                result = check(area, destination_point(vertex.lat, vertex.lon, middle, 99))
                self.assertTrue(result.is_inside)
                self.assertEqual(result.controlling_component, "圆角")
                self.assertFalse(check(area, destination_point(vertex.lat, vertex.lon, middle, 101)).is_inside)

    def test_crossing_route_keeps_earliest_control_without_polygon_holes(self):
        area = make_area(
            [point_xy(-1000, -1000), point_xy(1000, 1000),
             point_xy(-1000, 1000), point_xy(1000, -1000)],
            width=20,
        )
        result = check(area, point_xy(0, 0))
        self.assertTrue(result.is_inside)
        self.assertEqual(result.matched_segment_indices, (0, 2))
        self.assertEqual(result.segment_index, 0)
        self.assertAlmostEqual(result.along_track_m, 1414.21356, delta=0.02)
        self.assertTrue(any(
            _point_in_polygon(point_xy(0, 0), polygon)
            for polygon in sampled_eosid_polygons(area)
        ))

    def test_round_join_does_not_add_full_disk_behind_widening_strip(self):
        # A full disk would claim this point before the vertex even though the
        # incoming strip has not yet widened enough and the outgoing strip misses.
        vertex = point_xy(1000, 0)
        area = make_area(
            [point_xy(0, 0), vertex, destination_point(vertex.lat, vertex.lon, 80, 1000)],
            width=0, splay=0.2, maximum=500,
        )
        self.assertFalse(check(area, point_xy(900, -185)).is_inside)

    def test_u_turn_round_join_and_flat_terminal_caps(self):
        vertex = point_xy(1000, 0)
        area = make_area([point_xy(0, 0), vertex, point_xy(0, 0)])
        self.assertTrue(check(area, point_xy(1099, 0)).is_inside)
        self.assertFalse(check(area, point_xy(1101, 0)).is_inside)
        self.assertFalse(check(area, point_xy(-1, 0)).is_inside)
        self.assertTrue(check(area, point_xy(0, 50)).is_inside)

    def test_flat_start_end_and_boundary_tolerance(self):
        area = make_area([point_xy(0, 0), point_xy(1000, 0)])
        for x in (0, 500, 1000):
            self.assertTrue(check(area, point_xy(x, 100)).is_inside)
        self.assertFalse(check(area, point_xy(-0.002, 0)).is_inside)
        self.assertFalse(check(area, point_xy(1000.002, 0)).is_inside)
        self.assertTrue(check(area, point_xy(500, 100.0005)).is_inside)
        self.assertFalse(check(area, point_xy(500, 100.002)).is_inside)

    def test_collinear_and_duplicate_vertices_do_not_create_round_bulges(self):
        points = [point_xy(0, 0), point_xy(500, 0), point_xy(500, 0), point_xy(1000, 0)]
        area = make_area(points, width=0, splay=0.2, maximum=500)
        self.assertEqual(len(area.centerline), 3)
        self.assertFalse(any(isinstance(c, EosidTurnComponent) for c in area.protection_components))
        self.assertFalse(check(area, point_xy(450, 95)).is_inside)
        with self.assertRaises(ValueError):
            make_area([point_xy(0, 0), point_xy(0, 0)])

    def test_zero_width_is_a_finite_line_and_exports_no_invalid_polygon(self):
        area = make_area([point_xy(0, 0), point_xy(1000, 0)], width=0)
        self.assertTrue(check(area, point_xy(500, 0)).is_inside)
        self.assertFalse(check(area, point_xy(500, 0.002)).is_inside)
        self.assertFalse(check(area, point_xy(1001, 0)).is_inside)
        self.assertEqual(sampled_eosid_polygons(area), [])
        text = build_eosid_route_area_folder_kml(area, "TEST")
        self.assertIn("EOSID Centerline", text)
        self.assertNotIn("<Polygon>", text)

    def test_explicit_boundary_remains_authoritative_with_finite_projection(self):
        area = make_area(
            [point_xy(0, 0), point_xy(1000, 0)],
            width=10,
            boundaries=(
                [point_xy(0, 200), point_xy(2000, 200)],
                [point_xy(0, -200), point_xy(2000, -200)],
            ),
        )
        result = check(area, point_xy(1500, 0))
        self.assertTrue(result.is_inside)
        self.assertIsNone(result.allowed_half_width_m)
        self.assertAlmostEqual(result.along_track_m, 1000, delta=0.001)
        self.assertAlmostEqual(abs(result.cross_track_m), 500, delta=0.001)
        self.assertIn("KML", result.reason)
        self.assertEqual(len(sampled_eosid_polygons(area)), 1)

    def test_high_latitude_antimeridian_round_join_uses_arrival_tangent(self):
        start = GeoPoint(75.0, 179.0)
        vertex = destination_point(start.lat, start.lon, 90, 100000)
        arrival = (bearing_deg(vertex.lat, vertex.lon, start.lat, start.lon) + 180) % 360
        end = destination_point(vertex.lat, vertex.lon, arrival - 90, 10000)
        area = make_area([start, vertex, end], width=900, step=100000)
        point = destination_point(vertex.lat, vertex.lon, arrival + 45, 899)
        result = check(area, point)
        self.assertTrue(result.is_inside)
        self.assertEqual(result.controlling_component, "圆角")
        self.assertAlmostEqual(result.along_track_m, 100000, delta=0.01)

    def test_kml_is_union_of_shared_components_not_a_self_intersecting_ring(self):
        area = make_area([point_xy(0, 0), point_xy(1000, 0), point_xy(1000, 1000)])
        text = build_eosid_route_area_folder_kml(area, "TEST")
        root = ElementTree.fromstring(text)
        rings = root.findall(".//MultiGeometry/Polygon/outerBoundaryIs/LinearRing/coordinates")
        polygons = sampled_eosid_polygons(area)
        self.assertEqual(len(rings), 3)
        for coordinates, expected in zip(rings, polygons):
            actual = [tuple(map(float, item.split(","))) for item in coordinates.text.split()]
            self.assertEqual(len(actual), len(expected))
            for (lon, lat, _), expected_point in zip(actual, expected):
                self.assertAlmostEqual(lon, expected_point.lon, places=11)
                self.assertAlmostEqual(lat, expected_point.lat, places=11)
        for x in range(-200, 1401, 80):
            for y in range(-200, 1201, 80):
                point = point_xy(x, y)
                if min(
                    _distance_to_segment_m(point, start, end)
                    for ring in polygons for start, end in zip(ring, ring[1:])
                ) <= KML_MAX_DEVIATION_M + BOUNDARY_TOLERANCE_M:
                    continue
                self.assertEqual(
                    check(area, point).is_inside,
                    any(_point_in_polygon(point, ring) for ring in polygons),
                    (x, y),
                )

    def test_arc_display_error_bounded_and_independent_of_analytic_boundary(self):
        vertex = point_xy(1000, 0)
        area = make_area([point_xy(0, 0), vertex, point_xy(1000, 1000)], width=900)
        turn = next(c for c in area.protection_components if isinstance(c, EosidTurnComponent))
        ring = sampled_eosid_polygons(area)[-1]
        for start, end in zip(ring[1:-2], ring[2:-1]):
            b1 = bearing_deg(vertex.lat, vertex.lon, start.lat, start.lon)
            b2 = bearing_deg(vertex.lat, vertex.lon, end.lat, end.lon)
            delta = (b2 - b1 + 180) % 360 - 180
            for fraction in (0.2, 0.4, 0.6, 0.8):
                exact = destination_point(vertex.lat, vertex.lon, b1 + delta * fraction, turn.radius_m)
                self.assertLessEqual(_distance_to_segment_m(exact, start, end), KML_MAX_DEVIATION_M)
        for offset, expected in ((0, True), (0.0005, True), (0.002, False)):
            self.assertEqual(
                check(area, destination_point(vertex.lat, vertex.lon, 135, 900 + offset)).is_inside,
                expected,
            )

    def test_high_latitude_strip_sampling_stays_within_display_error(self):
        start = GeoPoint(78.0, 178.0)
        end = destination_point(start.lat, start.lon, 70, 100000)
        area = make_area([start, end], width=90, splay=0.125, maximum=900, step=100000)
        ring = sampled_eosid_polygons(area)[0]
        cap_chainage = (900 - 90) / 0.125
        self.assertTrue(any(abs(p.distance_m - cap_chainage) < 1e-6 for p in ring))
        segment = next(c for c in area.protection_components if isinstance(c, EosidSegmentComponent))
        for station in (123, 1500, 6000, 6480, 12000, 34567, 60000, 89999, 100000):
            center = destination_point(start.lat, start.lon, segment.initial_bearing_deg, station)
            tangent = (
                bearing_deg(center.lat, center.lon, end.lat, end.lon) if station < 100000
                else (bearing_deg(end.lat, end.lon, start.lat, start.lon) + 180) % 360
            )
            width = min(900, 90 + station * 0.125)
            for sign in (-1, 1):
                exact = destination_point(center.lat, center.lon, tangent + sign * 90, width)
                error = min(_distance_to_segment_m(exact, a, b) for a, b in zip(ring, ring[1:]))
                self.assertLessEqual(error, KML_MAX_DEVIATION_M, (station, sign, error))


if __name__ == "__main__":
    unittest.main()
