import sqlite3
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from openpyxl import load_workbook


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.exporters.obstacle_excel_exporter import (
    export_obstacle_check_results_xlsx,
)
from runway_path_builder.exporters.obstacle_kml_exporter import export_obstacle_check_kml
from runway_path_builder.exporters.nearby_obstacle_search_exporter import (
    export_manual_ft_obstacle_search_kml,
    export_manual_ft_obstacle_search_xlsx,
    export_manual_reference_polar_ft_obstacle_search_kml,
    export_manual_reference_polar_ft_obstacle_search_xlsx,
    export_manual_runway_polar_ft_obstacle_search_kml,
    export_manual_runway_polar_ft_obstacle_search_xlsx,
    export_nearby_obstacle_search_kml,
    export_nearby_obstacle_search_xlsx,
)
from runway_path_builder.parsers.arp_reference import ArpReference
from runway_path_builder.parsers.manual_polar_parser import (
    parse_manual_runway_polar_columns,
    parse_manual_runway_polar_entries,
)
from runway_path_builder.parsers.obstacle_records import ObstacleRecord
from runway_path_builder.parsers.eosid_kml_parser import GEOMETRY_MODE_KML_BOUNDARY
from runway_path_builder.services.geometry import GeoPoint, destination_point
from runway_path_builder.services.obstacle_check import (
    OFFSET_OUTPUT_OFFSET_ONLY,
    OFFSET_OUTPUT_ORIGINAL_AND_OFFSET,
    OFFSET_OUTPUT_ORIGINAL_ONLY,
    NearbySearchDatabase,
    check_obstacles_for_airport,
    locate_manual_ft_obstacle_nearby_databases,
    locate_manual_ft_obstacle_nearby_airports,
    locate_manual_point_nearby_databases,
    locate_manual_point_nearby_airports,
    locate_manual_reference_polar_ft_points_for_airport,
    locate_manual_reference_polar_points_for_airport,
    locate_manual_runway_polar_ft_points_nearby_airports,
    locate_manual_runway_polar_points_nearby_airports,
    locate_manual_obstacle_nearby_airports,
)
from runway_path_builder.services.runway_path_area import PathAreaParameters
from runway_path_builder.storage.eosid_route_store import StoredEosidRoute
from runway_path_builder.ui.result_tables import (
    MANUAL_FT_RESULT_COLUMNS,
    _format_compact_dms_coordinate,
)


class ObstacleCheckTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.work_dir = Path(self.temp_dir.name)
        self.db_path = self.work_dir / "nav.sqlite"
        self.output_path = self.work_dir / "obstacle_check.xlsx"
        self.kml_path = self.work_dir / "obstacle_check.kml"
        self.nearby_output_path = self.work_dir / "manual_obstacle_search.xlsx"
        self.nearby_kml_path = self.work_dir / "manual_obstacle_search.kml"
        self.arp_reference = ArpReference(0.0, 0.0, "N000000", "E000000")
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            """
            CREATE TABLE airport (
                airport_id INTEGER PRIMARY KEY,
                identifier TEXT NOT NULL,
                latitude REAL NOT NULL,
                longitude REAL NOT NULL,
                elevation REAL,
                magnetic_variation REAL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE runway (
                runway_id INTEGER PRIMARY KEY,
                airport_id INTEGER NOT NULL,
                identifier TEXT NOT NULL,
                length REAL,
                bearing REAL NOT NULL,
                elevation REAL,
                latitude REAL NOT NULL,
                longitude REAL NOT NULL,
                width REAL,
                threshold_displacement_distance REAL
            )
            """
        )
        conn.execute("INSERT INTO airport VALUES (1, 'ZABC', 0, 0, 100, -2)")
        conn.execute("INSERT INTO runway VALUES (1, 1, 'RW09', 3000, 90, 100, 0, 0, 45, 0)")
        conn.execute("INSERT INTO runway VALUES (2, 1, 'RW27', 3000, 270, 100, 0, 0, 45, 0)")
        conn.commit()
        conn.close()
        self.parameters = PathAreaParameters(
            length_m=2_000.0,
            initial_half_width_m=90.0,
            splay_ratio=0.0,
            max_half_width_m=90.0,
            step_m=500.0,
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def _add_rejected_explicit_der_for_runway_9(self, distance_m: float = 6.0):
        displacement_ft = 1000.0
        displacement_m = displacement_ft * 0.3048
        calculated_der = destination_point(0.0, 0.0, 90.0, displacement_m)
        explicit_der = destination_point(calculated_der.lat, calculated_der.lon, 0.0, distance_m)

        conn = sqlite3.connect(self.db_path)
        conn.execute(
            "UPDATE runway SET threshold_displacement_distance = ? WHERE identifier = 'RW27'",
            (displacement_ft,),
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS waypoint (
                waypoint_id INTEGER PRIMARY KEY,
                identifier TEXT NOT NULL,
                latitude REAL NOT NULL,
                longitude REAL NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS v_sid_legs (
                airport_identifier TEXT,
                route_identifier TEXT,
                fix_identifier TEXT,
                fix_id INTEGER
            )
            """
        )
        conn.execute("INSERT INTO waypoint VALUES (100, 'DER09', ?, ?)", (explicit_der.lat, explicit_der.lon))
        conn.execute("INSERT INTO v_sid_legs VALUES ('ZABC', 'RW09', 'DER09', 100)")
        conn.commit()
        conn.close()
        return calculated_der, explicit_der

    def test_checks_arp_polar_input_against_all_runways_and_calculates_height(self):
        obstacle = ObstacleRecord(
            identifier="001",
            name="中心线障碍物",
            elevation_m=100.0,
            source_values={"原始编号": "001", "障碍物名称": "中心线障碍物"},
            magnetic_bearing_deg=92.0,
            arp_distance_m=1_000.0,
        )

        result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            source_headers=["原始编号", "障碍物名称"],
            arp_reference=self.arp_reference,
        )

        self.assertEqual(len(result.checks), 2)
        runway_9 = next(check for check in result.checks if check.runway_id == "09")
        runway_27 = next(check for check in result.checks if check.runway_id == "27")
        self.assertTrue(runway_9.is_inside)
        self.assertTrue(runway_9.is_intruding)
        self.assertTrue(runway_9.is_vertical_penetration)
        self.assertAlmostEqual(runway_9.along_track_m, 1_000.0, delta=1.0)
        self.assertAlmostEqual(runway_9.cross_track_distance_m, 0.0, delta=0.1)
        self.assertAlmostEqual(runway_9.height_difference_m, 69.52, delta=0.01)
        self.assertAlmostEqual(runway_9.profile_elevation_m, 42.48, delta=0.02)
        self.assertEqual(runway_9.height_difference_ft, 229)
        self.assertFalse(runway_27.is_inside)
        self.assertEqual(runway_27.reason, "位于 DER 后方")

    def test_offset_magnetic_bearing_changes_obstacle_projection(self):
        offset_centerline_point = destination_point(0.0, 0.0, 118.0, 1_000.0)
        obstacle = ObstacleRecord(
            identifier="013",
            name="偏置中心线障碍物",
            elevation_m=100.0,
            latitude=offset_centerline_point.lat,
            longitude=offset_centerline_point.lon,
        )

        plain_result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
        )
        plain_runway_9 = next(check for check in plain_result.checks if check.runway_id == "09")
        self.assertFalse(plain_runway_9.is_inside)

        offset_result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            offset_magnetic_bearings={"9": 120.0},
        )
        original_runway_9 = next(
            check
            for check in offset_result.checks
            if check.runway_id == "09" and check.scenario_id == "original"
        )
        runway_9 = next(
            check
            for check in offset_result.checks
            if check.runway_id == "09" and check.scenario_id == "offset"
        )

        self.assertFalse(original_runway_9.is_inside)
        self.assertTrue(runway_9.is_inside)
        self.assertTrue(runway_9.uses_offset_bearing)
        self.assertEqual(runway_9.scenario_name, "偏置")
        self.assertAlmostEqual(runway_9.runway_bearing_deg, 90.0)
        self.assertAlmostEqual(runway_9.offset_magnetic_bearing_deg, 120.0)
        self.assertAlmostEqual(runway_9.effective_bearing_deg, 118.0)
        self.assertAlmostEqual(runway_9.offset_angle_deg, 28.0)
        self.assertAlmostEqual(runway_9.along_track_m, 1_000.0, delta=1.0)
        self.assertAlmostEqual(runway_9.cross_track_distance_m, 0.0, delta=0.1)

    def test_zero_true_runway_bearing_is_not_replaced_by_offset_bearing(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute("INSERT INTO runway VALUES (3, 1, 'RW36', 3000, 0, 100, 0, 0, 45, 0)")
        conn.execute("INSERT INTO runway VALUES (4, 1, 'RW18', 3000, 180, 100, 0, 0, 45, 0)")
        conn.commit()
        conn.close()
        obstacle = ObstacleRecord(
            identifier="027",
            name="north runway",
            elevation_m=100.0,
            latitude=0.0,
            longitude=0.0,
        )

        result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            runway_ids=["36"],
            runway_offset_output_modes={"36": OFFSET_OUTPUT_OFFSET_ONLY},
            offset_magnetic_bearings={"36": 10.0},
        )

        check = result.checks[0]
        self.assertAlmostEqual(check.runway_bearing_deg, 0.0)
        self.assertAlmostEqual(check.effective_bearing_deg, 8.0)

    def test_offset_output_mode_can_emit_only_offset_scenario(self):
        obstacle = ObstacleRecord(
            identifier="014",
            name="偏置输出模式",
            elevation_m=100.0,
            latitude=0.0,
            longitude=0.0,
        )

        result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            offset_magnetic_bearings={"9": 120.0},
            offset_output_mode=OFFSET_OUTPUT_OFFSET_ONLY,
        )

        runway_9_scenarios = [
            check.scenario_id for check in result.checks if check.runway_id == "09"
        ]
        runway_27_scenarios = [
            check.scenario_id for check in result.checks if check.runway_id == "27"
        ]
        self.assertEqual(runway_9_scenarios, ["offset"])
        self.assertEqual(runway_27_scenarios, ["original"])

    def test_aip_check_can_limit_selected_runways(self):
        obstacle = ObstacleRecord(
            identifier="019",
            name="仅选跑道",
            elevation_m=100.0,
            latitude=0.0,
            longitude=0.0,
        )

        result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            runway_ids=["09"],
            runway_offset_output_modes={"09": OFFSET_OUTPUT_ORIGINAL_ONLY},
        )

        self.assertEqual([area.runway_id for area in result.areas], ["09"])
        self.assertEqual({check.runway_id for check in result.checks}, {"09"})
        self.assertEqual(result.skipped_runways, [])

    def test_aip_check_uses_per_runway_scenario_modes(self):
        obstacle = ObstacleRecord(
            identifier="020",
            name="逐跑道场景",
            elevation_m=100.0,
            latitude=0.0,
            longitude=0.0,
        )

        result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            runway_ids=["09", "27"],
            runway_offset_output_modes={
                "09": OFFSET_OUTPUT_ORIGINAL_AND_OFFSET,
                "27": OFFSET_OUTPUT_OFFSET_ONLY,
            },
            offset_magnetic_bearings={"09": 120.0, "27": 250.0},
        )

        scenarios_by_runway = {
            runway_id: [area.scenario_id for area in result.areas if area.runway_id == runway_id]
            for runway_id in {"09", "27"}
        }
        self.assertEqual(scenarios_by_runway["09"], ["original", "offset"])
        self.assertEqual(scenarios_by_runway["27"], ["offset"])

    def test_aip_check_uses_manual_magnetic_variation_override(self):
        obstacle = ObstacleRecord(
            identifier="021",
            name="人工磁差",
            elevation_m=100.0,
            magnetic_bearing_deg=100.0,
            arp_distance_m=1_000.0,
        )

        default_result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            runway_ids=["09"],
            arp_reference=self.arp_reference,
        )
        default_runway_9 = default_result.checks[0]
        self.assertFalse(default_runway_9.is_inside)

        override_result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            runway_ids=["09"],
            arp_reference=self.arp_reference,
            magnetic_variation_override=-10.0,
        )
        override_runway_9 = override_result.checks[0]
        self.assertTrue(override_runway_9.is_inside)
        self.assertEqual(override_result.magnetic_variation_source, "人工输入")
        self.assertAlmostEqual(override_result.magnetic_variation, -10.0)

    def test_aip_check_uses_manual_runway_magnetic_bearing_with_decimal(self):
        point = destination_point(0.0, 0.0, 98.4, 1_000.0)
        obstacle = ObstacleRecord(
            identifier="023",
            name="人工跑道磁方位",
            elevation_m=100.0,
            latitude=point.lat,
            longitude=point.lon,
        )

        default_result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            runway_ids=["09"],
        )
        default_runway_9 = default_result.checks[0]
        self.assertFalse(default_runway_9.is_inside)

        override_result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            runway_ids=["09"],
            runway_magnetic_bearings={"09": 100.4},
        )
        override_runway_9 = override_result.checks[0]

        self.assertTrue(override_runway_9.is_inside)
        self.assertAlmostEqual(override_runway_9.runway_bearing_deg, 98.4)
        self.assertAlmostEqual(override_runway_9.effective_bearing_deg, 98.4)
        self.assertAlmostEqual(override_result.areas[0].bearing_deg, 98.4)
        self.assertAlmostEqual(override_runway_9.cross_track_distance_m, 0.0, delta=0.1)

    def test_aip_offset_delta_uses_manual_runway_magnetic_bearing(self):
        obstacle = ObstacleRecord(
            identifier="025",
            name="偏置差使用人工跑道方位",
            elevation_m=100.0,
            latitude=0.0,
            longitude=0.0,
        )

        result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            runway_ids=["09"],
            runway_magnetic_bearings={"09": 100.4},
            runway_offset_output_modes={"09": OFFSET_OUTPUT_ORIGINAL_AND_OFFSET},
            offset_magnetic_bearings={"09": 120.5},
        )

        original = next(check for check in result.checks if check.scenario_id == "original")
        offset = next(check for check in result.checks if check.scenario_id == "offset")
        self.assertAlmostEqual(original.runway_bearing_deg, 98.4)
        self.assertAlmostEqual(original.effective_bearing_deg, 98.4)
        self.assertAlmostEqual(offset.runway_bearing_deg, 98.4)
        self.assertAlmostEqual(offset.offset_magnetic_bearing_deg, 120.5)
        self.assertAlmostEqual(offset.effective_bearing_deg, 118.5)
        self.assertAlmostEqual(offset.offset_angle_deg, 20.1)

    def test_aip_manual_runway_magnetic_bearing_rejects_invalid_value(self):
        obstacle = ObstacleRecord(
            identifier="026",
            name="跑道磁方位错误",
            elevation_m=100.0,
            latitude=0.0,
            longitude=0.0,
        )

        with self.assertRaises(ValueError):
            check_obstacles_for_airport(
                self.db_path,
                "ZABC",
                [obstacle],
                self.parameters,
                runway_ids=["09"],
                runway_magnetic_bearings={"09": 360.1},
            )

    def test_aip_check_reports_missing_per_runway_offset_as_skipped_runway(self):
        obstacle = ObstacleRecord(
            identifier="022",
            name="缺少逐跑道偏置",
            elevation_m=100.0,
            latitude=0.0,
            longitude=0.0,
        )

        result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            runway_ids=["09"],
            runway_offset_output_modes={"09": OFFSET_OUTPUT_OFFSET_ONLY},
        )

        self.assertEqual(result.checks, [])
        self.assertEqual(len(result.skipped_runways), 1)
        self.assertIn("未填写偏置磁方位", result.skipped_runways[0].message)

    def test_clearway_starts_horizontal_protection_after_der_but_reports_der_distance(self):
        point = destination_point(0.0, 0.0, 90.0, 200.0)
        obstacle = ObstacleRecord(
            identifier="016",
            name="净空道内障碍物",
            elevation_m=100.0,
            latitude=point.lat,
            longitude=point.lon,
        )

        result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            clearway_lengths_m={"9": 300.0},
        )
        runway_9 = next(check for check in result.checks if check.runway_id == "09")

        self.assertFalse(runway_9.is_inside)
        self.assertEqual(runway_9.reason, "位于净空道内/保护区起点前")
        self.assertAlmostEqual(runway_9.along_track_m, 200.0, delta=1.0)
        self.assertAlmostEqual(runway_9.protection_along_track_m, -100.0, delta=1.0)
        self.assertAlmostEqual(runway_9.clearway_length_m, 300.0)
        self.assertIsNone(runway_9.allowed_half_width_m)

    def test_clearway_hit_uses_der_distance_for_vertical_profile(self):
        point = destination_point(0.0, 0.0, 90.0, 1_000.0)
        obstacle = ObstacleRecord(
            identifier="017",
            name="净空道后障碍物",
            elevation_m=100.0,
            latitude=point.lat,
            longitude=point.lon,
        )

        result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            clearway_lengths_m={"9": 300.0},
        )
        runway_9 = next(check for check in result.checks if check.runway_id == "09")

        self.assertTrue(runway_9.is_inside)
        self.assertAlmostEqual(runway_9.along_track_m, 1_000.0, delta=1.0)
        self.assertAlmostEqual(runway_9.protection_along_track_m, 700.0, delta=1.0)
        self.assertAlmostEqual(runway_9.profile_elevation_m, 42.48, delta=0.02)

    def test_uses_vertical_profile_and_configured_clearance_margin(self):
        obstacle = ObstacleRecord(
            identifier="009",
            name="profile below",
            elevation_m=40.0,
            magnetic_bearing_deg=92.0,
            arp_distance_m=1_000.0,
        )

        result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            arp_reference=self.arp_reference,
        )
        runway_9 = next(check for check in result.checks if check.runway_id == "09")

        self.assertTrue(runway_9.is_inside)
        self.assertFalse(runway_9.is_intruding)
        self.assertFalse(runway_9.is_vertical_penetration)
        self.assertEqual(runway_9.final_status, "水平命中，未侵入剖面")
        self.assertAlmostEqual(runway_9.vertical_clearance_m, 2.48, delta=0.02)

        strict_parameters = PathAreaParameters(
            length_m=2_000.0,
            initial_half_width_m=90.0,
            splay_ratio=0.0,
            max_half_width_m=90.0,
            step_m=500.0,
            vertical_clearance_margin_m=3.0,
        )
        strict_result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            strict_parameters,
            arp_reference=self.arp_reference,
        )
        strict_runway_9 = next(check for check in strict_result.checks if check.runway_id == "09")
        self.assertTrue(strict_runway_9.is_intruding)

    def test_obstacle_on_vertical_profile_is_intruding(self):
        obstacle = ObstacleRecord(
            identifier="018",
            name="on profile",
            elevation_m=42.48,
            magnetic_bearing_deg=92.0,
            arp_distance_m=1_000.0,
        )

        result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            arp_reference=self.arp_reference,
        )
        runway_9 = next(check for check in result.checks if check.runway_id == "09")

        self.assertTrue(runway_9.is_inside)
        self.assertTrue(runway_9.is_intruding)
        self.assertTrue(runway_9.is_vertical_penetration)
        self.assertAlmostEqual(runway_9.vertical_clearance_m, 0.0, delta=0.02)

    def test_marks_horizontal_hit_for_manual_review_when_der_elevation_is_missing(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute("UPDATE runway SET elevation = NULL WHERE identifier = 'RW27'")
        conn.commit()
        conn.close()
        obstacle = ObstacleRecord(
            identifier="010",
            name="missing DER elevation",
            elevation_m=100.0,
            magnetic_bearing_deg=92.0,
            arp_distance_m=1_000.0,
        )

        result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            arp_reference=self.arp_reference,
        )
        runway_9 = next(check for check in result.checks if check.runway_id == "09")

        self.assertTrue(runway_9.is_inside)
        self.assertFalse(runway_9.is_intruding)
        self.assertTrue(runway_9.needs_manual_review)
        self.assertIsNone(runway_9.profile_elevation_m)
        self.assertEqual(runway_9.final_status, "需人工复核")
        export_obstacle_check_kml(result, self.kml_path)
        self.assertIn("Manual Review Required (1)", self.kml_path.read_text(encoding="utf-8"))

    def test_marks_obstacle_outside_when_cross_track_distance_exceeds_width(self):
        centerline_point = destination_point(0.0, 0.0, 90.0, 1_000.0)
        right_side_point = destination_point(
            centerline_point.lat,
            centerline_point.lon,
            180.0,
            100.0,
        )
        obstacle = ObstacleRecord(
            identifier="002",
            name="横向超界",
            elevation_m=50.0,
            latitude=right_side_point.lat,
            longitude=right_side_point.lon,
        )

        result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            arp_reference=self.arp_reference,
        )
        runway_9 = next(check for check in result.checks if check.runway_id == "09")

        self.assertFalse(runway_9.is_inside)
        self.assertEqual(runway_9.side, "右侧")
        self.assertEqual(runway_9.reason, "横向距离超过该处保护区半宽")

    def test_boundary_margin_includes_obstacle_for_vertical_check_and_excel_note(self):
        centerline_point = destination_point(0.0, 0.0, 90.0, 1_000.0)
        boundary_point = destination_point(
            centerline_point.lat,
            centerline_point.lon,
            180.0,
            100.0,
        )
        obstacle = ObstacleRecord(
            identifier="030",
            name="边界外30m",
            elevation_m=100.0,
            source_values={"原始编号": "030", "障碍物名称": "边界外30m"},
            latitude=boundary_point.lat,
            longitude=boundary_point.lon,
        )

        result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            source_headers=["原始编号", "障碍物名称"],
            boundary_inclusion_margin_m=30.0,
        )
        runway_9 = next(check for check in result.checks if check.runway_id == "09")

        self.assertTrue(runway_9.is_inside)
        self.assertTrue(runway_9.is_boundary_review)
        self.assertTrue(runway_9.is_intruding)
        self.assertEqual(runway_9.review_note, "边界外30m，需人工复核")
        self.assertEqual(runway_9.horizontal_status, "边界外30m纳入")

        export_obstacle_check_results_xlsx(result, self.output_path)
        workbook = load_workbook(self.output_path, data_only=True)
        try:
            control_sheet = workbook["障碍物筛选-待检查"]
            self.assertEqual(
                [control_sheet.cell(3, column).value for column in range(1, 6)],
                ["序号", "名称", "高", "距离", "备注"],
            )
            self.assertEqual(control_sheet.cell(4, 1).value, "030")
            self.assertEqual(control_sheet.cell(4, 5).value, "边界外30m，需人工复核")
            result_sheet = workbook["校核结果"]
            headers = [cell.value for cell in result_sheet[1]]
            self.assertEqual(
                result_sheet.cell(2, headers.index("备注") + 1).value,
                "边界外30m，需人工复核",
            )
            self.assertEqual(
                result_sheet.cell(2, headers.index("最终判定") + 1).value,
                "侵入起飞保护区",
            )
        finally:
            workbook.close()

        export_obstacle_check_kml(result, self.kml_path)
        kml_text = self.kml_path.read_text(encoding="utf-8")
        self.assertIn("Obstacles Intruding Departure Profiles (1)", kml_text)
        self.assertIn("边界外30m，需人工复核", kml_text)

    def test_boundary_margin_does_not_include_obstacle_beyond_30m(self):
        centerline_point = destination_point(0.0, 0.0, 90.0, 1_000.0)
        beyond_margin_point = destination_point(
            centerline_point.lat,
            centerline_point.lon,
            180.0,
            125.0,
        )
        obstacle = ObstacleRecord(
            identifier="031",
            name="边界外超过30m",
            elevation_m=100.0,
            latitude=beyond_margin_point.lat,
            longitude=beyond_margin_point.lon,
        )

        result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            boundary_inclusion_margin_m=30.0,
        )
        runway_9 = next(check for check in result.checks if check.runway_id == "09")

        self.assertFalse(runway_9.is_inside)
        self.assertFalse(runway_9.is_boundary_review)
        self.assertEqual(runway_9.review_note, "")

    def test_rejected_explicit_der_warning_is_exported_in_aip_control_notes(self):
        calculated_der, _ = self._add_rejected_explicit_der_for_runway_9()
        obstacle_point = destination_point(calculated_der.lat, calculated_der.lon, 90.0, 1_000.0)
        obstacle = ObstacleRecord(
            identifier="032",
            name="DER差异提示",
            elevation_m=100.0,
            source_values={"原始编号": "032", "障碍物名称": "DER差异提示"},
            latitude=obstacle_point.lat,
            longitude=obstacle_point.lon,
        )

        result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            runway_ids=["09"],
            source_headers=["原始编号", "障碍物名称"],
        )
        runway_9 = result.checks[0]

        self.assertTrue(runway_9.is_intruding)
        self.assertIn("DER点与反算跑道末端相差 6.00 m", runway_9.der_warning_note)
        self.assertIn("现基于反算的跑道末端进行计算", runway_9.review_note)

        export_obstacle_check_results_xlsx(result, self.output_path)
        workbook = load_workbook(self.output_path, data_only=True)
        try:
            control_sheet = workbook["障碍物筛选-待检查"]
            self.assertIn("DER点与反算跑道末端相差 6.00 m", control_sheet.cell(4, 5).value)
            result_sheet = workbook["校核结果"]
            headers = [cell.value for cell in result_sheet[1]]
            self.assertIn(
                "现基于反算的跑道末端进行计算",
                result_sheet.cell(2, headers.index("备注") + 1).value,
            )
        finally:
            workbook.close()

    def test_rejected_explicit_der_warning_is_exported_in_manual_ft_summary(self):
        calculated_der, _ = self._add_rejected_explicit_der_for_runway_9()
        point = destination_point(calculated_der.lat, calculated_der.lon, 90.0, 1_000.0)

        result = locate_manual_ft_obstacle_nearby_airports(
            self.db_path,
            point.lat,
            point.lon,
            200.0,
            self.parameters,
            original_input="manual point",
        )

        self.assertTrue(result.has_matches)
        match = next(match for match in result.matches if match.check.runway_id == "09")
        self.assertIn("DER点与反算跑道末端相差 6.00 m", match.check.der_warning_note)

        export_manual_ft_obstacle_search_xlsx(result, self.nearby_output_path)
        workbook = load_workbook(self.nearby_output_path, data_only=True)
        try:
            summary_sheet = workbook["定位摘要"]
            summary_rows = {
                summary_sheet.cell(row, 1).value: summary_sheet.cell(row, 2).value
                for row in range(1, summary_sheet.max_row + 1)
            }
            self.assertIn("DER提示", summary_rows)
            self.assertIn("ZABC RWY09", summary_rows["DER提示"])
            self.assertIn("DER点与反算跑道末端相差 6.00 m", summary_rows["DER提示"])
            self.assertIn("现基于反算的跑道末端进行计算", summary_rows["DER提示"])
        finally:
            workbook.close()

    def test_exports_summary_results_and_skipped_runway_sheets(self):
        obstacle = ObstacleRecord(
            identifier="003",
            name="导出验证",
            elevation_m=100.0,
            source_values={"原始编号": "003", "障碍物名称": "导出验证"},
            magnetic_bearing_deg=92.0,
            arp_distance_m=1_000.0,
        )
        result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            source_headers=["原始编号", "障碍物名称"],
            arp_reference=self.arp_reference,
        )

        export_obstacle_check_results_xlsx(result, self.output_path)
        workbook = load_workbook(self.output_path, data_only=True)
        try:
            self.assertEqual(
                workbook.sheetnames,
                ["障碍物筛选-待检查", "校核摘要", "校核结果", "未校验跑道"],
            )
            control_sheet = workbook["障碍物筛选-待检查"]
            self.assertEqual(control_sheet.cell(1, 1).value, "09跑道计算出来的控制障碍物")
            self.assertEqual(
                [control_sheet.cell(3, column).value for column in range(1, 6)],
                ["序号", "名称", "高", "距离", "备注"],
            )
            self.assertEqual(control_sheet.cell(4, 1).value, "003")
            self.assertEqual(control_sheet.cell(4, 2).value, "导出验证")
            self.assertEqual(control_sheet.cell(4, 3).value, 229)
            self.assertEqual(control_sheet.cell(4, 4).value, 1000)
            self.assertEqual(control_sheet.cell(4, 5).value, None)
            self.assertEqual(control_sheet.cell(8, 1).value, "27跑道计算出来的控制障碍物")
            self.assertEqual(control_sheet.cell(11, 2).value, "无控制障碍物")
            result_sheet = workbook["校核结果"]
            headers = [cell.value for cell in result_sheet[1]]
            self.assertIn("最终判定", headers)
            self.assertIn("备注", headers)
            self.assertIn("投影点距 DER（m）", headers)
            self.assertIn("相对 DER 高差（ft，向上取整）", headers)
            self.assertEqual(result_sheet.max_row, 3)
            self.assertEqual(result_sheet.cell(2, headers.index("是否在保护区内") + 1).value, "在保护区内")
            self.assertEqual(result_sheet.cell(2, headers.index("最终判定") + 1).value, "侵入起飞保护区")
            self.assertEqual(
                result_sheet.cell(2, headers.index("相对 DER 高差（ft，向上取整）") + 1).value,
                229,
            )
            summary_sheet = workbook["校核摘要"]
            self.assertEqual(summary_sheet.cell(3, 2).value, "N000000")
            self.assertEqual(summary_sheet.cell(4, 2).value, "E000000")
        finally:
            workbook.close()

    def test_aip_check_can_override_der_elevation_in_feet(self):
        obstacle = ObstacleRecord(
            identifier="024",
            name="人工跑道末端高",
            elevation_m=100.0,
            magnetic_bearing_deg=92.0,
            arp_distance_m=1_000.0,
        )

        result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            runway_ids=["09"],
            arp_reference=self.arp_reference,
            der_elevation_overrides_ft={"09": 200.0},
        )

        runway_9 = result.checks[0]
        self.assertAlmostEqual(runway_9.der_elevation_m, 60.96)
        self.assertEqual(runway_9.height_difference_ft, 129)
        self.assertAlmostEqual(runway_9.profile_elevation_m, 72.96, delta=0.02)

        export_obstacle_check_results_xlsx(result, self.output_path)
        workbook = load_workbook(self.output_path, data_only=True)
        try:
            control_sheet = workbook["障碍物筛选-待检查"]
            self.assertEqual(control_sheet.cell(4, 3).value, 129)
            result_sheet = workbook["校核结果"]
            headers = [cell.value for cell in result_sheet[1]]
            self.assertEqual(
                result_sheet.cell(2, headers.index("DER 跑道端海拔（m）") + 1).value,
                60.96,
            )
        finally:
            workbook.close()

    def test_polar_input_requires_manual_arp(self):
        obstacle = ObstacleRecord(
            identifier="004",
            name="缺少 ARP",
            elevation_m=100.0,
            magnetic_bearing_deg=92.0,
            arp_distance_m=1_000.0,
        )

        result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
        )

        self.assertEqual(result.valid_obstacle_count, 0)
        self.assertEqual(result.checks, [])
        self.assertEqual(len(result.input_issues), 1)
        self.assertIn("手工输入机场基准点", result.input_issues[0].message)

    def test_locates_manual_obstacle_against_only_nearby_airport_matches(self):
        point = destination_point(0.0, 0.0, 90.0, 1_000.0)
        obstacle = ObstacleRecord(
            identifier="007",
            name="手工定位",
            elevation_m=100.0,
            latitude=point.lat,
            longitude=point.lon,
        )

        result = locate_manual_obstacle_nearby_airports(
            self.db_path,
            obstacle,
            self.parameters,
        )

        self.assertEqual(result.candidate_airport_icaos, ["ZABC"])
        self.assertEqual(len(result.matches), 1)
        match = result.matches[0]
        self.assertEqual(match.airport_icao, "ZABC")
        self.assertEqual(match.check.runway_id, "09")
        self.assertTrue(match.check.is_inside)
        self.assertAlmostEqual(match.check.along_track_m, 1_000.0, delta=1.0)

        export_nearby_obstacle_search_xlsx(result, self.nearby_output_path)
        export_nearby_obstacle_search_kml(result, self.nearby_kml_path)
        workbook = load_workbook(self.nearby_output_path, data_only=True)
        try:
            self.assertEqual(workbook.sheetnames, ["定位摘要", "命中航径区", "人工复核"])
            matches_sheet = workbook["命中航径区"]
            self.assertEqual(matches_sheet.cell(2, 1).value, "ZABC")
            self.assertEqual(matches_sheet.cell(2, 2).value, "09")
        finally:
            workbook.close()
        kml_text = self.nearby_kml_path.read_text(encoding="utf-8")
        self.assertIn("ZABC RWY 09", kml_text)
        self.assertNotIn("RWY 27", kml_text)

    def test_screens_manual_coordinate_without_elevation(self):
        point = destination_point(0.0, 0.0, 90.0, 1_000.0)

        result = locate_manual_point_nearby_airports(
            self.db_path,
            point.lat,
            point.lon,
            self.parameters,
            original_input="0.0, 0.00899",
        )

        self.assertEqual(result.candidate_airport_icaos, ["ZABC"])
        self.assertTrue(result.has_matches)
        self.assertEqual(len(result.matches), 1)
        match = result.matches[0]
        self.assertEqual(match.airport_icao, "ZABC")
        self.assertEqual(match.check.runway_id, "09")
        self.assertEqual(match.check.horizontal_status, "在保护区内")
        self.assertAlmostEqual(match.check.along_track_m, 1_000.0, delta=1.0)
        self.assertAlmostEqual(match.check.cross_track_distance_m, 0.0, delta=0.1)

    def test_manual_coordinate_screening_uses_imported_eosid_route(self):
        turn = destination_point(0.0, 0.0, 90.0, 500.0)
        end = destination_point(turn.lat, turn.lon, 0.0, 1_000.0)
        obstacle_point = destination_point(turn.lat, turn.lon, 0.0, 500.0)
        route = StoredEosidRoute(
            route_id="route-1",
            airport_icao="ZABC",
            runway_id="9",
            der_runway_id="27",
            route_name="NORTH TURN",
            internal_kml_path=str(self.work_dir / "route.kml"),
            source_path=str(self.work_dir / "source.kml"),
            imported_at="2026-01-01T00:00:00+00:00",
            points=[
                {"lat": 0.0, "lon": 0.0, "alt_m": 0.0},
                {"lat": turn.lat, "lon": turn.lon, "alt_m": 0.0},
                {"lat": end.lat, "lon": end.lon, "alt_m": 0.0},
            ],
            der_distance_from_kml_start_m=0.0,
            der_connection_mode="replaced_first_point",
            import_note="",
        )

        screening = locate_manual_point_nearby_airports(
            self.db_path,
            obstacle_point.lat,
            obstacle_point.lon,
            self.parameters,
            eosid_routes=[route],
        )

        eosid_matches = [
            match for match in screening.matches if match.check.scenario_name == "EOSID NORTH TURN"
        ]
        self.assertEqual(len(eosid_matches), 1)
        self.assertAlmostEqual(eosid_matches[0].check.along_track_m, 1_000.0, delta=2.0)
        self.assertAlmostEqual(eosid_matches[0].check.cross_track_distance_m, 0.0, delta=0.5)

        final = locate_manual_ft_obstacle_nearby_airports(
            self.db_path,
            obstacle_point.lat,
            obstacle_point.lon,
            200.0,
            self.parameters,
            eosid_routes=[route],
        )
        eosid_final_matches = [
            match for match in final.matches if match.check.scenario_name == "EOSID NORTH TURN"
        ]
        self.assertEqual(len(eosid_final_matches), 1)
        self.assertAlmostEqual(eosid_final_matches[0].check.height_difference_ft, 100.0)
        self.assertAlmostEqual(eosid_final_matches[0].check.along_track_m, 1_000.0, delta=2.0)

        export_manual_ft_obstacle_search_kml(final, self.nearby_kml_path)
        kml_text = self.nearby_kml_path.read_text(encoding="utf-8")
        self.assertIn("EOSID NORTH TURN", kml_text)
        self.assertIn("EOSID Centerline", kml_text)

    def test_manual_coordinate_screening_uses_imported_eosid_kml_boundaries(self):
        start = GeoPoint(0.0, 0.0)
        end = destination_point(0.0, 0.0, 90.0, 1_000.0)
        mid = destination_point(0.0, 0.0, 90.0, 500.0)
        obstacle_point = destination_point(mid.lat, mid.lon, 180.0, 120.0)
        left_start = destination_point(start.lat, start.lon, 0.0, 200.0)
        left_end = destination_point(end.lat, end.lon, 0.0, 200.0)
        right_start = destination_point(start.lat, start.lon, 180.0, 200.0)
        right_end = destination_point(end.lat, end.lon, 180.0, 200.0)
        route = StoredEosidRoute(
            route_id="route-2",
            airport_icao="ZABC",
            runway_id="9",
            der_runway_id="27",
            route_name="KML AREA",
            internal_kml_path=str(self.work_dir / "route.kml"),
            source_path=str(self.work_dir / "source.kml"),
            imported_at="2026-01-01T00:00:00+00:00",
            points=[
                {"lat": start.lat, "lon": start.lon, "alt_m": 0.0},
                {"lat": end.lat, "lon": end.lon, "alt_m": 0.0},
            ],
            der_distance_from_kml_start_m=0.0,
            der_connection_mode="replaced_first_point",
            import_note="",
            geometry_mode=GEOMETRY_MODE_KML_BOUNDARY,
            left_boundary=[
                {"lat": left_start.lat, "lon": left_start.lon, "alt_m": 0.0},
                {"lat": left_end.lat, "lon": left_end.lon, "alt_m": 0.0},
            ],
            right_boundary=[
                {"lat": right_start.lat, "lon": right_start.lon, "alt_m": 0.0},
                {"lat": right_end.lat, "lon": right_end.lon, "alt_m": 0.0},
            ],
        )
        narrow_parameters = PathAreaParameters(
            length_m=2_000.0,
            initial_half_width_m=10.0,
            splay_ratio=0.0,
            max_half_width_m=10.0,
            step_m=500.0,
        )

        screening = locate_manual_point_nearby_airports(
            self.db_path,
            obstacle_point.lat,
            obstacle_point.lon,
            narrow_parameters,
            eosid_routes=[route],
        )

        eosid_matches = [
            match for match in screening.matches if match.check.scenario_name == "EOSID KML AREA"
        ]
        self.assertEqual(len(eosid_matches), 1)
        self.assertEqual(eosid_matches[0].check.reason, "在 EOSID KML 保护区内")
        self.assertIsNone(eosid_matches[0].check.allowed_half_width_m)

    def test_parses_notam_runway_threshold_polar_points(self):
        entries = parse_manual_runway_polar_entries(
            "DIST 527M, MAG BRG 92 DEG AND DIST 606M, MAG BRG 67 DEG FROM RWY 30R THR."
        )

        self.assertEqual(len(entries), 2)
        self.assertAlmostEqual(entries[0].distance_m, 527.0)
        self.assertAlmostEqual(entries[0].magnetic_bearing_deg, 92.0)
        self.assertAlmostEqual(entries[1].distance_m, 606.0)
        self.assertAlmostEqual(entries[1].magnetic_bearing_deg, 67.0)

        simple = parse_manual_runway_polar_entries("92 527")
        self.assertEqual(len(simple), 1)
        self.assertAlmostEqual(simple[0].magnetic_bearing_deg, 92.0)
        self.assertAlmostEqual(simple[0].distance_m, 527.0)

        columns = parse_manual_runway_polar_columns("92\n67", "527\n606")
        self.assertEqual(len(columns), 2)
        self.assertAlmostEqual(columns[0].magnetic_bearing_deg, 92.0)
        self.assertAlmostEqual(columns[0].distance_m, 527.0)
        self.assertAlmostEqual(columns[1].magnetic_bearing_deg, 67.0)
        self.assertAlmostEqual(columns[1].distance_m, 606.0)

    def test_manual_result_table_formats_copyable_compact_dms_coordinate(self):
        self.assertIn("纬度/经度(WGS84)", MANUAL_FT_RESULT_COLUMNS)
        self.assertEqual(
            _format_compact_dms_coordinate(
                53 + 36 / 60 + 59 / 3600,
                9 + 57 / 60 + 34 / 3600,
            ),
            "533659N 0095734E",
        )

    def test_runway_threshold_polar_screening_reuses_nearby_runway_checks(self):
        entries = parse_manual_runway_polar_entries("DIST 1000M, MAG BRG 92 DEG")

        screening = locate_manual_runway_polar_points_nearby_airports(
            self.db_path,
            "ZABC",
            "09",
            entries,
            self.parameters,
        )

        self.assertTrue(screening.has_matches)
        self.assertEqual(len(screening.point_results), 1)
        point = screening.points[0]
        self.assertEqual(point.source_airport_icao, "ZABC")
        self.assertEqual(point.source_runway_id, "09")
        self.assertAlmostEqual(point.threshold_latitude, 0.0)
        self.assertAlmostEqual(point.threshold_longitude, 0.0)
        self.assertAlmostEqual(point.true_bearing_deg, 90.0)
        self.assertIn("MAG 92.000", point.original_input)
        match = screening.point_results[0].search_result.matches[0]
        self.assertEqual(match.airport_icao, "ZABC")
        self.assertEqual(match.check.runway_id, "09")
        self.assertAlmostEqual(match.check.along_track_m, 1_000.0, delta=1.0)

        final = locate_manual_runway_polar_ft_points_nearby_airports(
            self.db_path,
            screening.points,
            200.0,
            self.parameters,
        )
        self.assertTrue(final.has_matches)
        self.assertEqual(len(final.matches), 1)
        self.assertAlmostEqual(final.matches[0][1].check.height_difference_ft, 100.0)

        polar_output_path = self.work_dir / "manual_runway_polar.xlsx"
        polar_kml_path = self.work_dir / "manual_runway_polar.kml"
        export_manual_runway_polar_ft_obstacle_search_xlsx(final, polar_output_path)
        export_manual_runway_polar_ft_obstacle_search_kml(final, polar_kml_path)
        workbook = load_workbook(polar_output_path, data_only=True)
        try:
            self.assertEqual(workbook.sheetnames, ["定位摘要", "反算点", "命中航径区", "人工复核"])
            points_sheet = workbook["反算点"]
            self.assertEqual(points_sheet.cell(2, 1).value, "P1")
            self.assertEqual(points_sheet.cell(2, 2).value, "ZABC")
            self.assertEqual(points_sheet.cell(2, 3).value, "RWY09 THR")
            matches_sheet = workbook["命中航径区"]
            self.assertEqual(matches_sheet.cell(2, 1).value, "P1")
            self.assertEqual(matches_sheet.cell(2, 9).value, "ZABC")
            self.assertEqual(matches_sheet.cell(2, 10).value, "09")
            headers = [cell.value for cell in matches_sheet[1]]
            self.assertIn("跑道末端", headers)
            self.assertNotIn("DER 跑道端", headers)
            self.assertEqual(matches_sheet.cell(2, headers.index("跑道末端") + 1).value, "RWY27")
        finally:
            workbook.close()
        kml_text = polar_kml_path.read_text(encoding="utf-8")
        self.assertIn("P1 MAG 92.000 DIST 1000.0m", kml_text)
        self.assertIn("ZABC RWY 09", kml_text)
        self.assertNotIn("DER RWY27", kml_text)

    def test_reference_point_polar_screening_uses_user_magnetic_variation_and_exports(self):
        entries = parse_manual_runway_polar_entries("DIST 1000M, MAG BRG 92 DEG")

        screening = locate_manual_reference_polar_points_for_airport(
            self.db_path,
            "ZABC",
            self.arp_reference,
            entries,
            -2.0,
            self.parameters,
        )

        self.assertTrue(screening.has_matches)
        self.assertEqual(screening.candidate_airport_icaos, ["ZABC"])
        self.assertEqual(len(screening.points), 1)
        point = screening.points[0]
        self.assertEqual(point.source_airport_icao, "ZABC")
        self.assertAlmostEqual(point.true_bearing_deg, 90.0)
        self.assertAlmostEqual(point.latitude, 0.0, delta=0.00001)
        self.assertIn("REF", point.original_input)
        match = screening.point_results[0].search_result.matches[0]
        self.assertEqual(match.airport_icao, "ZABC")
        self.assertEqual(match.check.runway_id, "09")
        self.assertAlmostEqual(match.check.along_track_m, 1_000.0, delta=1.0)

        override = locate_manual_reference_polar_points_for_airport(
            self.db_path,
            "ZABC",
            self.arp_reference,
            entries,
            0.0,
            self.parameters,
        )
        self.assertAlmostEqual(override.points[0].true_bearing_deg, 92.0)

        final = locate_manual_reference_polar_ft_points_for_airport(
            self.db_path,
            screening.points,
            200.0,
            self.parameters,
        )
        self.assertTrue(final.has_matches)
        self.assertEqual(final.candidate_airport_icaos, ["ZABC"])
        self.assertEqual(len(final.matches), 1)
        self.assertAlmostEqual(final.matches[0][1].check.height_difference_ft, 100.0)

        reference_output_path = self.work_dir / "manual_reference_polar.xlsx"
        reference_kml_path = self.work_dir / "manual_reference_polar.kml"
        export_manual_reference_polar_ft_obstacle_search_xlsx(final, reference_output_path)
        export_manual_reference_polar_ft_obstacle_search_kml(final, reference_kml_path)

        workbook = load_workbook(reference_output_path, data_only=True)
        try:
            points_sheet = workbook.worksheets[1]
            matches_sheet = workbook.worksheets[2]
            self.assertEqual(points_sheet.cell(2, 1).value, "P1")
            self.assertEqual(points_sheet.cell(2, 2).value, "ZABC")
            self.assertEqual(points_sheet.cell(2, 9).value, -2)
            self.assertEqual(points_sheet.cell(2, 10).value, 90)
            self.assertEqual(matches_sheet.cell(2, 1).value, "P1")
            self.assertEqual(matches_sheet.cell(2, 7).value, -2)
            self.assertEqual(matches_sheet.cell(2, 8).value, 90)
            self.assertEqual(matches_sheet.cell(2, 11).value, "ZABC")
            self.assertEqual(matches_sheet.cell(2, 12).value, "09")
        finally:
            workbook.close()
        kml_text = reference_kml_path.read_text(encoding="utf-8")
        self.assertIn("P1 REF MAG 92.000 DIST 1000.0m", kml_text)
        self.assertIn("ZABC RWY09", kml_text)
        self.assertIn("-2.000 deg", kml_text)

    def test_horizontal_screening_keeps_hit_when_der_elevation_is_missing(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute("UPDATE runway SET elevation = NULL WHERE identifier = 'RW27'")
        conn.commit()
        conn.close()
        point = destination_point(0.0, 0.0, 90.0, 1_000.0)

        result = locate_manual_point_nearby_airports(
            self.db_path,
            point.lat,
            point.lon,
            self.parameters,
        )

        self.assertTrue(result.has_matches)
        self.assertEqual(len(result.matches), 1)
        self.assertIsNone(result.matches[0].check.der_elevation_m)

    def test_manual_coordinate_final_check_uses_feet_without_meter_roundtrip(self):
        point = destination_point(0.0, 0.0, 90.0, 1_000.0)

        result = locate_manual_ft_obstacle_nearby_airports(
            self.db_path,
            point.lat,
            point.lon,
            200.0,
            self.parameters,
            original_input="manual point",
        )

        self.assertEqual(result.candidate_airport_icaos, ["ZABC"])
        self.assertEqual(len(result.matches), 1)
        match = result.matches[0]
        self.assertEqual(match.airport_icao, "ZABC")
        self.assertEqual(match.check.runway_id, "09")
        self.assertAlmostEqual(match.check.der_elevation_ft, 100.0)
        self.assertAlmostEqual(match.check.height_difference_ft, 100.0)
        self.assertAlmostEqual(match.check.along_track_m, 1_000.0, delta=1.0)
        self.assertAlmostEqual(match.check.along_track_ft, 3_280.84, delta=1.0)
        self.assertAlmostEqual(match.check.profile_elevation_ft, 139.37, delta=0.05)
        self.assertTrue(match.check.is_intruding)

        export_manual_ft_obstacle_search_xlsx(result, self.nearby_output_path)
        export_manual_ft_obstacle_search_kml(result, self.nearby_kml_path)
        workbook = load_workbook(self.nearby_output_path, data_only=True)
        try:
            self.assertLess(
                MANUAL_FT_RESULT_COLUMNS.index("高差 (ft)"),
                MANUAL_FT_RESULT_COLUMNS.index("距跑道末端 (m)"),
            )
            summary_sheet = workbook["定位摘要"]
            summary_labels = [summary_sheet.cell(row, 1).value for row in range(1, summary_sheet.max_row + 1)]
            self.assertEqual(
                summary_labels,
                [
                    "项目",
                    "障碍物所在的机场",
                    "命中跑道及跑道末端高度",
                    "障碍物相对跑道末端高差",
                    "障碍物距跑道末端距离",
                    "导航数据库来源",
                    "重要提示",
                ],
            )
            self.assertEqual(summary_sheet.cell(2, 2).value, "ZABC")
            self.assertEqual(summary_sheet.cell(3, 2).value, "ZABC RWY09 跑道末端: 100.00 ft")
            self.assertEqual(summary_sheet.cell(4, 2).value, "ZABC RWY09: 100.00 ft")
            self.assertEqual(summary_sheet.cell(5, 2).value, "ZABC RWY09: 1000.00 m")
            self.assertEqual(summary_sheet.cell(6, 2).value, "当前导航库")
            self.assertIn("跑道末端位置及高度使用导航数据库数据", summary_sheet.cell(7, 2).value)
            self.assertIn("请以航图数据为准", summary_sheet.cell(7, 2).value)

            matches_sheet = workbook["命中航径区"]
            headers = [cell.value for cell in matches_sheet[1]]
            self.assertIn("跑道末端", headers)
            self.assertNotIn("DER 跑道端", headers)
            self.assertEqual(matches_sheet.cell(2, headers.index("跑道末端") + 1).value, "RWY27")
            self.assertIn("相对跑道末端高差（ft）", headers)
            self.assertIn("剖面允许海拔（ft）", headers)
            self.assertEqual(matches_sheet.cell(2, headers.index("相对跑道末端高差（ft）") + 1).value, 100)
        finally:
            workbook.close()
        kml_text = self.nearby_kml_path.read_text(encoding="utf-8")
        self.assertIn("障碍物所在的机场: ZABC", kml_text)
        self.assertIn("命中跑道及跑道末端高度: ZABC RWY09 跑道末端: 100.00 ft", kml_text)
        self.assertIn("障碍物相对跑道末端高差: ZABC RWY09: 100.00 ft", kml_text)
        self.assertIn("障碍物距跑道末端距离: ZABC RWY09: 1000.00 m", kml_text)
        self.assertIn(
            "重要提示: 跑道末端位置及高度使用导航数据库数据，且未考虑净空道或停止道，需进行人工复核，并请以航图数据为准。",
            kml_text,
        )
        self.assertIn("定位结论: 已找到航径区命中", kml_text)
        self.assertNotIn("KML 点高度", kml_text)
        self.assertNotIn("DER RWY27", kml_text)
        self.assertIn("相对跑道末端高差 100.00 ft", kml_text)
        self.assertIn("剖面允许海拔 139.37 ft", kml_text)

    def test_manual_coordinate_final_check_reviews_missing_der_feet(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute("UPDATE runway SET elevation = NULL WHERE identifier = 'RW27'")
        conn.commit()
        conn.close()
        point = destination_point(0.0, 0.0, 90.0, 1_000.0)

        result = locate_manual_ft_obstacle_nearby_airports(
            self.db_path,
            point.lat,
            point.lon,
            200.0,
            self.parameters,
        )

        self.assertEqual(result.matches, [])
        self.assertEqual(len(result.manual_reviews), 1)
        self.assertEqual(result.manual_reviews[0].check.final_status, "需人工复核")

    def test_nearby_search_exports_horizontal_hits_needing_manual_review(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute("UPDATE runway SET elevation = NULL WHERE identifier = 'RW27'")
        conn.commit()
        conn.close()
        point = destination_point(0.0, 0.0, 90.0, 1_000.0)
        obstacle = ObstacleRecord(
            identifier="012",
            name="nearby manual review",
            elevation_m=100.0,
            latitude=point.lat,
            longitude=point.lon,
        )

        result = locate_manual_obstacle_nearby_airports(
            self.db_path,
            obstacle,
            self.parameters,
        )

        self.assertEqual(result.matches, [])
        self.assertTrue(result.has_manual_reviews)
        self.assertEqual(len(result.manual_reviews), 1)
        self.assertEqual(result.manual_reviews[0].check.final_status, "需人工复核")

        export_nearby_obstacle_search_xlsx(result, self.nearby_output_path)
        export_nearby_obstacle_search_kml(result, self.nearby_kml_path)
        workbook = load_workbook(self.nearby_output_path, data_only=True)
        try:
            reviews_sheet = workbook["人工复核"]
            self.assertEqual(reviews_sheet.cell(2, 1).value, "ZABC")
            self.assertEqual(reviews_sheet.cell(2, 2).value, "09")
        finally:
            workbook.close()
        kml_text = self.nearby_kml_path.read_text(encoding="utf-8")
        self.assertIn("Manual Review", kml_text)
        self.assertIn("manualObstacleReview", kml_text)

    def test_manual_obstacle_search_reports_no_match_without_scanning_all_airports(self):
        obstacle = ObstacleRecord(
            identifier="008",
            name="无附近机场",
            elevation_m=100.0,
            latitude=1.0,
            longitude=1.0,
        )

        result = locate_manual_obstacle_nearby_airports(
            self.db_path,
            obstacle,
            self.parameters,
        )

        self.assertEqual(result.candidate_airport_icaos, [])
        self.assertEqual(result.matches, [])

    def test_nearby_coordinate_falls_back_to_another_imported_database(self):
        fallback_path = self.work_dir / "fallback.sqlite"
        source = sqlite3.connect(self.db_path)
        target = sqlite3.connect(fallback_path)
        source.backup(target)
        target.close()
        source.close()
        conn = sqlite3.connect(self.db_path)
        conn.execute("UPDATE airport SET latitude = 2, longitude = 2")
        conn.execute("UPDATE runway SET latitude = 2, longitude = 2")
        conn.commit()
        conn.close()
        point = destination_point(0.0, 0.0, 90.0, 1_000.0)
        databases = [
            NearbySearchDatabase(self.db_path, "主库", "primary"),
            NearbySearchDatabase(fallback_path, "备用库", "fallback"),
        ]

        screening = locate_manual_point_nearby_databases(
            databases,
            point.lat,
            point.lon,
            self.parameters,
        )
        self.assertTrue(screening.has_matches)
        self.assertTrue(screening.fallback_used)
        self.assertEqual(screening.searched_database_names, ["主库", "备用库"])
        self.assertEqual(screening.matches[0].source_database_name, "备用库")

        final = locate_manual_ft_obstacle_nearby_databases(
            databases,
            point.lat,
            point.lon,
            200.0,
            self.parameters,
        )
        self.assertEqual(len(final.matches), 1)
        self.assertEqual(final.matches[0].source_database_name, "备用库")

    def test_nearby_coordinate_keeps_primary_database_when_it_hits(self):
        fallback_path = self.work_dir / "fallback.sqlite"
        source = sqlite3.connect(self.db_path)
        target = sqlite3.connect(fallback_path)
        source.backup(target)
        target.close()
        source.close()
        point = destination_point(0.0, 0.0, 90.0, 1_000.0)
        result = locate_manual_point_nearby_databases(
            [
                NearbySearchDatabase(self.db_path, "主库", "primary"),
                NearbySearchDatabase(fallback_path, "备用库", "fallback"),
            ],
            point.lat,
            point.lon,
            self.parameters,
        )
        self.assertEqual(result.searched_database_names, ["主库"])
        self.assertFalse(result.fallback_used)
        self.assertEqual(result.matches[0].source_database_name, "主库")

    def test_nearby_search_uses_fixed_100km_runway_endpoint_radius(self):
        point = destination_point(0.0, 0.0, 90.0, 150_000.0)
        obstacle = ObstacleRecord(
            identifier="015",
            name="100km outside",
            elevation_m=100.0,
            latitude=point.lat,
            longitude=point.lon,
        )

        result = locate_manual_obstacle_nearby_airports(
            self.db_path,
            obstacle,
            PathAreaParameters(
                length_m=200_000.0,
                initial_half_width_m=90.0,
                splay_ratio=0.0,
                max_half_width_m=90.0,
                step_m=500.0,
            ),
        )

        self.assertEqual(result.candidate_radius_m, 100_000.0)
        self.assertEqual(result.candidate_airport_icaos, [])
        self.assertEqual(result.matches, [])

    def test_exports_obstacle_kml_with_arp_and_colored_folders(self):
        inside_obstacle = ObstacleRecord(
            identifier="005",
            name="保护区内",
            elevation_m=100.0,
            magnetic_bearing_deg=92.0,
            arp_distance_m=1_000.0,
        )
        outside_obstacle = ObstacleRecord(
            identifier="006",
            name="保护区外",
            elevation_m=100.0,
            latitude=1.0,
            longitude=0.0,
        )
        clear_obstacle = ObstacleRecord(
            identifier="011",
            name="below profile",
            elevation_m=40.0,
            magnetic_bearing_deg=92.0,
            arp_distance_m=1_000.0,
        )
        result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [inside_obstacle, clear_obstacle, outside_obstacle],
            self.parameters,
            arp_reference=self.arp_reference,
        )

        export_obstacle_check_kml(result, self.kml_path)
        kml_text = self.kml_path.read_text(encoding="utf-8")

        self.assertIn("Manual Reference Point", kml_text)
        self.assertIn("Obstacles Intruding Departure Profiles (1)", kml_text)
        self.assertIn("Horizontal Inside, Below Profiles (1)", kml_text)
        self.assertIn("Manual Review Required (0)", kml_text)
        self.assertIn("Obstacles Outside Horizontal Protection Areas (1)", kml_text)
        self.assertIn("N000000", kml_text)
        self.assertIn("爬升坡度 1.200%", kml_text)

    def test_obstacle_kml_grouping_does_not_depend_on_record_identity(self):
        obstacle = ObstacleRecord(
            identifier="028",
            name="copied record",
            elevation_m=100.0,
            magnetic_bearing_deg=92.0,
            arp_distance_m=1_000.0,
        )
        result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            arp_reference=self.arp_reference,
        )
        copied_checks = [
            replace(
                check,
                obstacle=replace(
                    check.obstacle,
                    record=replace(check.obstacle.record),
                ),
            )
            for check in result.checks
        ]

        export_obstacle_check_kml(replace(result, checks=copied_checks), self.kml_path)
        kml_text = self.kml_path.read_text(encoding="utf-8")

        self.assertIn("Obstacles Intruding Departure Profiles (1)", kml_text)
        self.assertIn("Obstacles Outside Horizontal Protection Areas (0)", kml_text)


    def test_missing_obstacle_elevation_is_collected_as_input_issue(self):
        obstacle = ObstacleRecord(
            identifier="missing-height",
            name="missing height",
            elevation_m=None,
            latitude=0.0,
            longitude=0.0,
        )

        result = check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
        )

        self.assertEqual(result.valid_obstacle_count, 0)
        self.assertEqual(len(result.input_issues), 1)
        self.assertIn("海拔高度", result.input_issues[0].message)

    def test_force_all_databases_drops_primary_review_when_fallback_matches(self):
        fallback_path = self.work_dir / "fallback-complete.sqlite"
        source = sqlite3.connect(self.db_path)
        target = sqlite3.connect(fallback_path)
        source.backup(target)
        target.close()
        source.close()
        primary = sqlite3.connect(self.db_path)
        primary.execute("UPDATE runway SET elevation = NULL WHERE identifier = 'RW27'")
        primary.commit()
        primary.close()
        point = destination_point(0.0, 0.0, 90.0, 1_000.0)

        result = locate_manual_ft_obstacle_nearby_databases(
            [
                NearbySearchDatabase(self.db_path, "主库", "primary"),
                NearbySearchDatabase(fallback_path, "备用库", "fallback"),
            ],
            point.lat,
            point.lon,
            200.0,
            self.parameters,
            force_all_databases=True,
        )

        self.assertEqual(len(result.matches), 1)
        self.assertEqual(result.matches[0].source_database_name, "备用库")
        self.assertEqual(result.manual_reviews, [])

    def test_aip_service_reports_monotonic_progress_and_honors_cancel(self):
        obstacle = ObstacleRecord(
            identifier="progress",
            name="progress",
            elevation_m=100.0,
            latitude=0.0,
            longitude=0.0,
        )
        progress: list[int] = []
        check_obstacles_for_airport(
            self.db_path,
            "ZABC",
            [obstacle],
            self.parameters,
            progress_callback=lambda value, _text: progress.append(value),
        )
        self.assertEqual(progress, sorted(progress))
        self.assertTrue(progress)

        with self.assertRaises(InterruptedError):
            check_obstacles_for_airport(
                self.db_path,
                "ZABC",
                [obstacle],
                self.parameters,
                cancel_check=lambda: True,
            )

    def test_manual_nearby_search_honors_cancel_before_database_access(self):
        with self.assertRaises(InterruptedError):
            locate_manual_point_nearby_databases(
                [NearbySearchDatabase(self.db_path, "主库", "primary")],
                0.0,
                0.0,
                self.parameters,
                cancel_check=lambda: True,
            )


if __name__ == "__main__":
    unittest.main()
