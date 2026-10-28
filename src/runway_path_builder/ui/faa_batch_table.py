"""Per-ASN overview and independent elevation editing for FAA batches."""

from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget, QTableWidgetItem

if TYPE_CHECKING:
    from runway_path_builder.services.faa_batch import FaaBatchResult


ASN_COLUMN = 0
HEIGHT_COLUMN = 3
ASN_ROLE = Qt.ItemDataRole.UserRole
HEIGHT_ROLE = Qt.ItemDataRole.UserRole + 1
EDITABLE_ROLE = Qt.ItemDataRole.UserRole + 2
_HEIGHT_PATTERN = re.compile(
    r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)\s*(ft|m|英尺|米)?",
    re.IGNORECASE,
)
_HEIGHT_HELP = "逐项填写障碍物总海拔：默认英尺，也可输入 120m 或 394ft；清空表示待补总高。"


def parse_batch_height(value: str) -> float | None:
    """Parse an optional per-item AMSL height, preserving zero and negative values."""
    text = value.strip()
    if not text:
        return None
    match = _HEIGHT_PATTERN.fullmatch(text)
    if match is None:
        raise ValueError("高度应为有限数字，可带 ft 或 m 单位，例如 394ft、120m。")
    height = float(match.group(1))
    if (match.group(2) or "ft").lower() in {"m", "米"}:
        height /= 0.3048
    if not math.isfinite(height):
        raise ValueError("高度必须是有限数字。")
    return height


class FaaBatchTable(QTableWidget):
    """One stable, sortable overview row for every ASN, including failed queries."""

    height_changed = Signal(str, object)

    def __init__(self) -> None:
        super().__init__(0, 8)
        self._updating = False
        self._busy = False
        self.last_validation_error = ""
        self.setHorizontalHeaderLabels(
            ["FAA ASN", "纬度/经度(WGS84)", "FAA 总海拔 (ft)", "采用总海拔 (ft)",
             "查询状态 / FAA 状态", "初筛状态", "高度状态", "原因 / 提示"]
        )
        self.setAlternatingRowColors(True)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.SelectedClicked
        )
        self.setWordWrap(False)
        self.setMinimumHeight(175)
        self.setMaximumHeight(330)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(30)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.horizontalHeader().setStretchLastSection(True)
        self.setSortingEnabled(True)
        self.sortItems(ASN_COLUMN, Qt.SortOrder.AscendingOrder)
        self.itemChanged.connect(self._height_edited)
        self.setToolTip(_HEIGHT_HELP)

    def show_batch(self, batch: FaaBatchResult) -> None:
        """Refresh the entire overview without emitting height changes."""
        self._updating = True
        self.setSortingEnabled(False)
        try:
            self.setRowCount(0)
            for row, entry in enumerate(batch.items):
                self.insertRow(row)
                record = entry.record
                faa_height = record.calculation_height_ft if record is not None else None
                errors = [
                    entry.query_error, entry.screening_error, entry.final_error,
                    entry.warnings,
                ]
                query_status = entry.query_status
                if record is not None and record.status_code:
                    query_status += f" / {record.status_code}"
                values = [
                    entry.asn,
                    record.website_coordinate if record is not None else "",
                    _height_text(faa_height),
                    _height_text(entry.elevation_ft),
                    query_status,
                    entry.screening_status,
                    entry.height_status,
                    "；".join(dict.fromkeys(error for error in errors if error)),
                ]
                for column, value in enumerate(values):
                    cell = QTableWidgetItem(value)
                    cell.setData(ASN_ROLE, entry.asn)
                    cell.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                    cell.setToolTip(value)
                    if column == 1 and record is not None:
                        cell.setToolTip(f"{record.website_coordinate}\nFAA 原始坐标：{record.api_coordinate}")
                    elif column == 2 and record is not None:
                        cell.setToolTip(record.calculation_height_source)
                    elif column == HEIGHT_COLUMN:
                        cell.setData(HEIGHT_ROLE, entry.elevation_ft)
                        cell.setData(EDITABLE_ROLE, record is not None)
                        source = "人工填写" if entry.height_overridden else (
                            record.calculation_height_source if record is not None else "等待查询"
                        )
                        cell.setToolTip(f"{source}\n{_HEIGHT_HELP}")
                        if record is not None and not self._busy:
                            cell.setFlags(cell.flags() | Qt.ItemFlag.ItemIsEditable)
                    self.setItem(row, column, cell)
        finally:
            self.setSortingEnabled(True)
            self._updating = False

    def set_busy(self, busy: bool) -> None:
        """Prevent editing while a worker is consuming the current batch snapshot."""
        self._busy = busy
        self._updating = True
        try:
            for row in range(self.rowCount()):
                cell = self.item(row, HEIGHT_COLUMN)
                if cell is None:
                    continue
                flags = cell.flags() & ~Qt.ItemFlag.ItemIsEditable
                if not busy and cell.data(EDITABLE_ROLE):
                    flags |= Qt.ItemFlag.ItemIsEditable
                cell.setFlags(flags)
        finally:
            self._updating = False

    def _height_edited(self, cell: QTableWidgetItem) -> None:
        if self._updating or cell.column() != HEIGHT_COLUMN:
            return
        old_height = cell.data(HEIGHT_ROLE)
        self._updating = True
        try:
            if self._busy or not cell.data(EDITABLE_ROLE):
                cell.setText(_height_text(old_height))
                return
            try:
                height = parse_batch_height(cell.text())
            except ValueError as exc:
                self.last_validation_error = str(exc)
                cell.setText(_height_text(old_height))
                cell.setBackground(QBrush(QColor("#fff1f0")))
                cell.setToolTip(f"输入无效，已恢复原值：{exc}\n{_HEIGHT_HELP}")
                return
            self.last_validation_error = ""
            cell.setData(HEIGHT_ROLE, height)
            cell.setText(_height_text(height))
            cell.setBackground(QBrush())
            cell.setToolTip(f"人工填写\n{_HEIGHT_HELP}")
            asn = cell.data(ASN_ROLE)
        finally:
            self._updating = False
        if height != old_height:
            self.height_changed.emit(asn, height)


def _height_text(value: float | None) -> str:
    return "" if value is None else f"{value:.10g}"
