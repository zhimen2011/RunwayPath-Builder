import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.exporters.output_transaction import write_output_group


class OutputTransactionTest(unittest.TestCase):
    def test_writer_failure_keeps_entire_existing_group(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "result.xlsx"
            second = root / "result.kml"
            first.write_text("old-xlsx", encoding="utf-8")
            second.write_text("old-kml", encoding="utf-8")

            def write_first(path: Path):
                path.write_text("new-xlsx", encoding="utf-8")

            def fail_second(_path: Path):
                raise OSError("simulated export failure")

            with self.assertRaises(OSError):
                write_output_group([(first, write_first), (second, fail_second)])

            self.assertEqual(first.read_text(encoding="utf-8"), "old-xlsx")
            self.assertEqual(second.read_text(encoding="utf-8"), "old-kml")
            self.assertFalse(list(root.glob("*.part.*")))

    def test_commit_failure_rolls_back_every_replaced_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "result.xlsx"
            second = root / "result.kml"
            first.write_text("old-xlsx", encoding="utf-8")
            second.write_text("old-kml", encoding="utf-8")
            real_replace = os.replace

            def replace_with_failure(source, target):
                source_path = Path(source)
                target_path = Path(target)
                if target_path == second and ".part" in source_path.name:
                    raise OSError("simulated commit failure")
                return real_replace(source, target)

            with patch(
                "runway_path_builder.exporters.output_transaction.os.replace",
                side_effect=replace_with_failure,
            ), self.assertRaises(OSError):
                write_output_group(
                    [
                        (first, lambda path: path.write_text("new-xlsx", encoding="utf-8")),
                        (second, lambda path: path.write_text("new-kml", encoding="utf-8")),
                    ]
                )

            self.assertEqual(first.read_text(encoding="utf-8"), "old-xlsx")
            self.assertEqual(second.read_text(encoding="utf-8"), "old-kml")


if __name__ == "__main__":
    unittest.main()
