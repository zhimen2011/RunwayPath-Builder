"""Runway table widget for runway, offset-bearing and clearway inputs."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget, QTableWidgetItem

from runway_path_builder.ui.controls import centered_table_checkbox, table_checkbox_checked
from runway_path_builder.services.runway_path_area import (
    magnetic_bearing_from_true,
    resolve_departure_bearing,
    validate_bearing_input,
    validate_clearway_length,
)


RUNWAY_COLUMNS = [
    "选择",
    "跑道",
    "DER",
    "跑道磁方位",
    "跑道真方位",
    "偏置磁方位",
    "有效真方位",
    "偏置差",
    "净空道(m)",
    "DER纬度",
    "DER经度",
    "状态",
]


class RunwayTable(QTableWidget):
    """Editable runway table with all runway-specific display logic."""

    def __init__(self) -> None:
        super().__init__(0, len(RUNWAY_COLUMNS))
        self.magnetic_variation: float | None = None
        self._setup()

    def _setup(self) -> None:
        self.setHorizontalHeaderLabels(RUNWAY_COLUMNS)
        self.setAlternatingRowColors(True)
        self.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.SelectedClicked
        )
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setMinimumHeight(260)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.horizontalHeader().setStretchLastSection(True)
        self.horizontalHeader().setHighlightSections(False)
        self.verticalHeader().setDefaultSectionSize(34)
        self.verticalHeader().setVisible(False)
        self.itemChanged.connect(self._handle_item_changed)

    def reset_rows(self, magnetic_variation: float | None = None) -> None:
        self.magnetic_variation = magnetic_variation
        self.blockSignals(True)
        try:
            self.setRowCount(0)
        finally:
            self.blockSignals(False)

    def set_magnetic_variation(self, magnetic_variation: float | None) -> None:
        self.magnetic_variation = magnetic_variation

    def append_runway_row(
        self,
        runway_id: str,
        der_runway_id: str,
        runway_true_bearing: float,
        start_lat: float,
        start_lon: float,
        status: str,
    ) -> None:
        row = self.rowCount()
        self.insertRow(row)
        runway_magnetic_bearing = self._runway_magnetic_bearing(runway_true_bearing)
        values = [
            "",
            runway_id,
            der_runway_id,
            "" if runway_magnetic_bearing is None else f"{runway_magnetic_bearing:.3f}",
            f"{runway_true_bearing:.3f}",
            "",
            f"{runway_true_bearing:.3f}" if status == "可生成" else "",
            "",
            "",
            f"{start_lat:.10f}",
            f"{start_lon:.10f}",
            status,
        ]
        for column, value in enumerate(values):
            item = QTableWidgetItem(value)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if column == 0:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                item.setToolTip("勾选后参与 KML 生成")
            elif column == 5 and status == "可生成":
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
                item.setToolTip("可选。输入偏置后的磁方位，例如 170；留空则使用跑道原方位。")
            elif column == 8 and status == "可生成":
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
                item.setToolTip("可选。输入净空道距离（m）；留空或 0 表示不使用净空道。")
            else:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if status == "可生成" and column == 11:
                item.setForeground(QBrush(QColor("#0f766e")))
            elif status != "可生成":
                item.setForeground(QBrush(QColor("#b42318")))
            self.setItem(row, column, item)
            if column == 0:
                self.setCellWidget(
                    row,
                    column,
                    centered_table_checkbox(
                        checked=status == "可生成",
                        enabled=status == "可生成",
                        tooltip="勾选后参与 KML 生成",
                    ),
                )

    def selected_runway_ids(self) -> list[str]:
        """Return runway IDs checked for generation."""
        selected: list[str] = []
        for row in range(self.rowCount()):
            runway_item = self.item(row, 1)
            if runway_item is None:
                continue
            if table_checkbox_checked(self, row, 0):
                selected.append(runway_item.text())
        return selected

    def offset_magnetic_bearings(self) -> dict[str, float]:
        offsets: dict[str, float] = {}
        for row in range(self.rowCount()):
            offset_item = self.item(row, 5)
            runway_item = self.item(row, 1)
            if offset_item is None or runway_item is None:
                continue
            text = offset_item.text().strip()
            if not text:
                continue
            try:
                offset_magnetic_bearing = validate_bearing_input(float(text), "偏置磁方位")
            except ValueError as exc:
                raise ValueError(f"RWY{runway_item.text()} 偏置磁方位无效: {exc}") from exc
            offsets[runway_item.text()] = offset_magnetic_bearing
        if offsets and self.magnetic_variation is None:
            raise ValueError("导航数据库缺少机场磁差，无法使用偏置磁方位")
        return offsets

    def clearway_lengths_m(self) -> dict[str, float]:
        clearways: dict[str, float] = {}
        for row in range(self.rowCount()):
            clearway_item = self.item(row, 8)
            runway_item = self.item(row, 1)
            if clearway_item is None or runway_item is None:
                continue
            text = clearway_item.text().strip()
            if not text:
                continue
            try:
                clearway_length_m = validate_clearway_length(float(text))
            except ValueError as exc:
                raise ValueError(f"RWY{runway_item.text()} 净空道距离无效: {exc}") from exc
            if clearway_length_m > 0.0:
                clearways[runway_item.text()] = clearway_length_m
        return clearways

    def _handle_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() == 5:
            self._update_offset_display(item.row())
        elif item.column() == 8:
            self._update_clearway_display(item.row())

    def _update_offset_display(self, row: int) -> None:
        status_item = self.item(row, 11)
        if status_item is None:
            return
        status_text = status_item.text()
        if status_text not in {"可生成", "可生成（偏置）", "净空道输入错误"} and not status_text.startswith("偏置"):
            return

        true_item = self.item(row, 4)
        offset_item = self.item(row, 5)
        effective_item = self.item(row, 6)
        delta_item = self.item(row, 7)
        if true_item is None or offset_item is None or effective_item is None or delta_item is None:
            return

        self.blockSignals(True)
        try:
            clearway_error = self._clearway_error(row)
            if clearway_error is not None:
                self._set_status(row, "净空道输入错误", "#b42318")
                return
            runway_true_bearing = float(true_item.text())
            offset_text = offset_item.text().strip()
            if not offset_text:
                effective_item.setText(f"{runway_true_bearing:.3f}")
                delta_item.setText("")
                self._set_status(row, "可生成", "#0f766e")
                return
            if self.magnetic_variation is None:
                effective_item.setText("")
                delta_item.setText("")
                self._set_status(row, "偏置需要机场磁差", "#b42318")
                return
            departure_bearing = resolve_departure_bearing(
                runway_true_bearing,
                offset_magnetic_bearing_deg=float(offset_text),
                magnetic_variation_deg=self.magnetic_variation,
            )
            effective_item.setText(f"{departure_bearing.effective_true_bearing_deg:.3f}")
            delta_item.setText(f"{departure_bearing.offset_angle_deg:+.3f}")
            self._set_status(row, "可生成（偏置）", "#0f766e")
        except ValueError:
            effective_item.setText("")
            delta_item.setText("")
            self._set_status(row, "偏置输入错误", "#b42318")
        finally:
            self.blockSignals(False)

    def _update_clearway_display(self, row: int) -> None:
        status_item = self.item(row, 11)
        if status_item is None:
            return
        status_text = status_item.text()
        if status_text not in {"可生成", "可生成（偏置）", "净空道输入错误"} and not status_text.startswith("偏置"):
            return
        if self._clearway_error(row) is not None:
            self._set_status(row, "净空道输入错误", "#b42318")
            return
        self._update_offset_display(row)

    def _clearway_error(self, row: int) -> str | None:
        clearway_item = self.item(row, 8)
        if clearway_item is None:
            return None
        text = clearway_item.text().strip()
        if not text:
            return None
        try:
            validate_clearway_length(float(text))
        except ValueError as exc:
            return str(exc)
        return None

    def _set_status(self, row: int, text: str, color: str) -> None:
        status_item = self.item(row, 11)
        if status_item is None:
            return
        status_item.setText(text)
        status_item.setForeground(QBrush(QColor(color)))

    def _runway_magnetic_bearing(self, runway_true_bearing: float) -> float | None:
        if self.magnetic_variation is None:
            return None
        return magnetic_bearing_from_true(runway_true_bearing, self.magnetic_variation)
