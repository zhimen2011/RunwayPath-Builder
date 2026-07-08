import sys
import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.exporters.csv_nav_issue_exporter import (
    export_csv_nav_parse_issue_summary_xlsx,
)
from runway_path_builder.parsers.csv_nav_parser import CsvNavParseIssue


class CsvNavIssueExporterTest(unittest.TestCase):
    def test_exports_csv_parse_issue_summary_workbook(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output_path = Path(temp_dir) / "csv_nav_parse_issue_summary.xlsx"
            issues = [
                CsvNavParseIssue(
                    table="Airports",
                    line_number=4,
                    message="ICAO 格式不正确",
                    row=("BAD", "N00-00-00.00", "E000-00-00.00"),
                ),
                CsvNavParseIssue(
                    table="Runways",
                    line_number=8,
                    message="Runway references an unloaded airport: ZZZZ",
                    row=("ZZZZ", "RW09"),
                ),
            ]

            export_csv_nav_parse_issue_summary_xlsx(
                issues,
                output_path,
                source_path="nav.csv",
                display_name="测试导航库",
            )

            workbook = load_workbook(output_path, data_only=True)
            try:
                self.assertEqual(workbook.sheetnames, ["摘要", "未导入记录"])
                summary_sheet = workbook["摘要"]
                self.assertEqual(summary_sheet.cell(2, 2).value, "测试导航库")
                self.assertEqual(summary_sheet.cell(3, 2).value, "nav.csv")
                self.assertEqual(summary_sheet.cell(4, 2).value, 2)

                details_sheet = workbook["未导入记录"]
                self.assertEqual(details_sheet.cell(2, 2).value, "Airports")
                self.assertEqual(details_sheet.cell(2, 3).value, 4)
                self.assertEqual(details_sheet.cell(2, 4).value, "ICAO 格式不正确")
                self.assertEqual(details_sheet.cell(3, 2).value, "Runways")
            finally:
                workbook.close()


if __name__ == "__main__":
    unittest.main()
