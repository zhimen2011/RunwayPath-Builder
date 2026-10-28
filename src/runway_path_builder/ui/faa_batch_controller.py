"""FAA batch orchestration kept separate from the single-obstacle workflow."""

from __future__ import annotations

from pathlib import Path
import threading

from PySide6.QtCore import QObject, QThread, QTimer, Qt, Signal, Slot

from runway_path_builder.exporters.faa_batch_exporter import (
    export_faa_batch_kml,
    export_faa_batch_manifest_xlsx,
    export_faa_batch_xlsx,
)
from runway_path_builder.services.faa_batch import (
    FaaBatchItem,
    FaaBatchResult,
    query_faa_batch,
    reset_faa_batch_screening,
    set_faa_batch_height,
)
from runway_path_builder.ui.task_progress import TaskProgressDialog as FaaBatchProgressDialog


class FaaBatchLookupWorker(QObject):
    """One cancellable, serial query job; only signals cross into the UI."""

    succeeded = Signal(int, object)
    failed = Signal(int, str)
    progress = Signal(int, str)
    finished = Signal()

    def __init__(self, batch: FaaBatchResult, revision: int, *, retry_only=False):
        super().__init__()
        self.batch = batch
        self.revision = revision
        self.retry_only = retry_only
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    @Slot()
    def run(self):
        try:
            result = query_faa_batch(
                self.batch,
                retry_only=self.retry_only,
                progress_callback=self.progress.emit,
                cancel_check=self._cancel.is_set,
            )
            self.succeeded.emit(self.revision, result)
        except Exception as exc:
            self.failed.emit(self.revision, str(exc))
        finally:
            self.finished.emit()


class FaaBatchController:
    """Mixin for the main window's FAA batch controls."""

    def _init_faa_batch_state(self):
        self.manual_faa_batch: FaaBatchResult | None = None
        self._faa_input_revision = 0
        self._manual_result_revision = 0
        self._faa_lookup_revision = None
        self._faa_lookup_progress = None
        self._faa_lookup_context_revision = None

    def _connect_faa_batch_signals(self):
        panel = self.ui.manual_obstacle
        panel.faa_retry_button.clicked.connect(self._retry_faa_batch)
        panel.faa_manifest_button.clicked.connect(self._export_faa_batch_manifest)
        panel.faa_batch_table.height_changed.connect(self._handle_faa_batch_height)

    def _begin_faa_batch(self, parsed):
        batch = FaaBatchResult(
            original_input=parsed.original_input,
            normalized_input=parsed.normalized_input,
            items=tuple(FaaBatchItem(asn=asn) for asn in parsed.asns),
        )
        self.manual_faa_case = None
        self._reset_manual_obstacle_screening()
        self.manual_faa_batch = batch
        self._refresh_faa_batch_panel()
        self._start_faa_batch_lookup(batch)

    def _start_faa_batch_lookup(self, batch, *, retry_only=False):
        if self._faa_lookup_thread is not None or self._manual_search_thread is not None:
            raise ValueError("请等待当前 FAA 查询或校核任务结束")
        self._faa_input_revision += 1
        revision = self._faa_input_revision
        self._faa_lookup_revision = revision
        self._manual_result_revision += 1
        self._faa_lookup_context_revision = self._manual_result_revision
        thread = QThread(self)
        worker = FaaBatchLookupWorker(batch, revision, retry_only=retry_only)
        progress = FaaBatchProgressDialog(
            "准备逐号查询 FAA", f"FAA 范围查询（{len(batch.items)} 个编号）", self,
        )
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.succeeded.connect(self._handle_faa_batch_lookup_result, Qt.ConnectionType.QueuedConnection)
        worker.failed.connect(self._handle_faa_batch_lookup_failure, Qt.ConnectionType.QueuedConnection)
        worker.progress.connect(self._update_faa_batch_progress, Qt.ConnectionType.QueuedConnection)
        # This slot only sets a threading.Event; queuing it behind run() would
        # delay cancellation until the whole serial request loop has finished.
        progress.canceled.connect(worker.cancel, Qt.ConnectionType.DirectConnection)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(self._finish_faa_batch_lookup, Qt.ConnectionType.QueuedConnection)
        self._faa_lookup_thread = thread
        self._faa_lookup_worker = worker
        self._faa_lookup_progress = progress
        self._set_faa_lookup_busy(True)
        self._refresh_faa_batch_panel()
        progress.show()
        thread.start()

    @Slot(int, str)
    def _update_faa_batch_progress(self, value, message):
        if self._faa_lookup_progress is not None:
            self._faa_lookup_progress.setValue(value)
            self._faa_lookup_progress.setLabelText(message)

    @Slot(int, object)
    def _handle_faa_batch_lookup_result(self, revision, batch):
        if revision != self._faa_input_revision:
            return
        if self._faa_lookup_context_revision != self._manual_result_revision:
            batch = reset_faa_batch_screening(batch)
        self.manual_faa_batch = batch
        self.manual_screening_result = batch if batch.snapshot is not None else None
        self.manual_final_result = batch if any(item.final_result is not None for item in batch.items) else None
        self._refresh_faa_batch_panel()
        if self.manual_final_result is not None:
            self.nearby_obstacle_table.show_faa_batch_ft_result(batch)
        elif self.manual_screening_result is not None:
            self.nearby_obstacle_table.show_faa_batch_horizontal_result(batch)
        self._log(f"FAA 范围查询：{batch.normalized_input}；{batch.summary}")
        self.statusBar().showMessage(
            ("查询已取消，保留已返回记录；" if batch.cancelled else "查询结束；")
            + batch.summary + "。可初筛成功项或重试失败／未查询项。"
        )

    @Slot(int, str)
    def _handle_faa_batch_lookup_failure(self, revision, message):
        if revision == self._faa_input_revision:
            self._show_error(message)

    @Slot()
    def _finish_faa_batch_lookup(self):
        thread = self._faa_lookup_thread
        if thread is None:
            return
        # finished can precede native thread cleanup. Keep its owner alive and
        # let the GUI event loop run until deleting QThread cannot block.
        if not thread.wait(0):
            QTimer.singleShot(10, self, self._finish_faa_batch_lookup)
            return
        if self._faa_lookup_progress is not None:
            self._faa_lookup_progress.accept()
            self._faa_lookup_progress.deleteLater()
        self._faa_lookup_progress = None
        self._faa_lookup_thread = None
        self._faa_lookup_worker = None
        self._set_faa_lookup_busy(False)
        self._refresh_faa_batch_panel()
        if thread is not None:
            thread.deleteLater()
        self._finish_deferred_close_if_idle()

    def _retry_faa_batch(self):
        try:
            if self.manual_faa_batch is None:
                raise ValueError("请先查询一个 ASN 范围")
            self._start_faa_batch_lookup(self.manual_faa_batch, retry_only=True)
        except Exception as exc:
            self._show_error(str(exc))

    def _refresh_faa_batch_panel(self):
        panel = self.ui.manual_obstacle
        batch = self.manual_faa_batch
        batch_mode = self._manual_input_mode() == "faa_asn" and batch is not None
        busy = self._faa_lookup_thread is not None or self._manual_search_thread is not None
        for widget in (panel.faa_batch_table, panel.faa_retry_button, panel.faa_manifest_button):
            widget.setVisible(batch_mode)
        panel.elevation_edit.setVisible(not batch_mode)
        panel.elevation_unit_combo.setVisible(not batch_mode)
        panel.elevation_label.setText("采用上表逐项高度" if batch_mode else "海拔高度")
        panel.faa_batch_table.set_busy(busy)
        panel.faa_retry_button.setEnabled(
            batch_mode and not busy and any(item.record is None for item in batch.items)
        )
        panel.faa_manifest_button.setEnabled(batch_mode and not busy)
        if not batch_mode:
            return
        panel.faa_batch_table.show_batch(batch)
        panel.faa_summary_label.setText(f"{batch.normalized_input}\n{batch.summary}")
        panel.screen_button.setEnabled(not busy and any(item.record is not None for item in batch.items))
        panel.height_box.setVisible(batch.has_matches)
        panel.final_check_button.setEnabled(not busy and batch.has_matches)
        self._set_manual_result_export_controls(
            not busy and self.manual_final_result is not None
            and bool(self.manual_final_result.matches or self.manual_final_result.manual_reviews)
        )

    @Slot(str, object)
    def _handle_faa_batch_height(self, asn, elevation_ft):
        if self.manual_faa_batch is None:
            return
        if self._faa_lookup_thread is not None or self._manual_search_thread is not None:
            return
        batch = set_faa_batch_height(self.manual_faa_batch, asn, elevation_ft)
        self._manual_result_revision += 1
        self.manual_faa_batch = batch
        self.manual_screening_result = batch if batch.snapshot is not None else None
        self.manual_final_result = batch if any(item.final_result is not None for item in batch.items) else None
        self._refresh_faa_batch_panel()
        if self.manual_final_result is not None:
            self.nearby_obstacle_table.show_faa_batch_ft_result(batch)
        elif batch.snapshot is not None:
            self.nearby_obstacle_table.show_faa_batch_horizontal_result(batch)
        self.statusBar().showMessage(f"{asn} 高度已更新，该项需重新计算")

    def _present_faa_batch_screening(self, batch):
        self.manual_faa_batch = batch
        self.manual_screening_result = batch
        self.manual_final_result = None
        self.nearby_obstacle_table.show_faa_batch_horizontal_result(batch)
        self._refresh_faa_batch_panel()
        self._log(f"FAA 范围初筛：{batch.summary}")
        self.statusBar().showMessage(batch.summary + "；命中项请确认上表逐项总高后计算")

    def _present_faa_batch_final(self, batch):
        self.manual_faa_batch = batch
        self.manual_screening_result = batch
        self.manual_final_result = batch
        self.nearby_obstacle_table.show_faa_batch_ft_result(batch)
        self._refresh_faa_batch_panel()
        self._log(f"FAA 范围高度校核：{batch.summary}")
        self.statusBar().showMessage(batch.summary + "；可导出已完成项或完整编号清单")

    @staticmethod
    def _faa_batch_output_stem(batch):
        return f"faa_{batch.items[0].asn}_THRU_{batch.items[-1].asn}"

    def _export_faa_batch_result(self, batch, target_dir: Path, *, selected):
        suffix = "_selected" if selected else ""
        stem = self._faa_batch_output_stem(batch)
        xlsx_path = target_dir / f"{stem}{suffix}.xlsx"
        kml_path = target_dir / f"{stem}{suffix}.kml"
        self._write_confirmed_output_group([
            (xlsx_path, lambda path: export_faa_batch_xlsx(batch, path)),
            (kml_path, lambda path: export_faa_batch_kml(batch, path)),
        ])
        return xlsx_path, kml_path

    def _export_faa_batch_manifest(self):
        try:
            batch = self.manual_faa_batch
            if batch is None:
                raise ValueError("请先查询一个 ASN 范围")
            target_dir = self._output_dir() / "nearby_runway_search"
            path = target_dir / f"{self._faa_batch_output_stem(batch)}_manifest.xlsx"
            self._write_confirmed_output_group([
                (path, lambda destination: export_faa_batch_manifest_xlsx(batch, destination)),
            ])
            self.last_generated_output_dir = target_dir
            self._log(f"FAA 完整编号清单：{path}")
            self.statusBar().showMessage(f"已导出 {len(batch.items)} 个编号的处理清单")
        except InterruptedError:
            self.statusBar().showMessage("已取消导出")
        except Exception as exc:
            self._show_error(str(exc))
