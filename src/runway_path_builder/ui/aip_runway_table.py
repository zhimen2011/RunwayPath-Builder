"""AIP obstacle runway scenario table."""

from __future__ import annotations

import math

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QHeaderView,
    QTableWidget,
    QTableWidgetItem,
)

from runway_path_builder.services.obstacle_check import (
    OFFSET_OUTPUT_OFFSET_ONLY,
    OFFSET_OUTPUT_ORIGINAL_AND_OFFSET,
    OFFSET_OUTPUT_ORIGINAL_ONLY,
)
from runway_path_builder.services.runway_path_area import (
    corrected_der_point,
    magnetic_bearing_from_true,
    resolve_departure_bearing,
    true_bearing_from_magnetic,
    validate_bearing_input,
    validate_clearway_length,
)
from runway_path_builder.ui.controls import centered_table_checkbox, table_checkbox_checked
from runway_path_builder.utils.units import meters_to_feet


AIP_RUNWAY_COLUMNS = [
    "选择",
    "跑道",
    "DER",
    "DER高",
    "单位",
    "跑道磁方位",
    "跑道真方位",
    "分析场景",
    "偏置磁方位",
    "偏置真方位",
    "偏置差",
    "净空道(m)",
    "DER纬度",
    "DER经度",
    "状态",
]

COL_SELECT = 0
COL_RUNWAY = 1
COL_DER = 2
COL_DER_ELEVATION = 3
COL_DER_ELEVATION_UNIT = 4
COL_RUNWAY_MAG = 5
COL_RUNWAY_TRUE = 6
COL_SCENARIO = 7
COL_OFFSET_MAG = 8
COL_OFFSET_TRUE = 9
COL_OFFSET_DELTA = 10
COL_CLEARWAY = 11
COL_DER_LAT = 12
COL_DER_LON = 13
COL_STATUS = 14

AVAILABLE_STATUS = "可分析"


class AipRunwayTable(QTableWidget):
    """Editable AIP obstacle runway table with per-runway scenario settings."""

    inputs_changed = Signal()

    def __init__(self) -> None:
        super().__init__(0, len(AIP_RUNWAY_COLUMNS))
        self.magnetic_variation: float | None = None
        self._der_metadata: list[tuple[float, float, float | None]] = []
        self._nav_true_bearings: list[float] = []
        self._source_magnetic_bearings: list[float | None] = []
        self._runway_bearing_modes: list[str] = []
        self._setup()

    def _setup(self) -> None:
        self.setHorizontalHeaderLabels(AIP_RUNWAY_COLUMNS)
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
        self.setMinimumHeight(230)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.horizontalHeader().setStretchLastSection(True)
        self.horizontalHeader().setHighlightSections(False)
        self.verticalHeader().setDefaultSectionSize(34)
        self.verticalHeader().setVisible(False)
        self.itemChanged.connect(self._handle_item_changed)

    def reset_rows(self, magnetic_variation: float | None = None) -> None:
        self.magnetic_variation = magnetic_variation
        blocker = QSignalBlocker(self)
        try:
            self.setRowCount(0)
            self._der_metadata.clear()
            self._nav_true_bearings.clear()
            self._source_magnetic_bearings.clear()
            self._runway_bearing_modes.clear()
        finally:
            blocker.unblock()

    def set_magnetic_variation(self, magnetic_variation: float | None) -> None:
        self.magnetic_variation = magnetic_variation
        blocker = QSignalBlocker(self)
        try:
            for row in range(self.rowCount()):
                if self._runway_bearing_modes[row] == "manual" and self._runway_magnetic_text(row):
                    self._update_runway_true_display(row)
                else:
                    self._restore_automatic_true_bearing(row)
                    self._update_runway_magnetic_display(row)
                self._update_der_coordinate_display(row)
                self._update_offset_display(row)
        finally:
            blocker.unblock()

    def append_runway_row(
        self,
        runway_id: str,
        der_runway_id: str,
        runway_true_bearing: float,
        der_elevation_m: float | None,
        der_elevation_ft: float | None,
        start_lat: float,
        start_lon: float,
        status: str,
        der_threshold_lat: float | None = None,
        der_threshold_lon: float | None = None,
        der_threshold_displacement_m: float | None = None,
        source_magnetic_bearing: float | None = None,
    ) -> None:
        with QSignalBlocker(self):
            row = self.rowCount()
            self.insertRow(row)
            self._der_metadata.append(
                (
                    start_lat if der_threshold_lat is None else der_threshold_lat,
                    start_lon if der_threshold_lon is None else der_threshold_lon,
                    der_threshold_displacement_m,
                )
            )
            self._nav_true_bearings.append(float(runway_true_bearing))
            self._source_magnetic_bearings.append(source_magnetic_bearing)
            self._runway_bearing_modes.append("auto")
            is_available = status == AVAILABLE_STATUS
            runway_magnetic_bearing = self._runway_magnetic_bearing(runway_true_bearing)
            der_elevation_value, der_elevation_unit = self._default_der_elevation(
                der_elevation_m,
                der_elevation_ft,
            )
            values = [
                "",
                runway_id,
                der_runway_id,
                der_elevation_value,
                "",
                "" if runway_magnetic_bearing is None else f"{runway_magnetic_bearing:.3f}",
                f"{runway_true_bearing:.3f}",
                "",
                "",
                "",
                "",
                "",
                f"{start_lat:.10f}",
                f"{start_lon:.10f}",
                status,
            ]

            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if column == COL_SELECT:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    item.setToolTip("勾选后参与 AIP 障碍物校核")
                elif column in {COL_DER_ELEVATION, COL_RUNWAY_MAG, COL_OFFSET_MAG, COL_CLEARWAY} and is_available:
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
                    if column == COL_DER_ELEVATION:
                        item.setToolTip("可人工覆盖跑道末端高度；单位由右侧列选择。")
                    elif column == COL_RUNWAY_MAG:
                        tip = "可人工覆盖跑道磁方位；清空后恢复自动方位。"
                        if source_magnetic_bearing is not None:
                            tip += "导航库未提供磁差，自动真方位由源磁方位和本次补录磁差计算。"
                        else:
                            tip += "自动行保持导航库真方位；人工方位使用本次磁差换算。"
                        item.setToolTip(tip)
                    elif column == COL_OFFSET_MAG:
                        item.setToolTip("选择偏置场景时必填，例如 170。")
                    else:
                        item.setToolTip("可选。净空道距离只改变保护区起点，输出距离仍以跑道末端为基准。")
                else:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)

                if is_available and column == COL_STATUS:
                    item.setForeground(QBrush(QColor("#0f766e")))
                elif not is_available:
                    item.setForeground(QBrush(QColor("#b42318")))
                self.setItem(row, column, item)
                if column == COL_SELECT:
                    self.setCellWidget(
                        row,
                        column,
                        centered_table_checkbox(
                            checked=is_available,
                            enabled=is_available,
                            tooltip="勾选后参与 AIP 障碍物校核",
                        ),
                    )

            unit_combo = self._elevation_unit_combo(is_available, der_elevation_unit)
            self.setCellWidget(row, COL_DER_ELEVATION_UNIT, unit_combo)
            unit_combo.currentIndexChanged.connect(lambda _index: self.inputs_changed.emit())
            checkbox = self.cellWidget(row, COL_SELECT).findChild(QCheckBox)
            checkbox.toggled.connect(lambda _checked: self.inputs_changed.emit())

            combo = self._scenario_combo(is_available)
            self.setCellWidget(row, COL_SCENARIO, combo)
            combo.currentIndexChanged.connect(lambda _index, widget=combo: self._handle_scenario_changed(widget))
            self._runway_bearing_modes[row] = "auto"
            self._update_offset_display(row)

    def selected_runway_ids(self) -> list[str]:
        selected: list[str] = []
        for row in range(self.rowCount()):
            if self._is_selected(row):
                selected.append(self._runway_id(row))
        return selected

    def runway_offset_output_modes(self) -> dict[str, str]:
        modes: dict[str, str] = {}
        for row in range(self.rowCount()):
            if self._is_selected(row):
                modes[self._runway_id(row)] = self._scenario_mode(row)
        return modes

    def runway_magnetic_bearings(self) -> dict[str, float]:
        """Return every selected row's displayed magnetic bearing.

        This is a presentation/validation view.  Service callers that need
        actual user overrides must use :meth:`runway_magnetic_bearing_overrides`
        so automatic display values never become downstream overrides.
        """
        bearings: dict[str, float] = {}
        for row in range(self.rowCount()):
            if not self._is_selected(row):
                continue
            runway_id = self._runway_id(row)
            text = self._runway_magnetic_text(row)
            if not text:
                raise ValueError(f"RWY{runway_id} 跑道磁方位不能为空")
            try:
                bearings[runway_id] = validate_bearing_input(float(text), "跑道磁方位")
            except ValueError as exc:
                raise ValueError(f"RWY{runway_id} 跑道磁方位无效: {exc}") from exc
        if bearings and self.magnetic_variation is None:
            raise ValueError("请先在磁差设置中输入机场磁差，才能使用跑道磁方位")
        return bearings

    def runway_magnetic_bearing_overrides(self) -> dict[str, float]:
        """Return only manually edited runway magnetic-bearing overrides.

        The parser resolves automatic rows from the original source bearing
        and, only when needed, the supplied missing-variation repair. Omitting
        automatic rows avoids turning rounded display values into overrides.
        """
        overrides: dict[str, float] = {}
        for row in range(self.rowCount()):
            if not self._is_selected(row) or self._runway_bearing_modes[row] != "manual":
                continue
            runway_id = self._runway_id(row)
            text = self._runway_magnetic_text(row)
            if not text:
                raise ValueError(f"RWY{runway_id} 跑道磁方位不能为空")
            try:
                overrides[runway_id] = validate_bearing_input(float(text), "跑道磁方位")
            except ValueError as exc:
                raise ValueError(f"RWY{runway_id} 跑道磁方位无效: {exc}") from exc
        if overrides and self.magnetic_variation is None:
            raise ValueError("请先在磁差设置中输入机场磁差，才能使用跑道磁方位")
        return overrides

    def offset_magnetic_bearings(self) -> dict[str, float]:
        offsets: dict[str, float] = {}
        for row in range(self.rowCount()):
            if not self._is_selected(row) or not self._scenario_uses_offset(row):
                continue
            runway_id = self._runway_id(row)
            offset_item = self.item(row, COL_OFFSET_MAG)
            text = "" if offset_item is None else offset_item.text().strip()
            if not text:
                raise ValueError(f"RWY{runway_id} 已选择偏置场景，请填写偏置磁方位")
            try:
                offsets[runway_id] = validate_bearing_input(float(text), "偏置磁方位")
            except ValueError as exc:
                raise ValueError(f"RWY{runway_id} 偏置磁方位无效: {exc}") from exc
        if offsets and self.magnetic_variation is None:
            raise ValueError("请先在磁差设置中输入机场磁差，才能使用偏置磁方位")
        return offsets

    def clearway_lengths_m(self) -> dict[str, float]:
        clearways: dict[str, float] = {}
        for row in range(self.rowCount()):
            if not self._is_selected(row):
                continue
            runway_id = self._runway_id(row)
            clearway_item = self.item(row, COL_CLEARWAY)
            text = "" if clearway_item is None else clearway_item.text().strip()
            if not text:
                continue
            try:
                clearway_length_m = validate_clearway_length(float(text))
            except ValueError as exc:
                raise ValueError(f"RWY{runway_id} 净空道距离无效: {exc}") from exc
            if clearway_length_m > 0.0:
                clearways[runway_id] = clearway_length_m
        return clearways

    def der_elevation_overrides_ft(self) -> dict[str, float]:
        elevations: dict[str, float] = {}
        for row in range(self.rowCount()):
            if not self._is_selected(row):
                continue
            runway_id = self._runway_id(row)
            elevation_item = self.item(row, COL_DER_ELEVATION)
            text = "" if elevation_item is None else elevation_item.text().strip()
            if not text:
                continue
            try:
                value = float(text)
            except ValueError as exc:
                raise ValueError(f"RWY{runway_id} DER 高度必须是有效数字") from exc
            if not math.isfinite(value):
                raise ValueError(f"RWY{runway_id} DER 高度必须是有效数字")
            unit = self._der_elevation_unit(row)
            elevations[runway_id] = value if unit == "ft" else float(meters_to_feet(value))
        return elevations

    def _scenario_combo(self, enabled: bool) -> QComboBox:
        combo = QComboBox()
        combo.addItem("正常", OFFSET_OUTPUT_ORIGINAL_ONLY)
        combo.addItem("仅偏置", OFFSET_OUTPUT_OFFSET_ONLY)
        combo.addItem("正常+偏置", OFFSET_OUTPUT_ORIGINAL_AND_OFFSET)
        combo.setEnabled(enabled)
        combo.setToolTip("选择该跑道参与校核的航径区场景")
        return combo

    def _elevation_unit_combo(self, enabled: bool, current_unit: str) -> QComboBox:
        combo = QComboBox()
        combo.addItem("ft", "ft")
        combo.addItem("m", "m")
        combo.setEnabled(enabled)
        combo.setToolTip("DER 高度单位")
        index = combo.findData(current_unit)
        if index >= 0:
            combo.setCurrentIndex(index)
        return combo

    def _handle_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() == COL_RUNWAY_MAG:
            row = item.row()
            if self._runway_magnetic_text(row):
                self._runway_bearing_modes[row] = "manual"
                updated = self._update_runway_true_display(row)
            else:
                self._runway_bearing_modes[row] = "auto"
                blocker = QSignalBlocker(self)
                try:
                    self._restore_automatic_true_bearing(row)
                    self._update_runway_magnetic_display(row)
                finally:
                    blocker.unblock()
                updated = True
            if updated:
                self._update_der_coordinate_display(item.row())
            self._update_offset_display(item.row())
        elif item.column() in {COL_OFFSET_MAG, COL_CLEARWAY}:
            self._update_offset_display(item.row())
        if item.column() in {COL_DER_ELEVATION, COL_RUNWAY_MAG, COL_OFFSET_MAG, COL_CLEARWAY}:
            self.inputs_changed.emit()

    def _handle_scenario_changed(self, widget: QComboBox) -> None:
        row = self._row_for_widget(widget)
        if row >= 0:
            self._update_offset_display(row)
            self.inputs_changed.emit()

    def _update_runway_magnetic_display(self, row: int) -> None:
        true_item = self.item(row, COL_RUNWAY_TRUE)
        mag_item = self.item(row, COL_RUNWAY_MAG)
        if true_item is None or mag_item is None:
            return
        if self.magnetic_variation is None:
            mag_item.setText("")
            return
        source_magnetic = self._source_magnetic_bearings[row]
        magnetic = (
            source_magnetic if source_magnetic is not None
            else self._runway_magnetic_bearing(self._runway_true_bearing(row))
        )
        mag_item.setText(f"{magnetic:.3f}")

    def _runway_true_bearing(self, row: int) -> float:
        """Resolve from full-precision inputs, never from formatted cells."""
        if self._runway_bearing_modes[row] == "manual":
            return true_bearing_from_magnetic(
                float(self._runway_magnetic_text(row)), self.magnetic_variation,
            )
        source_magnetic = self._source_magnetic_bearings[row]
        if source_magnetic is not None:
            return true_bearing_from_magnetic(source_magnetic, self.magnetic_variation)
        return self._nav_true_bearings[row]

    def _restore_automatic_true_bearing(self, row: int) -> None:
        true_item = self.item(row, COL_RUNWAY_TRUE)
        if true_item is not None and 0 <= row < len(self._nav_true_bearings):
            try:
                bearing = self._runway_true_bearing(row)
            except ValueError:
                true_item.setText("")
            else:
                true_item.setText(f"{bearing:.3f}")

    def has_manual_bearing_overrides(self) -> bool:
        return any(mode == "manual" for mode in self._runway_bearing_modes)

    def _update_runway_true_display(self, row: int) -> bool:
        true_item = self.item(row, COL_RUNWAY_TRUE)
        mag_item = self.item(row, COL_RUNWAY_MAG)
        if true_item is None or mag_item is None:
            return False
        text = mag_item.text().strip()
        if not text or self.magnetic_variation is None:
            true_item.setText("")
            return False
        try:
            runway_true_bearing = self._runway_true_bearing(row)
        except ValueError:
            true_item.setText("")
            return False
        true_item.setText(f"{runway_true_bearing:.3f}")
        return True

    def _update_der_coordinate_display(self, row: int) -> None:
        if row < 0 or row >= len(self._der_metadata):
            return
        true_item = self.item(row, COL_RUNWAY_TRUE)
        lat_item = self.item(row, COL_DER_LAT)
        lon_item = self.item(row, COL_DER_LON)
        if true_item is None or lat_item is None or lon_item is None:
            return
        text = true_item.text().strip()
        if not text:
            return
        threshold_lat, threshold_lon, displacement_m = self._der_metadata[row]
        try:
            der_point = corrected_der_point(
                threshold_lat,
                threshold_lon,
                self._runway_true_bearing(row),
                displacement_m,
            )
        except ValueError:
            return
        lat_item.setText(f"{der_point.lat:.10f}")
        lon_item.setText(f"{der_point.lon:.10f}")

    def _update_offset_display(self, row: int) -> None:
        status_item = self.item(row, COL_STATUS)
        if status_item is None or not self._is_available(row):
            return

        true_item = self.item(row, COL_RUNWAY_TRUE)
        offset_item = self.item(row, COL_OFFSET_MAG)
        effective_item = self.item(row, COL_OFFSET_TRUE)
        delta_item = self.item(row, COL_OFFSET_DELTA)
        if true_item is None or offset_item is None or effective_item is None or delta_item is None:
            return

        blocker = QSignalBlocker(self)
        try:
            runway_bearing_error = self._runway_bearing_error(row)
            if runway_bearing_error is not None:
                effective_item.setText("")
                delta_item.setText("")
                self._set_status(row, runway_bearing_error, "#b42318")
                return

            clearway_error = self._clearway_error(row)
            if clearway_error is not None:
                effective_item.setText("")
                delta_item.setText("")
                self._set_status(row, "净空道输入错误", "#b42318")
                return

            if not self._scenario_uses_offset(row):
                effective_item.setText("")
                delta_item.setText("")
                self._set_status(row, AVAILABLE_STATUS, "#0f766e")
                return

            offset_text = offset_item.text().strip()
            if not offset_text:
                effective_item.setText("")
                delta_item.setText("")
                self._set_status(row, "请输入偏置磁方位", "#b42318")
                return
            if self.magnetic_variation is None:
                effective_item.setText("")
                delta_item.setText("")
                self._set_status(row, "偏置需要机场磁差", "#b42318")
                return

            departure_bearing = resolve_departure_bearing(
                self._runway_true_bearing(row),
                offset_magnetic_bearing_deg=float(offset_text),
                magnetic_variation_deg=self.magnetic_variation,
            )
            effective_item.setText(f"{departure_bearing.effective_true_bearing_deg:.3f}")
            delta_item.setText(f"{departure_bearing.offset_angle_deg:+.3f}")
            self._set_status(row, "可分析（含偏置）", "#0f766e")
        except ValueError:
            effective_item.setText("")
            delta_item.setText("")
            self._set_status(row, "偏置输入错误", "#b42318")
        finally:
            blocker.unblock()

    def _clearway_error(self, row: int) -> str | None:
        clearway_item = self.item(row, COL_CLEARWAY)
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

    def _runway_bearing_error(self, row: int) -> str | None:
        text = self._runway_magnetic_text(row)
        if not text:
            return "请输入跑道磁方位"
        if self.magnetic_variation is None:
            return "跑道磁方位需要机场磁差"
        try:
            validate_bearing_input(float(text), "跑道磁方位")
            true_item = self.item(row, COL_RUNWAY_TRUE)
            if true_item is None or not true_item.text().strip():
                return "跑道磁方位输入错误"
            float(true_item.text())
        except ValueError:
            return "跑道磁方位输入错误"
        return None

    def _is_selected(self, row: int) -> bool:
        return self._is_available(row) and table_checkbox_checked(self, row, COL_SELECT)

    def _is_available(self, row: int) -> bool:
        widget = self.cellWidget(row, COL_SCENARIO)
        return isinstance(widget, QComboBox) and widget.isEnabled()

    def _runway_id(self, row: int) -> str:
        runway_item = self.item(row, COL_RUNWAY)
        return "" if runway_item is None else runway_item.text()

    def _runway_magnetic_text(self, row: int) -> str:
        item = self.item(row, COL_RUNWAY_MAG)
        return "" if item is None else item.text().strip()

    def _der_elevation_unit(self, row: int) -> str:
        widget = self.cellWidget(row, COL_DER_ELEVATION_UNIT)
        if isinstance(widget, QComboBox):
            return str(widget.currentData() or "ft")
        return "ft"

    def _scenario_mode(self, row: int) -> str:
        widget = self.cellWidget(row, COL_SCENARIO)
        if isinstance(widget, QComboBox):
            return str(widget.currentData() or OFFSET_OUTPUT_ORIGINAL_ONLY)
        return OFFSET_OUTPUT_ORIGINAL_ONLY

    def _scenario_uses_offset(self, row: int) -> bool:
        return self._scenario_mode(row) in {
            OFFSET_OUTPUT_OFFSET_ONLY,
            OFFSET_OUTPUT_ORIGINAL_AND_OFFSET,
        }

    def _row_for_widget(self, widget: QComboBox) -> int:
        for row in range(self.rowCount()):
            if self.cellWidget(row, COL_SCENARIO) is widget:
                return row
        return -1

    def _set_status(self, row: int, text: str, color: str) -> None:
        status_item = self.item(row, COL_STATUS)
        if status_item is None:
            return
        status_item.setText(text)
        status_item.setForeground(QBrush(QColor(color)))

    def _runway_magnetic_bearing(self, runway_true_bearing: float) -> float | None:
        if self.magnetic_variation is None:
            return None
        return magnetic_bearing_from_true(runway_true_bearing, self.magnetic_variation)

    def _default_der_elevation(
        self,
        elevation_m: float | None,
        elevation_ft: float | None,
    ) -> tuple[str, str]:
        if elevation_ft is not None:
            return _format_elevation(elevation_ft), "ft"
        if elevation_m is not None:
            return _format_elevation(elevation_m), "m"
        return "", "ft"


def _format_elevation(value: float) -> str:
    rounded = round(float(value), 2)
    if abs(rounded - int(rounded)) < 1e-9:
        return str(int(rounded))
    return f"{rounded:.2f}".rstrip("0").rstrip(".")
