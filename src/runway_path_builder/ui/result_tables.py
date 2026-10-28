"""Obstacle result table widgets for the desktop UI."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QHeaderView,
    QMenu,
    QTableWidget,
    QTableWidgetItem,
)

from runway_path_builder.services.obstacle_check import (
    AirportObstacleCheckResult,
    ManualReferencePolarFtBatchResult,
    ManualReferencePolarHorizontalBatchResult,
    ManualRunwayPolarFtBatchResult,
    ManualRunwayPolarHorizontalBatchResult,
    NearbyAirportManualFtSearchResult,
    NearbyAirportHorizontalSearchResult,
    NearbyAirportObstacleSearchResult,
)
from runway_path_builder.services.manual_result_selection import (
    FAA_BATCH_FT_KIND,
    MANUAL_REVIEWS_COLLECTION,
    MATCHES_COLLECTION,
    NEARBY_MANUAL_FT_KIND,
    REFERENCE_POLAR_FT_KIND,
    RUNWAY_POLAR_FT_KIND,
    ManualResultSelectionRef,
)
from runway_path_builder.ui.controls import centered_table_checkbox, table_checkbox_checked

if TYPE_CHECKING:
    from runway_path_builder.services.faa_batch import FaaBatchItem, FaaBatchResult


METRIC_RESULT_COLUMNS = [
    "障碍物",
    "机场",
    "跑道",
    "DER",
    "场景",
    "水平判定",
    "垂直判定",
    "最终判定",
    "距 DER (m)",
    "距中心线 (m)",
    "相对侧",
    "净空余量 (m)",
    "高差 (m)",
    "高差 (ft)",
    "备注",
    "原因",
]

MANUAL_FT_RESULT_COLUMNS = [
    "障碍物",
    "纬度/经度(WGS84)",
    "机场",
    "跑道",
    "跑道末端",
    "场景",
    "水平判定",
    "垂直判定",
    "最终判定",
    "高差 (ft)",
    "距跑道末端 (m)",
    "距中心线 (m)",
    "相对侧",
    "剖面允许海拔 (ft)",
    "净空余量 (ft)",
    "导航库",
    "原因",
]
MANUAL_FT_SELECTION_COLUMNS = ["选择", *MANUAL_FT_RESULT_COLUMNS]


class ObstacleResultTable(QTableWidget):
    """Shared result table for airport and nearby obstacle checks."""

    def __init__(self) -> None:
        super().__init__(0, len(METRIC_RESULT_COLUMNS))
        self._setup()

    def _setup(self) -> None:
        self._set_headers(METRIC_RESULT_COLUMNS)
        self.setAlternatingRowColors(True)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setMinimumHeight(250)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.horizontalHeader().setStretchLastSection(True)
        self.horizontalHeader().setHighlightSections(False)
        self.verticalHeader().setDefaultSectionSize(32)
        self.verticalHeader().setVisible(False)
        self._configure_column_widths()

    def _set_headers(self, headers: list[str]) -> None:
        if self.columnCount() != len(headers):
            self.setColumnCount(len(headers))
        self.setHorizontalHeaderLabels(headers)
        self._configure_column_widths()

    def _configure_column_widths(self) -> None:
        header = self.horizontalHeader()
        for column in range(self.columnCount()):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        selection_column = self._column_index("选择")
        if selection_column >= 0:
            header.setSectionResizeMode(selection_column, QHeaderView.ResizeMode.Fixed)
            self.setColumnWidth(selection_column, 70)
        header.setStretchLastSection(True)

    def _column_index(self, header: str) -> int:
        for column in range(self.columnCount()):
            item = self.horizontalHeaderItem(column)
            if item is not None and item.text() == header:
                return column
        return -1

    def keyPressEvent(self, event) -> None:
        if event.matches(QKeySequence.StandardKey.Copy):
            self._copy_current_or_selected()
            return
        super().keyPressEvent(event)

    def _show_context_menu(self, position) -> None:
        item = self.itemAt(position)
        if item is None:
            return
        self.setCurrentItem(item)
        menu = QMenu(self)
        copy_cell_action = menu.addAction("复制当前单元格")
        copy_row_action = menu.addAction("复制当前行")
        action = menu.exec(self.viewport().mapToGlobal(position))
        if action == copy_cell_action:
            self._copy_current_cell()
        elif action == copy_row_action:
            self._copy_current_row()

    def _copy_current_or_selected(self) -> None:
        coordinate_column = self._column_index("纬度/经度(WGS84)")
        current = self.currentItem()
        if current is not None and current.column() == coordinate_column:
            self._copy_current_cell()
            return
        selected = self.selectedIndexes()
        if selected:
            self._copy_selected_indexes(selected)
            return
        self._copy_current_cell()

    def _copy_current_cell(self) -> None:
        item = self.currentItem()
        if item is not None:
            QApplication.clipboard().setText(item.text())

    def _copy_current_row(self) -> None:
        row = self.currentRow()
        if row < 0:
            return
        values = [
            self.item(row, column).text() if self.item(row, column) is not None else ""
            for column in range(self.columnCount())
        ]
        QApplication.clipboard().setText("\t".join(values))

    def _copy_selected_indexes(self, indexes) -> None:
        rows = sorted({index.row() for index in indexes})
        columns = sorted({index.column() for index in indexes})
        lines = []
        for row in rows:
            values = []
            for column in columns:
                item = self.item(row, column)
                values.append(item.text() if item is not None else "")
            lines.append("\t".join(values))
        QApplication.clipboard().setText("\n".join(lines))

    def selected_manual_result_refs(self) -> list[ManualResultSelectionRef]:
        """Return stable final-result references for selected rows."""
        checked_refs = self._checked_manual_result_refs()
        if checked_refs:
            return checked_refs

        selection = self.selectionModel()
        if selection is None:
            return []
        refs: list[ManualResultSelectionRef] = []
        seen: set[ManualResultSelectionRef] = set()
        for index in selection.selectedRows():
            item = self.item(index.row(), self._manual_selection_ref_column())
            ref = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            if isinstance(ref, ManualResultSelectionRef) and ref not in seen:
                refs.append(ref)
                seen.add(ref)
        return refs

    def check_all_manual_result_rows(self) -> int:
        """Check every exportable manual final-result row and return the count."""
        selection_column = self._column_index("选择")
        if selection_column < 0:
            self.selectAll()
            return len(self.selected_manual_result_refs())

        checked_count = 0
        for row in range(self.rowCount()):
            item = self.item(row, selection_column)
            ref = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            if not isinstance(ref, ManualResultSelectionRef):
                continue
            widget = self.cellWidget(row, selection_column)
            checkbox = widget.findChild(QCheckBox) if widget is not None else None
            if checkbox is not None and checkbox.isEnabled():
                checkbox.setChecked(True)
                checked_count += 1
        return checked_count

    def _checked_manual_result_refs(self) -> list[ManualResultSelectionRef]:
        selection_column = self._column_index("选择")
        if selection_column < 0:
            return []
        refs: list[ManualResultSelectionRef] = []
        seen: set[ManualResultSelectionRef] = set()
        for row in range(self.rowCount()):
            if not table_checkbox_checked(self, row, selection_column):
                continue
            item = self.item(row, selection_column)
            ref = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            if isinstance(ref, ManualResultSelectionRef) and ref not in seen:
                refs.append(ref)
                seen.add(ref)
        return refs

    def _manual_selection_ref_column(self) -> int:
        selection_column = self._column_index("选择")
        return selection_column if selection_column >= 0 else 0

    def show_airport_result(self, result: AirportObstacleCheckResult) -> None:
        self._set_headers(METRIC_RESULT_COLUMNS)
        self.setRowCount(0)
        for check in result.checks:
            record = check.obstacle.record
            display_name = record.name or record.identifier or "未命名障碍物"
            self._append_result_row(
                [
                    display_name,
                    result.airport_icao,
                    check.runway_id,
                    check.der_runway_id or "",
                    check.scenario_name,
                    "在保护区内" if check.is_inside else "不在保护区内",
                    check.vertical_status,
                    check.final_status,
                    _format_optional_number(check.along_track_m),
                    _format_optional_number(check.cross_track_distance_m),
                    check.side,
                    _format_optional_number(check.vertical_clearance_m),
                    _format_optional_number(check.height_difference_m),
                    "" if check.height_difference_ft is None else str(check.height_difference_ft),
                    check.review_note,
                    check.final_reason,
                ],
                _check_classification(check),
            )

        for issue in result.input_issues:
            display_name = issue.name or issue.identifier or f"第 {issue.source_row} 行"
            self._append_result_row(
                [display_name, "", "", "", "", "", "", "输入错误", "", "", "", "", "", "", "", issue.message],
                "error",
            )
        for issue in result.skipped_runways:
            values = [""] * len(METRIC_RESULT_COLUMNS)
            values[1] = result.airport_icao
            values[2] = issue.runway_id
            values[7] = "未完成校核"
            values[-1] = issue.message
            self._append_result_row(values, "manual_review")
        self.scrollToTop()

    def _append_search_diagnostics(self, search, display_name: str, coordinate: str = "") -> None:
        if search.search_complete:
            return
        headers = MANUAL_FT_RESULT_COLUMNS if self._column_index("选择") >= 0 else METRIC_RESULT_COLUMNS
        values = [""] * len(headers)
        values[0] = display_name
        if "纬度/经度(WGS84)" in headers:
            values[headers.index("纬度/经度(WGS84)")] = coordinate
        values[headers.index("最终判定")] = search.search_status
        values[-1] = "；".join(search.search_warnings)
        self._append_result_row(values, "manual_review")

    def show_horizontal_nearby_result(self, result: NearbyAirportHorizontalSearchResult) -> None:
        self._set_headers(MANUAL_FT_SELECTION_COLUMNS)
        self.setRowCount(0)
        display_name = result.point.faa_case.asn if result.point.faa_case is not None else "手工坐标"
        coordinate_text = (
            result.point.faa_case.website_coordinate
            if result.point.faa_case is not None
            else _format_compact_dms_coordinate(result.point.latitude, result.point.longitude)
        )
        for match_index, match in enumerate(result.matches):
            check = match.check
            self._append_result_row(
                [
                    display_name,
                    coordinate_text,
                    match.airport_icao,
                    check.runway_id,
                    _manual_runway_end_label(check),
                    check.scenario_name,
                    check.horizontal_status,
                    "待输入高度",
                    "水平命中",
                    "",
                    _format_optional_number(check.along_track_m),
                    _format_optional_number(check.cross_track_distance_m),
                    check.side,
                    "",
                    "",
                    _source_database_name(match),
                    check.reason,
                ],
                "horizontal_clear",
            )
        self._append_search_diagnostics(result, display_name, coordinate_text)
        if not result.matches and result.search_complete:
            self._append_result_row(
                [
                    display_name,
                    coordinate_text,
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "未找到航径区命中",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    f"附近候选机场中未找到命中航径区（候选机场 {len(result.candidate_airport_icaos)} 个）",
                ],
                "outside",
            )
        self.scrollToTop()

    def show_faa_batch_horizontal_result(self, batch: FaaBatchResult) -> None:
        """Show per-ASN horizontal hits and unresolved review items."""
        sorting = self.isSortingEnabled()
        self.setSortingEnabled(False)
        try:
            self._set_headers(MANUAL_FT_SELECTION_COLUMNS)
            self.setRowCount(0)
            for entry in batch.items:
                self._append_faa_batch_horizontal_rows(entry)
                self._append_faa_batch_issue_row(entry)
        finally:
            self.setSortingEnabled(sorting)
        self.scrollToTop()

    def show_faa_batch_ft_result(self, batch: FaaBatchResult) -> None:
        """Keep original batch item identity on every exportable final row."""
        sorting = self.isSortingEnabled()
        self.setSortingEnabled(False)
        try:
            self._set_headers(MANUAL_FT_SELECTION_COLUMNS)
            self.setRowCount(0)
            for item_index, entry in enumerate(batch.items):
                search = entry.final_result
                if search is None:
                    self._append_faa_batch_horizontal_rows(entry)
                    self._append_faa_batch_issue_row(entry)
                    continue
                for collection, matches in (
                    (MATCHES_COLLECTION, search.matches),
                    (MANUAL_REVIEWS_COLLECTION, search.manual_reviews),
                ):
                    for match_index, match in enumerate(matches):
                        check = match.check
                        self._append_result_row(
                            [
                                entry.asn,
                                entry.record.website_coordinate,
                                match.airport_icao,
                                check.runway_id,
                                _manual_runway_end_label(check),
                                check.scenario_name,
                                check.horizontal_status,
                                check.vertical_status,
                                check.final_status,
                                _format_optional_number(check.height_difference_ft),
                                _format_optional_number(check.along_track_m),
                                _format_optional_number(check.cross_track_distance_m),
                                check.side,
                                _format_optional_number(check.profile_elevation_ft),
                                _format_optional_number(check.vertical_clearance_ft),
                                _source_database_name(match),
                                check.final_reason,
                            ],
                            "manual_review" if collection == MANUAL_REVIEWS_COLLECTION
                            else _manual_ft_check_classification(check),
                            ManualResultSelectionRef(
                                FAA_BATCH_FT_KIND, collection, match_index,
                                point_index=item_index,
                            ),
                        )
                self._append_faa_batch_issue_row(entry)
        finally:
            self.setSortingEnabled(sorting)
        self.scrollToTop()

    def _append_faa_batch_horizontal_rows(self, entry: FaaBatchItem) -> None:
        if entry.screening is None or entry.record is None:
            return
        for match in entry.screening.matches:
            check = match.check
            self._append_result_row(
                [
                    entry.asn,
                    entry.record.website_coordinate,
                    match.airport_icao,
                    check.runway_id,
                    _manual_runway_end_label(check),
                    check.scenario_name,
                    check.horizontal_status,
                    entry.height_status,
                    "水平命中，待高度复核",
                    "",
                    _format_optional_number(check.along_track_m),
                    _format_optional_number(check.cross_track_distance_m),
                    check.side,
                    "",
                    "",
                    _source_database_name(match),
                    check.reason,
                ],
                "horizontal_clear",
            )

    def _append_faa_batch_issue_row(self, entry: FaaBatchItem) -> None:
        if entry.record is None:
            return
        messages = [
            entry.screening_error, entry.final_error, entry.warnings,
        ]
        reason = "；".join(dict.fromkeys(message for message in messages if message))
        if not reason:
            return
        values = [""] * len(MANUAL_FT_RESULT_COLUMNS)
        values[0] = entry.asn
        values[1] = entry.record.website_coordinate if entry.record is not None else ""
        values[8] = "需复核"
        values[-1] = reason
        self._append_result_row(values, "manual_review")

    def show_runway_polar_horizontal_result(self, result: ManualRunwayPolarHorizontalBatchResult) -> None:
        self._set_headers(MANUAL_FT_SELECTION_COLUMNS)
        self.setRowCount(0)
        for point_result in result.point_results:
            point = point_result.source_point
            search = point_result.search_result
            display_name = _polar_point_label(point)
            for match in search.matches:
                check = match.check
                self._append_result_row(
                    [
                        display_name,
                        _format_compact_dms_coordinate(point.latitude, point.longitude),
                        match.airport_icao,
                        check.runway_id,
                        _manual_runway_end_label(check),
                        check.scenario_name,
                        check.horizontal_status,
                        "待输入高度",
                        "水平命中",
                        "",
                        _format_optional_number(check.along_track_m),
                        _format_optional_number(check.cross_track_distance_m),
                        check.side,
                        "",
                        "",
                        _source_database_name(match),
                        check.reason,
                    ],
                    "horizontal_clear",
                )
            self._append_search_diagnostics(
                search, display_name, _format_compact_dms_coordinate(point.latitude, point.longitude)
            )
            if not search.matches and search.search_complete:
                self._append_result_row(
                    [
                        display_name,
                        _format_compact_dms_coordinate(point.latitude, point.longitude),
                        "",
                        "",
                        "",
                        "",
                        "",
                        "",
                        "未找到航径区命中",
                        "",
                        "",
                        "",
                        "",
                        "",
                        "",
                        f"WGS84 {point.latitude:.8f}, {point.longitude:.8f}；候选机场 {len(search.candidate_airport_icaos)} 个",
                    ],
                    "outside",
                )
        self.scrollToTop()

    def show_reference_polar_horizontal_result(self, result: ManualReferencePolarHorizontalBatchResult) -> None:
        self._set_headers(MANUAL_FT_SELECTION_COLUMNS)
        self.setRowCount(0)
        for point_result in result.point_results:
            point = point_result.source_point
            search = point_result.search_result
            display_name = _reference_point_label(point)
            for match in search.matches:
                check = match.check
                self._append_result_row(
                    [
                        display_name,
                        _format_compact_dms_coordinate(point.latitude, point.longitude),
                        match.airport_icao,
                        check.runway_id,
                        _manual_runway_end_label(check),
                        check.scenario_name,
                        check.horizontal_status,
                        "待输入高度",
                        "水平命中",
                        "",
                        _format_optional_number(check.along_track_m),
                        _format_optional_number(check.cross_track_distance_m),
                        check.side,
                        "",
                        "",
                        check.reason,
                    ],
                    "horizontal_clear",
                )
            self._append_search_diagnostics(
                search, display_name, _format_compact_dms_coordinate(point.latitude, point.longitude)
            )
            if not search.matches and search.search_complete:
                self._append_result_row(
                    [
                        display_name,
                        _format_compact_dms_coordinate(point.latitude, point.longitude),
                        result.source_airport_icao,
                        "",
                        "",
                        "",
                        "",
                        "",
                        "未找到航径区命中",
                        "",
                        "",
                        "",
                        "",
                        "",
                        "",
                        f"WGS84 {point.latitude:.8f}, {point.longitude:.8f}；遍历机场 {result.source_airport_icao}",
                    ],
                    "outside",
                )
        self.scrollToTop()

    def show_manual_ft_nearby_result(self, result: NearbyAirportManualFtSearchResult) -> None:
        self._set_headers(MANUAL_FT_SELECTION_COLUMNS)
        self.setRowCount(0)
        display_name = result.obstacle.faa_case.asn if result.obstacle.faa_case is not None else "手工坐标"
        coordinate_text = (
            result.obstacle.faa_case.website_coordinate
            if result.obstacle.faa_case is not None
            else _format_compact_dms_coordinate(result.obstacle.latitude, result.obstacle.longitude)
        )
        for match_index, match in enumerate(result.matches):
            check = match.check
            self._append_result_row(
                [
                    display_name,
                    coordinate_text,
                    match.airport_icao,
                    check.runway_id,
                    _manual_runway_end_label(check),
                    check.scenario_name,
                    check.horizontal_status,
                    check.vertical_status,
                    check.final_status,
                    _format_optional_number(check.height_difference_ft),
                    _format_optional_number(check.along_track_m),
                    _format_optional_number(check.cross_track_distance_m),
                    check.side,
                    _format_optional_number(check.profile_elevation_ft),
                    _format_optional_number(check.vertical_clearance_ft),
                    _source_database_name(match),
                    check.final_reason,
                ],
                _manual_ft_check_classification(check),
                ManualResultSelectionRef(
                    NEARBY_MANUAL_FT_KIND,
                    MATCHES_COLLECTION,
                    match_index,
                ),
            )
        for review_index, review in enumerate(result.manual_reviews):
            check = review.check
            self._append_result_row(
                [
                    display_name,
                    coordinate_text,
                    review.airport_icao,
                    check.runway_id,
                    _manual_runway_end_label(check),
                    check.scenario_name,
                    check.horizontal_status,
                    check.vertical_status,
                    check.final_status,
                    _format_optional_number(check.height_difference_ft),
                    _format_optional_number(check.along_track_m),
                    _format_optional_number(check.cross_track_distance_m),
                    check.side,
                    _format_optional_number(check.profile_elevation_ft),
                    _format_optional_number(check.vertical_clearance_ft),
                    _source_database_name(review),
                    check.final_reason,
                ],
                "manual_review",
                ManualResultSelectionRef(
                    NEARBY_MANUAL_FT_KIND,
                    MANUAL_REVIEWS_COLLECTION,
                    review_index,
                ),
            )
        self._append_search_diagnostics(result, display_name, coordinate_text)
        if not result.matches and not result.manual_reviews and result.search_complete:
            self._append_result_row(
                [
                    display_name,
                    coordinate_text,
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "未找到航径区命中",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    f"附近候选机场中未找到命中航径区（候选机场 {len(result.candidate_airport_icaos)} 个）",
                ],
                "outside",
            )
        self.scrollToTop()

    def show_runway_polar_ft_result(self, result: ManualRunwayPolarFtBatchResult) -> None:
        self._set_headers(MANUAL_FT_SELECTION_COLUMNS)
        self.setRowCount(0)
        for point_index, point_result in enumerate(result.point_results):
            point = point_result.source_point
            search = point_result.search_result
            display_name = _polar_point_label(point)
            for match_index, match in enumerate(search.matches):
                check = match.check
                self._append_result_row(
                    [
                        display_name,
                        _format_compact_dms_coordinate(point.latitude, point.longitude),
                        match.airport_icao,
                        check.runway_id,
                        _manual_runway_end_label(check),
                        check.scenario_name,
                        check.horizontal_status,
                        check.vertical_status,
                        check.final_status,
                        _format_optional_number(check.height_difference_ft),
                        _format_optional_number(check.along_track_m),
                        _format_optional_number(check.cross_track_distance_m),
                        check.side,
                        _format_optional_number(check.profile_elevation_ft),
                        _format_optional_number(check.vertical_clearance_ft),
                        _source_database_name(match),
                        check.final_reason,
                    ],
                    _manual_ft_check_classification(check),
                    ManualResultSelectionRef(
                        RUNWAY_POLAR_FT_KIND,
                        MATCHES_COLLECTION,
                        match_index,
                        point_index=point_index,
                    ),
                )
            for review_index, review in enumerate(search.manual_reviews):
                check = review.check
                self._append_result_row(
                    [
                        display_name,
                        _format_compact_dms_coordinate(point.latitude, point.longitude),
                        review.airport_icao,
                        check.runway_id,
                        _manual_runway_end_label(check),
                        check.scenario_name,
                        check.horizontal_status,
                        check.vertical_status,
                        check.final_status,
                        _format_optional_number(check.height_difference_ft),
                        _format_optional_number(check.along_track_m),
                        _format_optional_number(check.cross_track_distance_m),
                        check.side,
                        _format_optional_number(check.profile_elevation_ft),
                        _format_optional_number(check.vertical_clearance_ft),
                        _source_database_name(review),
                        check.final_reason,
                    ],
                    "manual_review",
                    ManualResultSelectionRef(
                        RUNWAY_POLAR_FT_KIND,
                        MANUAL_REVIEWS_COLLECTION,
                        review_index,
                        point_index=point_index,
                    ),
                )
            self._append_search_diagnostics(
                search, display_name, _format_compact_dms_coordinate(point.latitude, point.longitude)
            )
            if not search.matches and not search.manual_reviews and search.search_complete:
                self._append_result_row(
                    [
                        display_name,
                        _format_compact_dms_coordinate(point.latitude, point.longitude),
                        "",
                        "",
                        "",
                        "",
                        "",
                        "",
                        "未找到航径区命中",
                        "",
                        "",
                        "",
                        "",
                        "",
                        "",
                        f"WGS84 {point.latitude:.8f}, {point.longitude:.8f}；候选机场 {len(search.candidate_airport_icaos)} 个",
                    ],
                    "outside",
                )
        self.scrollToTop()

    def show_reference_polar_ft_result(self, result: ManualReferencePolarFtBatchResult) -> None:
        self._set_headers(MANUAL_FT_SELECTION_COLUMNS)
        self.setRowCount(0)
        for point_index, point_result in enumerate(result.point_results):
            point = point_result.source_point
            search = point_result.search_result
            display_name = _reference_point_label(point)
            for match_index, match in enumerate(search.matches):
                check = match.check
                self._append_result_row(
                    [
                        display_name,
                        _format_compact_dms_coordinate(point.latitude, point.longitude),
                        match.airport_icao,
                        check.runway_id,
                        _manual_runway_end_label(check),
                        check.scenario_name,
                        check.horizontal_status,
                        check.vertical_status,
                        check.final_status,
                        _format_optional_number(check.height_difference_ft),
                        _format_optional_number(check.along_track_m),
                        _format_optional_number(check.cross_track_distance_m),
                        check.side,
                        _format_optional_number(check.profile_elevation_ft),
                        _format_optional_number(check.vertical_clearance_ft),
                        check.final_reason,
                    ],
                    _manual_ft_check_classification(check),
                    ManualResultSelectionRef(
                        REFERENCE_POLAR_FT_KIND,
                        MATCHES_COLLECTION,
                        match_index,
                        point_index=point_index,
                    ),
                )
            for review_index, review in enumerate(search.manual_reviews):
                check = review.check
                self._append_result_row(
                    [
                        display_name,
                        _format_compact_dms_coordinate(point.latitude, point.longitude),
                        review.airport_icao,
                        check.runway_id,
                        _manual_runway_end_label(check),
                        check.scenario_name,
                        check.horizontal_status,
                        check.vertical_status,
                        check.final_status,
                        _format_optional_number(check.height_difference_ft),
                        _format_optional_number(check.along_track_m),
                        _format_optional_number(check.cross_track_distance_m),
                        check.side,
                        _format_optional_number(check.profile_elevation_ft),
                        _format_optional_number(check.vertical_clearance_ft),
                        check.final_reason,
                    ],
                    "manual_review",
                    ManualResultSelectionRef(
                        REFERENCE_POLAR_FT_KIND,
                        MANUAL_REVIEWS_COLLECTION,
                        review_index,
                        point_index=point_index,
                    ),
                )
            self._append_search_diagnostics(
                search, display_name, _format_compact_dms_coordinate(point.latitude, point.longitude)
            )
            if not search.matches and not search.manual_reviews and search.search_complete:
                self._append_result_row(
                    [
                        display_name,
                        _format_compact_dms_coordinate(point.latitude, point.longitude),
                        result.source_airport_icao,
                        "",
                        "",
                        "",
                        "",
                        "",
                        "未找到航径区命中",
                        "",
                        "",
                        "",
                        "",
                        "",
                        "",
                        f"WGS84 {point.latitude:.8f}, {point.longitude:.8f}；遍历机场 {result.source_airport_icao}",
                    ],
                    "outside",
                )
        self.scrollToTop()

    def show_nearby_result(self, result: NearbyAirportObstacleSearchResult) -> None:
        self._set_headers(METRIC_RESULT_COLUMNS)
        self.setRowCount(0)
        record = result.obstacle.record
        display_name = record.name or record.identifier or "手工障碍物"
        for match in result.matches:
            check = match.check
            self._append_result_row(
                [
                    display_name,
                    match.airport_icao,
                    check.runway_id,
                    _manual_runway_end_label(check),
                    check.scenario_name,
                    "在保护区内",
                    check.vertical_status,
                    check.final_status,
                    _format_optional_number(check.along_track_m),
                    _format_optional_number(check.cross_track_distance_m),
                    check.side,
                    _format_optional_number(check.vertical_clearance_m),
                    _format_optional_number(check.height_difference_m),
                    "" if check.height_difference_ft is None else str(check.height_difference_ft),
                    check.review_note,
                    check.final_reason,
                ],
                _check_classification(check),
            )
        for review in result.manual_reviews:
            check = review.check
            self._append_result_row(
                [
                    display_name,
                    review.airport_icao,
                    check.runway_id,
                    _manual_runway_end_label(check),
                    check.scenario_name,
                    check.horizontal_status,
                    check.vertical_status,
                    check.final_status,
                    _format_optional_number(check.along_track_m),
                    _format_optional_number(check.cross_track_distance_m),
                    check.side,
                    _format_optional_number(check.vertical_clearance_m),
                    _format_optional_number(check.height_difference_m),
                    "" if check.height_difference_ft is None else str(check.height_difference_ft),
                    check.review_note,
                    check.final_reason,
                ],
                "manual_review",
            )
        self._append_search_diagnostics(result, display_name)
        if not result.matches and not result.manual_reviews and result.search_complete:
            self._append_result_row(
                [
                    display_name,
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "未找到航径区命中",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    f"附近候选机场中未找到命中航径区（候选机场 {len(result.candidate_airport_icaos)} 个）",
                ],
                "outside",
            )
        self.scrollToTop()

    def _append_result_row(
        self,
        values: list[str],
        classification: str,
        row_ref: ManualResultSelectionRef | None = None,
    ) -> None:
        values = self._normalized_result_values(values)
        row = self.rowCount()
        self.insertRow(row)
        selection_column = self._column_index("选择")
        row_values = ["", *values] if selection_column == 0 else values
        for column, value in enumerate(row_values):
            item = QTableWidgetItem(value)
            if row_ref is not None:
                item.setData(Qt.ItemDataRole.UserRole, row_ref)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if selection_column == 0 and column == 0:
                item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                self.setItem(row, column, item)
                self.setCellWidget(
                    row,
                    column,
                    centered_table_checkbox(
                        False,
                        row_ref is not None,
                        "勾选后可导出该条最终结果"
                        if row_ref is not None
                        else "输入高度并生成最终结果后可勾选导出",
                    ),
                )
                continue
            if column == self.columnCount() - 1:
                item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            if column == self._column_index("最终判定"):
                if classification in {"error", "intrusion"}:
                    item.setForeground(QBrush(QColor("#b42318")))
                elif classification == "horizontal_clear":
                    item.setForeground(QBrush(QColor("#a16207")))
                elif classification == "manual_review":
                    item.setForeground(QBrush(QColor("#c2410c")))
                else:
                    item.setForeground(QBrush(QColor("#64748b")))
            self.setItem(row, column, item)

    def _normalized_result_values(self, values: list[str]) -> list[str]:
        """Keep every result aligned to its named table schema."""
        selection_column = self._column_index("选择")
        expected = self.columnCount() - (1 if selection_column == 0 else 0)
        if selection_column == 0 and expected == len(MANUAL_FT_RESULT_COLUMNS) and len(values) == expected - 1:
            values = [*values[:15], "", *values[15:]]
        if len(values) != expected:
            raise ValueError(f"结果表列数不匹配：需要 {expected} 列，实际 {len(values)} 列")
        return values


def _check_classification(check) -> str:
    if check.is_intruding:
        return "intrusion"
    if check.needs_manual_review:
        return "manual_review"
    if check.is_inside:
        return "horizontal_clear"
    return "outside"


def _manual_ft_check_classification(check) -> str:
    if check.is_intruding:
        return "intrusion"
    if check.needs_manual_review:
        return "manual_review"
    if check.is_inside:
        return "horizontal_clear"
    return "outside"


def _manual_runway_end_label(check) -> str:
    return f"RWY{check.der_runway_id}" if check.der_runway_id else ""


def _format_compact_dms_coordinate(latitude: float | None, longitude: float | None) -> str:
    if latitude is None or longitude is None:
        return ""
    latitude_text = _format_compact_dms(latitude, "latitude")
    longitude_text = _format_compact_dms(longitude, "longitude")
    if not latitude_text or not longitude_text:
        return ""
    return f"{latitude_text} {longitude_text}"


def _source_database_name(match) -> str:
    """Return an auditable source label while keeping single-database results clear."""
    return str(getattr(match, "source_database_name", "") or "当前导航库")


def _format_compact_dms(value: float, axis: str) -> str:
    number = float(value)
    if not math.isfinite(number):
        return ""
    if axis == "latitude":
        hemisphere = "N" if number >= 0.0 else "S"
        degree_width = 2
        max_degrees = 90
    else:
        hemisphere = "E" if number >= 0.0 else "W"
        degree_width = 3
        max_degrees = 180

    total_seconds = int(round(abs(number) * 3600.0))
    total_seconds = min(total_seconds, max_degrees * 3600)
    degrees, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{degrees:0{degree_width}d}{minutes:02d}{seconds:02d}{hemisphere}"


def _format_optional_number(value: float | None) -> str:
    return "" if value is None else f"{value:.2f}"


def _polar_point_label(point) -> str:
    return f"{point.label} MAG {point.magnetic_bearing_deg:.3f} DIST {point.distance_m:.1f}m"


def _reference_point_label(point) -> str:
    return f"{point.label} REF MAG {point.magnetic_bearing_deg:.3f} DIST {point.distance_m:.1f}m"
