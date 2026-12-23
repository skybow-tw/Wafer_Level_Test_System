"""Settings dialogs for the Bolometer ROIC Function Tester window."""

from __future__ import annotations

from threading import Thread
from typing import Callable

from PySide6.QtCore import Signal, Slot
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from bolometer_asic_tcp_settings import BolometerAsicTcpSettingsStore
from instruments.e3648a import E3648A

PXIE4309_RANGE_OPTIONS: tuple[tuple[str, float], ...] = (
    ("±0.1 V", 0.1),
    ("±1.0 V", 1.0),
    ("±10 V", 10.0),
    ("±15 V", 15.0),
)
_AI_CHANNELS: tuple[str, ...] = tuple(f"ai{index}" for index in range(32))


class RoicDaqSettingsDialog(QDialog):
    """Configure PXIe-4309 AI channels and voltage ranges for BGR, DAC, and POR."""

    def __init__(
        self,
        settings: BolometerAsicTcpSettingsStore,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("DAQ Settings (PXIe-4309)")
        self._settings = settings
        config = settings.get_daq_channel_settings()

        root = QVBoxLayout(self)

        # BGR group
        bgr_group = QGroupBox("BGR Channels")
        bgr_layout = QGridLayout(bgr_group)
        self._bgr_combos: list[QComboBox] = []
        bgr_defaults = list(config["bgr_channels"])
        for index in range(4):
            label = QLabel(f"BGR {index + 1}:")
            combo = self._make_channel_combo(bgr_defaults[index])
            self._bgr_combos.append(combo)
            bgr_layout.addWidget(label, index // 2, (index % 2) * 2)
            bgr_layout.addWidget(combo, index // 2, (index % 2) * 2 + 1)
        bgr_layout.addWidget(QLabel("Range:"), 2, 0)
        self._bgr_range_combo = self._make_range_combo(float(config["bgr_range_v"]))
        bgr_layout.addWidget(self._bgr_range_combo, 2, 1)
        root.addWidget(bgr_group)

        # DAC group
        dac_group = QGroupBox("DAC Channels")
        dac_layout = QGridLayout(dac_group)
        self._dac_combos: list[QComboBox] = []
        dac_defaults = list(config["dac_channels"])
        for index, name in enumerate(("VL", "VH", "VREF")):
            combo = self._make_channel_combo(dac_defaults[index])
            self._dac_combos.append(combo)
            dac_layout.addWidget(QLabel(f"{name}:"), 0, index * 2)
            dac_layout.addWidget(combo, 0, index * 2 + 1)
        dac_layout.addWidget(QLabel("Range:"), 1, 0)
        self._dac_range_combo = self._make_range_combo(float(config["dac_range_v"]))
        dac_layout.addWidget(self._dac_range_combo, 1, 1)
        root.addWidget(dac_group)

        # POR group
        por_group = QGroupBox("POR Channel")
        por_layout = QGridLayout(por_group)
        por_layout.addWidget(QLabel("POR:"), 0, 0)
        self._por_combo = self._make_channel_combo(str(config["por_channel"]))
        por_layout.addWidget(self._por_combo, 0, 1)
        por_layout.addWidget(QLabel("Range:"), 0, 2)
        self._por_range_combo = self._make_range_combo(float(config["por_range_v"]))
        por_layout.addWidget(self._por_range_combo, 0, 3)
        root.addWidget(por_group)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._save_and_accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    @staticmethod
    def _make_channel_combo(default_channel: str) -> QComboBox:
        combo = QComboBox()
        combo.addItems(_AI_CHANNELS)
        idx = combo.findText(default_channel)
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        return combo

    @staticmethod
    def _make_range_combo(default_range_v: float) -> QComboBox:
        combo = QComboBox()
        for label, value in PXIE4309_RANGE_OPTIONS:
            combo.addItem(label, value)
        idx = combo.findData(default_range_v)
        combo.setCurrentIndex(idx if idx >= 0 else 2)
        return combo

    def _save_and_accept(self) -> None:
        self._settings.save_daq_channel_settings(
            {
                "bgr_channels": [c.currentText() for c in self._bgr_combos],
                "bgr_range_v": float(self._bgr_range_combo.currentData()),
                "dac_channels": [c.currentText() for c in self._dac_combos],
                "dac_range_v": float(self._dac_range_combo.currentData()),
                "por_channel": self._por_combo.currentText(),
                "por_range_v": float(self._por_range_combo.currentData()),
            }
        )
        self.accept()


class RoicPowerSettingsDialog(QDialog):
    """Read and configure E3648A Ch1/Ch2 voltages and Output state."""

    _op_done = Signal(str, object, str)

    def __init__(
        self,
        settings: BolometerAsicTcpSettingsStore,
        on_output_changed: Callable[[bool], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Power Settings (E3648A)")
        self._settings = settings
        self._on_output_changed = on_output_changed
        self._busy = False
        self._output_on = False
        self._resource = settings.get_power_supply_resource()
        self._op_done.connect(self._handle_op_done)

        root = QVBoxLayout(self)
        group = QGroupBox("E3648A Power Supply")
        group_layout = QVBoxLayout(group)

        resource_row = QHBoxLayout()
        resource_row.addWidget(QLabel("Resource:"))
        self._resource_label = QLabel(self._resource or "Not selected")
        resource_row.addWidget(self._resource_label)
        resource_row.addStretch()
        self._status_label = QLabel("")
        resource_row.addWidget(self._status_label)
        group_layout.addLayout(resource_row)

        settings_row = QHBoxLayout()
        self._ch_spins: list[QDoubleSpinBox] = []
        for channel in (1, 2):
            settings_row.addWidget(QLabel(f"Ch{channel}:"))
            spin = QDoubleSpinBox()
            spin.setRange(0.0, 20.0)
            spin.setDecimals(2)
            spin.setSingleStep(0.1)
            spin.setSuffix(" V")
            spin.setFixedWidth(90)
            self._ch_spins.append(spin)
            settings_row.addWidget(spin)
        self._btn_set = QPushButton("Set")
        self._btn_set.setFixedWidth(80)
        self._btn_set.clicked.connect(self._on_set_clicked)
        self._btn_output = QPushButton("Output")
        self._btn_output.setFixedWidth(80)
        self._btn_output.clicked.connect(self._on_output_clicked)
        self._output_lamp = QLabel()
        self._output_lamp.setFixedSize(24, 24)
        self._set_lamp(False)
        for widget in (self._btn_set, self._btn_output, self._output_lamp):
            settings_row.addWidget(widget)
        settings_row.addStretch()
        group_layout.addLayout(settings_row)
        root.addWidget(group)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        root.addWidget(buttons)

        if self._resource:
            self._run_op("read")
        else:
            self._set_controls_enabled(False)
            self._status_label.setText("No E3648A selected in guided setup")

    def _set_lamp(self, on: bool) -> None:
        self._output_on = on
        color = "#E53935" if on else "#4A2020"
        self._output_lamp.setStyleSheet(
            f"background: {color}; border: 2px solid #666; border-radius: 12px;"
        )

    def _set_controls_enabled(self, enabled: bool) -> None:
        for spin in self._ch_spins:
            spin.setEnabled(enabled)
        self._btn_set.setEnabled(enabled)
        self._btn_output.setEnabled(enabled)

    def _on_set_clicked(self) -> None:
        if self._resource:
            self._run_op("set", volts=tuple(s.value() for s in self._ch_spins))

    def _on_output_clicked(self) -> None:
        if self._resource:
            self._run_op("output", output=not self._output_on)

    def _run_op(
        self,
        op: str,
        volts: tuple[float, float] | None = None,
        output: bool | None = None,
    ) -> None:
        if self._busy or not self._resource:
            return
        self._busy = True
        self._status_label.setText("Working...")
        self._set_controls_enabled(False)
        resource = self._resource

        def worker() -> None:
            psu = E3648A(resource)
            try:
                psu.open()
                if op == "set" and volts is not None:
                    psu.set_voltage(1, volts[0])
                    psu.set_voltage(2, volts[1])
                elif op == "output" and output is not None:
                    psu.set_output_enabled(output)
                if op != "read":
                    error = psu.read_error()
                    if error:
                        raise RuntimeError(error)
                result = (
                    psu.get_voltage_setpoint(1),
                    psu.get_voltage_setpoint(2),
                    psu.is_output_enabled(),
                )
            except Exception as exc:
                self._op_done.emit(op, None, str(exc) or "error")
            else:
                self._op_done.emit(op, result, "")
            finally:
                try:
                    psu.close()
                except Exception:
                    pass

        Thread(target=worker, daemon=True).start()

    @Slot(str, object, str)
    def _handle_op_done(self, op: str, payload: object, error: str) -> None:
        self._busy = False
        self._set_controls_enabled(bool(self._resource))
        if error:
            short = "PSU not found" if "VI_ERROR_" in error else "PSU error"
            self._status_label.setText(short)
            self._status_label.setToolTip(error)
            return
        self._status_label.setToolTip("")
        ch1, ch2, output_on = payload
        for spin, value in zip(self._ch_spins, (ch1, ch2)):
            spin.setValue(value)
        self._set_lamp(output_on)
        if self._on_output_changed is not None:
            self._on_output_changed(output_on)
        self._status_label.setText("Loaded" if op == "read" else "OK")
