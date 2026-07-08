import sys
import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.parsers.obstacle_excel_parser import parse_obstacle_excel


class ObstacleExcelParserTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.excel_path = Path(self.temp_dir.name) / "obstacles.xlsx"
        workbook = Workbook()
        worksheet = workbook.active
        worksheet.append(["主要障碍物"])
        worksheet.append(
            [
                "原始编号",
                "障碍物名称",
                "磁方位（度）",
                "相对跑道基准点距离（m）",
                "海拔高度（m）",
                "是否人工修改",
            ]
        )
        worksheet.append(["001", "通讯塔", 360, 1_000, 2_000.5, "否"])
        worksheet.append(["002", "错误距离", 10, -1, 2_001, "否"])
        workbook.save(self.excel_path)
        workbook.close()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_parses_title_row_and_collects_invalid_rows_as_issues(self):
        imported = parse_obstacle_excel(self.excel_path)

        self.assertEqual(imported.source_headers[0], "原始编号")
        self.assertEqual(len(imported.records), 1)
        self.assertEqual(len(imported.issues), 1)
        self.assertEqual(imported.records[0].identifier, "001")
        self.assertEqual(imported.records[0].magnetic_bearing_deg, 360.0)
        self.assertEqual(imported.records[0].arp_distance_m, 1_000.0)
        self.assertIn("不能小于 0", imported.issues[0].message)


if __name__ == "__main__":
    unittest.main()
