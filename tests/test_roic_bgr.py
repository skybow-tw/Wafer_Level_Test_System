"""Checks for the ROIC BGR TCP/DAQ sequence without hardware."""

from __future__ import annotations

import os
import unittest
from collections import deque
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QWidget

from instruments.panels.function_test_window import FunctionTestWindow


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
        self.parent = QWidget()
        self.client = FakeClient([b"BGR_SET_OK\n"] * 4)
        self.window = FunctionTestWindow(parent=self.parent, tcp_client=self.client)

    def tearDown(self) -> None:
        self.window.close()
        self.parent.close()

    def test_each_bgr_setting_precedes_its_daq_read(self) -> None:
        readings = [
            [0.00499, 2.2, 1.47, 0.8],
            [0.00999, 2.2, 1.47, 0.8],
            [0.01989, 2.2, 1.47, 0.8],
            [0.04001, 2.2, 1.47, 0.8],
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
            self.window._read_voltages()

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
            [0.499, 0.999, 1.989, 4.001],
        )
        self.assertEqual(
            [display.value() for display in self.window._dac_voltage_displays],
            [2.2, 1.47, 0.8],
        )
        combos = self.window._bgr_resistance_combos
        self.assertEqual([combo.currentText() for combo in combos], ["10K"] * 4)
        self.assertEqual(
            [combos[0].itemText(index) for index in range(combos[0].count())],
            ["1k", "5K", "10K"],
        )
        combos[0].setCurrentIndex(0)
        self.assertEqual(self.window._bgr_current_displays[0].value(), 4.99)

    def test_unexpected_ack_stops_before_daq_read(self) -> None:
        self.client.replies = deque([b"BGR_ERROR\n"])
        with (
            patch("instruments.panels.function_test_window.read_roic_voltages") as read_daq,
            patch("instruments.panels.function_test_window.QMessageBox.warning") as warning,
        ):
            self.window._read_voltages()
        self.assertEqual(self.client.sent, ["PI5, SetBGR_0.5uA\n"])
        read_daq.assert_not_called()
        warning.assert_called_once()

    def test_bgr_ack_can_arrive_in_tcp_fragments(self) -> None:
        self.client.replies = deque([b"BGR_SET_", b"OK\n"])
        self.window._wait_for_bgr_ack(self.client)
        self.assertEqual(len(self.client.replies), 0)


if __name__ == "__main__":
    unittest.main()
