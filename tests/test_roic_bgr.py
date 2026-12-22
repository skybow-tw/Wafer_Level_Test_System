"""Checks for the ROIC BGR TCP/DAQ sequence without hardware."""

from __future__ import annotations

import os
import csv
import tempfile
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QGroupBox, QLabel, QTableWidgetItem, QWidget

from instruments.panels.function_test_window import FunctionTestWindow
from save_params import SaveParams


class FakeClient:
    def __init__(self, replies: list[bytes]) -> None:
        self.is_connected = True
        self.roic_clock_frequency = "10MHz"
        self.sent: list[str] = []
        self.replies = deque(replies)

    def send(self, command: str) -> None:
        self.sent.append(command)

    def recv(self, *, timeout: float) -> bytes:
        del timeout
        return self.replies.popleft()

    def disconnect(self) -> None:
        self.is_connected = False


class BgrMeasurementTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._work_dir = tempfile.TemporaryDirectory()
        self.parent = QWidget()
        self.client = FakeClient([b"BGR_SET_OK\n"] * 4)
        self.window = FunctionTestWindow(
            parent=self.parent, work_dir=Path(self._work_dir.name), tcp_client=self.client
        )

    def _dac_values(self) -> list[list[float]]:
        table = self.window._dac_table
        return [
            [float(table.item(row, column).text()) for column in range(1, table.columnCount())]
            for row in range(table.rowCount())
        ]


    def tearDown(self) -> None:
        self.window.close()
        self.parent.close()
        self._work_dir.cleanup()

    def test_test_switches_default_to_pclk_and_register_reads(self) -> None:
        group = next(
            group for group in self.window.findChildren(QGroupBox)
            if group.title() == "Test Item"
        )
        self.assertTrue(all(switch.parentWidget() is group
                            for switch in self.window._test_switches.values()))
        self.assertEqual(
            [label for label, switch in self.window._test_switches.items() if switch.isChecked()],
            ["PCLK", "Reg. Read"],
        )
        with patch.object(self.window, "_run_next_sequence_step"):
            self.window.start_button.click()
        self.assertEqual(
            list(self.window._pending_checks),
            ["PCLK_Check", "Read_Digital", "Read_Analog"],
        )

    def test_test_items_restore_last_toggle_selection(self) -> None:
        self.window._test_switches["PCLK"].setChecked(False)
        self.window._test_switches["Reg. W/R 0x00"].setChecked(True)
        reopened = FunctionTestWindow(
            parent=self.parent, work_dir=Path(self._work_dir.name), tcp_client=self.client
        )
        try:
            self.assertEqual(
                [label for label, switch in reopened._test_switches.items() if switch.isChecked()],
                ["Reg. Read", "Reg. W/R 0x00"],
            )
        finally:
            reopened.close()

    def test_empty_test_selection_is_restored(self) -> None:
        for switch in self.window._test_switches.values():
            switch.setChecked(False)
        reopened = FunctionTestWindow(
            parent=self.parent, work_dir=Path(self._work_dir.name), tcp_client=self.client
        )
        try:
            self.assertFalse(any(switch.isChecked() for switch in reopened._test_switches.values()))
        finally:
            reopened.close()

    def test_pclk_reply_uses_mhz_and_three_decimal_places(self) -> None:
        self.client.replies = deque([b"PCLK_Check,PASS,7.999MHz\n"])
        received: list[tuple[str, str, str, str]] = []
        self.window._read_finished.connect(
            lambda check, status, frequency, error: received.append(
                (check, status, frequency, error)
            )
        )
        self.window._read_result(self.client, "PI5, PCLK_Check\n", "PCLK_Check")
        self.assertEqual(received, [("PCLK_Check", "PASS", "7.999", "")])
        display, _lamp, _status = self.window._clock_rows["PCLK_Check"]
        self.assertEqual(display.value(), 7.999)
        self.assertEqual(display.digitCount(), 5)
        self.assertTrue(any(label.text() == "MHz" for label in self.window.findChildren(QLabel)))

    def test_selected_sync_and_analog_steps_keep_their_order(self) -> None:
        for label, switch in self.window._test_switches.items():
            switch.setChecked(label in ("Reg. W/R 0xFF", "Reg. W/R 0x00", "SYNC", "BGR_Current", "DAC"))
        with patch.object(self.window, "_run_next_sequence_step"):
            self.window.start_button.click()
        self.assertEqual(
            list(self.window._pending_checks),
            ["Write_FF", "Write_00", "Enable_Operation", "V_SYNC_Check", "H_SYNC_Check",
             "BGR_Current", "DAC"],
        )

    def test_sync_only_keeps_previous_register_map_visible(self) -> None:
        table = self.window._register_tables["Read_Digital"]
        table.setRowCount(1)
        table.setItem(0, 0, QTableWidgetItem("0x01"))
        for label, switch in self.window._test_switches.items():
            switch.setChecked(label == "SYNC")
        with patch.object(self.window, "_run_next_sequence_step"):
            self.window.start_button.click()
        self.assertEqual(table.item(0, 0).text(), "0x01")
        with tempfile.TemporaryDirectory() as directory:
            output = self.window.save_register_measurement(Path(directory), 1, 2)
            self.assertNotIn("0x01", output.read_text(encoding="utf-8-sig"))

    def test_register_read_clears_old_rows_before_new_read(self) -> None:
        table = self.window._register_tables["Read_Digital"]
        table.setRowCount(1)
        for label, switch in self.window._test_switches.items():
            switch.setChecked(label == "Reg. Read")
        with patch.object(self.window, "_run_next_sequence_step"):
            self.window.start_button.click()
        self.assertEqual(table.rowCount(), 0)

    def test_standalone_and_automated_csv_share_selected_layout(self) -> None:
        self.window._current_checks = ("PCLK_Check", "Read_Digital", "Read_Analog")
        self.window._pclk_frequency_mhz = "7.999"
        for check, address in (("Read_Digital", "0x01"), ("Read_Analog", "0x02")):
            table = self.window._register_tables[check]
            table.setRowCount(1)
            for column, value in enumerate((address, "0x00", "0xFF")):
                table.setItem(0, column, QTableWidgetItem(value))
        with tempfile.TemporaryDirectory() as directory:
            self.window._work_dir = Path(directory)
            standalone = self.window._save_manual_test_result()
            automated = self.window.save_register_measurement(Path(directory), 1, 2)
            with standalone.open(newline="", encoding="utf-8-sig") as handle:
                standalone_rows = list(csv.reader(handle))
            with automated.open(newline="", encoding="utf-8-sig") as handle:
                automated_rows = list(csv.reader(handle))
        self.assertEqual(standalone_rows, automated_rows)
        self.assertEqual(standalone_rows, [
            ["PCLK= 7.999 MHz"],
            ["Digital Register"], ["Address", "Default", "Read"],
            ["0x01", "0x00", "0xFF"],
            ["Analog Register"], ["Address", "Default", "Read"],
            ["0x02", "0x00", "0xFF"],
        ])

    def test_selected_sync_bgr_dac_and_write_read_csv_sections(self) -> None:
        self.window._current_checks = (
            "Write_FF", "Enable_Operation", "V_SYNC_Check", "H_SYNC_Check",
            "BGR_Current", "DAC",
        )
        self.window._sync_frequencies_hz = {"V_SYNC_Check": "60", "H_SYNC_Check": "12000"}
        self.window._bgr_voltages = [0.005, 0.01, 0.02, 0.04]
        self.window._dac_measurements = [[0.8, 2.2, 1.47]] * 4 + [[0.9, 2.3, 1.57]]
        with tempfile.TemporaryDirectory() as directory:
            output = self.window.save_register_measurement(Path(directory), 1, 2)
            with output.open(newline="", encoding="utf-8-sig") as handle:
                rows = list(csv.reader(handle))
        self.assertEqual(rows[:4], [
            ["Digital Register W/R 0xFF"], ["Address", "Default", "Read"],
            ["Analog Register W/R 0xFF"], ["Address", "Default", "Read"],
        ])
        self.assertNotIn(["SYNC"], rows)
        self.assertIn(["V_SYNC_Check", "60"], rows)
        self.assertIn(["H_SYNC_Check", "12000"], rows)
        self.assertIn(["0.5", "0.005", "0.500"], rows)
        self.assertIn(["VL", "0.800", "0.800", "0.800", "0.800", "0.900"], rows)
        self.assertIn(["VREF", "1.470", "1.470", "1.470", "1.470", "1.570"], rows)

    def test_write_read_waits_for_digital_and_analog_result(self) -> None:
        self.client.replies = deque([
            b"Reg_Dig,0x00,0x53,0x53,OK\nReg_Ana,0x00,0x07,0x06,Fail\n",
            b"Write_FF,Digital,PASS,Analog,FAIL\n",
            b"Reg_Tx_OK\n",
        ])
        self.window._current_checks = ("Write_FF",)
        self.window._write_read_rows["Write_FF"] = {"Reg_Dig": [], "Reg_Ana": []}
        self.window._read_result(self.client, "PI5, Write_FF\n", "Write_FF")
        self.assertEqual(self.client.sent, ["PI5, Write_FF\n"])
        self.assertEqual(self.window._write_read_status["Write_FF"], ("PASS", "FAIL"))
        self.assertEqual(self.window._register_tables["Read_Digital"].item(0, 0).text(), "0x00")
        self.assertEqual(self.window._register_tables["Read_Analog"].item(0, 2).text(), "0x06")
        with tempfile.TemporaryDirectory() as directory:
            output = self.window.save_register_measurement(Path(directory), 1, 2)
            with output.open(newline="", encoding="utf-8-sig") as handle:
                rows = list(csv.reader(handle))
        self.assertIn(["Result", "", "PASS"], rows)
        self.assertIn(["Result", "", "FAIL"], rows)
        self.assertIn(["0x00", "0x53", "0x53"], rows)
        self.assertIn(["0x00", "0x07", "0x06"], rows)

    def test_write_00_keeps_separate_rows_and_csv_section(self) -> None:
        self.window._current_checks = ("Write_FF", "Write_00")
        self.window._write_read_rows = {
            "Write_FF": {"Reg_Dig": [("0x01", "0xFF", "0xFF")], "Reg_Ana": []},
            "Write_00": {"Reg_Dig": [], "Reg_Ana": []},
        }
        self.client.replies = deque([
            b"Reg_Dig,0x01,0x00,0x00,OK\nReg_Ana,0x02,0x00,0x00,OK\n",
            b"Write_00,Digital,PASS,Analog,PASS\n",
            b"Reg_Tx_OK\n",
        ])
        self.window._read_result(self.client, "PI5, Write_00\n", "Write_00")
        self.assertEqual(self.client.sent, ["PI5, Write_00\n"])
        self.assertEqual(self.window._write_read_status["Write_00"], ("PASS", "PASS"))
        with tempfile.TemporaryDirectory() as directory:
            output = self.window.save_register_measurement(Path(directory), 1, 2)
            with output.open(newline="", encoding="utf-8-sig") as handle:
                rows = list(csv.reader(handle))
        self.assertIn(["Digital Register W/R 0xFF"], rows)
        self.assertIn(["Digital Register W/R 0x00"], rows)
        self.assertIn(["0x01", "0xFF", "0xFF"], rows)
        self.assertIn(["0x01", "0x00", "0x00"], rows)

    def test_register_read_snapshot_survives_both_write_modes(self) -> None:
        self.window._current_checks = ("Read_Digital", "Read_Analog", "Write_FF", "Write_00")
        table = self.window._register_tables["Read_Digital"]
        table.setRowCount(1)
        table.setItem(0, 0, QTableWidgetItem("0x53"))
        with patch.object(self.window, "_send_command") as send:
            self.window._write_read_test("Write_FF")
            self.window._write_read_test("Write_00")
        self.assertEqual(send.call_args_list[0].args, ("PI5, Write_FF\n",))
        self.assertEqual(send.call_args_list[1].args, ("PI5, Write_00\n",))
        self.assertEqual(self.window._read_register_snapshot["Read_Digital"][0][0], "0x53")

    def test_standalone_test_saves_after_sequence_completes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            self.window._work_dir = Path(directory)
            self.window._standalone = True
            self.window._active_sequence = self.window.start_button
            self.window._current_checks = ("PCLK_Check",)
            self.window._pclk_frequency_mhz = "7.999"
            self.window._finish_sequence("PCLK_Check", "")
            saved = list(Path(directory).glob("00_Datalog/*/ROIC_X1Y1_??????.csv"))
            self.window._standalone = False
        self.assertEqual(len(saved), 1)

    def test_main_window_test_saves_using_manual_parameters(self) -> None:
        params = SaveParams(folder_name="Manual", prefix="WaferA", x=2, y=3, suffix="PCLK")
        with tempfile.TemporaryDirectory() as directory:
            self.window._work_dir = Path(directory)
            self.window._active_sequence = self.window.start_button
            self.window._current_checks = ("PCLK_Check",)
            self.window._pclk_frequency_mhz = "7.999"
            with patch("instruments.panels.function_test_window.get_save_params", return_value=params):
                self.window._finish_sequence("PCLK_Check", "")
            output_dir = Path(directory) / "00_Datalog" / "Manual"
            self.assertEqual(len(list(output_dir.glob("ROIC_WaferA_X2Y3_PCLK_??????.csv"))), 1)

    def test_standalone_test_does_not_save_after_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            self.window._work_dir = Path(directory)
            self.window._standalone = True
            self.window._active_sequence = self.window.start_button
            self.window._current_checks = ("PCLK_Check",)
            self.window._finish_sequence("PCLK_Check", "Timeout")
            saved = list(Path(directory).glob("00_Datalog/*/ROIC_X1Y1_??????.csv"))
            self.window._standalone = False
        self.assertEqual(saved, [])

    def test_automated_measurement_uses_the_selected_test_plan(self) -> None:
        for label, switch in self.window._test_switches.items():
            switch.setChecked(label in ("PCLK", "SYNC", "DAC"))
        with patch.object(self.window, "_run_next_sequence_step"):
            started = self.window.start_measurement(automated=True)
        self.assertTrue(started)
        self.assertEqual(
            list(self.window._pending_checks),
            ["PCLK_Check", "Enable_Operation", "V_SYNC_Check", "H_SYNC_Check", "DAC"],
        )
        self.assertEqual(self.window.get_statistics_report_values(), ("N/A", "N/A"))

    def test_test_and_automated_start_select_both_write_commands(self) -> None:
        for label, switch in self.window._test_switches.items():
            switch.setChecked(label in ("Reg. W/R 0xFF", "Reg. W/R 0x00"))
        with patch.object(self.window, "_run_next_sequence_step"):
            self.window.start_button.click()
        self.assertEqual(list(self.window._pending_checks), ["Write_FF", "Write_00"])
        self.window._active_sequence = None
        self.window._pending_checks.clear()
        self.window._update_command_buttons()
        with patch.object(self.window, "_run_next_sequence_step"):
            self.assertTrue(self.window.start_measurement(automated=True))
        self.assertEqual(list(self.window._pending_checks), ["Write_FF", "Write_00"])

    def test_standalone_test_runs_both_write_commands_and_saves(self) -> None:
        class ImmediateThread:
            def __init__(self, target, args=(), daemon=False):
                self.target, self.args = target, args

            def start(self):
                self.target(*self.args)

        for label, switch in self.window._test_switches.items():
            switch.setChecked(label in ("Reg. W/R 0xFF", "Reg. W/R 0x00"))
        self.client.replies = deque([
            b"Reg_Dig,0x01,0xFF,0xFF,OK\nWrite_FF,Digital,PASS,Analog,PASS\nReg_Tx_OK\n",
            b"Reg_Ana,0x02,0x00,0x00,OK\nWrite_00,Digital,PASS,Analog,PASS\nReg_Tx_OK\n",
        ])
        with tempfile.TemporaryDirectory() as directory:
            self.window._work_dir = Path(directory)
            self.window._standalone = True
            with patch("instruments.panels.function_test_window.Thread", ImmediateThread):
                self.window.start_button.click()
            saved = list(Path(directory).glob("00_Datalog/*/ROIC_X1Y1_??????.csv"))
            with saved[0].open(newline="", encoding="utf-8-sig") as handle:
                rows = list(csv.reader(handle))
            self.window._standalone = False
        self.assertEqual(self.client.sent, ["PI5, Write_FF\n", "PI5, Write_00\n"])
        self.assertIn(["0x01", "0xFF", "0xFF"], rows)
        self.assertIn(["0x02", "0x00", "0x00"], rows)

    def test_automated_measurement_requires_a_selected_test(self) -> None:
        for switch in self.window._test_switches.values():
            switch.setChecked(False)
        self.assertFalse(self.window.start_measurement(automated=True))

    def test_sync_waits_for_enable_ack_before_checks(self) -> None:
        for label, switch in self.window._test_switches.items():
            switch.setChecked(label == "SYNC")
        with patch.object(self.window, "_send_command") as send:
            self.window.start_button.click()
            send.assert_called_once_with("PI5, EN_OP\n")
            self.window._apply_read_result("EN_OP", "", "", "")
            self.assertEqual(send.call_args.args, ("PI5, V_SYNC_Check\n",))

    def test_sync_error_stops_selected_test(self) -> None:
        for label, switch in self.window._test_switches.items():
            switch.setChecked(label == "SYNC")
        with patch.object(self.window, "_send_command") as send:
            self.window.start_button.click()
            self.window._apply_read_result("EN_OP", "", "", "Bad state")
        send.assert_called_once_with("PI5, EN_OP\n")
        self.assertIsNone(self.window._active_sequence)
        self.assertFalse(self.window._sync_checks_enabled)

    def test_each_bgr_setting_precedes_its_daq_read(self) -> None:
        readings = [
            [0.00499, 0, 0, 0, 0.8, 2.2, 1.47, 1.8],
            [0, 0.00999, 0, 0, 0.8, 2.2, 1.47, 1.8],
            [0, 0, 0.01989, 0, 0.8, 2.2, 1.47, 1.8],
            [0, 0, 0, 0.04001, 0.8, 2.2, 1.47, 1.8],
        ]
        events: list[str] = []
        original_send = self.client.send

        def record_send(command: str) -> None:
            events.append(command.strip())
            original_send(command)

        def read_daq(_device: str | None) -> list[float]:
            events.append("DAQ")
            return readings.pop(0)

        self.client.send = record_send
        with patch("instruments.panels.function_test_window.read_roic_voltages", read_daq):
            self.window._read_bgr_currents()

        self.assertEqual(
            events,
            [
                "PI5, SetBGR_0.5uA", "DAQ",
                "PI5, SetBGR_1uA", "DAQ",
                "PI5, SetBGR_2uA", "DAQ",
                "PI5, SetBGR_4uA", "DAQ",
            ],
        )
        self.assertEqual(
            [display.value() for display in self.window._bgr_current_displays],
            [0.50, 1.00, 1.99, 4.00],
        )
        self.assertEqual(
            self._dac_values(),
            [[0] * 3] * 5,
        )
        combo = self.window._bgr_resistance_combo
        self.assertEqual(combo.currentText(), "10K")
        self.assertEqual(
            [combo.itemText(index) for index in range(combo.count())],
            ["1k", "4.7k", "5K", "10K", "20K", "47k", "68K", "100K", "220K"],
        )
        combo.setCurrentIndex(0)
        self.assertEqual(
            [display.value() for display in self.window._bgr_current_displays],
            [4.99, 9.99, 19.89, 40.01],
        )
        for display in (*self.window._bgr_current_displays, *self.window._bgr_voltage_displays):
            self.assertEqual((display.width(), display.height()), (60, 25))

    def test_unexpected_ack_stops_before_daq_read(self) -> None:
        self.client.replies = deque([b"BGR_ERROR\n"])
        with (
            patch("instruments.panels.function_test_window.read_roic_voltages") as read_daq,
            patch("instruments.panels.function_test_window.QMessageBox.warning") as warning,
        ):
            self.window._read_bgr_currents()
        self.assertEqual(self.client.sent, ["PI5, SetBGR_0.5uA\n"])
        read_daq.assert_not_called()
        warning.assert_called_once()

    def test_bgr_ack_can_arrive_in_tcp_fragments(self) -> None:
        self.client.replies = deque([b"BGR_SET_", b"OK\n"])
        self.window._wait_for_bgr_ack(self.client)
        self.assertEqual(len(self.client.replies), 0)

    def test_dac_check_reads_only_dac_channels(self) -> None:
        displayed_rows = []

        def record_displayed_rows(_seconds: int) -> None:
            displayed_rows.append([
                row[0] for row in self._dac_values()
            ])

        self.client.replies = deque([
            b"Reg_Dig,0x0F,0x50\n",
            b"Reg_Dig,0x31,0xE2\n",
            b"Reg_Dig,0x31,0x22\n",
            b"Reg_Dig,0x31,0x22\n",
            b"Reg_Dig,0x31,0x22\n",
            b"Reg_Dig,0x31,0x22\n",
            b"Reg_Dig,0x31,0x22\n",
        ])
        with (
            patch("instruments.panels.function_test_window.read_roic_voltages", side_effect=[
                *([[0, 0, 0, 0, 0.8, 2.2, 1.47, 1.8]] * 4),
                [0, 0, 0, 0, 0.9, 2.3, 1.57, 1.8],
            ]) as read_daq,
            patch("instruments.panels.function_test_window.sleep",
                  side_effect=record_displayed_rows) as wait,
        ):
            self.window._read_dac_voltages()
        self.assertEqual(read_daq.call_count, 5)
        self.assertEqual(displayed_rows, [[0.8] * index + [0.0] * (5 - index)
                                          for index in range(5)])
        expected_voltages = ((0.8, 0.9), (2.2, 2.3), (1.47, 1.57))
        for series, name, color, (first, last) in zip(
            self.window._dac_series,
            ("VL", "VH", "VREF"),
            ("#0000ff", "#ff0000", "#000000"),
            expected_voltages,
        ):
            self.assertEqual(series.name(), name)
            self.assertEqual(series.color().name(), color)
            self.assertEqual([point.x() for point in series.points()], [0, 64, 128, 191, 255])
            self.assertEqual([point.y() for point in series.points()], [first] * 4 + [last])
        self.assertEqual(wait.call_args_list, [unittest.mock.call(1)] * 5)
        self.assertEqual(self.client.sent, [
            "PI5, SPI_WrtRegMap_Dig,0x3F,0x01\n",
            "PI5, SPI_WrtRegMap_Dig,0x12,0xBF\n",
            "PI5, SPI_WrtRegMap_Dig,0x0E,0x88\n",
            "PI5, SPI_RdRegMap_Dig,0x0F\n",
            "PI5, SPI_WrtRegMap_Dig,0x0F,0x5F\n",
            "PI5, SPI_WrtRegMap_Dig,0x3F,0x00\n",
            "PI5, SPI_RdRegMap_Dig,0x31\n",
            "PI5, SPI_WrtRegMap_Dig,0x31,0x22\n",
            "PI5, SPI_WrtRegMap_Dig,0x2E,0x00\n",
            "PI5, SPI_WrtRegMap_Dig,0x2F,0x00\n",
            "PI5, SPI_WrtRegMap_Dig,0x30,0x00\n",
            "PI5, SPI_RdRegMap_Dig,0x31\n",
            "PI5, SPI_WrtRegMap_Dig,0x31,0x23\n",
            "PI5, SPI_WrtRegMap_Dig,0x2E,0x40\n",
            "PI5, SPI_WrtRegMap_Dig,0x2F,0x40\n",
            "PI5, SPI_WrtRegMap_Dig,0x30,0x40\n",
            "PI5, SPI_RdRegMap_Dig,0x31\n",
            "PI5, SPI_WrtRegMap_Dig,0x31,0x23\n",
            "PI5, SPI_WrtRegMap_Dig,0x2E,0x80\n",
            "PI5, SPI_WrtRegMap_Dig,0x2F,0x80\n",
            "PI5, SPI_WrtRegMap_Dig,0x30,0x80\n",
            "PI5, SPI_RdRegMap_Dig,0x31\n",
            "PI5, SPI_WrtRegMap_Dig,0x31,0x23\n",
            "PI5, SPI_WrtRegMap_Dig,0x2E,0xBF\n",
            "PI5, SPI_WrtRegMap_Dig,0x2F,0xBF\n",
            "PI5, SPI_WrtRegMap_Dig,0x30,0xBF\n",
            "PI5, SPI_RdRegMap_Dig,0x31\n",
            "PI5, SPI_WrtRegMap_Dig,0x31,0x23\n",
            "PI5, SPI_WrtRegMap_Dig,0x2E,0xFF\n",
            "PI5, SPI_WrtRegMap_Dig,0x2F,0xFF\n",
            "PI5, SPI_WrtRegMap_Dig,0x30,0xFF\n",
            "PI5, SPI_RdRegMap_Dig,0x31\n",
            "PI5, SPI_WrtRegMap_Dig,0x31,0x23\n",
        ])
        self.assertEqual(
            self._dac_values(),
            [[0.8, 2.2, 1.47]] * 4 + [[0.9, 2.3, 1.57]],
        )

    def test_analog_test_runs_bgr_then_dac_without_enable_output(self) -> None:
        events: list[str] = []
        original_send = self.client.send

        def record_send(command: str) -> None:
            events.append(command.strip())
            original_send(command)

        readings = iter(
            [
                [0.005, 0, 0, 0, 0.8, 2.2, 1.47, 1.8],
                [0, 0.01, 0, 0, 0.8, 2.2, 1.47, 1.8],
                [0, 0, 0.02, 0, 0.8, 2.2, 1.47, 1.8],
                [0, 0, 0, 0.04, 0.8, 2.2, 1.47, 1.8],
                *([[0, 0, 0, 0, 0.8, 2.2, 1.47, 1.8]] * 4),
                [0, 0, 0, 0, 0.9, 2.3, 1.57, 1.8],
            ]
        )

        def read_daq(_device: str | None) -> list[float]:
            events.append("DAQ")
            return next(readings)

        class ImmediateThread:
            def __init__(self, target, daemon: bool) -> None:
                del daemon
                self.target = target

            def start(self) -> None:
                self.target()

        self.client.replies.extend([
            b"Reg_Dig,0x0F,0xA0\n",
            b"Reg_Dig,0x31,0xC4\n",
            b"Reg_Dig,0x31,0x04\n",
            b"Reg_Dig,0x31,0x04\n",
            b"Reg_Dig,0x31,0x04\n",
            b"Reg_Dig,0x31,0x04\n",
            b"Reg_Dig,0x31,0x04\n",
        ])
        self.client.send = record_send
        with (
            patch("instruments.panels.function_test_window.read_roic_voltages", read_daq),
            patch("instruments.panels.function_test_window.Thread", ImmediateThread),
            patch("instruments.panels.function_test_window.sleep"),
        ):
            for label, switch in self.window._test_switches.items():
                switch.setChecked(label in ("BGR_Current", "DAC"))
            self.window.start_button.click()
        self.assertEqual(
            events,
            [
                "PI5, SetBGR_0.5uA", "DAQ",
                "PI5, SetBGR_1uA", "DAQ",
                "PI5, SetBGR_2uA", "DAQ",
                "PI5, SetBGR_4uA", "DAQ",
                "PI5, SPI_WrtRegMap_Dig,0x3F,0x01",
                "PI5, SPI_WrtRegMap_Dig,0x12,0xBF",
                "PI5, SPI_WrtRegMap_Dig,0x0E,0x88",
                "PI5, SPI_RdRegMap_Dig,0x0F",
                "PI5, SPI_WrtRegMap_Dig,0x0F,0xAF",
                "PI5, SPI_WrtRegMap_Dig,0x3F,0x00",
                "PI5, SPI_RdRegMap_Dig,0x31",
                "PI5, SPI_WrtRegMap_Dig,0x31,0x04",
                "PI5, SPI_WrtRegMap_Dig,0x2E,0x00",
                "PI5, SPI_WrtRegMap_Dig,0x2F,0x00",
                "PI5, SPI_WrtRegMap_Dig,0x30,0x00",
                "PI5, SPI_RdRegMap_Dig,0x31",
                "PI5, SPI_WrtRegMap_Dig,0x31,0x05",
                "DAQ",
                "PI5, SPI_WrtRegMap_Dig,0x2E,0x40",
                "PI5, SPI_WrtRegMap_Dig,0x2F,0x40",
                "PI5, SPI_WrtRegMap_Dig,0x30,0x40",
                "PI5, SPI_RdRegMap_Dig,0x31",
                "PI5, SPI_WrtRegMap_Dig,0x31,0x05",
                "DAQ",
                "PI5, SPI_WrtRegMap_Dig,0x2E,0x80",
                "PI5, SPI_WrtRegMap_Dig,0x2F,0x80",
                "PI5, SPI_WrtRegMap_Dig,0x30,0x80",
                "PI5, SPI_RdRegMap_Dig,0x31",
                "PI5, SPI_WrtRegMap_Dig,0x31,0x05",
                "DAQ",
                "PI5, SPI_WrtRegMap_Dig,0x2E,0xBF",
                "PI5, SPI_WrtRegMap_Dig,0x2F,0xBF",
                "PI5, SPI_WrtRegMap_Dig,0x30,0xBF",
                "PI5, SPI_RdRegMap_Dig,0x31",
                "PI5, SPI_WrtRegMap_Dig,0x31,0x05",
                "DAQ",
                "PI5, SPI_WrtRegMap_Dig,0x2E,0xFF",
                "PI5, SPI_WrtRegMap_Dig,0x2F,0xFF",
                "PI5, SPI_WrtRegMap_Dig,0x30,0xFF",
                "PI5, SPI_RdRegMap_Dig,0x31",
                "PI5, SPI_WrtRegMap_Dig,0x31,0x05",
                "DAQ",
            ],
        )
        self.assertIsNone(self.window._active_sequence)
        self.assertEqual(
            self._dac_values(),
            [[0.8, 2.2, 1.47]] * 4 + [[0.9, 2.3, 1.57]],
        )

    def test_analog_buttons_are_left_of_measurement_rows(self) -> None:
        self.window.statusBar().showMessage("Saved")
        self.window.show()
        self.app.processEvents()
        content = self.window.centralWidget()
        dac_table = self.window._dac_table
        self.assertTrue(content.rect().contains(
            dac_table.mapTo(content, dac_table.rect().bottomRight())
        ))
        self.assertEqual(dac_table.rowAt(dac_table.viewport().height() - 1), 4)
        self.assertFalse(dac_table.verticalScrollBar().isVisible())
        bgr_last = next(
            label for label in self.window.findChildren(QLabel)
            if label.text() == "4uA:"
        )
        self.assertEqual(
            [dac_table.horizontalHeaderItem(column).text() for column in range(dac_table.columnCount())],
            ["Code", "VL (V)", "VH (V)", "VREF (V)"],
        )
        self.assertEqual(
            [dac_table.item(row, 0).text() for row in range(dac_table.rowCount())],
            ["0x00", "0x40", "0x80", "0xBF", "0xFF"],
        )
        y = lambda widget: widget.mapTo(self.window, widget.rect().topLeft()).y()
        x = lambda widget: widget.mapTo(self.window, widget.rect().topLeft()).x()
        self.assertLess(y(bgr_last), y(self.window.check_dac_button))
        self.assertLess(y(self.window.check_dac_button), y(dac_table))
        self.assertLess(x(self.window.check_bgr_button), x(bgr_last))
        self.assertEqual(x(self.window.check_dac_button), x(dac_table))
        self.assertEqual(
            len(self.window._bgr_resistance_combo.parent().findChildren(
                type(self.window._bgr_resistance_combo)
            )),
            1,
        )
        self.assertGreater(y(self.window._bgr_resistance_combo), y(self.window.check_bgr_button))
        self.assertEqual(self.window.check_bgr_button.text(), "Check BGR")
        self.assertFalse(hasattr(self.window, "enable_output_button"))


    def test_spi_test_dispatches_selected_command_and_aligns_lamps(self) -> None:
        self.window.show()
        self.app.processEvents()
        for check, (lamp, _) in self.window._register_indicators.items():
            table = self.window._register_tables[check]
            self.assertEqual(
                lamp.mapToGlobal(lamp.rect().topRight()).x(),
                table.mapToGlobal(table.rect().topRight()).x(),
            )

        combo = self.window._spi_test_combo
        self.assertEqual(
            combo.mapToGlobal(combo.rect().topLeft()).x(),
            self.window._register_tables["Read_Digital"].mapToGlobal(
                self.window._register_tables["Read_Digital"].rect().topLeft()
            ).x(),
        )
        for index, command in enumerate(("Read_Digital", "Read_Analog", "Write_FF", "Write_00")):
            with self.subTest(command=command):
                combo.setCurrentIndex(index)
                with patch.object(self.window, "_send_command") as send:
                    self.window.spi_test_button.click()
                send.assert_called_once_with(f"PI5, {command}\n")
                if command.startswith("Write_"):
                    self.assertEqual(self.window._write_read_rows[command], {"Reg_Dig": [], "Reg_Ana": []})

    def test_power_output_reads_initial_state_and_toggles_saved_psu(self) -> None:
        self.assertFalse(self.window.power_output_button.isEnabled())
        self.assertIn("#4A2020", self.window.power_output_lamp.styleSheet())

        self.window._roic_settings.save_power_supply_resource("GPIB0::5::INSTR")
        calls: list[tuple[str, object]] = []
        state = {"on": True}

        class FakePsu:
            def __init__(self, resource: str) -> None:
                calls.append(("init", resource))

            def open(self) -> None:
                calls.append(("open", None))

            def is_output_enabled(self) -> bool:
                calls.append(("is_output_enabled", state["on"]))
                return state["on"]

            def set_output_enabled(self, enabled: bool) -> None:
                calls.append(("set_output_enabled", enabled))
                state["on"] = enabled

            def read_error(self) -> str:
                return ""

            def close(self) -> None:
                calls.append(("close", None))

        class ImmediateThread:
            def __init__(self, target, daemon: bool) -> None:
                del daemon
                self.target = target

            def start(self) -> None:
                self.target()

        with (
            patch("instruments.panels.function_test_window.E3648A", FakePsu),
            patch("instruments.panels.function_test_window.Thread", ImmediateThread),
        ):
            reopened = FunctionTestWindow(
                parent=self.parent,
                work_dir=Path(self._work_dir.name),
                tcp_client=self.client,
            )
            self.app.processEvents()
            self.assertTrue(reopened.power_output_button.isEnabled())
            self.assertTrue(reopened._psu_output_on)
            self.assertIn("#E53935", reopened.power_output_lamp.styleSheet())

            reopened.power_output_button.click()
            self.app.processEvents()
            self.assertFalse(reopened._psu_output_on)
            self.assertIn("#4A2020", reopened.power_output_lamp.styleSheet())

            reopened.power_output_button.click()
            self.app.processEvents()
            self.assertTrue(reopened._psu_output_on)
            self.assertIn("#E53935", reopened.power_output_lamp.styleSheet())
            reopened.close()

        self.assertIn(("init", "GPIB0::5::INSTR"), calls)
        self.assertIn(("set_output_enabled", False), calls)
        self.assertIn(("set_output_enabled", True), calls)


if __name__ == "__main__":
    unittest.main()
