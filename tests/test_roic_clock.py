"""ROIC external clock selection and TCP command tests."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from bolometer_asic_tcp_settings import BolometerAsicTcpSettingsStore, ROIC_CLOCK_OPTIONS
from instruments.bmt_tcp import BmtTcpClient


class RoicClockTest(unittest.TestCase):
    def test_8mhz_option_can_be_saved(self) -> None:
        self.assertIn("8MHz", ROIC_CLOCK_OPTIONS)
        with TemporaryDirectory() as work_dir:
            settings = BolometerAsicTcpSettingsStore(Path(work_dir))
            settings.save_clock_frequency("8MHz")
            self.assertEqual(settings.get_clock_frequency(), "8MHz")

    def test_8mhz_generate_command_and_reply(self) -> None:
        client = BmtTcpClient()
        with (
            patch.object(client, "send") as send,
            patch.object(client, "recv", return_value=b"GenCLK_EXT,OK,8MHz\n"),
        ):
            client.generate_roic_clock("8MHz")

        send.assert_called_once_with("PI5, GenCLK_EXT,8MHz\n")
        self.assertEqual(client.roic_clock_frequency, "8MHz")


if __name__ == "__main__":
    unittest.main()
