import os
import sys
import unittest
from pathlib import Path


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtWidgets import QApplication

from runway_path_builder.ui.aip_runway_table import (
    COL_RUNWAY_MAG,
    COL_RUNWAY_TRUE,
    AipRunwayTable,
)


class AipRunwayTableTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_magnetic_variation_preserves_auto_true_and_manual_magnetic_sources(self):
        table = AipRunwayTable()
        table.reset_rows(2.3)
        table.append_runway_row(
            "09", "27", 90.0, 30.48, 100.0, 0.0, 0.0, "可分析"
        )
        self.assertEqual(table.item(0, COL_RUNWAY_MAG).text(), "87.700")
        self.assertEqual(table.item(0, COL_RUNWAY_TRUE).text(), "90.000")
        self.assertEqual(table.runway_magnetic_bearing_overrides(), {})

        table.set_magnetic_variation(-1.5)
        self.assertEqual(table.item(0, COL_RUNWAY_MAG).text(), "91.500")
        self.assertEqual(table.item(0, COL_RUNWAY_TRUE).text(), "90.000")

        table.item(0, COL_RUNWAY_MAG).setText("100")
        self.assertTrue(table.has_manual_bearing_overrides())
        self.assertEqual(table.runway_magnetic_bearing_overrides(), {"09": 100.0})
        self.assertEqual(table.item(0, COL_RUNWAY_TRUE).text(), "98.500")
        table.set_magnetic_variation(1.0)
        self.assertEqual(table.item(0, COL_RUNWAY_MAG).text(), "100")
        self.assertEqual(table.item(0, COL_RUNWAY_TRUE).text(), "101.000")

        table.item(0, COL_RUNWAY_MAG).setText("")
        self.assertFalse(table.has_manual_bearing_overrides())
        self.assertEqual(table.runway_magnetic_bearing_overrides(), {})
        self.assertEqual(table.item(0, COL_RUNWAY_MAG).text(), "89.000")
        self.assertEqual(table.item(0, COL_RUNWAY_TRUE).text(), "90.000")


if __name__ == "__main__":
    unittest.main()
