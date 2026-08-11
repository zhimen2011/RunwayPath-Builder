import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.parsers.arp_reference import (
    _token_axis,
    parse_arp_reference_line,
    parse_arp_coordinate,
    parse_arp_reference,
    parse_coordinate_pair,
    parse_obstacle_coordinate,
)


class ArpReferenceTest(unittest.TestCase):
    def test_parses_compact_dms_reference(self):
        arp = parse_arp_reference("N363048", "E1033715")

        self.assertAlmostEqual(arp.latitude, 36.5133333333)
        self.assertAlmostEqual(arp.longitude, 103.6208333333)
        self.assertEqual(arp.latitude_input, "N363048")
        self.assertEqual(arp.longitude_input, "E1033715")

    def test_parses_decimal_coordinates_with_optional_hemisphere(self):
        self.assertAlmostEqual(parse_arp_coordinate("36.513333", "latitude"), 36.513333)
        self.assertAlmostEqual(parse_arp_coordinate("E103.620833", "longitude"), 103.620833)

    def test_parses_pasted_coordinate_pair(self):
        pair = parse_coordinate_pair("36.476861, 103.652528", "障碍物坐标")

        self.assertAlmostEqual(pair.latitude, 36.476861)
        self.assertAlmostEqual(pair.longitude, 103.652528)

    def test_parses_pasted_coordinate_pair_with_hemispheres(self):
        pair = parse_coordinate_pair("0205725.8E 520757.9N", "障碍物坐标")

        self.assertAlmostEqual(pair.latitude, 52 + 7 / 60 + 57.9 / 3600)
        self.assertAlmostEqual(pair.longitude, 20 + 57 / 60 + 25.8 / 3600)

    def test_parses_dms_seconds_with_decimal_comma(self):
        pair = parse_coordinate_pair("500631,25N 0141453,14E", "coordinate")

        self.assertAlmostEqual(pair.latitude, 50 + 6 / 60 + 31.25 / 3600)
        self.assertAlmostEqual(pair.longitude, 14 + 14 / 60 + 53.14 / 3600)
        self.assertAlmostEqual(
            parse_obstacle_coordinate("500631,25N", "latitude"),
            50 + 6 / 60 + 31.25 / 3600,
        )
        self.assertAlmostEqual(
            parse_obstacle_coordinate("E0141453,14", "longitude"),
            14 + 14 / 60 + 53.14 / 3600,
        )

    def test_parses_compact_pasted_coordinate_pair_without_separator(self):
        pair = parse_coordinate_pair("353556.7N1394627.3E", "障碍物坐标")

        self.assertAlmostEqual(pair.latitude, 35 + 35 / 60 + 56.7 / 3600)
        self.assertAlmostEqual(pair.longitude, 139 + 46 / 60 + 27.3 / 3600)

    def test_parses_compact_pasted_coordinate_pair_in_longitude_first_order(self):
        pair = parse_coordinate_pair("1394627.3E353556.7N", "障碍物坐标")

        self.assertAlmostEqual(pair.latitude, 35 + 35 / 60 + 56.7 / 3600)
        self.assertAlmostEqual(pair.longitude, 139 + 46 / 60 + 27.3 / 3600)

    def test_parses_arp_reference_from_one_line(self):
        arp = parse_arp_reference_line("N363048 E1033715")

        self.assertAlmostEqual(arp.latitude, 36.5133333333)
        self.assertAlmostEqual(arp.longitude, 103.6208333333)

        compact = parse_arp_reference_line("N363048E1033715")
        self.assertAlmostEqual(compact.latitude, 36.5133333333)
        self.assertAlmostEqual(compact.longitude, 103.6208333333)

    def test_rejects_pasted_coordinate_pair_without_two_values(self):
        with self.assertRaises(ValueError):
            parse_coordinate_pair("36.4 103.6 100.0", "障碍物坐标")

    def test_parses_manual_obstacle_prefix_and_suffix_dms(self):
        self.assertAlmostEqual(
            parse_obstacle_coordinate("N362836.7", "latitude"),
            36 + 28 / 60 + 36.7 / 3600,
        )
        self.assertAlmostEqual(
            parse_obstacle_coordinate("520757.9N", "latitude"),
            52 + 7 / 60 + 57.9 / 3600,
        )
        self.assertAlmostEqual(
            parse_obstacle_coordinate("E1033909.1", "longitude"),
            103 + 39 / 60 + 9.1 / 3600,
        )
        self.assertAlmostEqual(
            parse_obstacle_coordinate("0205725.8E", "longitude"),
            20 + 57 / 60 + 25.8 / 3600,
        )

    def test_rejects_manual_obstacle_dms_with_invalid_seconds(self):
        with self.assertRaises(ValueError):
            parse_obstacle_coordinate("02055725.8E", "longitude")

    def test_rejects_signed_dms_with_hemisphere(self):
        with self.assertRaisesRegex(ValueError, "方向字母"):
            parse_obstacle_coordinate("-N36-28-36.7", "latitude")

    def test_rejects_invalid_coordinate_text(self):
        with self.assertRaises(ValueError):
            parse_arp_reference("N366099", "E1033715")

        with self.assertRaises(ValueError):
            parse_arp_reference("E1033715", "N363048")

    def test_token_axis_ignores_plain_words_containing_direction_letters(self):
        self.assertIsNone(_token_axis("RUNWAY"))
        self.assertIsNone(_token_axis("REMARK"))
        self.assertEqual(_token_axis("520757.9N"), "latitude")
        self.assertEqual(_token_axis("E1033909.1"), "longitude")


if __name__ == "__main__":
    unittest.main()
