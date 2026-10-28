"""Cancellable task progress that never pumps the GUI event loop implicitly."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QDialog, QLabel, QProgressBar, QPushButton, QVBoxLayout


class TaskProgressDialog(QDialog):
    """Keep cancellation visible until the worker has actually stopped."""

    canceled = Signal()

    def __init__(self, label: str, title: str, parent):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setMinimumWidth(430)
        self._cancelling = False
        self._label = QLabel(label)
        self._label.setWordWrap(True)
        self._bar = QProgressBar()
        self._bar.setRange(0, 100)
        self._cancel_button = QPushButton("取消")
        self._cancel_button.clicked.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self._label)
        layout.addWidget(self._bar)
        layout.addWidget(self._cancel_button)

    def setValue(self, value):
        self._bar.setValue(value)

    def setLabelText(self, text):
        if not self._cancelling:
            self._label.setText(text)

    def reject(self):
        if not self._cancelling:
            self._cancelling = True
            self._cancel_button.setEnabled(False)
            self._label.setText("正在取消，等待当前操作返回或超时…")
            self.canceled.emit()
