"""Composite panels used by the main desktop window."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QStyle,
    QHeaderView,
    QTableWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from runway_path_builder.ui.aip_runway_table import AipRunwayTable
from runway_path_builder.ui.controls import configure_button, number_spin
from runway_path_builder.ui.faa_batch_table import FaaBatchTable
from runway_path_builder.ui.result_tables import ObstacleResultTable
from runway_path_builder.ui.runway_table import RunwayTable


@dataclass(frozen=True)
class NavDatabasePanel:
    box: QGroupBox
    database_combo: QComboBox
    status_label: QLabel
    manage_button: QPushButton
    manage_dialog: QDialog
    manage_database_combo: QComboBox
    import_button: QPushButton
    delete_button: QPushButton


@dataclass(frozen=True)
class NavigationButtons:
    path_area_button: QPushButton
    manual_obstacle_button: QPushButton
    aip_obstacle_button: QPushButton


@dataclass(frozen=True)
class ProtectionPanel:
    box: QGroupBox
    dialog: QDialog
    open_button: QPushButton
    summary_label: QLabel
    length_spin: object
    initial_width_spin: object
    splay_spin: object
    max_width_spin: object
    step_spin: object
    climb_gradient_spin: object
    vertical_clearance_spin: object


@dataclass(frozen=True)
class OutputPanel:
    box: QGroupBox
    output_dir_edit: QLineEdit
    browse_output_button: QPushButton
    open_output_button: QPushButton


@dataclass(frozen=True)
class PathAreaScreen:
    page: QWidget
    airport_combo: QComboBox
    airport_list_button: QPushButton
    load_runways_button: QPushButton
    runway_table: RunwayTable
    generate_single_button: QPushButton
    generate_combined_button: QPushButton


@dataclass(frozen=True)
class ManualObstacleScreen:
    page: QWidget
    input_mode_combo: QComboBox
    coordinate_box: QGroupBox
    coordinate_edit: QLineEdit
    faa_box: QGroupBox
    faa_asn_edit: QLineEdit
    faa_lookup_button: QPushButton
    faa_summary_label: QLabel
    faa_batch_table: FaaBatchTable
    faa_retry_button: QPushButton
    faa_manifest_button: QPushButton
    polar_box: QGroupBox
    polar_airport_combo: QComboBox
    polar_runway_combo: QComboBox
    polar_bearing_edit: QTextEdit
    polar_distance_edit: QTextEdit
    reference_polar_box: QGroupBox
    reference_polar_airport_combo: QComboBox
    reference_polar_coordinate_edit: QLineEdit
    reference_polar_magnetic_variation_edit: QLineEdit
    reference_polar_bearing_edit: QTextEdit
    reference_polar_distance_edit: QTextEdit
    eosid_summary_label: QLabel
    eosid_manage_button: QPushButton
    eosid_dialog: QDialog
    eosid_airport_combo: QComboBox
    eosid_runway_combo: QComboBox
    eosid_name_edit: QLineEdit
    eosid_file_edit: QLineEdit
    eosid_browse_button: QPushButton
    eosid_import_button: QPushButton
    eosid_table: QTableWidget
    eosid_delete_button: QPushButton
    height_box: QGroupBox
    elevation_label: QLabel
    elevation_edit: QLineEdit
    elevation_unit_combo: QComboBox
    result_table: ObstacleResultTable
    screen_button: QPushButton
    final_check_button: QPushButton
    select_all_result_button: QPushButton
    export_selected_button: QPushButton
    export_all_button: QPushButton


@dataclass(frozen=True)
class AipObstacleScreen:
    page: QWidget
    excel_path_edit: QLineEdit
    browse_excel_button: QPushButton
    arp_coordinate_edit: QLineEdit
    airport_combo: QComboBox
    airport_list_button: QPushButton
    load_runways_button: QPushButton
    airport_label: QLabel
    magnetic_variation_summary_label: QLabel
    magnetic_variation_button: QPushButton
    magnetic_variation_dialog: QDialog
    magnetic_variation_spin: object
    runway_table: AipRunwayTable
    result_table: ObstacleResultTable
    check_button: QPushButton


@dataclass(frozen=True)
class LogPanel:
    box: QGroupBox
    log_edit: QTextEdit


@dataclass(frozen=True)
class MainWindowPanels:
    central_widget: QWidget
    stack: QStackedWidget
    navigation: NavigationButtons
    nav_database: NavDatabasePanel
    output: OutputPanel
    protection: ProtectionPanel
    path_area: PathAreaScreen
    manual_obstacle: ManualObstacleScreen
    aip_obstacle: AipObstacleScreen
    log: LogPanel


def build_main_panels(owner: QWidget) -> MainWindowPanels:
    """Build the main window layout and return handles to interactive widgets."""
    central = QWidget()
    root = QHBoxLayout(central)
    root.setContentsMargins(14, 14, 14, 12)
    root.setSpacing(12)

    sidebar = QWidget()
    sidebar.setMinimumWidth(285)
    sidebar.setMaximumWidth(340)
    sidebar_layout = QVBoxLayout(sidebar)
    sidebar_layout.setContentsMargins(0, 0, 0, 0)
    sidebar_layout.setSpacing(10)

    nav_database = _build_nav_database_panel(owner)
    navigation = _build_navigation_buttons(owner)
    output = _build_output_panel(owner)
    protection = _build_protection_panel(owner)
    log = _build_log_panel()

    sidebar_layout.addWidget(nav_database.box)
    sidebar_layout.addWidget(navigation.path_area_button)
    sidebar_layout.addWidget(navigation.manual_obstacle_button)
    sidebar_layout.addWidget(navigation.aip_obstacle_button)
    sidebar_layout.addWidget(output.box)
    sidebar_layout.addWidget(protection.box)
    sidebar_layout.addWidget(log.box, 1)

    stack = QStackedWidget()
    path_area = _build_path_area_screen(owner)
    manual_obstacle = _build_manual_obstacle_screen(owner)
    aip_obstacle = _build_aip_obstacle_screen(owner)
    stack.addWidget(path_area.page)
    stack.addWidget(manual_obstacle.page)
    stack.addWidget(aip_obstacle.page)

    root.addWidget(sidebar)
    root.addWidget(stack, 1)

    return MainWindowPanels(
        central_widget=central,
        stack=stack,
        navigation=navigation,
        nav_database=nav_database,
        output=output,
        protection=protection,
        path_area=path_area,
        manual_obstacle=manual_obstacle,
        aip_obstacle=aip_obstacle,
        log=log,
    )


def _build_nav_database_panel(owner: QWidget) -> NavDatabasePanel:
    database_combo = QComboBox()
    database_combo.setToolTip("选择已导入到软件内部的导航数据库")
    status_label = QLabel("当前导航库：未导入")
    status_label.setObjectName("navDatabaseStatus")
    status_label.setWordWrap(True)
    manage_button = QPushButton("导航库管理")
    configure_button(
        owner,
        manage_button,
        QStyle.StandardPixmap.SP_FileDialogDetailedView,
        role="secondary",
        tooltip="展开导入和删除导航库操作",
    )
    manage_button.setToolTip("打开导航数据库导入和删除窗口")
    import_button = QPushButton("导入导航数据库")
    configure_button(
        owner,
        import_button,
        QStyle.StandardPixmap.SP_DialogOpenButton,
        role="primary",
        tooltip="导入 SQLite 或 OneNav+ CSV，软件会复制到内部数据目录",
    )
    delete_button = QPushButton("删除当前导航库")
    configure_button(
        owner,
        delete_button,
        QStyle.StandardPixmap.SP_TrashIcon,
        role="secondary",
        tooltip="删除当前选中的软件内部导航库副本，不删除原始文件",
    )
    delete_button.setEnabled(False)

    box = QGroupBox("导航数据库")
    layout = QVBoxLayout(box)
    layout.setContentsMargins(14, 16, 14, 14)
    layout.setSpacing(8)
    layout.addWidget(status_label)
    layout.addWidget(database_combo)
    layout.addWidget(manage_button)

    manage_database_combo = QComboBox()
    manage_database_combo.setToolTip(database_combo.toolTip())
    manage_dialog = QDialog(owner)
    manage_dialog.setWindowTitle(manage_button.text())
    manage_dialog.setModal(True)
    manage_dialog.resize(520, 240)
    manage_layout = QVBoxLayout(manage_dialog)
    manage_layout.setContentsMargins(18, 18, 18, 14)
    manage_layout.setSpacing(12)

    selector_box = QGroupBox("已导入导航库")
    selector_layout = QVBoxLayout(selector_box)
    selector_layout.setContentsMargins(16, 18, 16, 16)
    selector_layout.setSpacing(8)
    selector_layout.addWidget(manage_database_combo)
    manage_layout.addWidget(selector_box)

    action_row = QWidget()
    action_layout = QHBoxLayout(action_row)
    action_layout.setContentsMargins(0, 0, 0, 0)
    action_layout.setSpacing(10)
    action_layout.addWidget(import_button)
    action_layout.addWidget(delete_button)
    manage_layout.addWidget(action_row)
    manage_layout.addStretch(1)

    button_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
    button_box.rejected.connect(manage_dialog.reject)
    manage_layout.addWidget(button_box)
    return NavDatabasePanel(
        box=box,
        database_combo=database_combo,
        status_label=status_label,
        manage_button=manage_button,
        manage_dialog=manage_dialog,
        manage_database_combo=manage_database_combo,
        import_button=import_button,
        delete_button=delete_button,
    )


def _build_navigation_buttons(owner: QWidget) -> NavigationButtons:
    path_area_button = QPushButton("起飞航径区 KML")
    manual_obstacle_button = QPushButton("障碍物手动筛选")
    aip_obstacle_button = QPushButton("机场 AIP 障碍物")
    for button in (path_area_button, manual_obstacle_button, aip_obstacle_button):
        configure_button(
            owner,
            button,
            QStyle.StandardPixmap.SP_ArrowRight,
            role="secondary",
        )
        button.setCheckable(True)
        button.setMinimumHeight(38)
    path_area_button.setChecked(True)
    return NavigationButtons(
        path_area_button=path_area_button,
        manual_obstacle_button=manual_obstacle_button,
        aip_obstacle_button=aip_obstacle_button,
    )


def _build_output_panel(owner: QWidget) -> OutputPanel:
    output_dir_edit = QLineEdit()
    output_dir_edit.setPlaceholderText("output")
    output_dir_edit.setClearButtonEnabled(True)
    browse_output_button = QPushButton("选择输出目录")
    open_output_button = QPushButton("打开输出目录")
    configure_button(
        owner,
        browse_output_button,
        QStyle.StandardPixmap.SP_DirOpenIcon,
        tooltip="选择 Excel 和 KML 输出目录",
    )
    configure_button(
        owner,
        open_output_button,
        QStyle.StandardPixmap.SP_DirIcon,
        role="secondary",
        tooltip="打开最近一次实际输出目录",
    )

    box = QGroupBox("输出")
    layout = QVBoxLayout(box)
    layout.setContentsMargins(14, 16, 14, 14)
    layout.setSpacing(8)
    layout.addWidget(output_dir_edit)
    layout.addWidget(browse_output_button)
    layout.addWidget(open_output_button)
    return OutputPanel(
        box=box,
        output_dir_edit=output_dir_edit,
        browse_output_button=browse_output_button,
        open_output_button=open_output_button,
    )


def _build_protection_panel(owner: QWidget) -> ProtectionPanel:
    box = QGroupBox("保护区参数")
    length_spin = number_spin(1.0, 1_000_000.0, 100_000.0, 0, " m")
    initial_width_spin = number_spin(0.0, 20_000.0, 90.0, 1, " m")
    splay_spin = number_spin(0.0, 10.0, 0.125, 3, "", single_step=0.001)
    max_width_spin = number_spin(0.0, 50_000.0, 900.0, 1, " m")
    step_spin = number_spin(1.0, 50_000.0, 250.0, 0, " m")
    climb_gradient_spin = number_spin(0.0, 100.0, 1.2, 3, " %", single_step=0.1)
    vertical_clearance_spin = number_spin(0.0, 10_000.0, 0.0, 1, " m")

    summary_label = QLabel()
    summary_label.setObjectName("protectionSummary")
    summary_label.setWordWrap(True)
    open_button = QPushButton("设置保护区参数")
    configure_button(
        owner,
        open_button,
        QStyle.StandardPixmap.SP_FileDialogDetailedView,
        role="secondary",
        tooltip="打开保护区参数设置弹窗",
    )

    layout = QVBoxLayout(box)
    layout.setContentsMargins(14, 16, 14, 14)
    layout.setSpacing(8)
    layout.addWidget(summary_label)
    layout.addWidget(open_button)

    dialog = QDialog(owner)
    dialog.setWindowTitle("保护区参数")
    dialog.setModal(True)
    dialog.resize(520, 360)
    dialog_layout = QVBoxLayout(dialog)
    dialog_layout.setContentsMargins(18, 18, 18, 14)
    dialog_layout.setSpacing(14)

    form = QGroupBox("航径区和垂直剖面")
    form_layout = QGridLayout(form)
    form_layout.setContentsMargins(16, 18, 16, 16)
    form_layout.setHorizontalSpacing(12)
    form_layout.setVerticalSpacing(10)
    form_layout.setColumnStretch(1, 1)
    _add_dialog_parameter(form_layout, 0, "长度", length_spin)
    _add_dialog_parameter(form_layout, 1, "起点半宽", initial_width_spin)
    _add_dialog_parameter(form_layout, 2, "扩张率", splay_spin)
    _add_dialog_parameter(form_layout, 3, "最大半宽", max_width_spin)
    _add_dialog_parameter(form_layout, 4, "采样间距", step_spin)
    _add_dialog_parameter(form_layout, 5, "爬升坡度", climb_gradient_spin)
    _add_dialog_parameter(form_layout, 6, "净空裕度", vertical_clearance_spin)
    dialog_layout.addWidget(form)

    button_box = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
    )
    button_box.accepted.connect(dialog.accept)
    button_box.rejected.connect(dialog.reject)
    dialog_layout.addWidget(button_box)

    return ProtectionPanel(
        box=box,
        dialog=dialog,
        open_button=open_button,
        summary_label=summary_label,
        length_spin=length_spin,
        initial_width_spin=initial_width_spin,
        splay_spin=splay_spin,
        max_width_spin=max_width_spin,
        step_spin=step_spin,
        climb_gradient_spin=climb_gradient_spin,
        vertical_clearance_spin=vertical_clearance_spin,
    )


def _add_dialog_parameter(layout: QGridLayout, row: int, label_text: str, field: QWidget) -> None:
    label = QLabel(label_text)
    label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    layout.addWidget(label, row, 0)
    layout.addWidget(field, row, 1)


def _build_path_area_screen(owner: QWidget) -> PathAreaScreen:
    page = _scroll_page()
    layout = page.widget().layout()

    airport_combo = QComboBox()
    airport_combo.setObjectName("airportCombo")
    airport_combo.setEditable(True)
    airport_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
    airport_combo.setMaxVisibleItems(20)
    airport_line_edit = airport_combo.lineEdit()
    if airport_line_edit is not None:
        airport_line_edit.setMaxLength(4)
        airport_line_edit.setPlaceholderText("选择/输入机场 ICAO")
    airport_list_button = QPushButton("机场列表")
    load_runways_button = QPushButton("读取跑道")
    generate_single_button = QPushButton("生成选中单跑道 KML")
    generate_combined_button = QPushButton("生成选中跑道合一 KML")
    configure_button(owner, airport_list_button, QStyle.StandardPixmap.SP_ArrowDown, role="secondary")
    configure_button(owner, load_runways_button, QStyle.StandardPixmap.SP_BrowserReload, role="secondary")
    configure_button(owner, generate_single_button, QStyle.StandardPixmap.SP_DialogApplyButton, role="primary")
    configure_button(owner, generate_combined_button, QStyle.StandardPixmap.SP_DialogApplyButton, role="primary")

    controls_box = QGroupBox("机场与跑道")
    controls_layout = QGridLayout(controls_box)
    controls_layout.setContentsMargins(14, 16, 14, 14)
    controls_layout.setHorizontalSpacing(10)
    controls_layout.setVerticalSpacing(10)
    controls_layout.setColumnStretch(1, 1)
    controls_layout.addWidget(QLabel("机场ICAO"), 0, 0)
    controls_layout.addWidget(airport_combo, 0, 1)
    controls_layout.addWidget(airport_list_button, 0, 2)
    controls_layout.addWidget(load_runways_button, 0, 3)
    controls_layout.addWidget(QLabel("勾选需要生成的跑道；偏置和净空道可按跑道填写。"), 1, 0, 1, 4)

    runway_table = RunwayTable()
    action_box = QGroupBox("生成")
    action_layout = QHBoxLayout(action_box)
    action_layout.setContentsMargins(14, 16, 14, 14)
    action_layout.addWidget(generate_single_button)
    action_layout.addWidget(generate_combined_button)
    action_layout.addStretch(1)

    layout.addWidget(_title("起飞航径区 KML"))
    layout.addWidget(controls_box)
    layout.addWidget(runway_table, 1)
    layout.addWidget(action_box)

    return PathAreaScreen(
        page=page,
        airport_combo=airport_combo,
        airport_list_button=airport_list_button,
        load_runways_button=load_runways_button,
        runway_table=runway_table,
        generate_single_button=generate_single_button,
        generate_combined_button=generate_combined_button,
    )


def _build_manual_obstacle_screen(owner: QWidget) -> ManualObstacleScreen:
    page = _scroll_page()
    layout = page.widget().layout()

    input_mode_combo = QComboBox()
    input_mode_combo.addItem("经纬度坐标", "coordinate")
    input_mode_combo.addItem("FAA ASN 编号", "faa_asn")
    input_mode_combo.addItem("跑道入口磁方位距离", "runway_polar")
    input_mode_combo.addItem("基准点磁方位距离", "reference_polar")
    coordinate_edit = QLineEdit()
    faa_asn_edit = QLineEdit()
    faa_asn_edit.setPlaceholderText("例如 2026-AWP-13311-OE 或 2026-AWP-1326 THRU 1330-NRA")
    faa_lookup_button = QPushButton("查询 FAA")
    configure_button(owner, faa_lookup_button, QStyle.StandardPixmap.SP_BrowserReload, role="primary")
    faa_summary_label = QLabel("输入 ASN 后查询 FAA OE/AAA 公开记录。")
    faa_summary_label.setWordWrap(True)
    faa_summary_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    faa_batch_table = FaaBatchTable()
    faa_batch_table.setVisible(False)
    faa_retry_button = QPushButton("重试失败 / 未查询编号")
    faa_manifest_button = QPushButton("导出编号清单")
    configure_button(owner, faa_retry_button, QStyle.StandardPixmap.SP_BrowserReload, role="secondary")
    configure_button(owner, faa_manifest_button, QStyle.StandardPixmap.SP_DialogSaveButton, role="secondary")
    faa_retry_button.setVisible(False)
    faa_manifest_button.setVisible(False)
    polar_airport_combo = QComboBox()
    polar_airport_combo.setEditable(True)
    polar_airport_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
    polar_airport_line_edit = polar_airport_combo.lineEdit()
    if polar_airport_line_edit is not None:
        polar_airport_line_edit.setMaxLength(4)
        polar_airport_line_edit.setPlaceholderText("机场 ICAO")
    polar_runway_combo = QComboBox()
    polar_runway_combo.setEditable(True)
    polar_runway_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
    polar_runway_line_edit = polar_runway_combo.lineEdit()
    if polar_runway_line_edit is not None:
        polar_runway_line_edit.setPlaceholderText("跑道入口，例如 30R")
    polar_bearing_edit = QTextEdit()
    polar_bearing_edit.setAcceptRichText(False)
    polar_bearing_edit.setMinimumHeight(92)
    polar_bearing_edit.setMaximumHeight(145)
    polar_bearing_edit.setPlaceholderText("每行一个磁方位，例如：\n92\n67")
    polar_distance_edit = QTextEdit()
    polar_distance_edit.setAcceptRichText(False)
    polar_distance_edit.setMinimumHeight(92)
    polar_distance_edit.setMaximumHeight(145)
    polar_distance_edit.setPlaceholderText("每行一个距离(m)，例如：\n527\n606")
    reference_polar_airport_combo = QComboBox()
    reference_polar_airport_combo.setEditable(True)
    reference_polar_airport_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
    reference_polar_airport_line_edit = reference_polar_airport_combo.lineEdit()
    if reference_polar_airport_line_edit is not None:
        reference_polar_airport_line_edit.setMaxLength(4)
        reference_polar_airport_line_edit.setPlaceholderText("机场 ICAO")
    reference_polar_coordinate_edit = QLineEdit()
    reference_polar_coordinate_edit.setPlaceholderText("基准点经纬度，例如 N363048E1033715")
    reference_polar_magnetic_variation_edit = QLineEdit()
    reference_polar_magnetic_variation_edit.setPlaceholderText("磁差，东正西负；默认读取导航库")
    reference_polar_bearing_edit = QTextEdit()
    reference_polar_bearing_edit.setAcceptRichText(False)
    reference_polar_bearing_edit.setMinimumHeight(92)
    reference_polar_bearing_edit.setMaximumHeight(145)
    reference_polar_bearing_edit.setPlaceholderText("每行一个磁方位，例如：\n92\n67")
    reference_polar_distance_edit = QTextEdit()
    reference_polar_distance_edit.setAcceptRichText(False)
    reference_polar_distance_edit.setMinimumHeight(92)
    reference_polar_distance_edit.setMaximumHeight(145)
    reference_polar_distance_edit.setPlaceholderText("每行一个距离(m)，例如：\n527\n606")
    elevation_edit = QLineEdit()
    elevation_unit_combo = QComboBox()
    elevation_unit_combo.addItem("英尺 ft", "ft")
    elevation_unit_combo.addItem("米 m", "m")
    coordinate_edit.setPlaceholderText("粘贴一行坐标，例如 36.476861, 103.652528 或 N362836.7 E1033909.1")
    elevation_edit.setPlaceholderText("障碍物海拔高度")
    screen_button = QPushButton("初筛保护区")
    final_check_button = QPushButton("计算高度")
    select_all_result_button = QPushButton("全选结果")
    export_selected_button = QPushButton("导出选中结果")
    export_all_button = QPushButton("导出全部结果")
    configure_button(owner, screen_button, QStyle.StandardPixmap.SP_DialogApplyButton, role="primary")
    configure_button(owner, final_check_button, QStyle.StandardPixmap.SP_DialogApplyButton, role="primary")
    configure_button(owner, select_all_result_button, QStyle.StandardPixmap.SP_FileDialogDetailedView, role="secondary")
    configure_button(owner, export_selected_button, QStyle.StandardPixmap.SP_DialogSaveButton, role="secondary")
    configure_button(owner, export_all_button, QStyle.StandardPixmap.SP_DialogSaveButton, role="secondary")
    final_check_button.setEnabled(False)
    select_all_result_button.setEnabled(False)
    export_selected_button.setEnabled(False)
    export_all_button.setEnabled(False)
    eosid_summary_label = QLabel("EOSID 轨迹：0 条")
    eosid_summary_label.setObjectName("protectionSummary")
    eosid_summary_label.setWordWrap(True)
    eosid_manage_button = QPushButton("EOSID 轨迹管理")
    configure_button(
        owner,
        eosid_manage_button,
        QStyle.StandardPixmap.SP_FileDialogDetailedView,
        role="secondary",
        tooltip="导入或删除按机场和跑道保存的 EOSID KML 轨迹",
    )

    mode_box = QGroupBox("障碍物定位方式")
    mode_layout = QGridLayout(mode_box)
    mode_layout.setContentsMargins(14, 16, 14, 14)
    mode_layout.setHorizontalSpacing(10)
    mode_layout.setVerticalSpacing(10)
    mode_layout.setColumnStretch(1, 1)
    mode_layout.addWidget(QLabel("输入方式"), 0, 0)
    mode_layout.addWidget(input_mode_combo, 0, 1)
    mode_layout.addWidget(QLabel("初筛检索障碍物附近 100 km 跑道端点；当前库无水平命中时自动补查其他已导入库。"), 1, 0, 1, 2)

    eosid_box = QGroupBox("EOSID 轨迹")
    eosid_layout = QGridLayout(eosid_box)
    eosid_layout.setContentsMargins(14, 16, 14, 14)
    eosid_layout.setHorizontalSpacing(10)
    eosid_layout.setVerticalSpacing(10)
    eosid_layout.setColumnStretch(0, 1)
    eosid_layout.addWidget(eosid_summary_label, 0, 0)
    eosid_layout.addWidget(eosid_manage_button, 0, 1)

    input_box = QGroupBox("障碍物坐标初筛")
    input_layout = QGridLayout(input_box)
    input_layout.setContentsMargins(14, 16, 14, 14)
    input_layout.setHorizontalSpacing(10)
    input_layout.setVerticalSpacing(10)
    input_layout.setColumnStretch(1, 1)
    input_layout.addWidget(QLabel("经纬度"), 0, 0)
    input_layout.addWidget(coordinate_edit, 0, 1)
    input_layout.addWidget(QLabel("检索范围：障碍物附近 100 km 跑道端点；当前库无命中时自动补查其他已导入库。"), 1, 0, 1, 2)

    faa_box = QGroupBox("FAA ASN 障碍物")
    faa_layout = QGridLayout(faa_box)
    faa_layout.setContentsMargins(14, 16, 14, 14)
    faa_layout.setHorizontalSpacing(10)
    faa_layout.setVerticalSpacing(10)
    faa_layout.setColumnStretch(1, 1)
    faa_layout.addWidget(QLabel("FAA ASN"), 0, 0)
    faa_layout.addWidget(faa_asn_edit, 0, 1)
    faa_layout.addWidget(faa_lookup_button, 0, 2)
    faa_layout.addWidget(faa_summary_label, 1, 0, 1, 3)
    faa_layout.addWidget(faa_batch_table, 2, 0, 1, 3)
    faa_layout.addWidget(faa_retry_button, 3, 1)
    faa_layout.addWidget(faa_manifest_button, 3, 2)
    faa_box.setVisible(False)

    polar_box = QGroupBox("跑道入口磁方位距离")
    polar_layout = QGridLayout(polar_box)
    polar_layout.setContentsMargins(14, 16, 14, 14)
    polar_layout.setHorizontalSpacing(10)
    polar_layout.setVerticalSpacing(10)
    polar_layout.setColumnStretch(1, 1)
    polar_layout.setColumnStretch(3, 1)
    polar_layout.addWidget(QLabel("机场 ICAO"), 0, 0)
    polar_layout.addWidget(polar_airport_combo, 0, 1)
    polar_layout.addWidget(QLabel("跑道入口"), 0, 2)
    polar_layout.addWidget(polar_runway_combo, 0, 3)
    polar_layout.addWidget(QLabel("磁方位(度)"), 1, 0)
    polar_layout.addWidget(polar_bearing_edit, 1, 1)
    polar_layout.addWidget(QLabel("距离(m)"), 1, 2)
    polar_layout.addWidget(polar_distance_edit, 1, 3)
    polar_layout.addWidget(QLabel("每行一组，左右两列按行配对；跑道入口仅用于反算坐标，反算后按现有附近跑道初筛。"), 2, 0, 1, 4)
    polar_box.setVisible(False)

    reference_polar_box = QGroupBox("基准点磁方位距离")
    reference_polar_layout = QGridLayout(reference_polar_box)
    reference_polar_layout.setContentsMargins(14, 16, 14, 14)
    reference_polar_layout.setHorizontalSpacing(10)
    reference_polar_layout.setVerticalSpacing(10)
    reference_polar_layout.setColumnStretch(1, 1)
    reference_polar_layout.setColumnStretch(3, 1)
    reference_polar_layout.addWidget(QLabel("机场 ICAO"), 0, 0)
    reference_polar_layout.addWidget(reference_polar_airport_combo, 0, 1)
    reference_polar_layout.addWidget(QLabel("机场磁差"), 0, 2)
    reference_polar_layout.addWidget(reference_polar_magnetic_variation_edit, 0, 3)
    reference_polar_layout.addWidget(QLabel("基准点经纬度"), 1, 0)
    reference_polar_layout.addWidget(reference_polar_coordinate_edit, 1, 1, 1, 3)
    reference_polar_layout.addWidget(QLabel("磁方位(度)"), 2, 0)
    reference_polar_layout.addWidget(reference_polar_bearing_edit, 2, 1)
    reference_polar_layout.addWidget(QLabel("距离(m)"), 2, 2)
    reference_polar_layout.addWidget(reference_polar_distance_edit, 2, 3)
    reference_polar_layout.addWidget(QLabel("每行一组，左右两列按行配对；磁差默认来自导航库，可手工修改，东磁差为正、西磁差为负。"), 3, 0, 1, 4)
    reference_polar_box.setVisible(False)

    height_box = QGroupBox("高度复核")
    height_layout = QGridLayout(height_box)
    height_layout.setContentsMargins(14, 16, 14, 14)
    height_layout.setHorizontalSpacing(10)
    height_layout.setVerticalSpacing(10)
    height_layout.setColumnStretch(1, 1)
    elevation_label = QLabel("海拔高度")
    height_layout.addWidget(elevation_label, 0, 0)
    height_layout.addWidget(elevation_edit, 0, 1)
    height_layout.addWidget(elevation_unit_combo, 0, 2)
    height_layout.addWidget(final_check_button, 1, 1, 1, 2)
    result_action_row = QWidget()
    result_action_layout = QHBoxLayout(result_action_row)
    result_action_layout.setContentsMargins(0, 0, 0, 0)
    result_action_layout.setSpacing(10)
    for button in (select_all_result_button, export_selected_button, export_all_button):
        button.setMinimumHeight(36)
        result_action_layout.addWidget(button, 1)
    height_layout.addWidget(result_action_row, 2, 0, 1, 3)
    height_box.setVisible(False)

    eosid_dialog = QDialog(owner)
    eosid_dialog.setWindowTitle("EOSID 轨迹管理")
    eosid_dialog.setModal(True)
    eosid_dialog.resize(780, 460)
    eosid_dialog_layout = QVBoxLayout(eosid_dialog)
    eosid_dialog_layout.setContentsMargins(18, 18, 18, 14)
    eosid_dialog_layout.setSpacing(12)

    eosid_import_box = QGroupBox("导入轨迹")
    eosid_import_layout = QGridLayout(eosid_import_box)
    eosid_import_layout.setContentsMargins(16, 18, 16, 16)
    eosid_import_layout.setHorizontalSpacing(10)
    eosid_import_layout.setVerticalSpacing(10)
    eosid_import_layout.setColumnStretch(1, 1)
    eosid_airport_combo = QComboBox()
    eosid_airport_combo.setEditable(True)
    eosid_airport_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
    eosid_airport_line_edit = eosid_airport_combo.lineEdit()
    if eosid_airport_line_edit is not None:
        eosid_airport_line_edit.setMaxLength(4)
        eosid_airport_line_edit.setPlaceholderText("机场 ICAO")
    eosid_runway_combo = QComboBox()
    eosid_runway_combo.setEditable(True)
    eosid_runway_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
    eosid_runway_line_edit = eosid_runway_combo.lineEdit()
    if eosid_runway_line_edit is not None:
        eosid_runway_line_edit.setPlaceholderText("跑道，例如 09")
    eosid_name_edit = QLineEdit()
    eosid_name_edit.setPlaceholderText("EOSID 名称")
    eosid_file_edit = QLineEdit()
    eosid_file_edit.setPlaceholderText("*.kml")
    eosid_file_edit.setClearButtonEnabled(True)
    eosid_browse_button = QPushButton("选择 KML")
    eosid_import_button = QPushButton("导入 EOSID")
    configure_button(owner, eosid_browse_button, QStyle.StandardPixmap.SP_DialogOpenButton, role="secondary")
    configure_button(owner, eosid_import_button, QStyle.StandardPixmap.SP_DialogApplyButton, role="primary")
    eosid_import_layout.addWidget(QLabel("机场 ICAO"), 0, 0)
    eosid_import_layout.addWidget(eosid_airport_combo, 0, 1)
    eosid_import_layout.addWidget(QLabel("跑道"), 0, 2)
    eosid_import_layout.addWidget(eosid_runway_combo, 0, 3)
    eosid_import_layout.addWidget(QLabel("EOSID 名称"), 1, 0)
    eosid_import_layout.addWidget(eosid_name_edit, 1, 1, 1, 3)
    eosid_import_layout.addWidget(QLabel("KML"), 2, 0)
    eosid_import_layout.addWidget(eosid_file_edit, 2, 1, 1, 2)
    eosid_import_layout.addWidget(eosid_browse_button, 2, 3)
    eosid_import_layout.addWidget(eosid_import_button, 3, 3)
    eosid_dialog_layout.addWidget(eosid_import_box)

    eosid_table = QTableWidget(0, 7)
    eosid_table.setHorizontalHeaderLabels(["机场", "跑道", "EOSID", "点数", "保护区来源", "DER 连接", "导入时间"])
    eosid_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    eosid_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    eosid_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    eosid_table.setAlternatingRowColors(True)
    eosid_table.verticalHeader().setVisible(False)
    eosid_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    eosid_table.horizontalHeader().setStretchLastSection(True)
    eosid_delete_button = QPushButton("删除选中轨迹")
    configure_button(owner, eosid_delete_button, QStyle.StandardPixmap.SP_TrashIcon, role="secondary")
    eosid_dialog_layout.addWidget(eosid_table, 1)
    eosid_dialog_layout.addWidget(eosid_delete_button)
    eosid_button_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
    eosid_button_box.rejected.connect(eosid_dialog.reject)
    eosid_dialog_layout.addWidget(eosid_button_box)

    result_table = ObstacleResultTable()
    layout.addWidget(_title("障碍物手动筛选"))
    layout.addWidget(mode_box)
    layout.addWidget(eosid_box)
    layout.addWidget(input_box)
    layout.addWidget(faa_box)
    layout.addWidget(polar_box)
    layout.addWidget(reference_polar_box)
    layout.addWidget(screen_button)
    layout.addWidget(height_box)
    layout.addWidget(result_table, 1)
    return ManualObstacleScreen(
        page=page,
        input_mode_combo=input_mode_combo,
        coordinate_box=input_box,
        coordinate_edit=coordinate_edit,
        faa_box=faa_box,
        faa_asn_edit=faa_asn_edit,
        faa_lookup_button=faa_lookup_button,
        faa_summary_label=faa_summary_label,
        faa_batch_table=faa_batch_table,
        faa_retry_button=faa_retry_button,
        faa_manifest_button=faa_manifest_button,
        polar_box=polar_box,
        polar_airport_combo=polar_airport_combo,
        polar_runway_combo=polar_runway_combo,
        polar_bearing_edit=polar_bearing_edit,
        polar_distance_edit=polar_distance_edit,
        reference_polar_box=reference_polar_box,
        reference_polar_airport_combo=reference_polar_airport_combo,
        reference_polar_coordinate_edit=reference_polar_coordinate_edit,
        reference_polar_magnetic_variation_edit=reference_polar_magnetic_variation_edit,
        reference_polar_bearing_edit=reference_polar_bearing_edit,
        reference_polar_distance_edit=reference_polar_distance_edit,
        eosid_summary_label=eosid_summary_label,
        eosid_manage_button=eosid_manage_button,
        eosid_dialog=eosid_dialog,
        eosid_airport_combo=eosid_airport_combo,
        eosid_runway_combo=eosid_runway_combo,
        eosid_name_edit=eosid_name_edit,
        eosid_file_edit=eosid_file_edit,
        eosid_browse_button=eosid_browse_button,
        eosid_import_button=eosid_import_button,
        eosid_table=eosid_table,
        eosid_delete_button=eosid_delete_button,
        height_box=height_box,
        elevation_label=elevation_label,
        elevation_edit=elevation_edit,
        elevation_unit_combo=elevation_unit_combo,
        result_table=result_table,
        screen_button=screen_button,
        final_check_button=final_check_button,
        select_all_result_button=select_all_result_button,
        export_selected_button=export_selected_button,
        export_all_button=export_all_button,
    )


def _build_aip_obstacle_screen(owner: QWidget) -> AipObstacleScreen:
    page = _scroll_page()
    layout = page.widget().layout()

    excel_path_edit = QLineEdit()
    excel_path_edit.setPlaceholderText("*.xlsx")
    excel_path_edit.setClearButtonEnabled(True)
    browse_excel_button = QPushButton("选择 Excel")
    configure_button(owner, browse_excel_button, QStyle.StandardPixmap.SP_DialogOpenButton)
    arp_coordinate_edit = QLineEdit()
    arp_coordinate_edit.setPlaceholderText("粘贴基准点经纬度，例如 N363048 E1033715")
    airport_combo = QComboBox()
    airport_combo.setObjectName("aipAirportCombo")
    airport_combo.setEditable(True)
    airport_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
    airport_combo.setMaxVisibleItems(20)
    airport_line_edit = airport_combo.lineEdit()
    if airport_line_edit is not None:
        airport_line_edit.setMaxLength(4)
        airport_line_edit.setPlaceholderText("机场 ICAO，例如 ZLLL")
    airport_list_button = QPushButton("机场列表")
    load_runways_button = QPushButton("读取跑道")
    configure_button(owner, airport_list_button, QStyle.StandardPixmap.SP_ArrowDown, role="secondary")
    configure_button(owner, load_runways_button, QStyle.StandardPixmap.SP_BrowserReload, role="secondary")
    airport_label = QLabel("机场：未读取")
    airport_label.setWordWrap(True)
    magnetic_variation_summary_label = QLabel("磁差：未读取")
    magnetic_variation_summary_label.setObjectName("protectionSummary")
    magnetic_variation_summary_label.setWordWrap(True)
    magnetic_variation_button = QPushButton("磁差设置")
    configure_button(
        owner,
        magnetic_variation_button,
        QStyle.StandardPixmap.SP_FileDialogDetailedView,
        role="secondary",
        tooltip="查看或人工修改本次 AIP 校核使用的机场磁差",
    )
    check_button = QPushButton("校核 AIP 障碍物并导出")
    configure_button(owner, check_button, QStyle.StandardPixmap.SP_DialogApplyButton, role="primary")

    input_box = QGroupBox("AIP 障碍物输入")
    input_layout = QGridLayout(input_box)
    input_layout.setContentsMargins(14, 16, 14, 14)
    input_layout.setHorizontalSpacing(10)
    input_layout.setVerticalSpacing(10)
    input_layout.setColumnStretch(1, 1)
    input_layout.addWidget(QLabel("障碍物 Excel"), 0, 0)
    input_layout.addWidget(excel_path_edit, 0, 1)
    input_layout.addWidget(browse_excel_button, 0, 2)
    input_layout.addWidget(QLabel("基准点经纬度"), 1, 0)
    input_layout.addWidget(arp_coordinate_edit, 1, 1, 1, 2)
    input_layout.addWidget(QLabel("机场名称（ICAO）"), 2, 0)
    input_layout.addWidget(airport_combo, 2, 1)
    input_layout.addWidget(airport_list_button, 2, 2)
    input_layout.addWidget(load_runways_button, 3, 1)
    input_layout.addWidget(magnetic_variation_button, 3, 2)
    input_layout.addWidget(magnetic_variation_summary_label, 4, 0, 1, 3)
    input_layout.addWidget(airport_label, 5, 0, 1, 3)

    magnetic_variation_dialog = QDialog(owner)
    magnetic_variation_dialog.setWindowTitle("磁差设置")
    magnetic_variation_dialog.setModal(True)
    magnetic_variation_dialog.resize(420, 180)
    magnetic_dialog_layout = QVBoxLayout(magnetic_variation_dialog)
    magnetic_dialog_layout.setContentsMargins(18, 18, 18, 14)
    magnetic_dialog_layout.setSpacing(12)
    magnetic_form = QGroupBox("本次 AIP 校核使用的机场磁差")
    magnetic_form_layout = QGridLayout(magnetic_form)
    magnetic_form_layout.setContentsMargins(16, 18, 16, 16)
    magnetic_form_layout.setHorizontalSpacing(12)
    magnetic_variation_spin = number_spin(-180.0, 180.0, 0.0, 3, "°", single_step=0.1)
    magnetic_form_layout.addWidget(QLabel("磁差"), 0, 0)
    magnetic_form_layout.addWidget(magnetic_variation_spin, 0, 1)
    magnetic_form_layout.addWidget(QLabel("东磁差为正数，西磁差为负数。"), 1, 0, 1, 2)
    magnetic_dialog_layout.addWidget(magnetic_form)
    magnetic_button_box = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
    )
    magnetic_button_box.accepted.connect(magnetic_variation_dialog.accept)
    magnetic_button_box.rejected.connect(magnetic_variation_dialog.reject)
    magnetic_dialog_layout.addWidget(magnetic_button_box)

    runway_table = AipRunwayTable()

    result_table = ObstacleResultTable()
    layout.addWidget(_title("机场 AIP 障碍物"))
    layout.addWidget(input_box)
    layout.addWidget(QLabel("读取机场后，勾选需要分析的跑道，并按跑道选择正常/偏置场景、偏置磁方位和净空道。"))
    layout.addWidget(runway_table)
    layout.addWidget(check_button)
    layout.addWidget(result_table, 1)
    return AipObstacleScreen(
        page=page,
        excel_path_edit=excel_path_edit,
        browse_excel_button=browse_excel_button,
        arp_coordinate_edit=arp_coordinate_edit,
        airport_combo=airport_combo,
        airport_list_button=airport_list_button,
        load_runways_button=load_runways_button,
        airport_label=airport_label,
        magnetic_variation_summary_label=magnetic_variation_summary_label,
        magnetic_variation_button=magnetic_variation_button,
        magnetic_variation_dialog=magnetic_variation_dialog,
        magnetic_variation_spin=magnetic_variation_spin,
        runway_table=runway_table,
        result_table=result_table,
        check_button=check_button,
    )


def _build_log_panel() -> LogPanel:
    log_edit = QTextEdit()
    log_edit.setObjectName("logOutput")
    log_edit.setReadOnly(True)
    log_edit.setMinimumHeight(150)

    box = QGroupBox("运行日志")
    layout = QVBoxLayout(box)
    layout.setContentsMargins(14, 16, 14, 14)
    layout.addWidget(log_edit)
    return LogPanel(box=box, log_edit=log_edit)


def _scroll_page() -> QScrollArea:
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.Shape.NoFrame)
    content = QWidget()
    layout = QVBoxLayout(content)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(12)
    scroll.setWidget(content)
    return scroll


def _title(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("screenTitle")
    label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    return label
