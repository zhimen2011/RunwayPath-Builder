"""Main window orchestration for the runway path area builder."""

from __future__ import annotations

import math
import os
import threading
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, QThread, QTimer, QUrl, Qt, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QMainWindow,
    QMessageBox,
    QProgressDialog,
    QTableWidgetItem,
)
from runway_path_builder import __version__

from runway_path_builder.exporters.csv_nav_issue_exporter import (
    export_csv_nav_parse_issue_summary_xlsx,
)
from runway_path_builder.exporters.nearby_obstacle_search_exporter import (
    export_manual_ft_obstacle_search_kml,
    export_manual_ft_obstacle_search_xlsx,
    export_manual_reference_polar_ft_obstacle_search_kml,
    export_manual_reference_polar_ft_obstacle_search_xlsx,
    export_manual_runway_polar_ft_obstacle_search_kml,
    export_manual_runway_polar_ft_obstacle_search_xlsx,
)
from runway_path_builder.exporters.obstacle_excel_exporter import (
    export_obstacle_check_results_xlsx,
)
from runway_path_builder.exporters.obstacle_kml_exporter import export_obstacle_check_kml
from runway_path_builder.exporters.output_transaction import OutputRecoveryError, write_output_group
from runway_path_builder.parsers.arp_reference import (
    ArpReference,
    parse_arp_reference_line,
    parse_coordinate_pair,
)
from runway_path_builder.parsers.manual_polar_parser import parse_manual_runway_polar_columns
from runway_path_builder.parsers.nav_database import create_nav_parser, nav_database_file_filter
from runway_path_builder.parsers.obstacle_excel_parser import parse_obstacle_excel
from runway_path_builder.parsers.obstacle_records import ObstacleInputIssue, ObstacleRecord
from runway_path_builder.services.batch_generator import generate_selected_runway_path_areas
from runway_path_builder.services.geometry import haversine_m
from runway_path_builder.services.faa_batch import (
    FaaBatchResult,
    check_faa_batch,
    reset_faa_batch_screening,
    screen_faa_batch,
)
from runway_path_builder.services.obstacle_check import (
    NearbyAirportHorizontalSearchResult,
    NearbyAirportManualFtSearchResult,
    ManualReferencePolarFtBatchResult,
    ManualReferencePolarHorizontalBatchResult,
    ManualRunwayPolarFtBatchResult,
    ManualRunwayPolarHorizontalBatchResult,
    NearbySearchDatabase,
    check_obstacles_for_airport,
    locate_manual_ft_obstacle_nearby_databases,
    locate_manual_point_nearby_databases,
    locate_manual_reference_polar_ft_points_for_airport,
    locate_manual_reference_polar_points_for_airport,
    locate_manual_runway_polar_ft_points_nearby_databases,
    locate_manual_runway_polar_points_nearby_databases,
    retain_screening_diagnostics,
)
from runway_path_builder.services.manual_result_selection import (
    ManualFinalResult,
    filter_manual_final_result,
    manual_final_result_row_count,
)
from runway_path_builder.services.runway_path_area import (
    PathAreaParameters,
    corrected_der_runway_for_context,
    magnetic_bearing_from_true,
)
from runway_path_builder.parsers.faa_case import (
    FaaCaseRecord,
    fetch_faa_case,
    parse_faa_asn_input,
)
from runway_path_builder.storage.eosid_route_store import EosidRouteStore
from runway_path_builder.storage.nav_database_store import ImportedNavDatabase, NavDatabaseStore
from runway_path_builder.ui.panels import MainWindowPanels, build_main_panels
from runway_path_builder.ui.faa_batch_controller import FaaBatchController, FaaBatchProgressDialog
from runway_path_builder.ui.styles import build_stylesheet
from runway_path_builder.ui.task_progress import TaskProgressDialog
from runway_path_builder.utils.units import meters_to_feet


AIP_BOUNDARY_INCLUSION_MARGIN_M = 30.0


class _FaaCaseLookupWorker(QObject):
    """Run a single FAA HTTPS request without blocking the Qt GUI thread."""

    succeeded = Signal(object)
    failed = Signal(str)
    finished = Signal()

    def __init__(self, asn: str) -> None:
        super().__init__()
        self.asn = asn

    @Slot()
    def run(self) -> None:
        try:
            self.succeeded.emit(fetch_faa_case(self.asn))
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            self.finished.emit()


class _NavImportWorker(QObject):
    succeeded = Signal(object)
    failed = Signal(str)
    cancelled = Signal()
    progress = Signal(int, str)
    finished = Signal()

    def __init__(self, store: NavDatabaseStore, path: Path) -> None:
        super().__init__()
        self.store = store
        self.path = path
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    @Slot()
    def run(self) -> None:
        try:
            imported = self.store.import_database(
                self.path,
                progress_callback=lambda value, text: self.progress.emit(value, text),
                cancel_check=self._cancel.is_set,
            )
            self.succeeded.emit(imported)
        except InterruptedError:
            self.cancelled.emit()
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            self.finished.emit()


class _AipCheckWorker(QObject):
    succeeded = Signal(object)
    failed = Signal(object)
    cancelled = Signal()
    progress = Signal(int, str)
    finished = Signal()

    def __init__(self, job: dict) -> None:
        super().__init__()
        self.job = job
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    @Slot()
    def run(self) -> None:
        try:
            self.progress.emit(5, "读取障碍物 Excel")
            imported = parse_obstacle_excel(self.job["excel_path"])
            if not imported.records and not imported.issues:
                raise ValueError("障碍物 Excel 中没有可读取的数据行")
            if self._cancel.is_set():
                raise InterruptedError("操作已取消")
            result = check_obstacles_for_airport(
                self.job["db_path"],
                self.job["airport_icao"],
                imported.records,
                self.job["parameters"],
                source_headers=imported.source_headers,
                input_issues=imported.issues,
                arp_reference=self.job["arp_reference"],
                runway_ids=self.job["runway_ids"],
                runway_magnetic_bearings=self.job["runway_magnetic_bearings"],
                runway_offset_output_modes=self.job["runway_offset_output_modes"],
                offset_magnetic_bearings=self.job["offset_magnetic_bearings"],
                clearway_lengths_m=self.job["clearway_lengths_m"],
                der_elevation_overrides_ft=self.job["der_elevation_overrides_ft"],
                magnetic_variation_override=self.job["magnetic_variation"],
                boundary_inclusion_margin_m=AIP_BOUNDARY_INCLUSION_MARGIN_M,
                progress_callback=lambda value, text: self.progress.emit(value, text),
                cancel_check=self._cancel.is_set,
            )
            if self._cancel.is_set():
                raise InterruptedError("操作已取消")
            self.progress.emit(88, "生成 Excel 和 KML")
            xlsx_path = self.job["xlsx_path"]
            kml_path = self.job["kml_path"]
            written = write_output_group(
                [
                    (xlsx_path, lambda path: export_obstacle_check_results_xlsx(result, path)),
                    (kml_path, lambda path: export_obstacle_check_kml(result, path)),
                ],
                cancel_check=self._cancel.is_set,
            )
            self.progress.emit(100, "AIP 障碍物校核完成")
            self.succeeded.emit((result, xlsx_path, kml_path, tuple(getattr(written, "cleanup_warnings", ()))))
        except InterruptedError:
            self.cancelled.emit()
        except Exception as exc:
            self.failed.emit(exc)
        finally:
            self.finished.emit()


class _ManualSearchWorker(QObject):
    """Run one manual screening or final-height job away from the GUI thread."""

    succeeded = Signal(object)
    failed = Signal(str)
    cancelled = Signal()
    progress = Signal(int, str)
    finished = Signal()

    def __init__(self, job: dict) -> None:
        super().__init__()
        self.job = job
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    @Slot()
    def run(self) -> None:
        try:
            operation = self.job["operation"]
            mode = self.job["mode"]
            self.progress.emit(5, "准备手工障碍物检索")
            cancel_check = self._cancel.is_set
            if operation == "screen":
                result = self._screen(mode, cancel_check)
            else:
                result = self._final(mode, cancel_check)
            if cancel_check():
                raise InterruptedError("操作已取消")
            self.progress.emit(100, "手工障碍物检索完成")
            self.succeeded.emit(result)
        except InterruptedError:
            self.cancelled.emit()
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            self.finished.emit()

    def _screen(self, mode: str, cancel_check):
        if mode == "faa_batch":
            return screen_faa_batch(
                self.job["batch"], self.job["databases"], self.job["parameters"],
                eosid_routes=self.job["eosid_routes"],
                progress_callback=self.progress.emit, cancel_check=cancel_check,
            )
        if mode in {"coordinate", "faa_asn"}:
            self.progress.emit(20, "检索附近机场和保护区")
            return locate_manual_point_nearby_databases(
                self.job["databases"],
                self.job["latitude"],
                self.job["longitude"],
                self.job["parameters"],
                original_input=self.job["original_input"],
                faa_case=self.job.get("faa_case"),
                eosid_routes=self.job["eosid_routes"],
                cancel_check=cancel_check,
            )
        if mode == "runway_polar":
            self.progress.emit(20, "反算跑道入口极坐标并初筛")
            return locate_manual_runway_polar_points_nearby_databases(
                self.job["databases"],
                self.job["airport_icao"],
                self.job["runway_id"],
                self.job["entries"],
                self.job["parameters"],
                eosid_routes=self.job["eosid_routes"],
                cancel_check=cancel_check,
            )
        self.progress.emit(20, "反算基准点极坐标并初筛")
        return locate_manual_reference_polar_points_for_airport(
            self.job["db_path"],
            self.job["airport_icao"],
            self.job["reference"],
            self.job["entries"],
            self.job["magnetic_variation"],
            self.job["parameters"],
            eosid_routes=self.job["eosid_routes"],
            cancel_check=cancel_check,
        )

    def _final(self, mode: str, cancel_check):
        if mode == "faa_batch":
            return check_faa_batch(
                self.job["batch"],
                progress_callback=self.progress.emit, cancel_check=cancel_check,
            )
        if mode in {"coordinate", "faa_asn"}:
            self.progress.emit(20, "执行附近保护区高度校核")
            result = locate_manual_ft_obstacle_nearby_databases(
                self.job["databases"],
                self.job["latitude"],
                self.job["longitude"],
                self.job["elevation_ft"],
                self.job["parameters"],
                original_input=self.job["original_input"],
                faa_case=self.job.get("faa_case"),
                eosid_routes=self.job["eosid_routes"],
                cancel_check=cancel_check,
            )
            return retain_screening_diagnostics(result, self.job["screening_result"])
        if mode == "runway_polar":
            self.progress.emit(20, "执行跑道入口极坐标高度校核")
            return locate_manual_runway_polar_ft_points_nearby_databases(
                self.job["databases"],
                self.job["screening_result"],
                self.job["elevation_ft"],
                self.job["parameters"],
                eosid_routes=self.job["eosid_routes"],
                cancel_check=cancel_check,
            )
        self.progress.emit(20, "执行基准点极坐标高度校核")
        result = locate_manual_reference_polar_ft_points_for_airport(
            self.job["db_path"],
            self.job["screening_result"].points,
            self.job["elevation_ft"],
            self.job["parameters"],
            eosid_routes=self.job["eosid_routes"],
            cancel_check=cancel_check,
        )
        return replace(result, point_results=[
            replace(final_point, search_result=retain_screening_diagnostics(
                final_point.search_result, screened_point.search_result
            ))
            for final_point, screened_point in zip(
                result.point_results, self.job["screening_result"].point_results, strict=True
            )
        ])


class MainWindow(FaaBatchController, QMainWindow):
    """Main PySide6 window with three independent workbench screens."""

    # Declare cross-thread receivers on the actual QObject subclass. Inherited
    # Python mixin slots can acquire a dynamic receiver with the wrong affinity
    # in PySide after repeated connections; explicit queued signals target these.
    @Slot(int, str)
    def _update_faa_batch_progress(self, value, message):
        FaaBatchController._update_faa_batch_progress(self, value, message)

    @Slot(int, object)
    def _handle_faa_batch_lookup_result(self, revision, batch):
        FaaBatchController._handle_faa_batch_lookup_result(self, revision, batch)

    @Slot(int, str)
    def _handle_faa_batch_lookup_failure(self, revision, message):
        FaaBatchController._handle_faa_batch_lookup_failure(self, revision, message)

    @Slot()
    def _finish_faa_batch_lookup(self):
        FaaBatchController._finish_faa_batch_lookup(self)

    def __init__(self) -> None:
        super().__init__()
        settings_file = os.environ.get("RUNWAY_PATH_BUILDER_SETTINGS_FILE")
        self.settings = (
            QSettings(settings_file, QSettings.Format.IniFormat)
            if settings_file else QSettings("RunwayPathBuilder", "RunwayPathBuilder")
        )
        self.nav_store = NavDatabaseStore()
        self.eosid_route_store = EosidRouteStore()
        self.active_database: ImportedNavDatabase | None = None
        self._nav_parse_issue_prompted_paths: set[str] = set()
        self.last_generated_output_dir: Path | None = None
        self.manual_screening_result: (
            NearbyAirportHorizontalSearchResult
            | ManualRunwayPolarHorizontalBatchResult
            | ManualReferencePolarHorizontalBatchResult
            | FaaBatchResult
            | None
        ) = None
        self.manual_final_result: ManualFinalResult | None = None
        self.manual_faa_case: FaaCaseRecord | None = None
        self._init_faa_batch_state()
        self._manual_height_revision = 0
        self._aip_result_revision = 0
        self._faa_lookup_thread: QThread | None = None
        self._faa_lookup_worker: _FaaCaseLookupWorker | None = None
        self._nav_import_thread: QThread | None = None
        self._nav_import_worker: _NavImportWorker | None = None
        self._nav_import_progress: TaskProgressDialog | None = None
        self._aip_check_thread: QThread | None = None
        self._aip_check_worker: _AipCheckWorker | None = None
        self._aip_check_progress: TaskProgressDialog | None = None
        self._aip_check_job: dict | None = None
        self._manual_search_thread: QThread | None = None
        self._manual_search_worker: _ManualSearchWorker | None = None
        self._manual_search_progress: QProgressDialog | None = None
        self._manual_search_job: dict | None = None
        self._close_when_idle = False
        self.aip_loaded_airport_icao: str | None = None
        self.aip_nav_magnetic_variation: float | None = None
        self.aip_magnetic_variation: float | None = None

        self.setWindowTitle(f"RunwayPath Builder {__version__}")
        self.resize(1220, 820)
        self.setMinimumSize(1020, 740)

        self.ui = build_main_panels(self)
        self._bind_widget_aliases(self.ui)
        self.setCentralWidget(self.ui.central_widget)
        self.setStyleSheet(build_stylesheet())
        self.statusBar().showMessage("就绪")

        self._connect_signals()
        self._load_settings()
        self._update_protection_summary()
        self._refresh_database_list()
        self._load_airports_from_active_database(show_errors=False)
        self._update_manual_input_mode()
        self._update_aip_magnetic_variation_summary()
        self._refresh_eosid_routes()
        self._show_store_recovery_notices()

    def _bind_widget_aliases(self, ui: MainWindowPanels) -> None:
        self.database_combo = ui.nav_database.database_combo
        self.database_manage_combo = ui.nav_database.manage_database_combo
        self.database_status_label = ui.nav_database.status_label
        self.output_dir_edit = ui.output.output_dir_edit
        self.airport_combo = ui.path_area.airport_combo
        self.runway_table = ui.path_area.runway_table
        self.manual_input_mode_combo = ui.manual_obstacle.input_mode_combo
        self.manual_coordinate_box = ui.manual_obstacle.coordinate_box
        self.manual_coordinate_edit = ui.manual_obstacle.coordinate_edit
        self.manual_faa_box = ui.manual_obstacle.faa_box
        self.manual_faa_asn_edit = ui.manual_obstacle.faa_asn_edit
        self.manual_faa_summary_label = ui.manual_obstacle.faa_summary_label
        self.manual_polar_box = ui.manual_obstacle.polar_box
        self.manual_polar_airport_combo = ui.manual_obstacle.polar_airport_combo
        self.manual_polar_runway_combo = ui.manual_obstacle.polar_runway_combo
        self.manual_polar_bearing_edit = ui.manual_obstacle.polar_bearing_edit
        self.manual_polar_distance_edit = ui.manual_obstacle.polar_distance_edit
        self.manual_reference_polar_box = ui.manual_obstacle.reference_polar_box
        self.manual_reference_polar_airport_combo = ui.manual_obstacle.reference_polar_airport_combo
        self.manual_reference_polar_coordinate_edit = ui.manual_obstacle.reference_polar_coordinate_edit
        self.manual_reference_polar_magnetic_variation_edit = (
            ui.manual_obstacle.reference_polar_magnetic_variation_edit
        )
        self.manual_reference_polar_bearing_edit = ui.manual_obstacle.reference_polar_bearing_edit
        self.manual_reference_polar_distance_edit = ui.manual_obstacle.reference_polar_distance_edit
        self.eosid_summary_label = ui.manual_obstacle.eosid_summary_label
        self.eosid_airport_combo = ui.manual_obstacle.eosid_airport_combo
        self.eosid_runway_combo = ui.manual_obstacle.eosid_runway_combo
        self.eosid_name_edit = ui.manual_obstacle.eosid_name_edit
        self.eosid_file_edit = ui.manual_obstacle.eosid_file_edit
        self.eosid_table = ui.manual_obstacle.eosid_table
        self.manual_height_box = ui.manual_obstacle.height_box
        self.manual_elevation_edit = ui.manual_obstacle.elevation_edit
        self.manual_elevation_unit_combo = ui.manual_obstacle.elevation_unit_combo
        self.nearby_obstacle_table = ui.manual_obstacle.result_table
        self.obstacle_excel_path_edit = ui.aip_obstacle.excel_path_edit
        self.arp_coordinate_edit = ui.aip_obstacle.arp_coordinate_edit
        self.aip_airport_combo = ui.aip_obstacle.airport_combo
        self.aip_airport_label = ui.aip_obstacle.airport_label
        self.aip_magnetic_variation_summary_label = ui.aip_obstacle.magnetic_variation_summary_label
        self.aip_magnetic_variation_dialog = ui.aip_obstacle.magnetic_variation_dialog
        self.aip_magnetic_variation_spin = ui.aip_obstacle.magnetic_variation_spin
        self.aip_runway_table = ui.aip_obstacle.runway_table
        self.airport_obstacle_table = ui.aip_obstacle.result_table
        self.log_edit = ui.log.log_edit
        self.length_spin = ui.protection.length_spin
        self.initial_width_spin = ui.protection.initial_width_spin
        self.splay_spin = ui.protection.splay_spin
        self.max_width_spin = ui.protection.max_width_spin
        self.step_spin = ui.protection.step_spin
        self.climb_gradient_spin = ui.protection.climb_gradient_spin
        self.vertical_clearance_spin = ui.protection.vertical_clearance_spin

    def _connect_signals(self) -> None:
        self.ui.nav_database.manage_button.clicked.connect(self._open_nav_database_dialog)
        self.ui.nav_database.import_button.clicked.connect(self._import_nav_database)
        self.ui.nav_database.delete_button.clicked.connect(self._delete_current_nav_database)
        self.database_combo.currentIndexChanged.connect(self._handle_database_selected)
        self.database_manage_combo.currentIndexChanged.connect(self._handle_database_selected)

        self.ui.navigation.path_area_button.clicked.connect(lambda: self._show_screen(0))
        self.ui.navigation.manual_obstacle_button.clicked.connect(lambda: self._show_screen(1))
        self.ui.navigation.aip_obstacle_button.clicked.connect(lambda: self._show_screen(2))

        airport_line_edit = self.airport_combo.lineEdit()
        if airport_line_edit is not None:
            airport_line_edit.editingFinished.connect(self._commit_airport_change)
        self.airport_combo.activated.connect(lambda _index: self._commit_airport_change())
        self.ui.path_area.airport_list_button.clicked.connect(self.airport_combo.showPopup)
        self.ui.path_area.load_runways_button.clicked.connect(self._load_runways)
        self.ui.path_area.generate_single_button.clicked.connect(self._generate_selected_single_runway)
        self.ui.path_area.generate_combined_button.clicked.connect(self._generate_selected_combined_kml)

        self.output_dir_edit.editingFinished.connect(self._handle_output_dir_changed)
        self.ui.output.browse_output_button.clicked.connect(self._browse_output_dir)
        self.ui.output.open_output_button.clicked.connect(self._open_output_dir)
        self.ui.protection.open_button.clicked.connect(self._open_protection_settings)

        self.ui.manual_obstacle.screen_button.clicked.connect(self._screen_manual_obstacle)
        self.ui.manual_obstacle.final_check_button.clicked.connect(self._check_manual_obstacle)
        self.ui.manual_obstacle.select_all_result_button.clicked.connect(self._select_all_manual_results)
        self.ui.manual_obstacle.export_selected_button.clicked.connect(self._export_selected_manual_results)
        self.ui.manual_obstacle.export_all_button.clicked.connect(self._export_all_manual_results)
        self.manual_input_mode_combo.currentIndexChanged.connect(self._update_manual_input_mode)
        self.manual_coordinate_edit.textChanged.connect(self._reset_manual_obstacle_screening)
        self.manual_elevation_edit.textChanged.connect(self._invalidate_manual_height_result)
        self.manual_elevation_unit_combo.currentIndexChanged.connect(self._invalidate_manual_height_result)
        self.manual_faa_asn_edit.textChanged.connect(self._handle_manual_faa_asn_changed)
        self.ui.manual_obstacle.faa_lookup_button.clicked.connect(self._lookup_manual_faa_case)
        self._connect_faa_batch_signals()
        self.manual_polar_airport_combo.currentTextChanged.connect(self._handle_manual_polar_airport_changed)
        self.manual_polar_runway_combo.currentTextChanged.connect(self._reset_manual_obstacle_screening)
        self.manual_polar_bearing_edit.textChanged.connect(self._reset_manual_obstacle_screening)
        self.manual_polar_distance_edit.textChanged.connect(self._reset_manual_obstacle_screening)
        self.manual_reference_polar_airport_combo.currentTextChanged.connect(
            self._handle_manual_reference_polar_airport_changed
        )
        self.manual_reference_polar_coordinate_edit.textChanged.connect(self._reset_manual_obstacle_screening)
        self.manual_reference_polar_magnetic_variation_edit.textChanged.connect(self._reset_manual_obstacle_screening)
        self.manual_reference_polar_bearing_edit.textChanged.connect(self._reset_manual_obstacle_screening)
        self.manual_reference_polar_distance_edit.textChanged.connect(self._reset_manual_obstacle_screening)
        self.ui.manual_obstacle.eosid_manage_button.clicked.connect(self._open_eosid_route_dialog)
        self.ui.manual_obstacle.eosid_browse_button.clicked.connect(self._browse_eosid_kml)
        self.ui.manual_obstacle.eosid_import_button.clicked.connect(self._import_eosid_route)
        self.ui.manual_obstacle.eosid_delete_button.clicked.connect(self._delete_selected_eosid_route)
        self.eosid_airport_combo.currentTextChanged.connect(self._handle_eosid_airport_changed)
        self.obstacle_excel_path_edit.editingFinished.connect(self._save_settings)
        self.obstacle_excel_path_edit.textChanged.connect(self._invalidate_aip_result)
        self.arp_coordinate_edit.textChanged.connect(self._invalidate_aip_result)
        self.aip_airport_combo.currentTextChanged.connect(self._reset_aip_runways)
        self.aip_runway_table.inputs_changed.connect(self._invalidate_aip_result)
        self.ui.aip_obstacle.browse_excel_button.clicked.connect(self._browse_obstacle_excel)
        self.ui.aip_obstacle.airport_list_button.clicked.connect(self.aip_airport_combo.showPopup)
        self.ui.aip_obstacle.load_runways_button.clicked.connect(self._load_aip_runways)
        self.ui.aip_obstacle.magnetic_variation_button.clicked.connect(self._open_aip_magnetic_variation_settings)
        self.ui.aip_obstacle.check_button.clicked.connect(self._check_aip_obstacles)
        aip_airport_line_edit = self.aip_airport_combo.lineEdit()
        if aip_airport_line_edit is not None:
            aip_airport_line_edit.editingFinished.connect(self._commit_aip_airport_change)
        self.aip_airport_combo.activated.connect(lambda _index: self._commit_aip_airport_change())

    def _show_screen(self, index: int) -> None:
        self.ui.stack.setCurrentIndex(index)
        buttons = [
            self.ui.navigation.path_area_button,
            self.ui.navigation.manual_obstacle_button,
            self.ui.navigation.aip_obstacle_button,
        ]
        for button_index, button in enumerate(buttons):
            button.setChecked(button_index == index)

    def _open_nav_database_dialog(self) -> None:
        preferred_id = self.active_database.database_id if self.active_database is not None else None
        self._refresh_database_list(preferred_id)
        self.ui.nav_database.manage_dialog.exec()

    def _import_nav_database(self) -> None:
        if self._nav_import_thread is not None:
            self._show_error("导航数据库正在导入，请等待当前任务结束")
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "导入导航数据库",
            str(Path.cwd()),
            nav_database_file_filter(),
        )
        if not path:
            return
        thread = QThread(self)
        worker = _NavImportWorker(self.nav_store, Path(path))
        progress = TaskProgressDialog("准备导入导航数据库", "导入导航数据库", self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._update_nav_import_progress, Qt.ConnectionType.QueuedConnection)
        progress.canceled.connect(worker.cancel, Qt.ConnectionType.DirectConnection)
        worker.succeeded.connect(self._handle_nav_import_success, Qt.ConnectionType.QueuedConnection)
        worker.failed.connect(self._handle_nav_import_error, Qt.ConnectionType.QueuedConnection)
        worker.cancelled.connect(self._handle_nav_import_cancelled, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(self._finish_nav_import, Qt.ConnectionType.QueuedConnection)
        self._nav_import_thread = thread
        self._nav_import_worker = worker
        self._nav_import_progress = progress
        progress.show()
        thread.start()

    @Slot(int, str)
    def _update_nav_import_progress(self, value: int, text: str) -> None:
        if self._nav_import_progress is not None:
            self._nav_import_progress.setValue(value)
            self._nav_import_progress.setLabelText(text)

    @Slot(str)
    def _handle_nav_import_error(self, message: str) -> None:
        self._show_error(message)

    @Slot()
    def _handle_nav_import_cancelled(self) -> None:
        self.statusBar().showMessage("导航数据库导入已取消")

    @Slot(object)
    def _handle_nav_import_success(self, imported: ImportedNavDatabase) -> None:
        self._invalidate_navigation_results()
        self._refresh_database_list(imported.database_id)
        self._load_airports_from_active_database(show_errors=True)
        self._log(f"已导入或激活导航数据库: {imported.display_name}（{imported.airport_count} 个机场）")
        message = self.nav_store.last_import_message or f"已导入或激活导航数据库：{imported.display_name}"
        self._log(message)
        QMessageBox.information(self, "导入完成", message)

    @Slot()
    def _finish_nav_import(self) -> None:
        thread = self._nav_import_thread
        if thread is None:
            return
        if not thread.wait(0):
            QTimer.singleShot(10, self, self._finish_nav_import)
            return
        if self._nav_import_progress is not None:
            self._nav_import_progress.accept()
            self._nav_import_progress.deleteLater()
        self._nav_import_progress = None
        self._nav_import_worker = None
        self._nav_import_thread = None
        thread.deleteLater()
        self._finish_deferred_close_if_idle()

    def _delete_current_nav_database(self) -> None:
        database_id = self.database_manage_combo.currentData() or self.database_combo.currentData()
        if not database_id:
            self._show_error("请选择需要删除的导航数据库")
            return
        database_name = self.active_database.display_name if self.active_database is not None else "当前导航库"
        answer = QMessageBox.question(
            self,
            "删除导航数据库",
            f"确认从列表移除导航库：{database_name}？\n"
            "移除后不再参加检索。内部文件和恢复清单将保留，原始文件不变。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            deleted = self.nav_store.delete_database(str(database_id))
            self._invalidate_navigation_results()
            self._refresh_database_list()
            if self.active_database is None:
                self._clear_database_dependent_state()
            else:
                self._load_airports_from_active_database(show_errors=True)
            self._log(f"已移除导航数据库: {deleted.display_name}；{self.nav_store.last_delete_message}")
            self.statusBar().showMessage("导航数据库已移除，恢复信息见日志")
        except Exception as exc:
            self._show_error(str(exc))

    def _refresh_database_list(self, preferred_id: str | None = None) -> None:
        databases = self.nav_store.list_databases()
        # A missing active file must remain selected; silently promoting a
        # fallback here would change the meaning of subsequent screening.
        active = next((database for database in databases if database.active), None)
        preferred_id = preferred_id or (active.database_id if active else None)

        self.database_combo.blockSignals(True)
        try:
            self.database_combo.clear()
            for database in databases:
                self.database_combo.addItem(
                    f"{database.display_name} ({database.airport_count} 机场)",
                    database.database_id,
                )
            if preferred_id:
                index = self.database_combo.findData(preferred_id)
                if index >= 0:
                    self.database_combo.setCurrentIndex(index)
            elif databases:
                self.database_combo.setCurrentIndex(0)
        finally:
            self.database_combo.blockSignals(False)

        if databases:
            current_id = self.database_combo.currentData()
            if current_id:
                if active is not None and current_id == active.database_id:
                    self.active_database = active
                else:
                    try:
                        self.active_database = self.nav_store.set_active(str(current_id))
                    except Exception:
                        self.active_database = active
        else:
            self.active_database = None
        self._refresh_manage_database_combo(preferred_id)
        self._update_database_status()

    def _refresh_manage_database_combo(self, preferred_id: str | None = None) -> None:
        current_id = preferred_id or self.database_combo.currentData()
        self.database_manage_combo.blockSignals(True)
        try:
            self.database_manage_combo.clear()
            for index in range(self.database_combo.count()):
                self.database_manage_combo.addItem(
                    self.database_combo.itemText(index),
                    self.database_combo.itemData(index),
                )
            if current_id:
                index = self.database_manage_combo.findData(current_id)
                if index >= 0:
                    self.database_manage_combo.setCurrentIndex(index)
        finally:
            self.database_manage_combo.blockSignals(False)

    def _sync_database_combo_selection(self, database_id: str) -> None:
        for combo in (self.database_combo, self.database_manage_combo):
            index = combo.findData(database_id)
            if index < 0 or index == combo.currentIndex():
                continue
            combo.blockSignals(True)
            try:
                combo.setCurrentIndex(index)
            finally:
                combo.blockSignals(False)

    def _handle_database_selected(self) -> None:
        sender = self.sender()
        database_id = (
            sender.currentData()
            if hasattr(sender, "currentData")
            else self.database_combo.currentData()
        )
        if not database_id:
            return
        try:
            self.active_database = self.nav_store.set_active(str(database_id))
            self._invalidate_navigation_results()
            self._sync_database_combo_selection(str(database_id))
            self._update_database_status()
            self._load_airports_from_active_database(show_errors=True)
            self._log(f"已切换导航数据库: {self.active_database.display_name}")
        except Exception as exc:
            self._show_error(str(exc))

    def _update_database_status(self) -> None:
        if self.active_database is None:
            self.database_status_label.setText("当前导航库：未导入")
            self.database_status_label.setToolTip("")
            self.ui.nav_database.delete_button.setEnabled(False)
            return
        self.ui.nav_database.delete_button.setEnabled(True)
        self.database_status_label.setText(
            f"当前导航库：{self.active_database.display_name}\n"
            + (
                f"机场数量：{self.active_database.airport_count}"
                if self.active_database.path.is_file()
                else "内部文件缺失，请重新导入或手动切换导航库"
            )
        )
        self.database_status_label.setToolTip(f"内部路径：{self.active_database.path}")

    def _active_nav_db_path(self) -> Path:
        if self.active_database is None:
            raise ValueError("请先导入导航数据库")
        if not self.active_database.path.exists():
            raise FileNotFoundError(f"内部导航数据库文件不存在: {self.active_database.path}")
        return self.active_database.path

    def _nearby_search_databases(self) -> list[NearbySearchDatabase]:
        """Return the active navigation database first, then local fallbacks."""
        active = self.active_database
        if active is None:
            raise ValueError("请先导入导航数据库")
        ordered = [active]
        ordered.extend(
            database
            for database in self.nav_store.list_databases()
            if database.database_id != active.database_id
        )
        return [
            NearbySearchDatabase(
                path=database.path,
                display_name=database.display_name,
                database_id=database.database_id,
            )
            for database in ordered
        ]

    def _nearby_search_databases_for_result(
        self,
        result: NearbyAirportHorizontalSearchResult | None,
    ) -> list[NearbySearchDatabase]:
        databases = self._nearby_search_databases()
        if result is None or not result.searched_database_ids:
            return databases[:1]
        wanted = set(result.searched_database_ids)
        selected = [database for database in databases if database.database_id in wanted]
        return selected or databases[:1]

    def _log_nav_parse_issues(self, parser) -> None:
        parse_issues = getattr(parser, "parse_issues", None)
        if not callable(parse_issues):
            return
        issues = parse_issues()
        if not issues:
            return
        self._log_nav_parse_issue_details(issues)
        issue_key = self._nav_parse_issue_key(parser)
        if issue_key in self._nav_parse_issue_prompted_paths:
            return
        self._nav_parse_issue_prompted_paths.add(issue_key)
        self._show_nav_parse_issue_prompt(issues, parser)

    def _log_nav_parse_issue_details(self, issues) -> None:
        preview = "；".join(
            f"{issue.table} 第 {issue.line_number} 行：{issue.message}"
            for issue in issues[:3]
        )
        suffix = f"；另有 {len(issues) - 3} 条" if len(issues) > 3 else ""
        affected_airports = sorted({issue.airport_icao for issue in issues if getattr(issue, "airport_icao", "")})
        affected_runways = sorted(
            {
                f"{issue.airport_icao or '?'} RWY{issue.runway_id}"
                for issue in issues
                if getattr(issue, "runway_id", "")
            }
        )
        context = ""
        if affected_airports:
            context += f"；受影响机场: {', '.join(affected_airports)}"
        if affected_runways:
            context += f"；受影响跑道: {', '.join(affected_runways)}"
        self._log(f"导航库有 {len(issues)} 条记录未导入成功：{preview}{suffix}{context}")

    def _nav_parse_issue_key(self, parser) -> str:
        source_path = self._nav_parse_issue_source_path(parser)
        if source_path is None:
            return ""
        try:
            return str(Path(source_path).resolve())
        except OSError:
            return str(source_path)

    def _nav_parse_issue_source_path(self, parser) -> Path | None:
        parser_path = getattr(parser, "csv_path", None)
        if parser_path is not None:
            return Path(parser_path)
        if self.active_database is not None:
            return self.active_database.path
        return None

    def _show_nav_parse_issue_prompt(self, issues, parser) -> None:
        message_box = QMessageBox(self)
        message_box.setIcon(QMessageBox.Icon.Warning)
        message_box.setWindowTitle("导航库部分记录未导入")
        affected = sorted(
            {
                f"{issue.airport_icao or '?'} RWY{issue.runway_id}"
                for issue in issues
                if getattr(issue, "runway_id", "")
            }
        )
        affected_text = f"\n受影响跑道：{', '.join(affected)}" if affected else ""
        message_box.setText(f"导航库有 {len(issues)} 条记录未导入成功。{affected_text}")
        message_box.setInformativeText("已成功解析的记录仍可继续使用。")
        export_button = message_box.addButton("导出报告摘要", QMessageBox.ButtonRole.ActionRole)
        message_box.addButton("知道了", QMessageBox.ButtonRole.AcceptRole)
        message_box.exec()
        if message_box.clickedButton() is export_button:
            try:
                self._export_nav_parse_issue_summary(issues, parser)
            except Exception as exc:
                self._show_error(str(exc))

    def _export_nav_parse_issue_summary(self, issues, parser) -> None:
        source_path = self._nav_parse_issue_source_path(parser)
        default_dir = self._default_nav_parse_issue_export_dir()
        default_path = default_dir / "csv_nav_parse_issue_summary.xlsx"
        path_text, _ = QFileDialog.getSaveFileName(
            self,
            "导出 CSV 未导入记录摘要",
            str(default_path),
            "Excel Workbook (*.xlsx);;All Files (*)",
        )
        if not path_text:
            return
        output_path = Path(path_text)
        if output_path.suffix.lower() != ".xlsx":
            output_path = output_path.with_suffix(".xlsx")
        display_name = self.active_database.display_name if self.active_database is not None else ""
        export_csv_nav_parse_issue_summary_xlsx(
            issues,
            output_path,
            source_path=source_path,
            display_name=display_name,
        )
        self._log(f"CSV 未导入记录摘要: {output_path}")
        QMessageBox.information(self, "导出完成", f"CSV 未导入记录摘要已导出：{output_path}")

    def _default_nav_parse_issue_export_dir(self) -> Path:
        try:
            return self._output_dir()
        except Exception:
            return Path.cwd() / "output"

    def _load_airports_from_active_database(self, show_errors: bool) -> None:
        if QApplication.closingDown() or self.active_database is None:
            return
        self.runway_table.reset_rows()
        try:
            current_airport = self.airport_combo.currentText().strip().upper()
            with create_nav_parser(self._active_nav_db_path()) as parser:
                airport_icaos = parser.list_airport_icaos()
                self._log_nav_parse_issues(parser)
            self._set_airport_options(airport_icaos, current_airport)
            self._log(f"读取到 {len(airport_icaos)} 个机场 ICAO")
            self.statusBar().showMessage("机场列表读取完成")
        except Exception as exc:
            if show_errors:
                self._show_error(str(exc))
            else:
                self.statusBar().showMessage("机场列表未读取")

    def _clear_database_dependent_state(self) -> None:
        combos = (
            self.airport_combo,
            self.manual_polar_airport_combo,
            self.manual_reference_polar_airport_combo,
            self.eosid_airport_combo,
            self.aip_airport_combo,
        )
        for combo in combos:
            combo.blockSignals(True)
        try:
            for combo in combos:
                combo.clear()
                combo.setEditText("")
            self.manual_polar_runway_combo.clear()
            self.eosid_runway_combo.clear()
        finally:
            for combo in combos:
                combo.blockSignals(False)
        self.runway_table.reset_rows()
        self._reset_aip_runways()
        self._reset_manual_obstacle_screening()
        self.statusBar().showMessage("当前没有已导入的导航数据库，请在导航库管理中手动导入")

    def _set_airport_options(self, airport_icaos: list[str], preferred_airport: str) -> None:
        self.airport_combo.blockSignals(True)
        self.manual_polar_airport_combo.blockSignals(True)
        self.manual_reference_polar_airport_combo.blockSignals(True)
        self.eosid_airport_combo.blockSignals(True)
        self.aip_airport_combo.blockSignals(True)
        try:
            self.airport_combo.clear()
            self.airport_combo.addItems(airport_icaos)
            self.manual_polar_airport_combo.clear()
            self.manual_polar_airport_combo.addItems(airport_icaos)
            current_reference_airport = self.manual_reference_polar_airport_combo.currentText().strip().upper()
            self.manual_reference_polar_airport_combo.clear()
            self.manual_reference_polar_airport_combo.addItems(airport_icaos)
            current_eosid_airport = self.eosid_airport_combo.currentText().strip().upper()
            self.eosid_airport_combo.clear()
            self.eosid_airport_combo.addItems(airport_icaos)
            current_aip_airport = self.aip_airport_combo.currentText().strip().upper()
            self.aip_airport_combo.clear()
            self.aip_airport_combo.addItems(airport_icaos)
            if preferred_airport and preferred_airport in airport_icaos:
                self.airport_combo.setCurrentText(preferred_airport)
                self.manual_polar_airport_combo.setCurrentText(preferred_airport)
                self.manual_reference_polar_airport_combo.setCurrentText(preferred_airport)
                self.eosid_airport_combo.setCurrentText(preferred_airport)
            elif airport_icaos:
                self.airport_combo.setCurrentIndex(0)
                self.manual_polar_airport_combo.setCurrentIndex(0)
                self.manual_reference_polar_airport_combo.setCurrentIndex(0)
                self.eosid_airport_combo.setCurrentIndex(0)
            else:
                self.airport_combo.setEditText(preferred_airport)
                self.manual_polar_airport_combo.setEditText(preferred_airport)
                self.manual_reference_polar_airport_combo.setEditText(preferred_airport)
                self.eosid_airport_combo.setEditText(preferred_airport)
            if current_reference_airport:
                self.manual_reference_polar_airport_combo.setEditText(current_reference_airport)
            if current_eosid_airport:
                self.eosid_airport_combo.setEditText(current_eosid_airport)
            if current_aip_airport:
                self.aip_airport_combo.setEditText(current_aip_airport)
            elif preferred_airport and preferred_airport in airport_icaos:
                self.aip_airport_combo.setCurrentText(preferred_airport)
            elif airport_icaos:
                self.aip_airport_combo.setCurrentIndex(0)
        finally:
            self.airport_combo.blockSignals(False)
            self.manual_polar_airport_combo.blockSignals(False)
            self.manual_reference_polar_airport_combo.blockSignals(False)
            self.eosid_airport_combo.blockSignals(False)
            self.aip_airport_combo.blockSignals(False)
        self._load_manual_polar_runways(show_errors=False)
        self._fill_manual_reference_polar_magnetic_variation(show_errors=False)
        self._load_eosid_runways(show_errors=False)
        self._save_settings()

    def _reset_aip_runways(self) -> None:
        self._invalidate_aip_result()
        self.aip_loaded_airport_icao = None
        self.aip_nav_magnetic_variation = None
        self.aip_magnetic_variation = None
        self.aip_magnetic_variation_spin.setValue(0.0)
        self.aip_runway_table.reset_rows()
        self.aip_airport_label.setText("机场：未读取")
        self._update_aip_magnetic_variation_summary()

    @Slot()
    def _invalidate_aip_result(self) -> None:
        had_result = self.airport_obstacle_table.rowCount() > 0
        self._aip_result_revision += 1
        self.airport_obstacle_table.setRowCount(0)
        if self._aip_check_worker is not None:
            self._aip_check_worker.cancel()
        if had_result or self._aip_check_worker is not None:
            self.statusBar().showMessage("AIP 条件已变更，请重新校核")

    def _invalidate_navigation_results(self) -> None:
        """A replacement can keep its database id while changing its data."""
        self._reset_manual_obstacle_screening()
        self.runway_table.reset_rows()
        self._reset_aip_runways()
        self.last_generated_output_dir = None

    def _browse_output_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择输出目录", str(Path.cwd() / "output"))
        if path:
            self.output_dir_edit.setText(path)
            self._handle_output_dir_changed()

    def _browse_obstacle_excel(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择障碍物 Excel 文件",
            str(Path.cwd()),
            "Excel Workbook (*.xlsx);;All Files (*)",
        )
        if path:
            self._invalidate_aip_result()
            self.obstacle_excel_path_edit.setText(path)
            self._save_settings()

    def _load_runways(self) -> None:
        try:
            db_path = self._active_nav_db_path()
            airport_icao = self._airport_icao()
            self._save_settings()
            self.runway_table.blockSignals(True)
            self.runway_table.setRowCount(0)
            with create_nav_parser(db_path) as parser:
                airport = parser.get_airport(airport_icao)
                self.runway_table.set_magnetic_variation(airport.magnetic_variation)
                runways = parser.get_runways(airport_icao)
                self._log_nav_parse_issues(parser)
                for runway in runways:
                    try:
                        context = parser.get_departure_runway_context(airport_icao, runway.runway_id)
                        der_runway = corrected_der_runway_for_context(context)
                        self.runway_table.append_runway_row(
                            runway_id=context.departure_runway.runway_id,
                            der_runway_id=context.der_runway.runway_id,
                            runway_true_bearing=context.departure_runway.bearing,
                            start_lat=der_runway.latitude,
                            start_lon=der_runway.longitude,
                            status="可生成",
                        )
                    except (LookupError, ValueError) as exc:
                        self.runway_table.append_runway_row(
                            runway_id=runway.runway_id,
                            der_runway_id="",
                            runway_true_bearing=runway.bearing,
                            start_lat=runway.latitude,
                            start_lon=runway.longitude,
                            status=str(exc),
                        )
            self._log(f"{airport_icao}: 读取到 {len(runways)} 条跑道")
            self.statusBar().showMessage("跑道读取完成")
        except Exception as exc:
            self._show_error(str(exc))
        finally:
            self.runway_table.blockSignals(False)

    def _generate_selected_single_runway(self) -> None:
        try:
            selected = self._selected_runway_ids()
            if len(selected) != 1:
                raise ValueError("生成单跑道 KML 时只能勾选一条跑道")
            self._generate_path_area_kml(selected, include_individual=True, include_combined=False)
        except InterruptedError:
            self.statusBar().showMessage("已取消 KML 生成")
        except Exception as exc:
            self._show_error(str(exc))

    def _generate_selected_combined_kml(self) -> None:
        try:
            selected = self._selected_runway_ids()
            self._generate_path_area_kml(selected, include_individual=False, include_combined=True)
        except InterruptedError:
            self.statusBar().showMessage("已取消 KML 生成")
        except Exception as exc:
            self._show_error(str(exc))

    def _generate_path_area_kml(
        self,
        runway_ids: list[str],
        *,
        include_individual: bool,
        include_combined: bool,
    ) -> None:
        result = generate_selected_runway_path_areas(
            self._active_nav_db_path(),
            self._airport_icao(),
            runway_ids,
            self._output_dir(),
            self._parameters(),
            include_individual=include_individual,
            include_combined=include_combined,
            offset_magnetic_bearings=self.runway_table.offset_magnetic_bearings(),
            clearway_lengths_m=self.runway_table.clearway_lengths_m(),
            confirm_callback=self._confirm_group_overwrite,
        )
        self.last_generated_output_dir = result.output_dir
        for item in result.generated:
            if item.output_path is not None:
                self._log(f"生成 RWY{item.runway_id}: {item.output_path}")
            else:
                self._log(f"加入合一 KML RWY{item.runway_id}")
        for item in result.skipped:
            self._log(f"跳过 RWY{item.runway_id}: {item.error}")
        if result.combined_output_path:
            self._log(f"合一 KML: {result.combined_output_path}")
        self._log(f"实际输出目录: {result.output_dir}")
        self.statusBar().showMessage("KML 生成完成")
        QMessageBox.information(self, "生成完成", f"成功处理 {len(result.generated)} 条跑道")

    def _screen_manual_obstacle(self) -> None:
        try:
            if self._manual_search_thread is not None or self._faa_lookup_thread is not None:
                raise ValueError("手工障碍物检索正在运行")
            job = self._manual_screening_job()
            if job["mode"] != "faa_batch":
                self.manual_final_result = None
                self.manual_screening_result = None
            self._set_manual_result_export_controls(False)
            self.manual_height_box.setVisible(False)
            self.ui.manual_obstacle.final_check_button.setEnabled(False)
            self._start_manual_search(job)
        except Exception as exc:
            self._show_error(str(exc))

    def _manual_screening_job(self) -> dict:
        mode = self._manual_input_mode()
        common = {
            "operation": "screen",
            "mode": mode,
            "parameters": self._parameters(),
            "eosid_routes": tuple(self._stored_eosid_routes()),
        }
        if mode == "faa_asn":
            if self.manual_faa_batch is not None:
                if not any(item.record is not None for item in self.manual_faa_batch.items):
                    raise ValueError("没有成功查询的编号，请先重试查询")
                return {
                    **common, "mode": "faa_batch", "batch": self.manual_faa_batch,
                    "databases": tuple(self._nearby_search_databases()),
                }
            record = self._manual_faa_case_record()
            return {
                **common,
                "databases": tuple(self._nearby_search_databases()),
                "latitude": record.latitude,
                "longitude": record.longitude,
                "original_input": record.asn,
                "faa_case": record,
            }
        if mode == "coordinate":
            pair = parse_coordinate_pair(self.manual_coordinate_edit.text(), "障碍物坐标")
            return {
                **common,
                "databases": tuple(self._nearby_search_databases()),
                "latitude": pair.latitude,
                "longitude": pair.longitude,
                "original_input": pair.original_input,
            }
        if mode == "runway_polar":
            return {
                **common,
                "databases": tuple(self._nearby_search_databases()),
                "airport_icao": self._manual_polar_airport_icao(),
                "runway_id": self._manual_polar_runway_id(),
                "entries": tuple(
                    parse_manual_runway_polar_columns(
                        self.manual_polar_bearing_edit.toPlainText(),
                        self.manual_polar_distance_edit.toPlainText(),
                    )
                ),
            }
        return {
            **common,
            "db_path": self._active_nav_db_path(),
            "airport_icao": self._manual_reference_polar_airport_icao(),
            "reference": parse_arp_reference_line(self.manual_reference_polar_coordinate_edit.text()),
            "entries": tuple(
                parse_manual_runway_polar_columns(
                    self.manual_reference_polar_bearing_edit.toPlainText(),
                    self.manual_reference_polar_distance_edit.toPlainText(),
                )
            ),
            "magnetic_variation": self._manual_reference_polar_magnetic_variation(),
        }

    def _manual_final_job(self, elevation_ft: float) -> dict:
        screening = self.manual_screening_result
        assert screening is not None
        common = {
            "operation": "final",
            "parameters": self._parameters(),
            "eosid_routes": tuple(self._stored_eosid_routes()),
            "elevation_ft": elevation_ft,
            "screening_result": screening,
        }
        if isinstance(screening, ManualRunwayPolarHorizontalBatchResult):
            return {**common, "mode": "runway_polar", "databases": tuple(self._nearby_search_databases())}
        if isinstance(screening, ManualReferencePolarHorizontalBatchResult):
            return {**common, "mode": "reference_polar", "db_path": self._active_nav_db_path()}
        point = screening.point
        return {
            **common,
            "mode": "faa_asn" if point.faa_case is not None else "coordinate",
            "databases": tuple(self._nearby_search_databases_for_result(screening)),
            "latitude": point.latitude,
            "longitude": point.longitude,
            "original_input": point.original_input,
            "faa_case": point.faa_case,
        }

    def _start_manual_search(self, job: dict) -> None:
        job = {**job, "revision": self._manual_result_revision}
        if job["operation"] == "final" and job["mode"] != "faa_batch":
            job["height_revision"] = self._manual_height_revision
        thread = QThread(self)
        worker = _ManualSearchWorker(job)
        title = "初筛保护区" if job["operation"] == "screen" else "障碍物高度校核"
        if job["mode"] == "faa_batch":
            progress = FaaBatchProgressDialog("准备手工障碍物检索", title, self)
        else:
            progress = QProgressDialog("准备手工障碍物检索", "取消", 0, 100, self)
            progress.setWindowTitle(title)
            progress.setWindowModality(Qt.WindowModality.WindowModal)
            progress.setAutoClose(False)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._update_manual_search_progress, Qt.ConnectionType.QueuedConnection)
        progress.canceled.connect(worker.cancel, Qt.ConnectionType.DirectConnection)
        worker.succeeded.connect(self._handle_manual_search_success, Qt.ConnectionType.QueuedConnection)
        worker.failed.connect(self._handle_manual_search_error, Qt.ConnectionType.QueuedConnection)
        worker.cancelled.connect(self._handle_manual_search_cancelled, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(self._finish_manual_search, Qt.ConnectionType.QueuedConnection)
        self._manual_search_thread = thread
        self._manual_search_worker = worker
        self._manual_search_progress = progress
        self._manual_search_job = job
        self.ui.manual_obstacle.screen_button.setEnabled(False)
        self.ui.manual_obstacle.final_check_button.setEnabled(False)
        self.ui.manual_obstacle.faa_lookup_button.setEnabled(False)
        self.manual_input_mode_combo.setEnabled(False)
        self._refresh_faa_batch_panel()
        progress.show()
        thread.start()

    @Slot(int, str)
    def _update_manual_search_progress(self, value: int, text: str) -> None:
        if self._manual_search_progress is not None:
            self._manual_search_progress.setValue(value)
            self._manual_search_progress.setLabelText(text)

    @Slot()
    def _finish_manual_search(self) -> None:
        thread = self._manual_search_thread
        if thread is None:
            return
        if not thread.wait(0):
            QTimer.singleShot(10, self, self._finish_manual_search)
            return
        if self._manual_search_progress is not None:
            if isinstance(self._manual_search_progress, FaaBatchProgressDialog):
                self._manual_search_progress.accept()
            else:
                self._manual_search_progress.close()
            self._manual_search_progress.deleteLater()
        self._manual_search_progress = None
        self._manual_search_worker = None
        self._manual_search_thread = None
        self._manual_search_job = None
        self.ui.manual_obstacle.screen_button.setEnabled(True)
        self.ui.manual_obstacle.final_check_button.setEnabled(
            self.manual_screening_result is not None and self.manual_screening_result.has_matches
        )
        self._set_faa_lookup_busy(self._faa_lookup_thread is not None)
        self._refresh_faa_batch_panel()
        thread.deleteLater()
        self._finish_deferred_close_if_idle()

    @Slot()
    def _handle_manual_search_cancelled(self) -> None:
        job = self._manual_search_job
        if not self._manual_search_job_is_current():
            return
        if job["operation"] == "screen":
            self.statusBar().showMessage("手工障碍物初筛已取消，未更新结果")
        else:
            self.statusBar().showMessage("手工障碍物高度校核已取消，保留初筛结果")

    @Slot(object)
    def _handle_manual_search_success(self, result) -> None:
        job = self._manual_search_job
        if not self._manual_search_job_is_current():
            return
        if job["operation"] == "screen":
            self._present_manual_screening_result(job["mode"], result)
        else:
            self._present_manual_final_result(job["mode"], result)

    @Slot(str)
    def _handle_manual_search_error(self, message: str) -> None:
        if self._manual_search_job_is_current():
            self._show_error(message)

    def _manual_search_job_is_current(self) -> bool:
        job = self._manual_search_job
        return bool(
            job is not None
            and job.get("revision") == self._manual_result_revision
            and (
                "height_revision" not in job
                or job["height_revision"] == self._manual_height_revision
            )
        )

    def _present_manual_screening_result(self, mode: str, result) -> None:
        if isinstance(result, FaaBatchResult):
            self._present_faa_batch_screening(result)
            return
        self.manual_screening_result = result
        if isinstance(result, ManualRunwayPolarHorizontalBatchResult):
            self.nearby_obstacle_table.show_runway_polar_horizontal_result(result)
            self._log(
                f"跑道入口磁方位距离初筛：反算点 {len(result.point_results)} 个，"
                f"候选机场 {len(result.candidate_airport_icaos)} 个，水平命中航径区 {result.total_match_count} 个"
            )
            for point in result.points:
                self._log(f"{point.original_input} -> WGS84 {point.latitude:.8f}, {point.longitude:.8f} (TRUE {point.true_bearing_deg:.3f} deg)")
            for item in result.point_results:
                self._log_nearby_search_warnings(item.search_result)
        elif isinstance(result, ManualReferencePolarHorizontalBatchResult):
            self.nearby_obstacle_table.show_reference_polar_horizontal_result(result)
            self._log(
                f"基准点磁方位距离初筛：机场 {result.source_airport_icao}，反算点 {len(result.point_results)} 个，"
                f"水平命中航径区 {result.total_match_count} 个，采用磁差 {result.magnetic_variation_deg:.3f}°"
            )
            for point in result.points:
                self._log(f"{point.original_input} -> WGS84 {point.latitude:.8f}, {point.longitude:.8f} (TRUE {point.true_bearing_deg:.3f} deg)")
            for item in result.point_results:
                self._log_nearby_search_warnings(item.search_result)
        else:
            self.nearby_obstacle_table.show_horizontal_nearby_result(result)
            if mode == "faa_asn":
                self._log(f"FAA ASN {result.point.original_input} 初筛：候选机场 {len(result.candidate_airport_icaos)} 个，水平命中航径区 {len(result.matches)} 个")
            else:
                self._log(f"手工坐标初筛：候选机场 {len(result.candidate_airport_icaos)} 个，水平命中航径区 {len(result.matches)} 个")
            self._log_nearby_search_warnings(result)
        self.manual_height_box.setVisible(result.has_matches)
        self.ui.manual_obstacle.final_check_button.setEnabled(result.has_matches)
        self._show_manual_screening_status(mode, result)

    def _show_manual_screening_status(self, mode: str, result) -> None:
        incomplete = _manual_search_incomplete_status(result)
        if incomplete:
            message = incomplete
            if result.has_matches:
                message += "；可继续计算已命中项"
        elif result.has_matches:
            message = (
                "初筛命中，请确认 FAA 总高后计算最终结果"
                if mode == "faa_asn"
                else "初筛命中，请输入高度后计算最终结果"
            )
        else:
            message = "初筛完成，未找到保护区命中"
        self.statusBar().showMessage(message)

    def _present_manual_final_result(self, mode: str, result) -> None:
        if isinstance(result, FaaBatchResult):
            self._present_faa_batch_final(result)
            return
        self.manual_final_result = result
        self._set_manual_result_export_controls(manual_final_result_row_count(result) > 0)
        if isinstance(result, ManualRunwayPolarFtBatchResult):
            self.nearby_obstacle_table.show_runway_polar_ft_result(result)
            self._log(f"跑道入口磁方位距离最终校核：反算点 {len(result.point_results)} 个，候选机场 {len(result.candidate_airport_icaos)} 个，命中航径区 {len(result.matches)} 个")
            if result.has_manual_reviews:
                self._log(f"垂直剖面需人工复核 {len(result.manual_reviews)} 条")
            for item in result.point_results:
                self._log_nearby_search_warnings(item.search_result)
        elif isinstance(result, ManualReferencePolarFtBatchResult):
            self.nearby_obstacle_table.show_reference_polar_ft_result(result)
            self._log(f"基准点磁方位距离最终校核：机场 {result.source_airport_icao}，反算点 {len(result.point_results)} 个，命中航径区 {len(result.matches)} 个，采用磁差 {result.magnetic_variation_deg:.3f}°")
            if result.has_manual_reviews:
                self._log(f"垂直剖面需人工复核 {len(result.manual_reviews)} 条")
            for item in result.point_results:
                self._log_nearby_search_warnings(item.search_result)
        else:
            self.nearby_obstacle_table.show_manual_ft_nearby_result(result)
            if mode == "faa_asn":
                self._log(f"FAA ASN {result.obstacle.original_input} 最终校核：采用 {result.obstacle.elevation_ft:g} ft，命中航径区 {len(result.matches)} 个")
            else:
                self._log(f"障碍物手动筛选最终校核：候选机场 {len(result.candidate_airport_icaos)} 个，命中航径区 {len(result.matches)} 个，检索半径 {result.candidate_radius_m:.0f} m")
            if result.has_manual_reviews:
                self._log(f"垂直剖面需人工复核 {len(result.manual_reviews)} 条")
            self._log_nearby_search_warnings(result)
        incomplete = _manual_search_incomplete_status(result)
        self.statusBar().showMessage(
            f"高度校核完成，可选择并导出结果；{incomplete}"
            if incomplete else "障碍物手动筛选高度校核完成，可选择并导出结果"
        )

    def _screen_manual_faa_obstacle(self) -> None:
        record = self._manual_faa_case_record()
        result = locate_manual_point_nearby_databases(
            self._nearby_search_databases(),
            record.latitude,
            record.longitude,
            self._parameters(),
            original_input=record.asn,
            faa_case=record,
            eosid_routes=self._stored_eosid_routes(),
        )
        self.manual_screening_result = result
        self.nearby_obstacle_table.show_horizontal_nearby_result(result)
        self.manual_height_box.setVisible(result.has_matches)
        self.ui.manual_obstacle.final_check_button.setEnabled(result.has_matches)
        self._log(
            f"FAA ASN {record.asn} 初筛：候选机场 {len(result.candidate_airport_icaos)} 个，"
            f"水平命中航径区 {len(result.matches)} 个"
        )
        self._log_nearby_search_warnings(result)
        self.statusBar().showMessage(
            "初筛命中，请确认 FAA 总高后计算最终结果"
            if result.has_matches
            else "初筛完成，未找到保护区命中"
        )

    def _screen_manual_coordinate_obstacle(self) -> None:
        pair = parse_coordinate_pair(self.manual_coordinate_edit.text(), "障碍物坐标")
        result = locate_manual_point_nearby_databases(
            self._nearby_search_databases(),
            pair.latitude,
            pair.longitude,
            self._parameters(),
            original_input=pair.original_input,
            eosid_routes=self._stored_eosid_routes(),
        )
        self.manual_screening_result = result
        self.nearby_obstacle_table.show_horizontal_nearby_result(result)
        self.manual_height_box.setVisible(result.has_matches)
        self.ui.manual_obstacle.final_check_button.setEnabled(result.has_matches)
        self._log(
            f"手工坐标初筛：候选机场 {len(result.candidate_airport_icaos)} 个，"
            f"水平命中航径区 {len(result.matches)} 个"
        )
        self._log_nearby_search_warnings(result)
        if result.has_matches:
            self.statusBar().showMessage("初筛命中，请输入高度后计算最终结果")
        else:
            self.statusBar().showMessage("初筛完成，未找到保护区命中")

    def _screen_manual_runway_polar_obstacle(self) -> None:
        entries = parse_manual_runway_polar_columns(
            self.manual_polar_bearing_edit.toPlainText(),
            self.manual_polar_distance_edit.toPlainText(),
        )
        result = locate_manual_runway_polar_points_nearby_databases(
            self._nearby_search_databases(),
            self._manual_polar_airport_icao(),
            self._manual_polar_runway_id(),
            entries,
            self._parameters(),
            eosid_routes=self._stored_eosid_routes(),
        )
        self.manual_screening_result = result
        self.nearby_obstacle_table.show_runway_polar_horizontal_result(result)
        self.manual_height_box.setVisible(result.has_matches)
        self.ui.manual_obstacle.final_check_button.setEnabled(result.has_matches)
        self._log(
            f"跑道入口磁方位距离初筛：反算点 {len(result.point_results)} 个，"
            f"候选机场 {len(result.candidate_airport_icaos)} 个，水平命中航径区 {result.total_match_count} 个"
        )
        for point in result.points:
            self._log(
                f"{point.original_input} -> WGS84 {point.latitude:.8f}, {point.longitude:.8f} "
                f"(TRUE {point.true_bearing_deg:.3f} deg)"
            )
        for item in result.point_results:
            self._log_nearby_search_warnings(item.search_result)
        if result.has_matches:
            self.statusBar().showMessage("初筛命中，请输入高度后计算最终结果")
        else:
            self.statusBar().showMessage("初筛完成，未找到保护区命中")

    def _screen_manual_reference_polar_obstacle(self) -> None:
        entries = parse_manual_runway_polar_columns(
            self.manual_reference_polar_bearing_edit.toPlainText(),
            self.manual_reference_polar_distance_edit.toPlainText(),
        )
        reference = parse_arp_reference_line(self.manual_reference_polar_coordinate_edit.text())
        airport_icao = self._manual_reference_polar_airport_icao()
        magnetic_variation = self._manual_reference_polar_magnetic_variation()
        result = locate_manual_reference_polar_points_for_airport(
            self._active_nav_db_path(),
            airport_icao,
            reference,
            entries,
            magnetic_variation,
            self._parameters(),
            eosid_routes=self._stored_eosid_routes(),
        )
        self.manual_screening_result = result
        self.nearby_obstacle_table.show_reference_polar_horizontal_result(result)
        self.manual_height_box.setVisible(result.has_matches)
        self.ui.manual_obstacle.final_check_button.setEnabled(result.has_matches)
        self._log(
            f"基准点磁方位距离初筛：机场 {result.source_airport_icao}，"
            f"反算点 {len(result.point_results)} 个，水平命中航径区 {result.total_match_count} 个，"
            f"采用磁差 {result.magnetic_variation_deg:.3f}°"
        )
        for point in result.points:
            self._log(
                f"{point.original_input} -> WGS84 {point.latitude:.8f}, {point.longitude:.8f} "
                f"(TRUE {point.true_bearing_deg:.3f} deg)"
            )
        for item in result.point_results:
            self._log_nearby_search_warnings(item.search_result)
        if result.has_matches:
            self.statusBar().showMessage("初筛命中，请输入高度后计算最终结果")
        else:
            self.statusBar().showMessage("初筛完成，未找到保护区命中")

    def _check_manual_obstacle(self) -> None:
        try:
            if self._manual_search_thread is not None or self._faa_lookup_thread is not None:
                raise ValueError("手工障碍物检索正在运行")
            if self.manual_screening_result is None:
                raise ValueError("请先完成保护区初筛")
            if not self.manual_screening_result.has_matches:
                raise ValueError("初筛未命中保护区，无需输入高度计算最终结果")
            if isinstance(self.manual_screening_result, FaaBatchResult):
                job = {
                    "operation": "final", "mode": "faa_batch",
                    "batch": self.manual_screening_result,
                }
            else:
                elevation_ft = self._manual_elevation_ft()
                job = self._manual_final_job(elevation_ft)
                self.manual_final_result = None
            self._set_manual_result_export_controls(False)
            self._start_manual_search(job)
        except Exception as exc:
            self._show_error(str(exc))

    def _run_manual_ft_obstacle_search(self, pair, elevation_ft: float) -> None:
        result = locate_manual_ft_obstacle_nearby_databases(
            self._nearby_search_databases_for_result(getattr(self, "manual_screening_result", None)),
            pair.latitude,
            pair.longitude,
            elevation_ft,
            self._parameters(),
            original_input=pair.original_input,
            eosid_routes=self._stored_eosid_routes(),
        )
        self.nearby_obstacle_table.show_manual_ft_nearby_result(result)
        self.manual_final_result = result
        self._set_manual_result_export_controls(manual_final_result_row_count(result) > 0)
        self._log(
            f"障碍物手动筛选最终校核：候选机场 {len(result.candidate_airport_icaos)} 个，"
            f"命中航径区 {len(result.matches)} 个，检索半径 {result.candidate_radius_m:.0f} m"
        )
        if result.has_manual_reviews:
            self._log(f"垂直剖面需人工复核 {len(result.manual_reviews)} 条")
        warning_logger = getattr(self, "_log_nearby_search_warnings", None)
        if callable(warning_logger):
            warning_logger(result)
        self.statusBar().showMessage("障碍物手动筛选高度校核完成，可选择并导出结果")

    def _run_manual_faa_ft_obstacle_search(self, elevation_ft: float) -> None:
        record = self._manual_faa_case_record()
        result = locate_manual_ft_obstacle_nearby_databases(
            self._nearby_search_databases_for_result(self.manual_screening_result),
            record.latitude,
            record.longitude,
            elevation_ft,
            self._parameters(),
            original_input=record.asn,
            faa_case=record,
            eosid_routes=self._stored_eosid_routes(),
        )
        self.nearby_obstacle_table.show_manual_ft_nearby_result(result)
        self.manual_final_result = result
        self._set_manual_result_export_controls(manual_final_result_row_count(result) > 0)
        self._log(
            f"FAA ASN {record.asn} 最终校核：采用 {elevation_ft:g} ft，"
            f"命中航径区 {len(result.matches)} 个"
        )
        self._log_nearby_search_warnings(result)
        self.statusBar().showMessage("FAA ASN 高度校核完成，可选择并导出结果")

    def _run_manual_runway_polar_ft_obstacle_search(
        self,
        screening_result: ManualRunwayPolarHorizontalBatchResult,
        elevation_ft: float,
    ) -> None:
        result = locate_manual_runway_polar_ft_points_nearby_databases(
            self._nearby_search_databases(),
            screening_result,
            elevation_ft,
            self._parameters(),
            eosid_routes=self._stored_eosid_routes(),
        )
        self.nearby_obstacle_table.show_runway_polar_ft_result(result)
        self.manual_final_result = result
        self._set_manual_result_export_controls(manual_final_result_row_count(result) > 0)
        self._log(
            f"跑道入口磁方位距离最终校核：反算点 {len(result.point_results)} 个，"
            f"候选机场 {len(result.candidate_airport_icaos)} 个，"
            f"命中航径区 {len(result.matches)} 个"
        )
        if result.has_manual_reviews:
            self._log(f"垂直剖面需人工复核 {len(result.manual_reviews)} 条")
        warning_logger = getattr(self, "_log_nearby_search_warnings", None)
        if callable(warning_logger):
            for item in result.point_results:
                warning_logger(item.search_result)
        self.statusBar().showMessage("跑道入口磁方位距离障碍物高度校核完成，可选择并导出结果")

    def _run_manual_reference_polar_ft_obstacle_search(
        self,
        screening_result: ManualReferencePolarHorizontalBatchResult,
        elevation_ft: float,
    ) -> None:
        result = locate_manual_reference_polar_ft_points_for_airport(
            self._active_nav_db_path(),
            screening_result.points,
            elevation_ft,
            self._parameters(),
            eosid_routes=self._stored_eosid_routes(),
        )
        self.nearby_obstacle_table.show_reference_polar_ft_result(result)
        self.manual_final_result = result
        self._set_manual_result_export_controls(manual_final_result_row_count(result) > 0)
        self._log(
            f"基准点磁方位距离最终校核：机场 {result.source_airport_icao}，"
            f"反算点 {len(result.point_results)} 个，命中航径区 {len(result.matches)} 个，"
            f"采用磁差 {result.magnetic_variation_deg:.3f}°"
        )
        if result.has_manual_reviews:
            self._log(f"垂直剖面需人工复核 {len(result.manual_reviews)} 条")
        warning_logger = getattr(self, "_log_nearby_search_warnings", None)
        if callable(warning_logger):
            for item in result.point_results:
                warning_logger(item.search_result)
        self.statusBar().showMessage("基准点磁方位距离障碍物高度校核完成，可选择并导出结果")

    def _select_all_manual_results(self) -> None:
        if self.manual_final_result is None:
            self._show_error("请先完成高度校核")
            return
        checked_count = self.nearby_obstacle_table.check_all_manual_result_rows()
        self.statusBar().showMessage(f"已全选最终结果 {checked_count} 条")

    def _export_selected_manual_results(self) -> None:
        try:
            if self.manual_final_result is None:
                raise ValueError("请先完成高度校核")
            refs = self.nearby_obstacle_table.selected_manual_result_refs()
            if not refs:
                raise ValueError("请先在最终结果表中选择至少一条命中")
            selected_result = filter_manual_final_result(self.manual_final_result, refs)
            row_count = manual_final_result_row_count(selected_result)
            if row_count <= 0:
                raise ValueError("所选行不包含可导出的最终命中")
            output_path, kml_path = self._export_manual_final_result(selected_result, selected=True)
            self._log(f"已导出选中手工筛选结果 {row_count} 条")
            self._log(f"选中结果 Excel: {output_path}")
            self._log(f"选中结果 KML: {kml_path}")
            self.statusBar().showMessage("选中结果导出完成")
            QMessageBox.information(self, "导出完成", f"已导出选中结果 {row_count} 条")
        except InterruptedError:
            self.statusBar().showMessage("已取消导出")
        except Exception as exc:
            self._show_error(str(exc))

    def _export_all_manual_results(self) -> None:
        try:
            if self.manual_final_result is None:
                raise ValueError("请先完成高度校核")
            row_count = manual_final_result_row_count(self.manual_final_result)
            if row_count <= 0:
                raise ValueError("当前最终结果中没有可导出的命中")
            output_path, kml_path = self._export_manual_final_result(
                self.manual_final_result,
                selected=False,
            )
            self._log(f"已导出全部手工筛选结果 {row_count} 条")
            self._log(f"全部结果 Excel: {output_path}")
            self._log(f"全部结果 KML: {kml_path}")
            self.statusBar().showMessage("全部结果导出完成")
            QMessageBox.information(self, "导出完成", f"已导出全部结果 {row_count} 条")
        except InterruptedError:
            self.statusBar().showMessage("已取消导出")
        except Exception as exc:
            self._show_error(str(exc))

    def _export_manual_final_result(
        self,
        result: ManualFinalResult,
        *,
        selected: bool,
    ) -> tuple[Path, Path]:
        target_dir = self._output_dir() / "nearby_runway_search"
        if isinstance(result, FaaBatchResult):
            output_path, kml_path = self._export_faa_batch_result(result, target_dir, selected=selected)
        elif isinstance(result, ManualRunwayPolarFtBatchResult):
            output_path, kml_path = self._export_manual_runway_polar_ft_result(
                result,
                target_dir,
                selected=selected,
            )
        elif isinstance(result, ManualReferencePolarFtBatchResult):
            output_path, kml_path = self._export_manual_reference_polar_ft_result(
                result,
                target_dir,
                selected=selected,
            )
        else:
            output_path, kml_path = self._export_manual_ft_result(
                result,
                target_dir,
                selected=selected,
            )
        self.last_generated_output_dir = target_dir
        return output_path, kml_path

    def _export_manual_ft_result(
        self,
        result: NearbyAirportManualFtSearchResult,
        target_dir: Path,
        *,
        selected: bool,
    ) -> tuple[Path, Path]:
        suffix = "_selected" if selected else ""
        if result.obstacle.faa_case is None:
            stem = "manual_obstacle_nearby_runway_search"
        else:
            stem = f"faa_{result.obstacle.faa_case.asn}_obstacle_search"
        output_path = target_dir / f"{stem}{suffix}.xlsx"
        kml_path = target_dir / f"{stem}{suffix}.kml"
        self._write_confirmed_output_group(
            [
                (output_path, lambda path: export_manual_ft_obstacle_search_xlsx(result, path)),
                (kml_path, lambda path: export_manual_ft_obstacle_search_kml(result, path)),
            ]
        )
        return output_path, kml_path

    def _export_manual_runway_polar_ft_result(
        self,
        result: ManualRunwayPolarFtBatchResult,
        target_dir: Path,
        *,
        selected: bool,
    ) -> tuple[Path, Path]:
        suffix = "_selected" if selected else ""
        output_path = target_dir / f"manual_runway_polar_obstacle_search{suffix}.xlsx"
        kml_path = target_dir / f"manual_runway_polar_obstacle_search{suffix}.kml"
        self._write_confirmed_output_group(
            [
                (output_path, lambda path: export_manual_runway_polar_ft_obstacle_search_xlsx(result, path)),
                (kml_path, lambda path: export_manual_runway_polar_ft_obstacle_search_kml(result, path)),
            ]
        )
        return output_path, kml_path

    def _export_manual_reference_polar_ft_result(
        self,
        result: ManualReferencePolarFtBatchResult,
        target_dir: Path,
        *,
        selected: bool,
    ) -> tuple[Path, Path]:
        suffix = "_selected" if selected else ""
        output_path = target_dir / f"manual_reference_polar_obstacle_search{suffix}.xlsx"
        kml_path = target_dir / f"manual_reference_polar_obstacle_search{suffix}.kml"
        self._write_confirmed_output_group(
            [
                (output_path, lambda path: export_manual_reference_polar_ft_obstacle_search_xlsx(result, path)),
                (kml_path, lambda path: export_manual_reference_polar_ft_obstacle_search_kml(result, path)),
            ]
        )
        return output_path, kml_path

    def _write_confirmed_output_group(self, outputs) -> None:
        paths = [path for path, _writer in outputs]
        if not self._confirm_group_overwrite(paths):
            raise InterruptedError("已取消导出")
        written = write_output_group(outputs)
        self._report_output_cleanup_warnings(getattr(written, "cleanup_warnings", ()))

    def _report_output_cleanup_warnings(self, warnings) -> None:
        if not warnings:
            return
        message = "\n".join(str(warning) for warning in warnings)
        self._log(f"输出已成功提交，备份清理提示：{message}")
        QMessageBox.warning(self, "输出已保存，部分备份待清理", message)

    def _confirm_group_overwrite(self, paths: list[Path]) -> bool:
        existing = [path for path in paths if path.exists()]
        if not existing:
            return True
        listing = "\n".join(f"• {path}" for path in paths)
        answer = QMessageBox.question(
            self,
            "确认覆盖整组输出",
            f"下列输出中已有 {len(existing)} 个文件存在。继续将成组替换全部输出：\n\n{listing}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _set_manual_result_export_controls(self, enabled: bool) -> None:
        self.ui.manual_obstacle.select_all_result_button.setEnabled(enabled)
        self.ui.manual_obstacle.export_selected_button.setEnabled(enabled)
        self.ui.manual_obstacle.export_all_button.setEnabled(enabled)

    def _load_aip_runways(self) -> None:
        had_manual_override = (
            self.aip_runway_table.has_manual_bearing_overrides()
            or (
                self.aip_magnetic_variation is not None
                and (
                    self.aip_nav_magnetic_variation is None
                    or abs(self.aip_magnetic_variation - self.aip_nav_magnetic_variation) > 1e-9
                )
            )
        )
        self._reset_aip_runways()
        try:
            db_path = self._active_nav_db_path()
            airport_icao = self._aip_airport_icao()
            self._save_settings()
            with create_nav_parser(db_path) as parser:
                airport = parser.get_airport(airport_icao)
                source_magnetic_variation = airport.magnetic_variation
                supplemented_variation = (
                    db_path.suffix.lower() == ".csv" and source_magnetic_variation is None
                )
                if supplemented_variation:
                    variation = self._request_missing_aip_magnetic_variation(airport.icao)
                    if variation is None:
                        self.statusBar().showMessage("已取消磁差补录，请重新读取机场跑道")
                        return
                    parser.configure_overrides(airport.icao, magnetic_variation=variation)
                    airport = parser.get_airport(airport.icao)
                    self._log(f"{airport.icao}: 导航库未提供磁差，本次补录 {variation:.3f}°")
                runways = parser.get_runways(airport.icao)
                self._log_nav_parse_issues(parser)
                self.aip_loaded_airport_icao = airport.icao
                self.aip_nav_magnetic_variation = source_magnetic_variation
                self.aip_magnetic_variation = airport.magnetic_variation
                self.aip_magnetic_variation_spin.setValue(airport.magnetic_variation or 0.0)
                self.aip_runway_table.reset_rows(self.aip_magnetic_variation)
                for runway in runways:
                    # Retain the full-precision source magnetic reference only
                    # for rows whose true bearing required a missing-var repair.
                    source_magnetic_bearing = (
                        magnetic_bearing_from_true(runway.bearing, airport.magnetic_variation)
                        if supplemented_variation else None
                    )
                    try:
                        context = parser.get_departure_runway_context(airport.icao, runway.runway_id)
                        der_runway = corrected_der_runway_for_context(context)
                        self.aip_runway_table.append_runway_row(
                            runway_id=context.departure_runway.runway_id,
                            der_runway_id=context.der_runway.runway_id,
                            runway_true_bearing=context.departure_runway.bearing,
                            der_elevation_m=context.der_runway.elevation_m,
                            der_elevation_ft=context.der_runway.elevation_ft,
                            start_lat=der_runway.latitude,
                            start_lon=der_runway.longitude,
                            der_threshold_lat=context.der_runway.latitude,
                            der_threshold_lon=context.der_runway.longitude,
                            der_threshold_displacement_m=context.der_runway.threshold_displacement_m,
                            source_magnetic_bearing=source_magnetic_bearing,
                            status="可分析",
                        )
                    except (LookupError, ValueError) as exc:
                        self.aip_runway_table.append_runway_row(
                            runway_id=runway.runway_id,
                            der_runway_id="",
                            runway_true_bearing=runway.bearing,
                            der_elevation_m=runway.elevation_m,
                            der_elevation_ft=runway.elevation_ft,
                            start_lat=runway.latitude,
                            start_lon=runway.longitude,
                            source_magnetic_bearing=source_magnetic_bearing,
                            status=str(exc),
                        )
                self._update_aip_airport_label(airport)
                self._update_aip_magnetic_variation_summary()
            self._log(f"{airport_icao}: AIP 障碍物页读取到 {len(runways)} 条跑道")
            if had_manual_override:
                message = (
                    "已重新读取跑道；跑道磁方位人工覆盖已重置，磁差使用本次重新确认的补录值。"
                    if supplemented_variation else
                    "已重新读取跑道；本次磁差和跑道磁方位人工覆盖已恢复为导航库默认值。"
                )
                self._log(message)
                QMessageBox.information(self, "人工覆盖已重置", message)
            self.statusBar().showMessage("AIP 机场跑道读取完成")
        except Exception as exc:
            self._reset_aip_runways()
            self._show_error(str(exc))

    def _request_missing_aip_magnetic_variation(self, airport_icao: str) -> float | None:
        """Ask before loading CSV runways that have no source true bearing."""
        dialog = self.aip_magnetic_variation_dialog
        previous_title = dialog.windowTitle()
        dialog.setWindowTitle(f"{airport_icao} 导航库缺少磁差，请补录")
        self.aip_magnetic_variation_spin.setValue(0.0)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted:
                return float(self.aip_magnetic_variation_spin.value())
            self.aip_magnetic_variation_spin.setValue(0.0)
            return None
        finally:
            dialog.setWindowTitle(previous_title)

    def _open_aip_magnetic_variation_settings(self) -> None:
        snapshot = self.aip_magnetic_variation
        self.aip_magnetic_variation_spin.setValue(snapshot or 0.0)
        result = self.aip_magnetic_variation_dialog.exec()
        if result != QDialog.DialogCode.Accepted:
            self.aip_magnetic_variation_spin.setValue(snapshot or 0.0)
            return
        self.aip_magnetic_variation = float(self.aip_magnetic_variation_spin.value())
        self.aip_runway_table.set_magnetic_variation(self.aip_magnetic_variation)
        self._update_aip_magnetic_variation_summary()
        if self.aip_magnetic_variation != snapshot:
            self._invalidate_aip_result()
        self._log(f"AIP 磁差已设置为 {self.aip_magnetic_variation:.3f}°")

    def _check_aip_obstacles(self) -> None:
        if self._aip_check_thread is not None:
            self._show_error("AIP 障碍物校核正在运行")
            return
        try:
            excel_path_text = self.obstacle_excel_path_edit.text().strip()
            if not excel_path_text:
                raise ValueError("请选择障碍物 Excel 文件")
            arp_reference = parse_arp_reference_line(self.arp_coordinate_edit.text())
            selected_airport = self._aip_airport_icao()
            if self.aip_loaded_airport_icao != selected_airport or self.aip_runway_table.rowCount() == 0:
                raise ValueError("请先读取该机场跑道，再选择需要分析的跑道")
            runway_ids = self.aip_runway_table.selected_runway_ids()
            if not runway_ids:
                raise ValueError("请至少勾选一条需要分析的跑道")
            magnetic_variation = self._aip_magnetic_variation_value()
            runway_magnetic_bearings = self.aip_runway_table.runway_magnetic_bearing_overrides()
            runway_modes = self.aip_runway_table.runway_offset_output_modes()
            offset_magnetic_bearings = self.aip_runway_table.offset_magnetic_bearings()
            clearway_lengths_m = self.aip_runway_table.clearway_lengths_m()
            der_elevation_overrides_ft = self.aip_runway_table.der_elevation_overrides_ft()
            target_dir = self._airport_output_dir(self._output_dir(), selected_airport)
            output_label = Path(excel_path_text).stem
            xlsx_path = target_dir / f"{output_label}_obstacle_check.xlsx"
            kml_path = target_dir / f"{output_label}_obstacle_check.kml"
            if not self._confirm_group_overwrite([xlsx_path, kml_path]):
                return
            job = {
                "db_path": self._active_nav_db_path(),
                "airport_icao": selected_airport,
                "excel_path": Path(excel_path_text),
                "parameters": self._parameters(),
                "arp_reference": arp_reference,
                "runway_ids": runway_ids,
                "runway_magnetic_bearings": runway_magnetic_bearings,
                "runway_offset_output_modes": runway_modes,
                "offset_magnetic_bearings": offset_magnetic_bearings,
                "clearway_lengths_m": clearway_lengths_m,
                "der_elevation_overrides_ft": der_elevation_overrides_ft,
                "magnetic_variation": magnetic_variation,
                "xlsx_path": xlsx_path,
                "kml_path": kml_path,
            }
            self._start_aip_check(job)
        except Exception as exc:
            self._show_error(str(exc))

    def _start_aip_check(self, job: dict) -> None:
        job = {**deepcopy(job), "revision": self._aip_result_revision}
        thread = QThread(self)
        worker = _AipCheckWorker(job)
        progress = TaskProgressDialog("准备 AIP 障碍物校核", "AIP 障碍物校核", self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._update_aip_check_progress, Qt.ConnectionType.QueuedConnection)
        progress.canceled.connect(worker.cancel, Qt.ConnectionType.DirectConnection)
        worker.succeeded.connect(self._handle_aip_check_success, Qt.ConnectionType.QueuedConnection)
        worker.failed.connect(self._handle_aip_check_error, Qt.ConnectionType.QueuedConnection)
        worker.cancelled.connect(self._handle_aip_check_cancelled, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(self._finish_aip_check, Qt.ConnectionType.QueuedConnection)
        self._aip_check_thread = thread
        self._aip_check_worker = worker
        self._aip_check_progress = progress
        self._aip_check_job = job
        self.ui.aip_obstacle.check_button.setEnabled(False)
        progress.show()
        thread.start()

    @Slot(int, str)
    def _update_aip_check_progress(self, value: int, text: str) -> None:
        if self._aip_check_progress is not None:
            self._aip_check_progress.setValue(value)
            self._aip_check_progress.setLabelText(text)

    @Slot(object)
    def _handle_aip_check_error(self, error) -> None:
        # Output recovery concerns persistent files, even when an input edit
        # already made the calculation result obsolete.
        if self._aip_check_job_is_current() or isinstance(error, OutputRecoveryError):
            self._show_error(str(error))
        else:
            self._log(f"已失效 AIP 任务失败：{error}")

    @Slot()
    def _handle_aip_check_cancelled(self) -> None:
        if self._aip_check_job_is_current():
            self.statusBar().showMessage("AIP 障碍物校核已取消，未提交输出")

    @Slot(object)
    def _handle_aip_check_success(self, payload) -> None:
        result, output_path, kml_path, cleanup_warnings = payload
        job = self._aip_check_job
        if self._aip_check_job_is_current():
            self._present_aip_result(
                result, output_path, kml_path, job["runway_ids"], job["magnetic_variation"]
            )
        else:
            self._log(f"AIP 任务按启动时条件生成输出，当前条件已变更，未显示旧结果：{output_path}")
        self._report_output_cleanup_warnings(cleanup_warnings)

    def _aip_check_job_is_current(self) -> bool:
        return (
            self._aip_check_job is not None
            and self._aip_check_job["revision"] == self._aip_result_revision
        )

    @Slot()
    def _finish_aip_check(self) -> None:
        thread = self._aip_check_thread
        if thread is None:
            return
        if not thread.wait(0):
            QTimer.singleShot(10, self, self._finish_aip_check)
            return
        if self._aip_check_progress is not None:
            self._aip_check_progress.accept()
            self._aip_check_progress.deleteLater()
        self._aip_check_progress = None
        self._aip_check_worker = None
        self._aip_check_thread = None
        self._aip_check_job = None
        self.ui.aip_obstacle.check_button.setEnabled(True)
        thread.deleteLater()
        self._finish_deferred_close_if_idle()

    def _run_aip_obstacle_check(
        self,
        airport_icao: str,
        records: list[ObstacleRecord],
        source_headers: list[str],
        input_issues: list[ObstacleInputIssue],
        output_label: str,
        arp_reference: ArpReference,
        runway_ids: list[str],
        runway_magnetic_bearings: dict[str, float],
        runway_offset_output_modes: dict[str, str],
        offset_magnetic_bearings: dict[str, float],
        clearway_lengths_m: dict[str, float],
        der_elevation_overrides_ft: dict[str, float],
        magnetic_variation: float,
    ) -> None:
        result = check_obstacles_for_airport(
            self._active_nav_db_path(),
            airport_icao,
            records,
            self._parameters(),
            source_headers=source_headers,
            input_issues=input_issues,
            arp_reference=arp_reference,
            runway_ids=runway_ids,
            runway_magnetic_bearings=runway_magnetic_bearings,
            runway_offset_output_modes=runway_offset_output_modes,
            offset_magnetic_bearings=offset_magnetic_bearings,
            clearway_lengths_m=clearway_lengths_m,
            der_elevation_overrides_ft=der_elevation_overrides_ft,
            magnetic_variation_override=magnetic_variation,
            boundary_inclusion_margin_m=AIP_BOUNDARY_INCLUSION_MARGIN_M,
        )
        target_dir = self._airport_output_dir(self._output_dir(), result.airport_icao)
        output_path = target_dir / f"{output_label}_obstacle_check.xlsx"
        kml_path = target_dir / f"{output_label}_obstacle_check.kml"
        written = write_output_group(
            [
                (output_path, lambda path: export_obstacle_check_results_xlsx(result, path)),
                (kml_path, lambda path: export_obstacle_check_kml(result, path)),
            ]
        )
        self._present_aip_result(result, output_path, kml_path, runway_ids, magnetic_variation)
        self._report_output_cleanup_warnings(getattr(written, "cleanup_warnings", ()))

    def _present_aip_result(
        self,
        result,
        output_path: Path,
        kml_path: Path,
        runway_ids: list[str],
        magnetic_variation: float,
    ) -> None:
        self.airport_obstacle_table.show_airport_result(result)
        self.last_generated_output_dir = output_path.parent
        self._log(
            f"{result.airport_icao}: 校核 {result.valid_obstacle_count} 个 AIP 障碍物，"
            f"生成 {len(result.checks)} 条跑道结果，命中 {result.inside_count} 条，"
            f"磁差 {magnetic_variation:.3f}°，跑道 {', '.join(runway_ids)}"
        )
        for issue in result.input_issues:
            location = f"第 {issue.source_row} 行" if issue.source_row else "输入"
            self._log(f"障碍物输入错误 {location}: {issue.message}")
        for issue in result.skipped_runways:
            self._log(f"未校验 RWY{issue.runway_id}: {issue.message}")
        data_warnings = getattr(result, "data_warnings", ())
        for warning in data_warnings:
            self._log(f"导航数据提示：{warning}")
        self._log(f"AIP 障碍物校核 Excel: {output_path}")
        self._log(f"AIP 障碍物校核 KML: {kml_path}")
        self.statusBar().showMessage(
            f"AIP 障碍物校核：{getattr(result, 'completeness_status', '完成')}"
            + (f"；{len(data_warnings)} 条导航数据提示见日志" if data_warnings else "")
        )

    def _selected_runway_ids(self) -> list[str]:
        runway_ids = self.runway_table.selected_runway_ids()
        if not runway_ids:
            raise ValueError("请先勾选至少一条可生成跑道")
        return runway_ids

    def _handle_output_dir_changed(self) -> None:
        self.last_generated_output_dir = None
        self._save_settings()

    def _open_output_dir(self) -> None:
        try:
            output_dir = self.last_generated_output_dir or self._output_dir()
            if not output_dir.exists() or not output_dir.is_dir():
                raise ValueError(f"输出目录不存在: {output_dir}")
            opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(output_dir.resolve())))
            if not opened:
                raise RuntimeError(f"无法打开输出目录: {output_dir}")
        except Exception as exc:
            self._show_error(str(exc))

    def _parameters(self) -> PathAreaParameters:
        return PathAreaParameters(
            length_m=self.length_spin.value(),
            initial_half_width_m=self.initial_width_spin.value(),
            splay_ratio=self.splay_spin.value(),
            max_half_width_m=self.max_width_spin.value(),
            step_m=self.step_spin.value(),
            climb_gradient_percent=self.climb_gradient_spin.value(),
            vertical_clearance_margin_m=self.vertical_clearance_spin.value(),
        ).validate()

    def _open_protection_settings(self) -> None:
        snapshot = self._protection_values()
        result = self.ui.protection.dialog.exec()
        if result == QDialog.DialogCode.Accepted:
            try:
                self._parameters()
            except Exception as exc:
                self._set_protection_values(snapshot)
                self._update_protection_summary()
                self._show_error(str(exc))
                return
            self._update_protection_summary()
            if self._protection_values() != snapshot:
                self._reset_manual_obstacle_screening()
                self._invalidate_aip_result()
            self._save_settings()
            self._log("已更新保护区参数")
        else:
            self._set_protection_values(snapshot)
            self._update_protection_summary()

    def _protection_values(self) -> tuple[float, float, float, float, float, float, float]:
        return (
            self.length_spin.value(),
            self.initial_width_spin.value(),
            self.splay_spin.value(),
            self.max_width_spin.value(),
            self.step_spin.value(),
            self.climb_gradient_spin.value(),
            self.vertical_clearance_spin.value(),
        )

    def _set_protection_values(self, values: tuple[float, float, float, float, float, float, float]) -> None:
        spins = (
            self.length_spin,
            self.initial_width_spin,
            self.splay_spin,
            self.max_width_spin,
            self.step_spin,
            self.climb_gradient_spin,
            self.vertical_clearance_spin,
        )
        for spin, value in zip(spins, values):
            spin.setValue(value)

    def _update_protection_summary(self) -> None:
        length_km = self.length_spin.value() / 1000.0
        self.ui.protection.summary_label.setText(
            f"长度 {length_km:g} km\n"
            f"半宽 {self.initial_width_spin.value():g} -> {self.max_width_spin.value():g} m\n"
            f"坡度 {self.climb_gradient_spin.value():g}% / 裕度 {self.vertical_clearance_spin.value():g} m"
        )

    def _output_dir(self) -> Path:
        text = self.output_dir_edit.text().strip()
        if not text:
            raise ValueError("请选择输出目录")
        return Path(text)

    def _handle_airport_changed(self, _text: str) -> None:
        self.runway_table.reset_rows()
        self.last_generated_output_dir = None
        self._save_settings()

    def _commit_airport_change(self) -> None:
        self._handle_airport_changed(self.airport_combo.currentText())

    def _commit_aip_airport_change(self) -> None:
        selected = self.aip_airport_combo.currentText().strip().upper()
        if selected != (self.aip_loaded_airport_icao or ""):
            self._reset_aip_runways()
            self.aip_airport_label.setText(f"机场：{selected or '未选择'}；请读取跑道")
        self._save_settings()

    def _manual_input_mode(self) -> str:
        return str(self.manual_input_mode_combo.currentData() or "coordinate")

    def _handle_manual_faa_asn_changed(self, _text: str) -> None:
        self._faa_input_revision += 1
        self.manual_faa_case = None
        self.manual_faa_batch = None
        self.manual_faa_summary_label.setText("输入 ASN 后查询 FAA OE/AAA 公开记录。")
        self._reset_manual_obstacle_screening()
        self._refresh_faa_batch_panel()
        if self._manual_input_mode() == "faa_asn":
            self.ui.manual_obstacle.screen_button.setEnabled(False)

    def _lookup_manual_faa_case(self) -> None:
        try:
            if self._faa_lookup_thread is not None or self._manual_search_thread is not None:
                raise ValueError("请等待当前 FAA 查询或校核任务结束")
            parsed = parse_faa_asn_input(self.manual_faa_asn_edit.text())
            if len(parsed.asns) > 1:
                self._begin_faa_batch(parsed)
                return
            asn = parsed.asns[0]
        except ValueError as exc:
            self._show_error(str(exc))
            return
        self.manual_faa_asn_edit.setText(asn)
        self.manual_faa_batch = None
        self.manual_faa_case = None
        self._reset_manual_obstacle_screening()
        self._faa_lookup_revision = self._faa_input_revision
        self._set_faa_lookup_busy(True)
        self.manual_faa_summary_label.setText(f"正在查询 FAA ASN {asn}…")
        thread = QThread(self)
        worker = _FaaCaseLookupWorker(asn)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.succeeded.connect(self._handle_manual_faa_record, Qt.ConnectionType.QueuedConnection)
        worker.failed.connect(self._handle_manual_faa_lookup_error, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(self._finish_single_faa_lookup, Qt.ConnectionType.QueuedConnection)
        self._faa_lookup_thread = thread
        self._faa_lookup_worker = worker
        thread.start()

    @Slot(object)
    def _handle_manual_faa_record(self, record: FaaCaseRecord) -> None:
        if self._faa_lookup_revision != self._faa_input_revision:
            return
        self.manual_faa_case = record
        self._apply_manual_faa_case(record)
        self._log(
            f"已查询 FAA ASN {record.asn}：{record.website_coordinate}；API 原始坐标 {record.api_coordinate}；"
            f"{record.calculation_height_source}"
        )
        self.statusBar().showMessage("FAA 查询完成，请点击“初筛保护区”")

    @Slot(str)
    def _handle_manual_faa_lookup_error(self, message: str) -> None:
        if self._faa_lookup_revision != self._faa_input_revision:
            return
        self.manual_faa_case = None
        self.manual_faa_summary_label.setText("FAA 查询失败，未保留旧记录。")
        self._show_error(message)

    @Slot()
    def _finish_single_faa_lookup(self) -> None:
        thread = self._faa_lookup_thread
        if thread is not None:
            self._finish_manual_faa_lookup(thread)

    def _finish_manual_faa_lookup(self, thread: QThread) -> None:
        if thread is not self._faa_lookup_thread:
            return
        if not thread.wait(0):
            QTimer.singleShot(10, self, self._finish_single_faa_lookup)
            return
        self._faa_lookup_thread = None
        self._faa_lookup_worker = None
        self._set_faa_lookup_busy(False)
        thread.deleteLater()
        self._finish_deferred_close_if_idle()

    def _set_faa_lookup_busy(self, busy: bool) -> None:
        busy = busy or self._manual_search_thread is not None
        self.ui.manual_obstacle.faa_lookup_button.setEnabled(not busy)
        self.manual_faa_asn_edit.setEnabled(not busy)
        self.manual_input_mode_combo.setEnabled(not busy)
        if self._manual_input_mode() == "faa_asn":
            self.ui.manual_obstacle.screen_button.setEnabled(not busy and self.manual_faa_case is not None)
        self._refresh_faa_batch_panel()

    def _apply_manual_faa_case(self, record: FaaCaseRecord) -> None:
        height_text = (
            "未提供；初筛命中后请手工输入海拔高度"
            if record.calculation_height_ft is None
            else f"{record.calculation_height_ft:g} ft（{record.calculation_height_source}）"
        )
        structure = " / ".join(value for value in (record.structure_type, record.structure_description) if value) or "未提供"
        nearest = " / ".join(value for value in (record.locator_id, record.nearest_airport_name) if value) or "未提供"
        self.manual_faa_summary_label.setText(
            f"ASN: {record.asn}；状态: {record.status_code or '未提供'}\n"
            f"结构: {structure}\n"
            f"FAA 官网式坐标: {record.website_coordinate}\n"
            f"FAA API 原始坐标: {record.api_coordinate}（精度 {record.lat_long_accuracy or '未提供'}）\n"
            f"总高(AMSL): {height_text}\n"
            f"地面高程: {_format_optional_ft(record.site_elevation_proposed_ft)}；"
            f"AGL: {_format_optional_ft(_faa_agl_height(record))}；"
            f"最近机场: {nearest}"
        )
        if record.calculation_height_ft is not None:
            self.manual_elevation_unit_combo.setCurrentIndex(
                max(0, self.manual_elevation_unit_combo.findData("ft"))
            )
            self.manual_elevation_edit.setText(f"{record.calculation_height_ft:g}")
        else:
            self.manual_elevation_edit.clear()
        self.ui.manual_obstacle.screen_button.setEnabled(True)

    def _manual_faa_case_record(self) -> FaaCaseRecord:
        if self.manual_faa_case is None:
            raise ValueError("请先查询 FAA ASN 记录")
        return self.manual_faa_case

    def _update_manual_input_mode(self) -> None:
        mode = self._manual_input_mode()
        use_runway_polar = mode == "runway_polar"
        use_reference_polar = mode == "reference_polar"
        self.manual_coordinate_box.setVisible(mode == "coordinate")
        self.manual_faa_box.setVisible(mode == "faa_asn")
        self.manual_polar_box.setVisible(use_runway_polar)
        self.manual_reference_polar_box.setVisible(use_reference_polar)
        if use_runway_polar:
            self._load_manual_polar_runways(show_errors=False)
        if use_reference_polar:
            self._fill_manual_reference_polar_magnetic_variation(show_errors=False)
        self._reset_manual_obstacle_screening()
        can_screen = self._faa_lookup_thread is None
        if mode == "faa_asn":
            can_screen = can_screen and self.manual_faa_case is not None
        self.ui.manual_obstacle.screen_button.setEnabled(can_screen)
        self._refresh_faa_batch_panel()

    def _handle_manual_polar_airport_changed(self, _text: str) -> None:
        self._load_manual_polar_runways(show_errors=False)
        self._reset_manual_obstacle_screening()

    def _handle_manual_reference_polar_airport_changed(self, _text: str) -> None:
        self._fill_manual_reference_polar_magnetic_variation(show_errors=False, overwrite=True)
        self._reset_manual_obstacle_screening()

    def _load_manual_polar_runways(self, show_errors: bool) -> None:
        self.manual_polar_runway_combo.blockSignals(True)
        try:
            self.manual_polar_runway_combo.clear()
            if self.active_database is None:
                return
            airport_icao = self.manual_polar_airport_combo.currentText().strip().upper()
            if not airport_icao:
                return
            with create_nav_parser(self._active_nav_db_path()) as parser:
                runways = parser.get_runways(airport_icao)
            self.manual_polar_runway_combo.addItems([runway.runway_id for runway in runways])
        except Exception as exc:
            if show_errors:
                self._show_error(str(exc))
        finally:
            self.manual_polar_runway_combo.blockSignals(False)

    def _fill_manual_reference_polar_magnetic_variation(self, show_errors: bool, *, overwrite: bool = False) -> None:
        if self.active_database is None:
            return
        airport_icao = self.manual_reference_polar_airport_combo.currentText().strip().upper()
        if len(airport_icao) != 4:
            return
        if self.manual_reference_polar_magnetic_variation_edit.text().strip() and not overwrite:
            return
        try:
            with create_nav_parser(self._active_nav_db_path()) as parser:
                airport = parser.get_airport(airport_icao)
            self.manual_reference_polar_magnetic_variation_edit.blockSignals(True)
            try:
                if airport.magnetic_variation is None:
                    self.manual_reference_polar_magnetic_variation_edit.clear()
                else:
                    self.manual_reference_polar_magnetic_variation_edit.setText(
                        f"{float(airport.magnetic_variation):.3f}"
                    )
            finally:
                self.manual_reference_polar_magnetic_variation_edit.blockSignals(False)
        except Exception as exc:
            if show_errors:
                self._show_error(str(exc))

    def _handle_eosid_airport_changed(self, _text: str) -> None:
        self._load_eosid_runways(show_errors=False)

    def _load_eosid_runways(self, show_errors: bool) -> None:
        self.eosid_runway_combo.blockSignals(True)
        try:
            self.eosid_runway_combo.clear()
            if self.active_database is None:
                return
            airport_icao = self.eosid_airport_combo.currentText().strip().upper()
            if not airport_icao:
                return
            with create_nav_parser(self._active_nav_db_path()) as parser:
                runways = parser.get_runways(airport_icao)
            self.eosid_runway_combo.addItems([runway.runway_id for runway in runways])
        except Exception as exc:
            if show_errors:
                self._show_error(str(exc))
        finally:
            self.eosid_runway_combo.blockSignals(False)

    def _open_eosid_route_dialog(self) -> None:
        self._refresh_eosid_routes()
        self._load_eosid_runways(show_errors=False)
        self.ui.manual_obstacle.eosid_dialog.exec()

    def _browse_eosid_kml(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择 EOSID KML",
            str(Path.cwd()),
            "KML (*.kml);;All Files (*)",
        )
        if path:
            self.eosid_file_edit.setText(path)

    def _import_eosid_route(self) -> None:
        try:
            kml_path = self.eosid_file_edit.text().strip()
            if not kml_path:
                raise ValueError("请选择 EOSID KML 文件")
            airport_icao = self.eosid_airport_combo.currentText().strip().upper()
            runway_id = self.eosid_runway_combo.currentText().strip().upper()
            route_name = self.eosid_name_edit.text().strip()
            imported = self.eosid_route_store.import_route(
                kml_path,
                airport_icao,
                runway_id,
                route_name,
                self._active_nav_db_path(),
            )
            self._refresh_eosid_routes()
            self._reset_manual_obstacle_screening()
            self._log(
                f"已导入 EOSID: {imported.airport_icao} RWY{imported.runway_id} "
                f"{imported.route_name}；{imported.import_note}"
            )
            QMessageBox.information(self, "EOSID 导入完成", imported.import_note)
        except Exception as exc:
            self._show_error(str(exc))

    def _delete_selected_eosid_route(self) -> None:
        row = self.eosid_table.currentRow()
        if row < 0:
            self._show_error("请选择需要删除的 EOSID 轨迹")
            return
        item = self.eosid_table.item(row, 0)
        route_id = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if not route_id:
            self._show_error("未找到选中 EOSID 轨迹的内部编号")
            return
        answer = QMessageBox.question(
            self,
            "删除 EOSID",
            "确认从列表移除选中的 EOSID 轨迹？\n"
            "移除后不再参加检索。内部文件和恢复清单将保留。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            if self.eosid_route_store.delete_route(str(route_id)):
                self._refresh_eosid_routes()
                self._reset_manual_obstacle_screening()
                self._log(f"已移除 EOSID 轨迹: {route_id}；{self.eosid_route_store.last_delete_message}")
        except Exception as exc:
            self._show_error(str(exc))

    def _refresh_eosid_routes(self) -> None:
        routes = self.eosid_route_store.list_routes()
        self.eosid_summary_label.setText(f"EOSID 轨迹：{len(routes)} 条")
        self.eosid_table.setRowCount(0)
        for route in routes:
            row = self.eosid_table.rowCount()
            self.eosid_table.insertRow(row)
            values = [
                route.airport_icao,
                route.runway_id,
                route.route_name,
                str(len(route.points)),
                _eosid_geometry_label(route),
                _eosid_connection_label(route),
                route.imported_at[:19].replace("T", " "),
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, route.route_id)
                self.eosid_table.setItem(row, column, item)

    def _stored_eosid_routes(self):
        return self.eosid_route_store.list_routes()

    def _manual_polar_airport_icao(self) -> str:
        value = self.manual_polar_airport_combo.currentText().strip().upper()
        if not value:
            raise ValueError("请输入跑道入口所属机场 ICAO")
        return value

    def _manual_polar_runway_id(self) -> str:
        value = self.manual_polar_runway_combo.currentText().strip().upper()
        if not value:
            raise ValueError("请选择或输入跑道入口")
        return value

    def _manual_reference_polar_airport_icao(self) -> str:
        value = self.manual_reference_polar_airport_combo.currentText().strip().upper()
        if not value:
            raise ValueError("请输入基准点所属机场 ICAO")
        return value

    def _manual_reference_polar_magnetic_variation(self) -> float:
        text = self.manual_reference_polar_magnetic_variation_edit.text().strip()
        if not text:
            raise ValueError("请输入机场磁差；导航数据库缺失时需要手工填写")
        try:
            value = float(text)
        except ValueError as exc:
            raise ValueError("机场磁差必须是有效数字，东正西负") from exc
        if not math.isfinite(value):
            raise ValueError("机场磁差必须是有效数字，东正西负")
        if value < -180.0 or value > 180.0:
            raise ValueError("机场磁差必须在 -180 到 180 度之间")
        return value

    @staticmethod
    def _airport_output_dir(base_output_dir: Path, airport_icao: str) -> Path:
        return base_output_dir if base_output_dir.name.upper() == airport_icao else base_output_dir / airport_icao

    @staticmethod
    def _manual_number(value: str, label: str) -> float:
        text = value.strip()
        if not text:
            raise ValueError(f"请输入{label}")
        try:
            return float(text)
        except ValueError as exc:
            raise ValueError(f"{label}必须是有效数字") from exc

    def _manual_elevation_ft(self) -> float:
        text = self.manual_elevation_edit.text().strip()
        if not text:
            raise ValueError("请输入障碍物海拔高度")
        value_text, unit = self._split_manual_elevation(text)
        try:
            value = float(value_text)
        except ValueError as exc:
            raise ValueError("障碍物海拔高度必须是有效数字") from exc
        if not math.isfinite(value):
            raise ValueError("障碍物海拔高度必须是有效数字")
        return float(meters_to_feet(value)) if unit == "m" else value

    def _split_manual_elevation(self, text: str) -> tuple[str, str]:
        normalized = text.strip().lower().replace(" ", "")
        selected_unit = str(self.manual_elevation_unit_combo.currentData() or "ft")
        suffixes = (
            ("feet", "ft"),
            ("foot", "ft"),
            ("英尺", "ft"),
            ("ft", "ft"),
            ("米", "m"),
            ("meter", "m"),
            ("metre", "m"),
            ("m", "m"),
        )
        for suffix, unit in suffixes:
            if normalized.endswith(suffix):
                return normalized[: -len(suffix)], unit
        return normalized, selected_unit

    @Slot()
    def _invalidate_manual_height_result(self) -> None:
        """A height edit invalidates vertical results, not horizontal geometry."""
        if self._manual_input_mode() == "faa_asn" and self.manual_faa_batch is not None:
            return
        self._manual_height_revision += 1
        self.manual_final_result = None
        self._set_manual_result_export_controls(False)
        screening = self.manual_screening_result
        if screening is None:
            return
        if isinstance(screening, ManualRunwayPolarHorizontalBatchResult):
            self.nearby_obstacle_table.show_runway_polar_horizontal_result(screening)
        elif isinstance(screening, ManualReferencePolarHorizontalBatchResult):
            self.nearby_obstacle_table.show_reference_polar_horizontal_result(screening)
        else:
            self.nearby_obstacle_table.show_horizontal_nearby_result(screening)
        self.ui.manual_obstacle.final_check_button.setEnabled(
            screening.has_matches
            and self._manual_search_thread is None
            and self._faa_lookup_thread is None
        )
        self.statusBar().showMessage("高度或单位已修改，请重新计算最终结果")

    def _reset_manual_obstacle_screening(self) -> None:
        self._manual_result_revision += 1
        if self.manual_faa_batch is not None:
            self.manual_faa_batch = reset_faa_batch_screening(self.manual_faa_batch)
        self.manual_screening_result = None
        self.manual_final_result = None
        self.manual_height_box.setVisible(False)
        self.ui.manual_obstacle.final_check_button.setEnabled(False)
        self._set_manual_result_export_controls(False)
        self.nearby_obstacle_table.setRowCount(0)
        self._refresh_faa_batch_panel()

    def _airport_icao(self) -> str:
        value = self.airport_combo.currentText().strip().upper()
        if not value:
            raise ValueError("请输入机场ICAO")
        return value

    def _aip_airport_icao(self) -> str:
        value = self.aip_airport_combo.currentText().strip().upper()
        if not value:
            raise ValueError("请输入 AIP 障碍物要校核的机场 ICAO")
        return value

    def _aip_magnetic_variation_value(self) -> float:
        if self.aip_magnetic_variation is None:
            raise ValueError("请先读取机场磁差，或在磁差设置中手动输入机场磁差")
        return float(self.aip_magnetic_variation)

    def _update_aip_airport_label(self, airport) -> None:
        text = f"机场：{airport.icao}"
        reference_text = self.arp_coordinate_edit.text().strip()
        if reference_text:
            reference = parse_arp_reference_line(reference_text)
            distance_m = haversine_m(
                reference.latitude,
                reference.longitude,
                airport.latitude,
                airport.longitude,
            )
            text += f"；基准点距导航库机场坐标 {distance_m:.0f} m"
        else:
            text += "；基准点未输入，未计算距离"
        self.aip_airport_label.setText(text)

    def _update_aip_magnetic_variation_summary(self) -> None:
        nav_text = self._format_magnetic_variation(self.aip_nav_magnetic_variation)
        active_text = self._format_magnetic_variation(self.aip_magnetic_variation)
        if self.aip_magnetic_variation is None:
            self.aip_magnetic_variation_summary_label.setText(
                f"磁差：未设置；导航库默认 {nav_text}。请点击“磁差设置”输入本次校核磁差。"
            )
            return
        source = "导航库默认"
        if (
            self.aip_nav_magnetic_variation is None
            or abs(float(self.aip_magnetic_variation) - float(self.aip_nav_magnetic_variation)) > 1e-9
        ):
            source = "人工输入"
        self.aip_magnetic_variation_summary_label.setText(
            f"磁差：{active_text}（{source}）；导航库默认 {nav_text}"
        )

    @staticmethod
    def _format_magnetic_variation(value: float | None) -> str:
        return "未提供" if value is None else f"{float(value):.3f}°"

    def _log(self, message: str) -> None:
        self.log_edit.append(message)

    def _show_store_recovery_notices(self) -> None:
        notices = [
            *self.nav_store.pop_recovery_notices(),
            *self.eosid_route_store.pop_recovery_notices(),
        ]
        if not notices:
            return
        message = "\n".join(notices)
        self._log(f"数据恢复: {message}")
        QMessageBox.warning(self, "本地数据已恢复", message)

    def _log_nearby_search_warnings(self, result) -> None:
        warnings = getattr(result, "search_warnings", None)
        if warnings is None:
            warnings = [
                *getattr(result, "database_warnings", ()),
                *getattr(result, "eosid_warnings", ()),
                *(str(issue) for issue in getattr(result, "runway_issues", ())),
            ]
        for warning in warnings:
            self._log(f"检索未完成提示: {warning}")

    def _show_error(self, message: str) -> None:
        self.statusBar().showMessage("操作失败")
        self._log(f"错误: {message}")
        QMessageBox.critical(self, "操作失败", message)

    def _load_settings(self) -> None:
        output_dir = self.settings.value("output_dir", "", str)
        airport_icao = self.settings.value("airport_icao", "", str)
        aip_airport_icao = self.settings.value("aip_airport_icao", airport_icao, str)
        obstacle_excel_path = self.settings.value("obstacle_excel_path", "", str)
        manual_input_mode = self.settings.value("manual_obstacle_input_mode", "coordinate", str)
        climb_gradient_percent = self.settings.value("climb_gradient_percent", 1.2, float)
        vertical_clearance_margin_m = self.settings.value("vertical_clearance_margin_m", 0.0, float)
        length_m = self.settings.value("length_m", 100_000.0, float)
        initial_half_width_m = self.settings.value("initial_half_width_m", 90.0, float)
        splay_ratio = self.settings.value("splay_ratio", 0.125, float)
        max_half_width_m = self.settings.value("max_half_width_m", 900.0, float)
        step_m = self.settings.value("step_m", 250.0, float)
        if output_dir:
            self.output_dir_edit.setText(output_dir)
        if airport_icao:
            self.airport_combo.setEditText(airport_icao)
            self.manual_polar_airport_combo.setEditText(airport_icao)
            self.manual_reference_polar_airport_combo.setEditText(airport_icao)
            self.eosid_airport_combo.setEditText(airport_icao)
        if aip_airport_icao:
            self.aip_airport_combo.setEditText(aip_airport_icao)
        if obstacle_excel_path:
            self.obstacle_excel_path_edit.setText(obstacle_excel_path)
        manual_mode_index = self.manual_input_mode_combo.findData(manual_input_mode)
        if manual_mode_index >= 0:
            self.manual_input_mode_combo.setCurrentIndex(manual_mode_index)
        self.length_spin.setValue(length_m)
        self.initial_width_spin.setValue(initial_half_width_m)
        self.splay_spin.setValue(splay_ratio)
        self.max_width_spin.setValue(max_half_width_m)
        self.step_spin.setValue(step_m)
        self.climb_gradient_spin.setValue(climb_gradient_percent)
        self.vertical_clearance_spin.setValue(vertical_clearance_margin_m)

    def _save_settings(self) -> None:
        if QApplication.closingDown():
            return
        self.settings.setValue("output_dir", self.output_dir_edit.text().strip())
        self.settings.setValue("airport_icao", self.airport_combo.currentText().strip().upper())
        self.settings.setValue("aip_airport_icao", self.aip_airport_combo.currentText().strip().upper())
        self.settings.setValue("manual_obstacle_input_mode", self._manual_input_mode())
        self.settings.setValue("obstacle_excel_path", self.obstacle_excel_path_edit.text().strip())
        self.settings.setValue("length_m", self.length_spin.value())
        self.settings.setValue("initial_half_width_m", self.initial_width_spin.value())
        self.settings.setValue("splay_ratio", self.splay_spin.value())
        self.settings.setValue("max_half_width_m", self.max_width_spin.value())
        self.settings.setValue("step_m", self.step_spin.value())
        self.settings.setValue("climb_gradient_percent", self.climb_gradient_spin.value())
        self.settings.setValue("vertical_clearance_margin_m", self.vertical_clearance_spin.value())

    def closeEvent(self, event) -> None:
        active_threads = [
            thread
            for thread in (
                self._nav_import_thread,
                self._aip_check_thread,
                self._faa_lookup_thread,
                self._manual_search_thread,
            )
            if thread is not None and thread.isRunning()
        ]
        if not active_threads:
            self._close_when_idle = False
            event.accept()
            return
        self._close_when_idle = True
        if self._nav_import_worker is not None:
            self._nav_import_worker.cancel()
        if self._aip_check_worker is not None:
            self._aip_check_worker.cancel()
        if self._manual_search_worker is not None:
            self._manual_search_worker.cancel()
        if self._faa_lookup_thread is not None:
            self._faa_lookup_thread.requestInterruption()
            cancel = getattr(self._faa_lookup_worker, "cancel", None)
            if callable(cancel):
                cancel()
        self.statusBar().showMessage("正在取消后台任务，完成后将自动关闭")
        event.ignore()

    def _finish_deferred_close_if_idle(self) -> None:
        if not self._close_when_idle:
            return
        threads = (
            self._nav_import_thread,
            self._aip_check_thread,
            self._faa_lookup_thread,
            self._manual_search_thread,
        )
        if any(thread is not None and thread.isRunning() for thread in threads):
            return
        QTimer.singleShot(0, self.close)


def _manual_search_incomplete_status(result) -> str:
    point_results = getattr(result, "point_results", None)
    if point_results is not None:
        incomplete = [
            item for item in point_results
            if not getattr(item.search_result, "search_complete", True)
        ]
        return f"{len(incomplete)} 个点检索未完成，不能排除障碍物影响" if incomplete else ""
    if not getattr(result, "search_complete", True):
        return getattr(result, "search_status", "检索未完成，不能排除障碍物影响")
    return ""


def _eosid_connection_label(route) -> str:
    if route.der_connection_mode == "prepended_der":
        return f"补 DER {route.der_distance_from_kml_start_m:.0f} m"
    if route.der_connection_mode == "replaced_first_point":
        return "校准 DER"
    return route.der_connection_mode


def _eosid_geometry_label(route) -> str:
    if route.has_kml_boundary:
        return "KML 保护区"
    return "中心线自动生成"


def _format_optional_ft(value: float | None) -> str:
    return "未提供" if value is None else f"{value:g} ft"


def _faa_agl_height(record: FaaCaseRecord) -> float | None:
    return (
        record.agl_structure_height_determined_ft
        if record.agl_structure_height_determined_ft is not None
        else record.agl_structure_height_ft
    )
