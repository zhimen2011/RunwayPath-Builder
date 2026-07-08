import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.utils.validation import opposite_runway_id


class ValidationTest(unittest.TestCase):
    def test_opposite_runway_id_swaps_runway_end(self):
        cases = {
            "15": "33",
            "33": "15",
            "16L": "34R",
            "34R": "16L",
            "16C": "34C",
            "RW05": "23",
        }

        for runway_id, expected in cases.items():
            with self.subTest(runway_id=runway_id):
                self.assertEqual(opposite_runway_id(runway_id), expected)

    def test_opposite_runway_id_rejects_invalid_id(self):
        with self.assertRaises(ValueError):
            opposite_runway_id("37")


if __name__ == "__main__":
    unittest.main()
