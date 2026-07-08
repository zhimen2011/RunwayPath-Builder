import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.cli import build_arg_parser


class CliTest(unittest.TestCase):
    def test_cli_accepts_nav_db_argument(self):
        args = build_arg_parser().parse_args(
            [
                "--nav-db",
                "nav.csv",
                "--airport",
                "ZABC",
                "--runway",
                "09",
                "--output",
                "out.kml",
            ]
        )

        self.assertEqual(args.nav_db, "nav.csv")
        self.assertEqual(args.length_m, 100_000.0)

    def test_cli_keeps_sqlite_argument_for_compatibility(self):
        args = build_arg_parser().parse_args(
            [
                "--sqlite",
                "nav.sqlite",
                "--airport",
                "ZABC",
                "--runway",
                "09",
                "--output",
                "out.kml",
            ]
        )

        self.assertEqual(args.sqlite, "nav.sqlite")

    def test_cli_accepts_offset_magnetic_bearing(self):
        args = build_arg_parser().parse_args(
            [
                "--nav-db",
                "nav.sqlite",
                "--airport",
                "ZABC",
                "--runway",
                "09",
                "--output",
                "out.kml",
                "--offset-magnetic-bearing",
                "170",
            ]
        )

        self.assertEqual(args.offset_magnetic_bearing, 170.0)

    def test_cli_accepts_clearway_length(self):
        args = build_arg_parser().parse_args(
            [
                "--nav-db",
                "nav.sqlite",
                "--airport",
                "ZABC",
                "--runway",
                "09",
                "--output",
                "out.kml",
                "--clearway-length-m",
                "300",
            ]
        )

        self.assertEqual(args.clearway_length_m, 300.0)


if __name__ == "__main__":
    unittest.main()
