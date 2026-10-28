import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.parsers.nav_records import (
    DerCandidateRecord,
    DepartureRunwayContext,
    RunwayRecord,
)
from runway_path_builder.services.geometry import destination_point, haversine_m
from runway_path_builder.services.runway_path_area import (
    DER_SOURCE_EXPLICIT_REJECTED,
    DER_SOURCE_EXPLICIT_WITHIN_TOLERANCE,
    DER_SOURCE_OPPOSITE_THRESHOLD,
    PathAreaParameters,
    build_departure_path_area,
    build_runway_path_area,
    magnetic_bearing_from_true,
    resolve_departure_bearing,
)


class RunwayPathAreaTest(unittest.TestCase):
    def test_default_length_is_100km(self):
        parameters = PathAreaParameters()
        self.assertEqual(parameters.length_m, 100_000.0)
        self.assertEqual(parameters.climb_gradient_percent, 1.2)
        self.assertEqual(parameters.vertical_clearance_margin_m, 0.0)

    def test_build_straight_path_area_from_runway_threshold(self):
        runway = RunwayRecord(
            airport_icao="ZGSZ",
            runway_id="15",
            latitude=22.6256,
            longitude=113.8181,
            bearing=156.0,
        )
        params = PathAreaParameters(
            length_m=1_000.0,
            initial_half_width_m=90.0,
            splay_ratio=0.125,
            max_half_width_m=120.0,
            step_m=500.0,
        )

        area = build_runway_path_area(runway, params)

        self.assertEqual([p.distance_m for p in area.centerline], [0.0, 240.0, 500.0, 1000.0])
        self.assertEqual(len(area.left_boundary), len(area.centerline))
        self.assertEqual(len(area.right_boundary), len(area.centerline))
        self.assertAlmostEqual(area.centerline[0].lat, runway.latitude)
        self.assertAlmostEqual(area.centerline[0].lon, runway.longitude)
        self.assertEqual([p.width_m for p in area.left_boundary], [90.0, 120.0, 120.0, 120.0])
        self.assertEqual(area.polygon[0], area.polygon[-1])

    def test_centerline_does_not_duplicate_endpoint_from_float_rounding(self):
        runway = RunwayRecord(
            airport_icao="ZABC",
            runway_id="36",
            latitude=0.0,
            longitude=0.0,
            bearing=0.0,
        )

        area = build_runway_path_area(
            runway,
            PathAreaParameters(length_m=1.0, step_m=0.1),
        )

        self.assertEqual(len(area.centerline), 11)
        self.assertEqual(area.centerline[-1].distance_m, 1.0)

    def test_departure_area_starts_from_der_but_uses_departure_bearing(self):
        departure_runway = RunwayRecord(
            airport_icao="ZGSZ",
            runway_id="15",
            latitude=22.6529,
            longitude=113.8031,
            bearing=153.0,
        )
        der_runway = RunwayRecord(
            airport_icao="ZGSZ",
            runway_id="33",
            latitude=22.6256,
            longitude=113.8181,
            bearing=333.0,
        )
        context = DepartureRunwayContext(
            departure_runway=departure_runway,
            der_runway=der_runway,
        )

        area = build_departure_path_area(
            context,
            PathAreaParameters(length_m=500.0, step_m=500.0),
        )

        self.assertEqual(area.runway_id, "15")
        self.assertEqual(area.der_runway_id, "33")
        self.assertAlmostEqual(area.centerline[0].lat, der_runway.latitude)
        self.assertAlmostEqual(area.centerline[0].lon, der_runway.longitude)
        self.assertAlmostEqual(area.bearing_deg, departure_runway.bearing)
        self.assertAlmostEqual(area.runway_true_bearing_deg, departure_runway.bearing)
        self.assertFalse(area.uses_offset_bearing)

    def test_departure_area_corrects_der_from_reciprocal_displaced_threshold(self):
        departure_runway = RunwayRecord(
            airport_icao="ZABC",
            runway_id="9",
            latitude=0.0,
            longitude=0.0,
            bearing=90.0,
        )
        der_runway = RunwayRecord(
            airport_icao="ZABC",
            runway_id="27",
            latitude=0.0,
            longitude=0.0,
            bearing=270.0,
            threshold_displacement_m=300.0,
        )
        context = DepartureRunwayContext(
            departure_runway=departure_runway,
            der_runway=der_runway,
        )

        area = build_departure_path_area(
            context,
            PathAreaParameters(length_m=500.0, step_m=500.0),
        )

        expected = destination_point(der_runway.latitude, der_runway.longitude, 90.0, 300.0)
        self.assertEqual(area.der_runway_id, "27")
        self.assertAlmostEqual(area.der_start.lat, expected.lat)
        self.assertAlmostEqual(area.der_start.lon, expected.lon)
        self.assertAlmostEqual(area.centerline[0].lat, expected.lat)
        self.assertAlmostEqual(area.centerline[0].lon, expected.lon)

    def test_departure_area_uses_explicit_der_only_for_displaced_threshold_within_5m(self):
        departure_runway = RunwayRecord(
            airport_icao="ZABC",
            runway_id="9",
            latitude=0.0,
            longitude=0.0,
            bearing=90.0,
        )
        der_runway = RunwayRecord(
            airport_icao="ZABC",
            runway_id="27",
            latitude=0.0,
            longitude=0.0,
            bearing=270.0,
            threshold_displacement_m=300.0,
        )
        calculated = destination_point(0.0, 0.0, 90.0, 300.0)
        explicit = destination_point(calculated.lat, calculated.lon, 0.0, 4.0)
        context = DepartureRunwayContext(
            departure_runway=departure_runway,
            der_runway=der_runway,
            explicit_der_candidates=(
                DerCandidateRecord("ZABC", "9", "DER09", explicit.lat, explicit.lon),
            ),
        )

        area = build_departure_path_area(
            context,
            PathAreaParameters(length_m=500.0, step_m=500.0),
        )

        self.assertEqual(area.der_source, DER_SOURCE_EXPLICIT_WITHIN_TOLERANCE)
        self.assertEqual(area.explicit_der_identifier, "DER09")
        self.assertLessEqual(area.explicit_der_distance_m, 5.0)
        self.assertAlmostEqual(area.der_start.lat, explicit.lat)
        self.assertAlmostEqual(area.der_start.lon, explicit.lon)

    def test_departure_area_rejects_explicit_der_when_displaced_threshold_differs_over_5m(self):
        departure_runway = RunwayRecord(
            airport_icao="ZABC",
            runway_id="9",
            latitude=0.0,
            longitude=0.0,
            bearing=90.0,
        )
        der_runway = RunwayRecord(
            airport_icao="ZABC",
            runway_id="27",
            latitude=0.0,
            longitude=0.0,
            bearing=270.0,
            threshold_displacement_m=300.0,
        )
        calculated = destination_point(0.0, 0.0, 90.0, 300.0)
        explicit = destination_point(calculated.lat, calculated.lon, 0.0, 6.0)
        context = DepartureRunwayContext(
            departure_runway=departure_runway,
            der_runway=der_runway,
            explicit_der_candidates=(
                DerCandidateRecord("ZABC", "9", "DER09", explicit.lat, explicit.lon),
            ),
        )

        area = build_departure_path_area(
            context,
            PathAreaParameters(length_m=500.0, step_m=500.0),
        )

        self.assertEqual(area.der_source, DER_SOURCE_EXPLICIT_REJECTED)
        self.assertEqual(area.explicit_der_identifier, "DER09")
        self.assertGreater(area.explicit_der_distance_m, 5.0)
        self.assertAlmostEqual(area.der_start.lat, calculated.lat)
        self.assertAlmostEqual(area.der_start.lon, calculated.lon)

    def test_departure_area_ignores_explicit_der_when_reciprocal_threshold_is_not_displaced(self):
        departure_runway = RunwayRecord(
            airport_icao="ZABC",
            runway_id="9",
            latitude=0.0,
            longitude=0.0,
            bearing=90.0,
        )
        der_runway = RunwayRecord(
            airport_icao="ZABC",
            runway_id="27",
            latitude=0.0,
            longitude=0.0,
            bearing=270.0,
            threshold_displacement_m=0.0,
        )
        explicit = destination_point(0.0, 0.0, 90.0, 2.0)
        context = DepartureRunwayContext(
            departure_runway=departure_runway,
            der_runway=der_runway,
            explicit_der_candidates=(
                DerCandidateRecord("ZABC", "9", "DER09", explicit.lat, explicit.lon),
            ),
        )

        area = build_departure_path_area(
            context,
            PathAreaParameters(length_m=500.0, step_m=500.0),
        )

        self.assertEqual(area.der_source, DER_SOURCE_OPPOSITE_THRESHOLD)
        self.assertIsNone(area.explicit_der_identifier)
        self.assertAlmostEqual(area.der_start.lat, der_runway.latitude)
        self.assertAlmostEqual(area.der_start.lon, der_runway.longitude)

    def test_der_correction_uses_runway_true_bearing_not_offset_bearing(self):
        departure_runway = RunwayRecord(
            airport_icao="ZABC",
            runway_id="9",
            latitude=0.0,
            longitude=0.0,
            bearing=90.0,
        )
        der_runway = RunwayRecord(
            airport_icao="ZABC",
            runway_id="27",
            latitude=0.0,
            longitude=0.0,
            bearing=270.0,
            threshold_displacement_m=300.0,
        )
        context = DepartureRunwayContext(
            departure_runway=departure_runway,
            der_runway=der_runway,
        )

        area = build_departure_path_area(
            context,
            PathAreaParameters(length_m=500.0, step_m=500.0),
            offset_magnetic_bearing_deg=180.0,
            magnetic_variation_deg=0.0,
        )

        expected = destination_point(der_runway.latitude, der_runway.longitude, 90.0, 300.0)
        self.assertAlmostEqual(area.der_start.lat, expected.lat)
        self.assertAlmostEqual(area.der_start.lon, expected.lon)
        self.assertAlmostEqual(area.bearing_deg, 180.0)
        self.assertAlmostEqual(area.runway_true_bearing_deg, 90.0)

    def test_clearway_moves_protection_start_but_keeps_der_reference(self):
        departure_runway = RunwayRecord(
            airport_icao="ZABC",
            runway_id="9",
            latitude=0.0,
            longitude=0.0,
            bearing=90.0,
        )
        der_runway = RunwayRecord(
            airport_icao="ZABC",
            runway_id="27",
            latitude=0.0,
            longitude=0.0,
            bearing=270.0,
        )
        context = DepartureRunwayContext(
            departure_runway=departure_runway,
            der_runway=der_runway,
        )

        area = build_departure_path_area(
            context,
            PathAreaParameters(length_m=500.0, step_m=500.0),
            clearway_length_m=300.0,
        )

        self.assertAlmostEqual(area.clearway_length_m, 300.0)
        self.assertIsNotNone(area.der_start)
        self.assertAlmostEqual(area.der_start.lat, der_runway.latitude)
        self.assertAlmostEqual(area.der_start.lon, der_runway.longitude)
        self.assertAlmostEqual(
            haversine_m(area.der_start.lat, area.der_start.lon, area.runway_start.lat, area.runway_start.lon),
            300.0,
            delta=0.1,
        )
        self.assertAlmostEqual(area.centerline[0].lat, area.runway_start.lat)
        self.assertAlmostEqual(area.centerline[0].lon, area.runway_start.lon)
        self.assertEqual(area.centerline[0].distance_m, 0.0)

    def test_offset_magnetic_bearing_resolves_to_effective_true_bearing(self):
        departure_bearing = resolve_departure_bearing(
            152.0,
            offset_magnetic_bearing_deg=170.0,
            magnetic_variation_deg=-3.0,
        )

        self.assertAlmostEqual(magnetic_bearing_from_true(152.0, -3.0), 155.0)
        self.assertAlmostEqual(departure_bearing.effective_true_bearing_deg, 167.0)
        self.assertAlmostEqual(departure_bearing.offset_angle_deg, 15.0)

    def test_departure_area_uses_offset_true_bearing_when_provided(self):
        departure_runway = RunwayRecord(
            airport_icao="ZGSZ",
            runway_id="15",
            latitude=22.6529,
            longitude=113.8031,
            bearing=152.0,
        )
        der_runway = RunwayRecord(
            airport_icao="ZGSZ",
            runway_id="33",
            latitude=22.6256,
            longitude=113.8181,
            bearing=332.0,
        )
        context = DepartureRunwayContext(
            departure_runway=departure_runway,
            der_runway=der_runway,
        )

        area = build_departure_path_area(
            context,
            PathAreaParameters(length_m=500.0, step_m=500.0),
            offset_magnetic_bearing_deg=170.0,
            magnetic_variation_deg=-3.0,
        )

        self.assertAlmostEqual(area.runway_true_bearing_deg, 152.0)
        self.assertAlmostEqual(area.offset_magnetic_bearing_deg, 170.0)
        self.assertAlmostEqual(area.bearing_deg, 167.0)
        self.assertAlmostEqual(area.effective_true_bearing_deg, 167.0)
        self.assertAlmostEqual(area.offset_angle_deg, 15.0)
        self.assertTrue(area.uses_offset_bearing)

    def test_offset_magnetic_bearing_requires_magnetic_variation(self):
        runway = RunwayRecord(
            airport_icao="ZGSZ",
            runway_id="15",
            latitude=22.6256,
            longitude=113.8181,
            bearing=156.0,
        )

        with self.assertRaises(ValueError):
            build_runway_path_area(
                runway,
                PathAreaParameters(length_m=500.0, step_m=500.0),
                offset_magnetic_bearing_deg=170.0,
            )

    def test_rejects_invalid_width_parameters(self):
        runway = RunwayRecord(
            airport_icao="ZGSZ",
            runway_id="15",
            latitude=22.6256,
            longitude=113.8181,
            bearing=156.0,
        )
        params = PathAreaParameters(initial_half_width_m=100.0, max_half_width_m=90.0)

        with self.assertRaises(ValueError):
            build_runway_path_area(runway, params)

    def test_rejects_negative_vertical_profile_parameters(self):
        with self.assertRaises(ValueError):
            PathAreaParameters(climb_gradient_percent=-0.1).validate()

        with self.assertRaises(ValueError):
            PathAreaParameters(vertical_clearance_margin_m=-0.1).validate()


if __name__ == "__main__":
    unittest.main()
