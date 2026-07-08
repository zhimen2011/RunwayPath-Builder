"""Shared Qt style definitions for the desktop UI."""

from __future__ import annotations


def build_stylesheet() -> str:
    """Return the application QSS stylesheet."""
    return """
    QMainWindow {
        background: #f4f7f9;
        color: #18232e;
    }

    QWidget {
        font-family: "Microsoft YaHei UI", "Segoe UI", Arial, sans-serif;
        font-size: 13px;
    }

    QLabel {
        color: #34495e;
    }

    QLabel#screenTitle {
        font-size: 20px;
        font-weight: 700;
        color: #12343b;
        padding: 4px 0 2px 2px;
    }

    QLabel#protectionSummary {
        background: #f8fbfc;
        border: 1px solid #e1e8ee;
        border-radius: 4px;
        color: #2d4655;
        font-weight: 500;
        padding: 8px;
    }

    QLabel#navDatabaseStatus {
        background: #f8fbfc;
        border: 1px solid #e1e8ee;
        border-radius: 4px;
        color: #203847;
        font-weight: 500;
        padding: 7px 8px;
    }

    QGroupBox {
        background: #ffffff;
        border: 1px solid #d8e2ea;
        border-radius: 6px;
        margin-top: 14px;
        font-weight: 600;
    }

    QGroupBox::title {
        subcontrol-origin: margin;
        left: 12px;
        padding: 0 6px;
        color: #12343b;
        background: #f4f7f9;
    }

    QLineEdit,
    QComboBox,
    QDoubleSpinBox {
        min-height: 30px;
        padding: 4px 8px;
        border: 1px solid #c8d4dd;
        border-radius: 4px;
        background: #ffffff;
        selection-background-color: #bde7e8;
    }

    QComboBox {
        padding-right: 36px;
    }

    QLineEdit:focus,
    QComboBox:focus,
    QDoubleSpinBox:focus {
        border: 1px solid #16818a;
        background: #fbffff;
    }

    QComboBox::drop-down {
        width: 34px;
        border-left: 1px solid #bfd0d8;
        background: #e7f3f4;
        border-top-right-radius: 4px;
        border-bottom-right-radius: 4px;
    }

    QComboBox::drop-down:hover {
        background: #d1ecee;
    }

    QComboBox#airportCombo,
    QComboBox#aipAirportCombo {
        border-color: #0f766e;
        background: #fbffff;
        font-weight: 600;
    }

    QComboBox#airportCombo::drop-down,
    QComboBox#aipAirportCombo::drop-down {
        border-left: 1px solid #8fc5ca;
        background: #dff3f4;
    }

    QComboBox QAbstractItemView {
        background: #ffffff;
        border: 1px solid #8fc5ca;
        selection-background-color: #d4eef0;
        selection-color: #14242d;
        outline: none;
    }

    QPushButton {
        min-height: 30px;
        padding: 5px 12px;
        border: 1px solid #b9c9d3;
        border-radius: 4px;
        background: #f8fbfc;
        color: #19303d;
    }

    QPushButton:hover {
        background: #edf6f7;
        border-color: #78aeb6;
    }

    QPushButton:pressed {
        background: #dcecee;
    }

    QPushButton[buttonRole="primary"] {
        background: #0f766e;
        border-color: #0f766e;
        color: #ffffff;
        font-weight: 600;
    }

    QPushButton[buttonRole="primary"]:hover {
        background: #0d8a81;
        border-color: #0d8a81;
    }

    QPushButton[buttonRole="secondary"] {
        background: #eef6f8;
        color: #164e63;
    }

    QPushButton[buttonRole="secondary"]:disabled {
        background: #f2f6f8;
        border-color: #d4e0e7;
        color: #8395a3;
    }

    QPushButton[buttonRole="secondary"]:checked {
        background: #d4eef0;
        border-color: #0f766e;
        color: #0f3f3c;
        font-weight: 600;
    }

    QTableWidget {
        background: #ffffff;
        border: 1px solid #d8e2ea;
        border-radius: 6px;
        gridline-color: #e6edf2;
        alternate-background-color: #f8fbfc;
        selection-background-color: #d4eef0;
        selection-color: #14242d;
    }

    QHeaderView::section {
        background: #eaf1f5;
        color: #243746;
        border: none;
        border-right: 1px solid #d7e1e8;
        border-bottom: 1px solid #d7e1e8;
        padding: 7px 8px;
        font-weight: 600;
    }

    QTableCornerButton::section {
        background: #eaf1f5;
        border: none;
        border-bottom: 1px solid #d7e1e8;
    }

    QCheckBox[tableCheckbox="true"]::indicator {
        width: 18px;
        height: 18px;
        border: 1px solid #7aa7b0;
        border-radius: 3px;
        background: #ffffff;
    }

    QCheckBox[tableCheckbox="true"]::indicator:hover {
        border-color: #0f766e;
        background: #eefafa;
    }

    QCheckBox[tableCheckbox="true"]::indicator:checked {
        background: #0f766e;
        border-color: #0f766e;
    }

    QCheckBox[tableCheckbox="true"]::indicator:disabled {
        background: #eef3f5;
        border-color: #cbd7de;
    }

    QTextEdit#logOutput {
        background: #111827;
        color: #d5e7eb;
        border: 1px solid #1f2937;
        border-radius: 6px;
        padding: 8px;
        font-family: Consolas, "Microsoft YaHei UI", monospace;
    }

    QStatusBar {
        background: #edf3f6;
        color: #496170;
        border-top: 1px solid #d8e2ea;
    }
    """
