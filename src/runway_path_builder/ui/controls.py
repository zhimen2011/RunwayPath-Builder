"""Small reusable Qt controls and layout helpers for the desktop UI."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStyle,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)


class ManualInputDoubleSpinBox(QDoubleSpinBox):
    """Double spin box that only changes through typed input."""

    def stepBy(self, steps: int) -> None:
        return

    def wheelEvent(self, event) -> None:
        event.ignore()


def number_spin(
    minimum: float,
    maximum: float,
    value: float,
    decimals: int,
    suffix: str,
    single_step: float | None = None,
) -> QDoubleSpinBox:
    """Create a numeric field with wheel and arrow changes disabled."""
    spin = ManualInputDoubleSpinBox()
    spin.setDecimals(decimals)
    spin.setRange(minimum, maximum)
    spin.setValue(value)
    spin.setSuffix(suffix)
    step = single_step if single_step is not None else (1.0 if decimals == 0 else 0.1)
    spin.setSingleStep(step)
    spin.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
    spin.setAlignment(Qt.AlignmentFlag.AlignRight)
    spin.setMinimumWidth(120)
    return spin


def add_parameter_block(
    layout: QGridLayout,
    row: int,
    column: int,
    label_text: str,
    field: QDoubleSpinBox,
) -> None:
    """Add a compact label + field block to the protection-parameter grid."""
    container = QWidget()
    container.setMinimumWidth(130)
    block_layout = QVBoxLayout(container)
    block_layout.setContentsMargins(0, 0, 0, 0)
    block_layout.setSpacing(4)
    label = QLabel(label_text)
    label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    block_layout.addWidget(label)
    block_layout.addWidget(field)
    layout.addWidget(container, row, column)


def centered_table_checkbox(
    checked: bool,
    enabled: bool = True,
    tooltip: str | None = None,
) -> QWidget:
    """Create a real checkbox centered inside a table cell."""
    container = QWidget()
    layout = QHBoxLayout(container)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)

    checkbox = QCheckBox()
    checkbox.setChecked(checked)
    checkbox.setEnabled(enabled)
    checkbox.setCursor(Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor)
    checkbox.setProperty("tableCheckbox", True)
    if tooltip:
        checkbox.setToolTip(tooltip)
        container.setToolTip(tooltip)

    layout.addWidget(checkbox, alignment=Qt.AlignmentFlag.AlignCenter)
    return container


def table_checkbox_checked(table: QTableWidget, row: int, column: int) -> bool:
    """Return the checked state of a checkbox installed by centered_table_checkbox."""
    widget = table.cellWidget(row, column)
    if widget is None:
        return False
    checkbox = widget.findChild(QCheckBox)
    return bool(checkbox is not None and checkbox.isEnabled() and checkbox.isChecked())


def configure_button(
    owner: QWidget,
    button: QPushButton,
    icon: QStyle.StandardPixmap,
    role: str | None = None,
    tooltip: str | None = None,
) -> None:
    """Apply the shared icon, cursor and role styling to a button."""
    button.setIcon(owner.style().standardIcon(icon))
    button.setIconSize(QSize(16, 16))
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if role is not None:
        button.setProperty("buttonRole", role)
    if tooltip:
        button.setToolTip(tooltip)
