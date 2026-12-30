"""Entry window for the Bolometer ASIC function test workflow."""

from __future__ import annotations

import csv
import logging
from collections import deque
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import re
from threading import Event, Thread
from time import monotonic, sleep

from PySide6.QtCharts import QCategoryAxis, QChart, QChartView, QLineSeries, QValueAxis
from PySide6.QtCore import QMargins, Qt, Signal, Slot, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QGridLayout,
    QGroupBox,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLCDNumber,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from bolometer_asic_tcp_settings import BolometerAsicTcpSettingsStore
from datalog import sanitize_path_component
from instruments.bmt_tcp import BmtTcpClient
from instruments.e3648a import E3648A
from instruments.panels.base import InstrumentPanelBase
from instruments.panels.roic_settings_dialogs import (
    RoicDaqSettingsDialog,
    RoicPowerSettingsDialog,
)
from instruments.roic_daq import read_roic_voltages
from save_params import get_save_params

_CLOCK_REPLY = re.compile(
    rb"(PCLK_Check|V_SYNC_Check|H_SYNC_Check),\s*(PASS|FAIL),\s*([0-9]+(?:\.[0-9]+)?)\s*(MHz|kHz|Hz)"
)
_CLOCK_UNITS = {"PCLK_Check": "MHz", "V_SYNC_Check": "Hz", "H_SYNC_Check": "kHz"}
_WRITE_REPLY = re.compile(
    rb"(Write_FF|Write_00),Digital,(PASS|FAIL),Analog,(PASS|FAIL)"
)
_TRANSPARENT_LABEL = "background-color: transparent;"
_BGR_TARGETS = ("0.5", "1", "2", "4")
_BGR_TRIM_CODES = ("0x00", "0x40", "0x80", "0xBF", "0xFF")
_DAC_CODES = ("0x00", "0x09", "0x12", "0x1B", "0x24", "0x2D", "0x36", "0x3F")
_STANDALONE_TIMEOUT_MS = 11_000
logger = logging.getLogger(__name__)
_REGISTER_READS = {
    "Read_Digital": ("Reg_Dig",),
    "Read_Analog": ("Reg_Dig", "Reg_Ana"),
}
_TEST_OPTIONS = (
    ("PCLK", ("PCLK_Check",)),
    ("Reg. Read", ("Read_Digital", "Read_Analog")),
    ("Reg. W/R 0xFF", ("Write_FF",)),
    ("Reg. W/R 0x00", ("Write_00",)),
    ("SYNC", ("Enable_Operation", "V_SYNC_Check", "H_SYNC_Check")),
    ("BGR_Current", ("BGR_Current",)),
    ("DAC", ("DAC",)),
    ("POR", ("POR",)),
)
_TEST_ITEM_CAPTIONS = {
    "Reg. Read": "Read Register",
    "Reg. W/R 0xFF": "Write 0xFF",
    "Reg. W/R 0x00": "Write 0x00",
    "BGR_Current": "BGR",
}


class FunctionTestWindow(InstrumentPanelBase):
    _read_finished = Signal(str, str, str, str)
    _register_received = Signal(str, str, str, str, bool)
    _write_read_row_received = Signal(str, str, str, str, str, bool)
    _bgr_voltage_received = Signal(int, float)
    _bgr_row_received = Signal(int, object)
    _bgr_finished = Signal(str)
    _dac_row_received = Signal(int, object)
    _dac_finished = Signal(object, str)
    _por_finished = Signal(object, str)
    _standalone_finished = Signal(str, str, str, str)
    _psu_op_finished = Signal(str, bool, str)
    _psu_metrics_finished = Signal(object, str)

    def __init__(
        self,
        parent: QWidget | None = None,
        work_dir: Path | None = None,
        tcp_client: BmtTcpClient | None = None,
    ) -> None:
        super().__init__(
            "Bolometer ROIC Function Tester (RPI5)", parent=parent, work_dir=work_dir
        )
        self._tcp_client = tcp_client
        self._roic_settings = BolometerAsicTcpSettingsStore(work_dir)
        self._standalone = False
        self._standalone_starting = False
        self._standalone_cancelled = Event()
        self._standalone_timer = QTimer(self)
        self._standalone_timer.setSingleShot(True)
        self._standalone_timer.timeout.connect(self._on_standalone_timeout)
        self._standalone_daq_device: str | None = None
        self._standalone_finished.connect(self._apply_standalone_result)
        self._psu_op_finished.connect(self._on_psu_op_done)
        self._psu_metrics_finished.connect(self._on_psu_metrics_done)
        self._psu_busy = False
        self._psu_output_on = False
        self._por_voltage: float | None = None
        self._reply_buffer = b""
        self._clock_rows: dict[str, tuple[QLCDNumber, QLabel, QLabel]] = {}
        self._pending_checks: deque[str] = deque()
        self._current_checks: tuple[str, ...] = ()
        self._pclk_frequency_mhz: str | None = None
        self._sync_frequencies_hz: dict[str, str] = {}
        self._dac_measurements: list[list[float]] | None = None
        self._expected_dac_dig_values: dict[int, int] = {}
        self._expected_dac_dig_0x31: int | None = None
        self._checking_dac_values = False
        self._write_read_status: dict[str, tuple[str, str]] = {}
        self._write_read_rows: dict[str, dict[str, list[tuple[str, str, str]]]] = {}
        self._read_register_snapshot: dict[str, list[tuple[str, str, str]]] | None = (
            None
        )
        self._active_sequence: QPushButton | None = None
        self._command_buttons: list[QPushButton] = []
        self._clock_check_buttons: list[QPushButton] = []
        self._read_finished.connect(self._apply_read_result)
        self._register_received.connect(self._append_register)
        self._write_read_row_received.connect(self._append_write_read_row)
        self._register_has_failure = False
        self._register_passed: dict[str, bool | None] = {
            check: None for check in _REGISTER_READS
        }
        self._automated_measurement = False
        self._analog_reading = False
        self._bgr_voltage_received.connect(self._apply_bgr_voltage)
        self._bgr_row_received.connect(self._apply_bgr_row)
        self._bgr_finished.connect(self._apply_bgr_finished)
        self._bgr_trim_measurements: list[list[float]] | None = None
        self._dac_row_received.connect(self._apply_dac_row)
        self._dac_finished.connect(self._apply_dac_result)
        self._por_finished.connect(self._apply_por_result)
        self._init_settings_menu()
        root = QWidget(self)
        layout = QHBoxLayout(root)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(16)

        sidebar = QVBoxLayout()
        sidebar.setSpacing(8)
        sections = QVBoxLayout()
        sections.setSpacing(10)
        layout.addLayout(sidebar)
        layout.addLayout(sections, stretch=1)
        self.start_button = QPushButton("Test")
        self.start_button.setProperty("btnRole", "primary")
        self.start_button.setFixedSize(130, 30)
        font = self.start_button.font()
        font.setBold(True)
        self.start_button.setFont(font)
        self.start_button.setStyleSheet("QPushButton { font-weight: bold; }")
        self.start_button.setEnabled(False)
        self.start_button.setToolTip("Run the selected tests in order.")
        self.start_button.clicked.connect(self._start_selected_tests)
        sidebar.addWidget(self.start_button)
        power_output_row = QHBoxLayout()
        power_output_row.setSpacing(8)
        self.power_output_button = QPushButton("Power Output")
        self.power_output_button.setFixedSize(130, 30)
        self.power_output_button.setEnabled(False)
        self.power_output_button.clicked.connect(self._on_power_output_clicked)
        self.power_output_lamp = QLabel()
        self.power_output_lamp.setFixedSize(24, 24)
        self._set_psu_lamp(False)
        power_output_row.addWidget(self.power_output_button)
        power_output_row.addWidget(self.power_output_lamp)
        power_output_row.addStretch()
        sidebar.addLayout(power_output_row)
        self.power_update_button = QPushButton("Update")
        self.power_update_button.setFixedSize(130, 30)
        self.power_update_button.setEnabled(False)
        self.power_update_button.clicked.connect(self._on_power_update_clicked)
        sidebar.addWidget(self.power_update_button)
        self._psu_ch_labels: list[QLabel] = []
        for channel in (1, 2):
            lbl = QLabel(f"Ch{channel}: --.-- V / --.--- A")
            lbl.setStyleSheet(_TRANSPARENT_LABEL)
            self._psu_ch_labels.append(lbl)
            sidebar.addWidget(lbl)
        test_selection_group = QGroupBox("Test Item")
        test_selection_layout = QVBoxLayout(test_selection_group)
        test_selection_layout.setSpacing(8)
        saved_test_items = self._roic_settings.get_test_items(
            tuple(label for label, _steps in _TEST_OPTIONS), ("PCLK", "Reg. Read")
        )
        self._test_switches: dict[str, QPushButton] = {}
        for label, _steps in _TEST_OPTIONS:
            row = QHBoxLayout()
            caption = QLabel(
                _TEST_ITEM_CAPTIONS.get(label, label), test_selection_group
            )
            caption.setStyleSheet(_TRANSPARENT_LABEL)
            switch = QPushButton(test_selection_group)
            switch.setCheckable(True)
            switch.setChecked(label in saved_test_items)
            switch.setFixedSize(52, 24)
            switch.setStyleSheet(
                "QPushButton { border-radius: 12px; background: #888; color: white; }"
                "QPushButton:checked { background: #2E7D32; }"
            )
            switch.toggled.connect(
                lambda checked, toggle=switch: toggle.setText(
                    "ON" if checked else "OFF"
                )
            )
            switch.setText("ON" if switch.isChecked() else "OFF")
            self._test_switches[label] = switch
            switch.toggled.connect(self._save_test_items)
            row.addWidget(caption)
            row.addStretch()
            row.addWidget(switch)
            test_selection_layout.addLayout(row)
        sidebar.addWidget(test_selection_group)
        self.exit_button = QPushButton("Exit")
        self.exit_button.setProperty("btnRole", "close")
        self.exit_button.setFixedSize(130, 30)
        self.exit_button.clicked.connect(self._exit_tester)
        sidebar.addWidget(self.exit_button)
        sidebar.addStretch()

        pclk_layout = QHBoxLayout()
        sync_group = QGroupBox("Digital_SYNC Signals")
        sync_layout = QGridLayout(sync_group)
        self._sync_checks_enabled = False
        self._sync_check_buttons: list[QPushButton] = []
        self.enable_sync_button = QPushButton("Enable OP")
        self.enable_sync_button.setFixedSize(130, 30)
        self.enable_sync_button.clicked.connect(self._enable_operation)
        sync_layout.addWidget(self.enable_sync_button, 0, 0)
        for index, (name, check) in enumerate(
            (
                ("Check PCLK", "PCLK_Check"),
                ("Check V_SYNC", "V_SYNC_Check"),
                ("Check H_SYNC", "H_SYNC_Check"),
            )
        ):
            button = self._make_command_button(name, f"PI5, {check}\n")
            self._clock_check_buttons.append(button)
            display = QLCDNumber()
            display.setSmallDecimalPoint(True)
            display.setDigitCount(5)
            display.setFixedSize(130, 30)
            display.setSegmentStyle(QLCDNumber.SegmentStyle.Flat)
            display.display("00.000")
            unit = QLabel(_CLOCK_UNITS[check])
            unit.setStyleSheet(f"{_TRANSPARENT_LABEL} font-size: 9pt;")
            lamp = QLabel()
            lamp.setFixedSize(24, 24)
            self._set_indicator(lamp, None)
            status_label = QLabel("PASS")
            status_label.setStyleSheet(f"{_TRANSPARENT_LABEL} font-size: 9pt;")
            if index == 0:
                for widget in (button, display, unit, lamp, status_label):
                    pclk_layout.addWidget(widget)
            else:
                self._sync_check_buttons.append(button)
                button.setStyleSheet(
                    "QPushButton:disabled { background-color: #e4e4e4; color: #777; }"
                )
                for column, widget in enumerate(
                    (button, display, unit, lamp, status_label), 1
                ):
                    sync_layout.addWidget(widget, index - 1, column)
            self._clock_rows[check] = display, lamp, status_label
        pclk_layout.addStretch()
        sections.addLayout(pclk_layout)

        register_map = QGroupBox("Digital_Register Map")
        register_layout = QVBoxLayout(register_map)
        register_layout.setContentsMargins(10, 4, 10, 8)
        register_layout.setSpacing(4)
        register_tables = QHBoxLayout()
        self._spi_test_combo = QComboBox(register_map)
        self._spi_test_combo.setAccessibleName("SPI test command")
        for label, command in (
            ("Read Digital", "Read_Digital"),
            ("Read Analog", "Read_Analog"),
            ("Write 0xFF", "Write_FF"),
            ("Write 0x00", "Write_00"),
        ):
            self._spi_test_combo.addItem(label, command)
        self.spi_test_button = QPushButton("SPI Test")
        self.spi_test_button.setFixedSize(120, 30)
        self.spi_test_button.clicked.connect(self._run_spi_test)
        self._command_buttons.append(self.spi_test_button)
        self._register_indicators: dict[str, tuple[QLabel, QLabel]] = {}
        self._register_tables: dict[str, QTableWidget] = {}
        for check in _REGISTER_READS:
            column_layout = QVBoxLayout()
            column_layout.setSpacing(4)
            register_buttons = QHBoxLayout()
            register_buttons.setSpacing(4)
            if check == "Read_Digital":
                register_buttons.addWidget(self._spi_test_combo)
                register_buttons.addWidget(self.spi_test_button)
            register_buttons.addStretch()
            lamp = QLabel()
            lamp.setFixedSize(24, 24)
            status = QLabel("PASS")
            status.setStyleSheet(f"{_TRANSPARENT_LABEL} font-size: 9pt;")
            status.ensurePolished()
            status.setFixedWidth(status.fontMetrics().horizontalAdvance("PASS") + 8)
            register_buttons.addWidget(status)
            register_buttons.addWidget(lamp)
            self._register_indicators[check] = (lamp, status)
            self._set_indicator(lamp, None)
            column_layout.addLayout(register_buttons)
            digital = check == "Read_Digital"
            table = self._make_register_table(register_map, expand_width=digital)
            self._register_tables[check] = table
            if digital:
                column_layout.addWidget(table)
            else:
                column_layout.addWidget(table, alignment=Qt.AlignmentFlag.AlignRight)
            register_tables.addLayout(column_layout)
        register_tables.addStretch()
        register_layout.addLayout(register_tables)
        sections.addWidget(register_map, alignment=Qt.AlignmentFlag.AlignLeft)
        sections.addWidget(sync_group, alignment=Qt.AlignmentFlag.AlignLeft)

        analog = QGroupBox("Analog_Output Test")
        analog_layout = QGridLayout(analog)
        analog_tabs = QTabWidget(analog)
        bgr_tab = QWidget(analog_tabs)
        bgr_tab_layout = QGridLayout(bgr_tab)
        bgr_tab_layout.setColumnStretch(2, 1)
        dac_tab = QWidget(analog_tabs)
        dac_tab_layout = QGridLayout(dac_tab)
        dac_tab_layout.setColumnStretch(2, 1)
        analog_layout.addWidget(analog_tabs, 0, 0, 1, 3)

        self.check_bgr_button = QPushButton("Check BGR")
        self.check_bgr_button.setToolTip(
            "電流 (µA) = 量測電壓 (V) ÷ RL (Ω) × 1,000,000"
        )
        self.check_bgr_button.setFixedSize(130, 30)
        self.check_bgr_button.clicked.connect(self._check_bgr_current)
        bgr_header_row = QHBoxLayout()
        bgr_header_row.addWidget(self.check_bgr_button)
        resistance_row = QHBoxLayout()
        resistance_label = QLabel("RL:")
        resistance_label.setStyleSheet(_TRANSPARENT_LABEL)
        resistance_row.addWidget(resistance_label)
        self._bgr_resistance_combo = QComboBox(bgr_tab)
        for label_text, ohms in (
            ("1k", 1000),
            ("4.7k", 4700),
            ("5K", 5000),
            ("10K", 10000),
            ("20K", 20000),
            ("47k", 47000),
            ("68K", 68000),
            ("100K", 100000),
            ("220K", 220000),
        ):
            self._bgr_resistance_combo.addItem(label_text, ohms)
        self._bgr_resistance_combo.setCurrentIndex(
            self._bgr_resistance_combo.findData(10000)
        )
        self._bgr_resistance_combo.setFixedWidth(65)
        self._bgr_resistance_combo.setAccessibleName("BGR resistance")
        self._bgr_resistance_combo.currentIndexChanged.connect(
            self._update_all_bgr_currents
        )
        resistance_row.addWidget(self._bgr_resistance_combo)
        resistance_unit = QLabel("Ω")
        resistance_unit.setStyleSheet(_TRANSPARENT_LABEL)
        resistance_row.addWidget(resistance_unit)
        resistance_row.addStretch()
        bgr_header_row.addLayout(resistance_row)
        bgr_header_row.addStretch()
        bgr_tab_layout.addLayout(bgr_header_row, 0, 0, 1, 3)
        self._bgr_voltage_displays: list[QLCDNumber] = []
        self._bgr_current_displays: list[QLCDNumber] = []
        self._bgr_voltages: list[float | None] = [None] * 4
        bgr_label_width = (
            max(
                analog.fontMetrics().horizontalAdvance(f"{target}uA:")
                for target in _BGR_TARGETS
            )
            + 4
        )
        for index, target in enumerate(_BGR_TARGETS):
            row, column = divmod(index, 2)
            bgr_row = QHBoxLayout()
            bgr_row.setContentsMargins(0, 0, 0, 0)
            bgr_row.setSpacing(3)
            label = QLabel(f"{target}uA:")
            label.setStyleSheet(_TRANSPARENT_LABEL)
            if column == 0:
                label.setFixedWidth(bgr_label_width)
            bgr_row.addWidget(label)
            voltage_display = self._make_analog_display(bgr_tab, "000.0")
            self._bgr_voltage_displays.append(voltage_display)
            bgr_row.addWidget(voltage_display)
            voltage_unit = QLabel("mV ->")
            voltage_unit.setStyleSheet(_TRANSPARENT_LABEL)
            bgr_row.addWidget(voltage_unit)
            current_display = self._make_analog_display(bgr_tab, "00.00")
            self._bgr_current_displays.append(current_display)
            bgr_row.addWidget(current_display)
            current_unit = QLabel("uA")
            current_unit.setStyleSheet(_TRANSPARENT_LABEL)
            bgr_row.addWidget(current_unit)
            bgr_row.addStretch()
            bgr_tab_layout.addLayout(bgr_row, row + 1, column)

        self._bgr_table = QTableWidget(len(_BGR_TRIM_CODES), 5, bgr_tab)
        self._bgr_table.setAccessibleName("BGR trim current readings")
        self._bgr_table.setHorizontalHeaderLabels(
            ("TRIM", "0.5uA", "1uA", "2uA", "4uA")
        )
        self._bgr_table.verticalHeader().hide()
        self._bgr_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._bgr_table.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._bgr_table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        bgr_header = self._bgr_table.horizontalHeader()
        bgr_header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self._bgr_table.ensurePolished()
        for column in range(self._bgr_table.columnCount()):
            self._bgr_table.setColumnWidth(
                column, max(62, bgr_header.sectionSizeHint(column))
            )
        for row, code in enumerate(_BGR_TRIM_CODES):
            code_item = QTableWidgetItem(code)
            code_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._bgr_table.setItem(row, 0, code_item)
            for column in range(1, 5):
                item = QTableWidgetItem("0.00")
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._bgr_table.setItem(row, column, item)
            self._bgr_table.setRowHeight(row, 22)
        bgr_frame = 2 * self._bgr_table.frameWidth()
        self._bgr_table.setFixedSize(
            bgr_header.length() + bgr_frame,
            bgr_header.sizeHint().height()
            + self._bgr_table.verticalHeader().length()
            + bgr_frame,
        )
        bgr_results = QHBoxLayout()
        bgr_results.addWidget(self._bgr_table, alignment=Qt.AlignmentFlag.AlignTop)
        bgr_results.addWidget(
            self._make_bgr_chart(self._bgr_table.height()),
            alignment=Qt.AlignmentFlag.AlignTop,
        )
        bgr_results.addStretch()
        bgr_tab_layout.addLayout(bgr_results, 3, 0, 1, 3)
        analog_tabs.addTab(bgr_tab, "BGR")

        self.check_dac_button = QPushButton("Check DAC")
        self.check_dac_button.setFixedSize(130, 30)
        self.check_dac_button.clicked.connect(self._check_dac)
        self.check_value_button = QPushButton("Check Value")
        self.check_value_button.setFixedSize(130, 30)
        self.check_value_button.clicked.connect(self._check_value)
        self._check_value_status = QLabel("")
        self._check_value_status.setStyleSheet(_TRANSPARENT_LABEL)
        dac_button_row = QHBoxLayout()
        dac_button_row.addWidget(self.check_dac_button)
        dac_button_row.addWidget(self.check_value_button)
        dac_button_row.addWidget(self._check_value_status)
        dac_button_row.addStretch()
        dac_tab_layout.addLayout(dac_button_row, 0, 0, 1, 3)
        self._dac_table = QTableWidget(len(_DAC_CODES), 4, dac_tab)
        self._dac_table.setAccessibleName("DAC voltage readings")
        self._dac_table.setHorizontalHeaderLabels(
            ("Code", "VL (V)", "VH (V)", "VREF (V)")
        )
        self._dac_table.verticalHeader().hide()
        self._dac_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._dac_table.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._dac_table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        header = self._dac_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self._dac_table.ensurePolished()
        for column in range(self._dac_table.columnCount()):
            self._dac_table.setColumnWidth(
                column, max(76, header.sectionSizeHint(column))
            )
        for row, code in enumerate(_DAC_CODES):
            code_item = QTableWidgetItem(code)
            code_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._dac_table.setItem(row, 0, code_item)
            for column in range(1, 4):
                item = QTableWidgetItem("0.000")
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._dac_table.setItem(row, column, item)
            self._dac_table.setRowHeight(row, 20)
        frame = 2 * self._dac_table.frameWidth()
        self._dac_table.setFixedSize(
            header.length() + frame,
            header.sizeHint().height()
            + self._dac_table.verticalHeader().length()
            + frame,
        )
        dac_results = QHBoxLayout()
        dac_results.addWidget(self._dac_table, alignment=Qt.AlignmentFlag.AlignTop)
        dac_results.addWidget(
            self._make_dac_chart(self._dac_table.height()),
            alignment=Qt.AlignmentFlag.AlignTop,
        )
        dac_results.addStretch()
        dac_tab_layout.addLayout(dac_results, 1, 0, 1, 3)

        self.check_por_button = QPushButton("Check POR")
        self.check_por_button.setFixedSize(130, 30)
        self.check_por_button.clicked.connect(self._check_por)
        dac_tab_layout.addWidget(
            self.check_por_button, 2, 0, Qt.AlignmentFlag.AlignLeft
        )
        por_row = QHBoxLayout()
        por_label = QLabel("POR:")
        por_label.setStyleSheet(_TRANSPARENT_LABEL)
        por_row.addWidget(por_label)
        self._por_voltage_display = self._make_analog_display(dac_tab, "00.00")
        por_row.addWidget(self._por_voltage_display)
        por_unit = QLabel("V")
        por_unit.setStyleSheet(_TRANSPARENT_LABEL)
        por_row.addWidget(por_unit)
        por_row.addStretch()
        dac_tab_layout.addLayout(por_row, 2, 1, 1, 2)
        analog_tabs.addTab(dac_tab, "DAC / POR")

        sections.addWidget(analog, alignment=Qt.AlignmentFlag.AlignLeft)
        sections.addStretch()
        self.setCentralWidget(root)
        status_bar = self.statusBar()
        self.ensurePolished()
        status_bar.ensurePolished()
        self.setFixedSize(
            max(1024, layout.sizeHint().width()),
            max(
                768,
                layout.sizeHint().height()
                + status_bar.sizeHint().height()
                + self.menuBar().sizeHint().height(),
            ),
        )
        self._update_command_buttons()
        self._refresh_power_output_state()

    def _init_settings_menu(self) -> None:
        settings_menu = self.menuBar().addMenu("Settings")
        daq_action = settings_menu.addAction("DAQ(PXIe-4309)")
        daq_action.triggered.connect(self._open_daq_settings)
        power_action = settings_menu.addAction("Power(E3648A)")
        power_action.triggered.connect(self._open_power_settings)

    def _open_daq_settings(self) -> None:
        dialog = RoicDaqSettingsDialog(self._roic_settings, parent=self)
        dialog.exec()

    def _open_power_settings(self) -> None:
        dialog = RoicPowerSettingsDialog(
            self._roic_settings,
            on_output_changed=self._set_psu_lamp,
            parent=self,
        )
        dialog.exec()

    def _set_psu_lamp(self, on: bool) -> None:
        self._psu_output_on = on
        color = "#E53935" if on else "#4A2020"
        self.power_output_lamp.setStyleSheet(
            f"background: {color}; border: 2px solid #666; border-radius: 12px;"
        )

    def _refresh_power_output_state(self) -> None:
        resource = self._roic_settings.get_power_supply_resource()
        if not resource:
            self._set_psu_lamp(False)
            self.power_output_button.setEnabled(False)
            self.power_update_button.setEnabled(False)
            self.power_output_button.setToolTip("No E3648A power supply selected.")
            return
        self._run_psu_op("read", resource)

    def _on_power_update_clicked(self) -> None:
        resource = self._roic_settings.get_power_supply_resource()
        if not resource or self._psu_busy:
            return
        self._psu_busy = True
        self.power_output_button.setEnabled(False)
        self.power_update_button.setEnabled(False)

        def worker() -> None:
            psu = E3648A(resource)
            try:
                psu.open()
                metrics = (
                    (psu.get_voltage_setpoint(1), psu.measure_current(1)),
                    (psu.get_voltage_setpoint(2), psu.measure_current(2)),
                    psu.is_output_enabled(),
                )
            except Exception as exc:
                self._psu_metrics_finished.emit(None, str(exc) or "error")
            else:
                self._psu_metrics_finished.emit(metrics, "")
            finally:
                try:
                    psu.close()
                except Exception:
                    pass

        Thread(target=worker, daemon=True).start()

    @Slot(object, str)
    def _on_psu_metrics_done(self, payload: object, error: str) -> None:
        self._psu_busy = False
        resource = self._roic_settings.get_power_supply_resource()
        self.power_output_button.setEnabled(bool(resource))
        self.power_update_button.setEnabled(bool(resource))
        if error:
            short = "PSU not found" if "VI_ERROR_" in error else "PSU error"
            self.statusBar().showMessage(short)
            self.statusBar().setToolTip(error)
            return
        ch1, ch2, output_on = payload
        self._set_psu_lamp(output_on)
        for label, channel, (volts, amps) in zip(
            self._psu_ch_labels, (1, 2), (ch1, ch2)
        ):
            label.setText(f"Ch{channel}: {volts:.2f} V / {amps:.3f} A")

    def _on_power_output_clicked(self) -> None:
        resource = self._roic_settings.get_power_supply_resource()
        if not resource or self._psu_busy:
            return
        self._run_psu_op("output", resource, output=not self._psu_output_on)

    def _run_psu_op(
        self,
        op: str,
        resource: str,
        output: bool | None = None,
    ) -> None:
        if self._psu_busy:
            return
        self._psu_busy = True
        self.power_output_button.setEnabled(False)
        self.power_update_button.setEnabled(False)

        def worker() -> None:
            psu = E3648A(resource)
            try:
                psu.open()
                if op == "output" and output is not None:
                    psu.set_output_enabled(output)
                    error = psu.read_error()
                    if error:
                        raise RuntimeError(error)
                state = psu.is_output_enabled()
            except Exception as exc:
                self._psu_op_finished.emit(op, False, str(exc) or "error")
            else:
                self._psu_op_finished.emit(op, state, "")
            finally:
                try:
                    psu.close()
                except Exception:
                    pass

        Thread(target=worker, daemon=True).start()

    @Slot(str, bool, str)
    def _on_psu_op_done(self, op: str, output_on: bool, error: str) -> None:
        self._psu_busy = False
        resource = self._roic_settings.get_power_supply_resource()
        self.power_output_button.setEnabled(bool(resource))
        self.power_update_button.setEnabled(bool(resource))
        if error:
            short = "PSU not found" if "VI_ERROR_" in error else "PSU error"
            self.power_output_button.setToolTip(f"{short}: {error}")
            self.statusBar().showMessage(short)
            self.statusBar().setToolTip(error)
            return
        self._set_psu_lamp(output_on)
        self.power_output_button.setToolTip(
            f"{resource} ({'ON' if output_on else 'OFF'})"
        )

    def _make_bgr_chart(self, height: int = 160) -> QChartView:
        chart = QChart()
        chart.setMargins(QMargins(4, 0, 4, 2))
        chart.setBackgroundRoundness(0)
        chart.layout().setContentsMargins(0, 0, 0, 0)
        code_axis = QCategoryAxis()
        code_axis.setStartValue(-1)
        code_axis.setLabelsPosition(
            QCategoryAxis.AxisLabelsPosition.AxisLabelsPositionOnValue
        )
        for code in _BGR_TRIM_CODES:
            code_axis.append(code, int(code, 16))
        code_axis.setRange(-5, 260)
        self._bgr_current_axis = QValueAxis()
        self._bgr_current_axis.setTitleText("Current (uA)")
        self._bgr_current_axis.setRange(0, 5)
        chart.addAxis(code_axis, Qt.AlignmentFlag.AlignBottom)
        chart.addAxis(self._bgr_current_axis, Qt.AlignmentFlag.AlignLeft)
        self._bgr_series = []
        for target, color in (
            ("0.5uA", "blue"),
            ("1uA", "green"),
            ("2uA", "orange"),
            ("4uA", "red"),
        ):
            series = QLineSeries()
            series.setName(target)
            series.setPointsVisible(True)
            chart.addSeries(series)
            series.setColor(QColor(color))
            series.attachAxis(code_axis)
            series.attachAxis(self._bgr_current_axis)
            self._bgr_series.append(series)
        legend = chart.legend()
        legend.setAlignment(Qt.AlignmentFlag.AlignTop)
        legend.setContentsMargins(0, 0, 0, 0)
        font = legend.font()
        font.setPointSize(8)
        legend.setFont(font)
        view = QChartView(chart)
        view.setRenderHint(QPainter.RenderHint.Antialiasing)
        view.setFixedSize(400, height)
        return view

    def _make_dac_chart(self, height: int = 185) -> QChartView:
        chart = QChart()
        chart.setMargins(QMargins(4, 0, 4, 2))
        chart.setBackgroundRoundness(0)
        chart.layout().setContentsMargins(0, 0, 0, 0)
        code_axis = QCategoryAxis()
        code_axis.setStartValue(-1)
        code_axis.setLabelsPosition(
            QCategoryAxis.AxisLabelsPosition.AxisLabelsPositionOnValue
        )
        for code in _DAC_CODES:
            code_axis.append(code, int(code, 16))
        code_axis.setRange(-2, 65)
        self._dac_voltage_axis = QValueAxis()
        self._dac_voltage_axis.setTitleText("Voltage (V)")
        self._dac_voltage_axis.setRange(0, 1)
        chart.addAxis(code_axis, Qt.AlignmentFlag.AlignBottom)
        chart.addAxis(self._dac_voltage_axis, Qt.AlignmentFlag.AlignLeft)
        self._dac_series = []
        for channel, color in (("VL", "blue"), ("VH", "red"), ("VREF", "black")):
            series = QLineSeries()
            series.setName(channel)
            series.setPointsVisible(True)
            chart.addSeries(series)
            series.setColor(QColor(color))
            series.attachAxis(code_axis)
            series.attachAxis(self._dac_voltage_axis)
            self._dac_series.append(series)
        legend = chart.legend()
        legend.setAlignment(Qt.AlignmentFlag.AlignTop)
        legend.setContentsMargins(0, 0, 0, 0)
        font = legend.font()
        font.setPointSize(8)
        legend.setFont(font)
        view = QChartView(chart)
        view.setRenderHint(QPainter.RenderHint.Antialiasing)
        view.setFixedSize(400, height)
        return view

    @staticmethod
    def _make_analog_display(parent: QWidget, initial_value: str) -> QLCDNumber:
        display = QLCDNumber(parent)
        display.setDigitCount(6)
        display.setFixedSize(60, 25)
        display.setSegmentStyle(QLCDNumber.SegmentStyle.Flat)
        display.display(initial_value)
        return display

    @staticmethod
    def _make_register_table(
        parent: QWidget, *, expand_width: bool = False
    ) -> QTableWidget:
        table = QTableWidget(0, 3, parent)
        table.setHorizontalHeaderLabels(("Address", "Default", "Read"))
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        table.verticalHeader().setVisible(False)
        table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.ensurePolished()
        header.ensurePolished()
        if any(
            header.sectionSizeHint(column) > 85 for column in range(table.columnCount())
        ):
            header.setStyleSheet("QHeaderView { font-size: 11px; }")
        for column in range(table.columnCount()):
            table.setColumnWidth(column, 85)
        frame = 2 * table.frameWidth()
        width = header.length() + table.verticalScrollBar().sizeHint().width() + frame
        table.setFixedHeight(
            header.sizeHint().height()
            + 3 * table.verticalHeader().defaultSectionSize()
            + frame
        )
        if expand_width:
            table.setMinimumWidth(width)
            header.setStretchLastSection(True)
        else:
            table.setFixedWidth(width)
        return table

    def start_standalone(self) -> None:
        """Connect and configure the tester using the last local settings."""
        if self._standalone:
            return
        self._standalone = True
        self._standalone_starting = True
        client = BmtTcpClient()
        self._tcp_client = client
        self.check_bgr_button.setEnabled(False)
        self.check_dac_button.setEnabled(False)
        self._standalone_status = QLabel("連線中…")
        self._standalone_status.setStyleSheet(_TRANSPARENT_LABEL)
        self._standalone_status.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.statusBar().addWidget(self._standalone_status, 1)
        content_height = self.centralWidget().layout().minimumSize().height()
        self.setFixedHeight(
            max(self.height(), content_height + self.statusBar().sizeHint().height())
        )
        self._standalone_timer.start(_STANDALONE_TIMEOUT_MS)
        Thread(target=self._configure_standalone, args=(client,), daemon=True).start()

    def _configure_standalone(self, client: BmtTcpClient) -> None:
        server = device = frequency = error = ""
        try:
            endpoint = self._roic_settings.get_endpoint()
            client.connect(endpoint.ip, endpoint.port)
            if not self._standalone_cancelled.is_set():
                connected_at = datetime.now().astimezone()
                server = f"{endpoint.ip}:{endpoint.port}｜連線時間 {connected_at:%Y-%m-%d %H:%M:%S}"
                device = self._roic_settings.get_daq_device() or ""
                frequency = self._roic_settings.get_clock_frequency()
                if not self._standalone_cancelled.is_set():
                    client.generate_roic_clock(frequency)
        except (OSError, RuntimeError, ValueError) as exc:
            error = str(exc) or type(exc).__name__
            logger.warning("ROIC startup failed: %s", error)
        except Exception as exc:
            error = str(exc) or type(exc).__name__
            logger.warning("ROIC startup failed: %s", error, exc_info=True)
        finally:
            if self._standalone_cancelled.is_set():
                client.disconnect_roic()
            else:
                self._standalone_finished.emit(server, device, frequency, error)

    def _on_standalone_timeout(self) -> None:
        self._cancel_standalone_startup()
        self._standalone_status.setText("連線失敗（啟動逾時）")
        self._update_command_buttons()

    def _cancel_standalone_startup(self) -> None:
        self._standalone_timer.stop()
        self._standalone_cancelled.set()
        self._standalone_starting = False

    @Slot(str, str, str, str)
    def _apply_standalone_result(
        self, server: str, device: str, frequency: str, error: str
    ) -> None:
        if self._standalone_cancelled.is_set():
            if self._tcp_client is not None:
                Thread(target=self._tcp_client.disconnect_roic, daemon=True).start()
            return
        self._standalone_timer.stop()
        self._standalone_starting = False
        self._standalone_daq_device = device or None
        self._update_command_buttons()
        if not server:
            self._standalone_status.setText("連線失敗")
            self._standalone_status.setToolTip(error)
            return
        result = "失敗" if error else "成功"
        self._standalone_status.setText(
            f"Server：{server}　｜　"
            f"DAQ：{device or '未選擇（自動偵測）'}　｜　"
            f"CLK_EXT：{frequency}（{result}）"
        )
        self.setFixedWidth(
            max(self.width(), self._standalone_status.sizeHint().width() + 20)
        )
        self._standalone_status.setToolTip(error)

    def _exit_tester(self) -> None:
        if not self._standalone and self._tcp_client is not None:
            self._tcp_client.disconnect_roic()
        self.close()

    def closeEvent(self, event) -> None:
        if self._standalone_starting:
            self._cancel_standalone_startup()
        elif (
            self._standalone
            and self._tcp_client is not None
            and not self._standalone_cancelled.is_set()
        ):
            self._tcp_client.disconnect_roic()
        super().closeEvent(event)

    @staticmethod
    def _set_indicator(lamp: QLabel, passed: bool | None) -> None:
        color = {True: "#2E7D32", False: "#C62828", None: "#000000"}[passed]
        lamp.setStyleSheet(
            f"background: {color}; border: 2px solid #666; border-radius: 12px;"
        )

    def _begin_analog_check(self) -> bool:
        if self._analog_reading or self._active_sequence not in (
            None,
            self.start_button,
        ):
            return False
        self._analog_reading = True
        for button in (
            *self._command_buttons,
            self.start_button,
            self.check_bgr_button,
            self.check_dac_button,
            self.check_por_button,
            self.enable_sync_button,
            self.exit_button,
        ):
            button.setEnabled(False)
        return True

    def _check_bgr_current(self) -> None:
        if not self._begin_analog_check():
            return
        self._bgr_voltages = [None] * 4
        self._bgr_trim_measurements = None
        for series in self._bgr_series:
            series.clear()
        self._bgr_current_axis.setRange(0, 5)
        for row in range(self._bgr_table.rowCount()):
            for column in range(1, 5):
                self._bgr_table.item(row, column).setText("--")
        for display in (*self._bgr_current_displays, *self._bgr_voltage_displays):
            display.display("--")
        Thread(target=self._read_bgr_currents, daemon=True).start()

    @Slot(int, object)
    def _apply_bgr_row(self, row: int, voltages: list[float]) -> None:
        resistance = self._bgr_resistance_combo.currentData()
        code_value = int(_BGR_TRIM_CODES[row], 16)
        currents = [
            (v * 1_000_000 / resistance) if resistance else 0.0 for v in voltages
        ]
        for index, (voltage, current) in enumerate(zip(voltages, currents)):
            self._bgr_voltages[index] = voltage
            v_text = f"{voltage * 1000:05.1f}"
            self._bgr_voltage_displays[index].setDigitCount(max(6, len(v_text)))
            self._bgr_voltage_displays[index].display(v_text)
            c_text = f"{current:05.2f}"
            self._bgr_current_displays[index].setDigitCount(max(6, len(c_text)))
            self._bgr_current_displays[index].display(c_text)
            self._bgr_table.item(row, index + 1).setText(f"{current:.2f}")
            self._bgr_series[index].append(code_value, current)
        max_current = max(
            (point.y() for series in self._bgr_series for point in series.points()),
            default=0.0,
        )
        self._bgr_current_axis.setRange(0, max(1.0, max_current * 1.15))

    def _check_dac(self) -> None:
        if not self._begin_analog_check():
            return
        self._dac_measurements = None
        for series in self._dac_series:
            series.clear()
        self._dac_voltage_axis.setRange(0, 1)
        for row in range(self._dac_table.rowCount()):
            self._set_dac_row_text(row, ("--", "--", "--"))
        Thread(target=self._read_dac_voltages, daemon=True).start()

    def _check_por(self) -> None:
        if not self._begin_analog_check():
            return
        self._por_voltage_display.display("--")
        Thread(target=self._read_por_voltage, daemon=True).start()

    def _read_por_voltage(self) -> None:
        try:
            device = (
                self._standalone_daq_device
                if self._standalone
                else self._roic_settings.get_daq_device()
            )
            readings = read_roic_voltages(device)
            if len(readings) != 8:
                raise RuntimeError("Expected eight voltage readings from NI DAQ.")
            voltage = readings[7]
        except Exception as exc:
            self._por_finished.emit(None, str(exc))
        else:
            self._por_finished.emit(voltage, "")

    @Slot(object, str)
    def _apply_por_result(self, voltage: object, error: str) -> None:
        self._analog_reading = False
        if error:
            self._por_voltage_display.display("--")
        elif isinstance(voltage, (int, float)):
            self._por_voltage = float(voltage)
            voltage_text = f"{voltage:05.2f}"
            self._por_voltage_display.setDigitCount(max(6, len(voltage_text)))
            self._por_voltage_display.display(voltage_text)
        if self._active_sequence is not None:
            if error:
                self._finish_sequence("POR", error)
            else:
                self._advance_or_finish("POR")
        else:
            self._update_command_buttons()
        if error:
            QMessageBox.warning(self, "POR check failed", error)

    def _update_bgr_current(self, index: int) -> None:
        voltage = self._bgr_voltages[index]
        resistance = self._bgr_resistance_combo.currentData()
        if voltage is None or not resistance:
            self._bgr_current_displays[index].display("--")
            return
        current_text = f"{voltage * 1_000_000 / resistance:05.2f}"
        display = self._bgr_current_displays[index]
        display.setDigitCount(max(6, len(current_text)))
        display.display(current_text)

    def _update_all_bgr_currents(self) -> None:
        for index in range(len(self._bgr_voltages)):
            self._update_bgr_current(index)

    def _read_bgr_currents(self) -> None:
        try:
            client = self._tcp_client
            if client is None or not client.is_connected:
                raise ConnectionError("Server is not connected.")
            device = (
                self._standalone_daq_device
                if self._standalone
                else self._roic_settings.get_daq_device()
            )
            self._reply_buffer = b""
            client.send("PI5, SPI_WrtRegMap_Dig,0x3F,0x01\n")
            client.send("PI5, SPI_WrtRegMap_Dig,0x02,0x88\n")
            reg_03 = self._read_dig_register(client, "0x03")
            client.send(
                f"PI5, SPI_WrtRegMap_Dig,0x03,0x{(reg_03 & 0xF0) | 0x08:02X}\n"
            )
            measurements = []
            for index, code in enumerate(_BGR_TRIM_CODES):
                client.send(f"PI5, SPI_WrtRegMap_Dig,0x12,{code}\n")
                values = read_roic_voltages(device)
                if len(values) != 8:
                    raise RuntimeError("Expected eight voltage readings from NI DAQ.")
                voltages = values[:4]
                measurements.append(voltages)
                self._bgr_row_received.emit(index, voltages)
            self._bgr_trim_measurements = measurements
        except Exception as exc:
            self._bgr_finished.emit(str(exc))
        else:
            self._bgr_finished.emit("")

    def _read_dac_voltages(self) -> None:
        try:
            client = self._tcp_client
            if client is None or not client.is_connected:
                raise ConnectionError("Server is not connected.")
            device = (
                self._standalone_daq_device
                if self._standalone
                else self._roic_settings.get_daq_device()
            )
            self._reply_buffer = b""
            expected: dict[int, int] = {}

            def write_dig(address: str, value: int, *, track: bool = False) -> None:
                client.send(f"PI5, SPI_WrtRegMap_Dig,{address},0x{value:02X}\n")
                if track:
                    expected[int(address, 16)] = value

            write_dig("0x3F", 0x01)
            write_dig("0x0E", 0x88, track=True)
            reg_0f = self._read_dig_register(client, "0x0F")
            write_dig("0x0F", reg_0f | 0x0F, track=True)
            write_dig("0x3F", 0x00)
            reg_31 = self._read_dig_register(client, "0x31")
            expected_0x31 = reg_31 & 0x3F
            write_dig("0x31", expected_0x31)
            addresses = ("0x2E", "0x2F", "0x30")
            measurements = []
            for index, code in enumerate(_DAC_CODES):
                code_val = int(code, 16)
                for address in addresses:
                    write_dig(address, code_val)
                reg_31 = self._read_dig_register(client, "0x31")
                write_dig("0x31", reg_31 | 0x01)
                sleep(1)
                readings = read_roic_voltages(device)
                if len(readings) != 8:
                    raise RuntimeError("Expected eight voltage readings from NI DAQ.")
                voltages = readings[4:7]
                measurements.append(voltages)
                self._dac_row_received.emit(index, voltages)
            self._expected_dac_dig_values = expected
            self._expected_dac_dig_0x31 = expected_0x31
        except Exception as exc:
            self._dac_finished.emit([], str(exc))
        else:
            self._dac_finished.emit(measurements, "")

    def _read_dig_register(self, client: BmtTcpClient, address: str) -> int:
        client.send(f"PI5, SPI_RdRegMap_Dig,{address}\n")
        deadline = monotonic() + 5
        expected_addr = int(address, 16)
        while (remaining := deadline - monotonic()) > 0:
            while b"\n" in self._reply_buffer:
                line, _, self._reply_buffer = self._reply_buffer.partition(b"\n")
                parts = [
                    part.strip() for part in line.decode(errors="replace").split(",")
                ]
                if len(parts) >= 2 and parts[0] == "SPI_WrtRegMap_Dig" and parts[1] == "OK":
                    continue
                if len(parts) == 3 and parts[0] == "Reg_Dig":
                    try:
                        reply_addr = int(parts[1], 16)
                        reply_val = int(parts[2], 16)
                    except ValueError as exc:
                        raise ValueError(
                            f"Unexpected register reply: {line!r}"
                        ) from exc
                    if reply_addr == expected_addr:
                        return reply_val
                raise ValueError(f"Unexpected register reply: {line!r}")
            chunk = client.recv(timeout=remaining)
            if not chunk:
                client.disconnect()
                raise ConnectionError("Server disconnected.")
            self._reply_buffer += chunk
            if len(self._reply_buffer) > 65536:
                raise ValueError("Server reply is too long.")
        raise TimeoutError(f"Timed out waiting for register {address} reply.")

    def _wait_for_bgr_ack(self, client: BmtTcpClient) -> None:
        deadline = monotonic() + 5
        while (remaining := deadline - monotonic()) > 0:
            while b"\n" in self._reply_buffer:
                line, _, self._reply_buffer = self._reply_buffer.partition(b"\n")
                if line.strip() == b"BGR_SET_OK":
                    return
                raise ValueError(f"Unexpected BGR reply: {line!r}")
            chunk = client.recv(timeout=remaining)
            if not chunk:
                client.disconnect()
                raise ConnectionError("Server disconnected.")
            self._reply_buffer += chunk
            if len(self._reply_buffer) > 65536:
                raise ValueError("Server reply is too long.")
        raise TimeoutError("BGR setting reply timed out.")

    @Slot(int, float)
    def _apply_bgr_voltage(self, index: int, value: float) -> None:
        self._bgr_voltages[index] = value
        voltage_text = f"{value * 1000:05.1f}"
        display = self._bgr_voltage_displays[index]
        display.setDigitCount(max(6, len(voltage_text)))
        display.display(voltage_text)
        self._update_bgr_current(index)

    @Slot(str)
    def _apply_bgr_finished(self, error: str) -> None:
        self._analog_reading = False
        if self._active_sequence is not None:
            if error:
                self._finish_sequence("BGR_Current", error)
            else:
                self._advance_or_finish("BGR_Current")
        else:
            self._update_command_buttons()
        if error:
            QMessageBox.warning(self, "BGR current check failed", error)

    @Slot(int, object)
    def _apply_dac_row(self, index: int, voltages: list[float]) -> None:
        self._set_dac_row_text(index, tuple(f"{voltage:.3f}" for voltage in voltages))
        code = int(_DAC_CODES[index], 16)
        for series, voltage in zip(self._dac_series, voltages):
            series.append(code, voltage)
        values = [point.y() for series in self._dac_series for point in series.points()]
        low, high = min(0.0, *values), max(0.0, *values)
        padding = max(0.05, (high - low) * 0.1)
        self._dac_voltage_axis.setRange(low - padding, high + padding)

    def _set_dac_row_text(self, row: int, values: tuple[str, ...]) -> None:
        for column, value in enumerate(values, 1):
            self._dac_table.item(row, column).setText(value)

    @Slot(object, str)
    def _apply_dac_result(self, values: list[list[float]], error: str) -> None:
        self._analog_reading = False
        if not error:
            self._dac_measurements = values
        if self._active_sequence is not None:
            if error:
                self._finish_sequence("DAC", error)
            else:
                self._advance_or_finish("DAC")
        else:
            self._update_command_buttons()
        if error:
            QMessageBox.warning(self, "DAC check failed", error)

    def _update_command_buttons(self) -> None:
        if self._analog_reading:
            return
        connected = (
            self._tcp_client is not None
            and self._tcp_client.is_connected
            and not self._standalone_cancelled.is_set()
        )
        clock_enabled = connected and bool(self._tcp_client.roic_clock_frequency)
        self.enable_sync_button.setEnabled(
            clock_enabled and not self._sync_checks_enabled
        )
        self.check_bgr_button.setEnabled(connected)
        self.check_dac_button.setEnabled(connected)
        self.check_por_button.setEnabled(True)
        self.start_button.setEnabled(connected)
        for switch in self._test_switches.values():
            switch.setEnabled(connected)
        self.exit_button.setEnabled(True)
        for button in self._command_buttons:
            if button in self._sync_check_buttons:
                button.setEnabled(clock_enabled and self._sync_checks_enabled)
            elif button in self._clock_check_buttons:
                button.setEnabled(clock_enabled)
            else:
                button.setEnabled(connected)

    def _selected_test_checks(self) -> tuple[str, ...]:
        return tuple(
            step
            for label, steps in _TEST_OPTIONS
            if self._test_switches[label].isChecked()
            for step in steps
        )

    def _save_test_items(self) -> None:
        selected = [
            label for label, switch in self._test_switches.items() if switch.isChecked()
        ]
        try:
            self._roic_settings.save_test_items(selected)
        except OSError as exc:
            logger.warning("Unable to save ROIC test items: %s", exc)

    def _start_selected_tests(self) -> None:
        if self._standalone and self._save_params_window is not None:
            self._save_params_window.align_to_host(self)
            self._save_params_window.show()
        checks = self._selected_test_checks()
        if checks:
            self._start_sequence(checks)

    def _start_sequence(self, checks: tuple[str, ...]) -> None:
        if not self.start_button.isEnabled() or self._active_sequence is not None:
            return
        self._active_sequence = self.start_button
        self._current_checks = checks
        self._read_register_snapshot = None
        if "PCLK_Check" in checks:
            self._pclk_frequency_mhz = None
        if "V_SYNC_Check" in checks:
            self._sync_frequencies_hz.clear()
        if "BGR_Current" in checks:
            self._bgr_voltages = [None] * 4
        if "DAC" in checks:
            self._dac_measurements = None
        if "POR" in checks:
            self._por_voltage = None
        if any(check in checks for check in ("Write_FF", "Write_00")):
            self._write_read_status = {}
            self._write_read_rows = {}
        for switch in self._test_switches.values():
            switch.setEnabled(False)
        for check in _REGISTER_READS:
            self._register_passed[check] = None
            if check in checks:
                self._set_indicator(self._register_indicators[check][0], None)
                self._register_tables[check].setRowCount(0)
        self._pending_checks.extend(checks)
        self._run_next_sequence_step()

    def _run_next_sequence_step(self) -> None:
        while self._pending_checks:
            check = self._pending_checks.popleft()
            self._active_sequence.setToolTip(f"In progress: {check}")
            if check in ("Write_FF", "Write_00"):
                self._write_read_test(check)
                return
            elif check == "BGR_Current":
                self._check_bgr_current()
                return
            elif check == "DAC":
                self._check_dac()
                return
            elif check == "POR":
                self._check_por()
                return
            elif check == "Enable_Operation":
                self._enable_operation()
                return
            else:
                self._send_command(f"PI5, {check}\n")
                return
        self._finish_sequence(check, "")

    def _advance_or_finish(self, check: str) -> None:
        if self._pending_checks:
            self._run_next_sequence_step()
        else:
            self._finish_sequence(check, "")

    def _write_read_test(self, check: str) -> None:
        if (
            "Read_Digital" in self._current_checks
            and self._read_register_snapshot is None
        ):
            self._read_register_snapshot = {
                check: self._table_rows(table)
                for check, table in self._register_tables.items()
            }
        self._write_read_rows[check] = {"Reg_Dig": [], "Reg_Ana": []}
        for table_check, table in self._register_tables.items():
            table.setRowCount(0)
            self._set_indicator(self._register_indicators[table_check][0], None)
        self._send_command(f"PI5, {check}\n")

    def _run_spi_test(self) -> None:
        check = self._spi_test_combo.currentData()
        if check in ("Write_FF", "Write_00"):
            self._write_read_test(check)
        else:
            self._send_command(f"PI5, {check}\n")

    def _enable_operation(self) -> None:
        """Send EN_OP and wait for the server before enabling sync checks."""
        self._send_command("PI5, EN_OP\n")

    def _check_value(self) -> None:
        if not self.check_value_button.isEnabled() or self._active_sequence is not None:
            return
        self._check_value_status.setText("")
        self._check_value_status.setToolTip("")
        self._checking_dac_values = True
        self._start_sequence(("Read_Digital", "Read_Analog"))

    def _evaluate_dac_value_check(self, error: str) -> None:
        if error or not self._expected_dac_dig_values:
            self._check_value_status.setText("FAIL")
            self._check_value_status.setStyleSheet(
                "background-color: transparent; color: #C62828; font-weight: bold;"
            )
            self._check_value_status.setToolTip(error or "Run Check DAC first.")
            return
        table = self._register_tables["Read_Analog"]
        actual: dict[int, int] = {}
        for row in range(table.rowCount()):
            addr_item = table.item(row, 0)
            read_item = table.item(row, 2)
            if addr_item is None or read_item is None:
                continue
            try:
                actual[int(addr_item.text().strip(), 16)] = int(
                    read_item.text().strip(), 16
                )
            except ValueError:
                continue
        mismatches = [
            f"Analog 0x{addr:02X}: expected 0x{exp:02X}, got "
            + (f"0x{actual[addr]:02X}" if addr in actual else "missing")
            for addr, exp in sorted(self._expected_dac_dig_values.items())
            if actual.get(addr) != exp
        ]
        if self._expected_dac_dig_0x31 is not None:
            dig_table = self._register_tables["Read_Digital"]
            actual_dig: dict[int, int] = {}
            for row in range(dig_table.rowCount()):
                addr_item = dig_table.item(row, 0)
                read_item = dig_table.item(row, 2)
                if addr_item is None or read_item is None:
                    continue
                try:
                    actual_dig[int(addr_item.text().strip(), 16)] = int(
                        read_item.text().strip(), 16
                    )
                except ValueError:
                    continue
            if actual_dig.get(0x31) != self._expected_dac_dig_0x31:
                got = (
                    f"0x{actual_dig[0x31]:02X}" if 0x31 in actual_dig else "missing"
                )
                mismatches.append(
                    f"Digital 0x31: expected 0x{self._expected_dac_dig_0x31:02X}, got {got}"
                )
        if mismatches:
            self._check_value_status.setText("FAIL")
            self._check_value_status.setStyleSheet(
                "background-color: transparent; color: #C62828; font-weight: bold;"
            )
            self._check_value_status.setToolTip("\n".join(mismatches))
        else:
            self._check_value_status.setText("PASS")
            self._check_value_status.setStyleSheet(
                "background-color: transparent; color: #2E7D32; font-weight: bold;"
            )
            self._check_value_status.setToolTip("All DAC register values match.")

    def _finish_sequence(self, check: str, error: str) -> None:
        if self._checking_dac_values:
            self._checking_dac_values = False
            self._evaluate_dac_value_check(error)
        button = self._active_sequence
        self._active_sequence = None
        self._pending_checks.clear()
        if button is not None:
            button.setToolTip(
                f"Stopped at {check}: {error}" if error else "Sequence complete."
            )
        self._update_command_buttons()
        if (
            button is self.start_button
            and not self._automated_measurement
            and not error
        ):
            try:
                output_path = self._save_manual_test_result()
            except OSError as exc:
                QMessageBox.warning(self, "Save test result failed", str(exc))
            else:
                self.statusBar().showMessage(f"Saved: {output_path}")
        if self._automated_measurement:
            self._automated_measurement = False
            if error:
                self.measurement_failed.emit(
                    f"ROIC register read stopped at {check}: {error}"
                )
            else:
                self.measurement_finished.emit([], [])

    def _make_command_button(self, label: str, command: str) -> QPushButton:
        button = QPushButton(label)
        button.setFixedSize(130, 30)
        button.setEnabled(
            self._tcp_client is not None and self._tcp_client.is_connected
        )
        button.clicked.connect(lambda: self._send_command(command))
        self._command_buttons.append(button)
        return button

    def _send_command(self, command: str) -> None:
        if self._tcp_client is None or not self._tcp_client.is_connected:
            QMessageBox.warning(self, "TCP connection", "Server is not connected.")
            return
        check = command.partition(",")[2].strip()
        if (
            check in self._clock_rows
            or check in _REGISTER_READS
            or check in ("EN_OP", "Write_FF", "Write_00")
        ):
            if check == "EN_OP":
                self._sync_checks_enabled = False
            for button in self._command_buttons:
                button.setEnabled(False)
            self.start_button.setEnabled(False)
            self.check_bgr_button.setEnabled(False)
            self.check_dac_button.setEnabled(False)
            self.check_por_button.setEnabled(False)
            self.enable_sync_button.setEnabled(False)
            self.exit_button.setEnabled(False)
            if check in _REGISTER_READS:
                self._register_tables[check].setRowCount(0)
                self._register_has_failure = False
                self._register_passed[check] = None
                self._set_indicator(self._register_indicators[check][0], None)
                self._register_indicators[check][1].setToolTip(
                    "Reading register map..."
                )
            elif check in self._clock_rows:
                _, lamp, label = self._clock_rows[check]
                self._set_indicator(lamp, None)
                label.setToolTip("Testing...")
            Thread(
                target=self._read_result,
                args=(self._tcp_client, command, check),
                daemon=True,
            ).start()
            return
        try:
            self._tcp_client.send(command)
        except (OSError, RuntimeError) as exc:
            QMessageBox.warning(self, "TCP command failed", str(exc))

    def _read_result(self, client: BmtTcpClient, command: str, check: str) -> None:
        register_prefixes = _REGISTER_READS.get(check)
        write_summary: tuple[str, str] | None = None
        try:
            client.send(command)
            deadline = monotonic() + 5
            while (remaining := deadline - monotonic()) > 0:
                while b"\n" in self._reply_buffer:
                    line, _, self._reply_buffer = self._reply_buffer.partition(b"\n")
                    if check in ("Write_FF", "Write_00"):
                        reply_line = line.removesuffix(b"\r")
                        if reply_line == b"Reg_Tx_OK" and write_summary is not None:
                            self._read_finished.emit(check, *write_summary, "")
                            return
                        reply = _WRITE_REPLY.fullmatch(reply_line)
                        if reply is not None and reply[1].decode("ascii") == check:
                            write_summary = (
                                reply[2].decode("ascii"),
                                reply[3].decode("ascii"),
                            )
                            continue
                        fields = [
                            part.strip()
                            for part in reply_line.decode(
                                "ascii", errors="replace"
                            ).split(",")
                        ]
                        if (
                            len(fields) == 5
                            and fields[0] in ("Reg_Dig", "Reg_Ana")
                            and fields[4].casefold() in ("ok", "fail")
                        ):
                            self._write_read_row_received.emit(
                                check,
                                fields[0],
                                fields[1],
                                fields[2],
                                fields[3],
                                fields[4].casefold() == "fail",
                            )
                            deadline = monotonic() + 5
                        continue
                    if check == "EN_OP":
                        reply = line.removesuffix(b"\r")
                        if reply == b"EN_OP":
                            self._read_finished.emit(check, "", "", "")
                            return
                        if reply.startswith(b"EN_OP,ERR,"):
                            reason = reply[len(b"EN_OP,ERR,") :].decode(
                                "utf-8", errors="replace"
                            )
                            self._read_finished.emit(
                                check, "", "", reason or "Unknown error"
                            )
                            return
                        continue
                    if register_prefixes is not None:
                        if line.strip() == b"Reg_Tx_OK":
                            self._read_finished.emit(check, "", "", "")
                            return
                        fields = [
                            field.strip()
                            for field in line.decode("ascii", errors="replace").split(
                                ","
                            )
                        ]
                        if len(fields) == 5 and fields[0] in register_prefixes:
                            _, address, default, actual, status = fields
                            if status.casefold() in ("ok", "fail"):
                                self._register_received.emit(
                                    check,
                                    address,
                                    default,
                                    actual,
                                    status.casefold() == "fail",
                                )
                                deadline = monotonic() + 5
                        continue
                    reply = _CLOCK_REPLY.fullmatch(line.strip())
                    expected_unit = _CLOCK_UNITS[check].encode("ascii")
                    if (
                        reply is not None
                        and reply[1].decode("ascii") == check
                        and reply[4] == expected_unit
                    ):
                        self._read_finished.emit(
                            check,
                            reply[2].decode("ascii"),
                            reply[3].decode("ascii"),
                            "",
                        )
                        return
                chunk = client.recv(timeout=max(0.0, deadline - monotonic()))
                if not chunk:
                    client.disconnect()
                    raise ConnectionError("Server disconnected.")
                self._reply_buffer += chunk
                if len(self._reply_buffer) > 65536:
                    raise ValueError("Server reply is too long.")
            raise TimeoutError
        except TimeoutError:
            self._reply_buffer = b""
            self._read_finished.emit(check, "", "", "Timeout")
        except (OSError, RuntimeError, ValueError):
            self._reply_buffer = b""
            self._read_finished.emit(check, "", "", "Error")

    @Slot(str, str, str, str, bool)
    def _append_register(
        self, check: str, address: str, default: str, actual: str, failed: bool
    ) -> None:
        self._register_has_failure |= failed
        table = self._register_tables[check]
        row = table.rowCount()
        table.insertRow(row)
        for column, value in enumerate((address, default, actual)):
            item = QTableWidgetItem(value)
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if failed and column == 2:
                item.setBackground(QColor("#F44336"))
            table.setItem(row, column, item)

    @Slot(str, str, str, str, str, bool)
    def _append_write_read_row(
        self,
        command: str,
        prefix: str,
        address: str,
        default: str,
        actual: str,
        failed: bool,
    ) -> None:
        self._write_read_rows[command][prefix].append((address, default, actual))
        check = "Read_Digital" if prefix == "Reg_Dig" else "Read_Analog"
        table = self._register_tables[check]
        row = table.rowCount()
        table.insertRow(row)
        for column, value in enumerate((address, default, actual)):
            item = QTableWidgetItem(value)
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if failed and column == 2:
                item.setBackground(QColor("#F44336"))
            table.setItem(row, column, item)

    @Slot(str, str, str, str)
    def _apply_read_result(
        self, check: str, status: str, frequency: str, error: str
    ) -> None:
        if check in self._clock_rows:
            display, lamp, status_label = self._clock_rows[check]
            if check == "PCLK_Check":
                if not error and frequency:
                    self._pclk_frequency_mhz = frequency
                display.display(f"{float(frequency):.3f}" if frequency else "--")
            else:
                if not error and frequency:
                    self._sync_frequencies_hz[check] = (
                        format(Decimal(frequency).scaleb(3), "f")
                        if check == "H_SYNC_Check"
                        else frequency
                    )
                display.setDigitCount(max(7, len(frequency.replace(".", ""))))
                display.display(frequency or "--")
            status_label.setToolTip(error or status)
            self._set_indicator(lamp, not error and status == "PASS")
        elif check in _REGISTER_READS:
            passed = not error and not self._register_has_failure
            self._register_passed[check] = passed
            self._set_indicator(self._register_indicators[check][0], passed)
            result = (
                "Register check failed"
                if self._register_has_failure
                else "Register map complete"
            )
            label = self._register_indicators[check][1]
            label.setText("PASS" if passed else "FAIL")
            label.setToolTip(error or result)
        elif check == "EN_OP":
            if not error:
                self._sync_checks_enabled = True
            self.enable_sync_button.setToolTip(error or "Operation enabled")
            if error and self._active_sequence is None:
                QMessageBox.warning(self, "Enable Operation failed", error)
        elif check in ("Write_FF", "Write_00"):
            if not error:
                self._write_read_status[check] = (status, frequency)
            for table_check, outcome in zip(_REGISTER_READS, (status, frequency)):
                lamp, label = self._register_indicators[table_check]
                passed = not error and outcome == "PASS"
                self._set_indicator(lamp, passed)
                label.setText("PASS" if passed else "FAIL")
                label.setToolTip(error or outcome)
            (self._active_sequence or self.spi_test_button).setToolTip(
                error or f"{check}: Digital {status}, Analog {frequency}"
            )
        if self._active_sequence is not None:
            connected = self._tcp_client is not None and self._tcp_client.is_connected
            if not error and connected:
                self._advance_or_finish(check)
                return
            self._finish_sequence(check, error or "Server disconnected")
            return
        self._update_command_buttons()

    def start_measurement(
        self,
        die_x: int | None = None,
        die_y: int | None = None,
        *,
        automated: bool = False,
    ) -> bool:
        del die_x, die_y
        if (
            not automated
            or self._active_sequence is not None
            or self._automated_measurement
        ):
            return False
        if not self.start_button.isEnabled():
            return False
        checks = self._selected_test_checks()
        if not checks:
            return False
        self._automated_measurement = True
        self._start_sequence(checks)
        return True

    @property
    def is_measuring(self) -> bool:
        return self._automated_measurement

    @property
    def uses_statistics_report(self) -> bool:
        return True

    @property
    def uses_register_measurement(self) -> bool:
        return True

    def get_statistics_report_headers(self) -> tuple[str, ...]:
        return ("X", "Y", "Digital Reg.", "Analog Re.")

    def get_statistics_report_values(self) -> tuple[str, str]:
        return (
            self._register_report_value("Read_Digital"),
            self._register_report_value("Read_Analog"),
        )

    def _register_report_value(self, check: str) -> str:
        passed = self._register_passed[check]
        return "N/A" if passed is None else ("PASS" if passed else "fail")

    def register_measurement_passed(self) -> bool:
        return all(passed is not False for passed in self._register_passed.values())

    def save_register_measurement(
        self, session_dir: Path, die_x: int, die_y: int
    ) -> Path:
        """Save the selected ROIC results for one automated die."""
        params = get_save_params()
        parts = (
            sanitize_path_component(params.prefix),
            f"X{die_x}_Y{die_y}",
            sanitize_path_component(params.suffix),
            "ROIC",
        )
        output_path = session_dir / ("_".join(part for part in parts if part) + ".csv")
        self._write_selected_test_csv(output_path, mode="w")
        return output_path

    def _save_manual_test_result(self) -> Path:
        """Save the selected results using the shared manual save parameters."""
        timestamp = datetime.now().strftime("%H%M%S")
        params = get_save_params()
        output_path = params.output_dir(self._work_dir or Path.cwd()) / (
            "ROIC_" + params.filename(tag=timestamp)
        )
        self._write_selected_test_csv(output_path, mode="x")
        return output_path

    def _write_selected_test_csv(self, output_path: Path, *, mode: str) -> None:
        """Write the same selected-result layout for standalone and wafer runs."""
        with output_path.open(mode, newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle)
            if (
                "PCLK_Check" in self._current_checks
                and self._pclk_frequency_mhz is not None
            ):
                writer.writerow([f"PCLK= {float(self._pclk_frequency_mhz):.3f} MHz"])
            if "Read_Digital" in self._current_checks:
                for check, title in (
                    ("Read_Digital", "Digital Register"),
                    ("Read_Analog", "Analog Register"),
                ):
                    rows = (
                        self._read_register_snapshot[check]
                        if self._read_register_snapshot is not None
                        else self._table_rows(self._register_tables[check])
                    )
                    self._write_register_csv_section(writer, title, rows)
            for command, suffix in (("Write_FF", "0xFF"), ("Write_00", "0x00")):
                if command in self._current_checks:
                    command_rows = self._write_read_rows.get(command, {})
                    for index, (title, prefix) in enumerate(
                        (
                            (f"Digital Register W/R {suffix}", "Reg_Dig"),
                            (f"Analog Register W/R {suffix}", "Reg_Ana"),
                        )
                    ):
                        self._write_register_csv_section(
                            writer, title, command_rows.get(prefix, [])
                        )
                        if command in self._write_read_status:
                            writer.writerow(
                                ["Result", "", self._write_read_status[command][index]]
                            )
            if "V_SYNC_Check" in self._current_checks:
                writer.writerow(["Signal", "Frequency (Hz)"])
                for check in ("V_SYNC_Check", "H_SYNC_Check"):
                    writer.writerow([check, self._sync_frequencies_hz.get(check, "")])
            if "BGR_Current" in self._current_checks:
                writer.writerow(["BGR_Current"])
                writer.writerow(["Target (uA)", "Voltage (V)", "Current (uA)"])
                resistance = self._bgr_resistance_combo.currentData()
                for target, voltage in zip(_BGR_TARGETS, self._bgr_voltages):
                    current = (
                        voltage * 1_000_000 / resistance
                        if voltage is not None and resistance
                        else None
                    )
                    writer.writerow(
                        [
                            target,
                            f"{voltage:.3f}" if voltage is not None else "",
                            f"{current:.3f}" if current is not None else "",
                        ]
                    )
            if "DAC" in self._current_checks:
                writer.writerow(["DAC"])
                writer.writerow(["Channel", *(f"{code} (V)" for code in _DAC_CODES)])
                measurements = self._dac_measurements or [[] for _ in _DAC_CODES]
                for index, channel in enumerate(("VL", "VH", "VREF")):
                    writer.writerow(
                        [
                            channel,
                            *(
                                f"{values[index]:.3f}" if len(values) > index else ""
                                for values in measurements
                            ),
                        ]
                    )
            if "POR" in self._current_checks and self._por_voltage is not None:
                writer.writerow([f"POR = {self._por_voltage:.2f} V"])

    @staticmethod
    def _table_rows(table: QTableWidget) -> list[tuple[str, str, str]]:
        return [
            tuple(
                table.item(row, column).text() if table.item(row, column) else ""
                for column in range(3)
            )
            for row in range(table.rowCount())
        ]

    @staticmethod
    def _write_register_csv_section(
        writer, title: str, rows: list[tuple[str, str, str]]
    ) -> None:
        writer.writerow([title])
        writer.writerow(["Address", "Default", "Read"])
        writer.writerows(rows)
