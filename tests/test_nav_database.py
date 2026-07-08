import sys
import tempfile
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.parsers.csv_nav_parser import CsvNavParser
from runway_path_builder.parsers.nav_database import create_nav_parser
from runway_path_builder.parsers.sqlite_nav_parser import SQLiteNavParser


class NavDatabaseFactoryTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.work_dir = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_creates_sqlite_parser_for_sqlite_suffix(self):
        db_path = self.work_dir / "nav.sqlite"
        db_path.touch()

        parser = create_nav_parser(db_path)

        self.assertIsInstance(parser, SQLiteNavParser)

    def test_creates_csv_parser_for_csv_suffix(self):
        csv_path = self.work_dir / "nav.csv"
        csv_path.touch()

        parser = create_nav_parser(csv_path)

        self.assertIsInstance(parser, CsvNavParser)

    def test_rejects_unsupported_suffix(self):
        txt_path = self.work_dir / "nav.txt"
        txt_path.touch()

        with self.assertRaises(ValueError):
            create_nav_parser(txt_path)


if __name__ == "__main__":
    unittest.main()
