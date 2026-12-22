"""Persist the ROIC tester endpoint, DAQ device and external clock selection."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path


logger = logging.getLogger(__name__)

SETTINGS_FILE_NAME = "bolometer_asic_tcp_settings.json"
DEFAULT_IP = "192.168.50.186"
DEFAULT_PORT = 5000
ROIC_CLOCK_OPTIONS = ("1MHz", "5MHz", "8MHz", "10MHz")
DEFAULT_PSU_PRE_ON_DELAY_MS = 500
DEFAULT_PSU_POST_ON_DELAY_MS = 100
DEFAULT_PSU_POST_OFF_DELAY_MS = 100


@dataclass(frozen=True)
class BolometerAsicTcpEndpoint:
    ip: str
    port: int


@dataclass(frozen=True)
class PowerSupplyDelays:
    pre_on_ms: int = DEFAULT_PSU_PRE_ON_DELAY_MS
    post_on_ms: int = DEFAULT_PSU_POST_ON_DELAY_MS
    post_off_ms: int = DEFAULT_PSU_POST_OFF_DELAY_MS


class BolometerAsicTcpSettingsStore:
    def __init__(self, work_dir: Path | None = None) -> None:
        self._path = (work_dir or Path.cwd()) / SETTINGS_FILE_NAME

    def _read_settings(self) -> dict:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            logger.warning("Unable to read %s: %s", self._path, exc)
            return {}
        return raw if isinstance(raw, dict) else {}

    def get_endpoint(self) -> BolometerAsicTcpEndpoint:
        raw = self._read_settings()
        if "ip" in raw or "port" in raw:
            ip = raw.get("ip")
            port = raw.get("port")
            if (
                isinstance(ip, str)
                and ip.strip()
                and isinstance(port, int)
                and not isinstance(port, bool)
                and 1 <= port <= 65535
            ):
                return BolometerAsicTcpEndpoint(ip.strip(), port)
            logger.warning("Invalid Bolometer ASIC server settings in %s", self._path)
        return BolometerAsicTcpEndpoint(DEFAULT_IP, DEFAULT_PORT)

    def get_clock_frequency(self) -> str:
        frequency = self._read_settings().get("clock_frequency")
        return frequency if frequency in ROIC_CLOCK_OPTIONS else ROIC_CLOCK_OPTIONS[0]

    def save_clock_frequency(self, frequency: str) -> None:
        if frequency in ROIC_CLOCK_OPTIONS:
            self._save_settings(clock_frequency=frequency)

    def get_daq_device(self) -> str | None:
        name = self._read_settings().get("daq_device")
        if isinstance(name, str) and name.strip():
            return name.strip()
        try:
            return self._path.with_name("roic_daq_device.txt").read_text(encoding="utf-8").strip() or None
        except (OSError, UnicodeError):
            return None

    def save_daq_device(self, name: str) -> None:
        self._save_settings(daq_device=name)

    def get_power_supply_resource(self) -> str | None:
        """VISA resource name of the selected E3648A (e.g. ``GPIB0::5::INSTR``)."""
        name = self._read_settings().get("power_supply_resource")
        return name.strip() if isinstance(name, str) and name.strip() else None

    def save_power_supply_resource(self, resource: str) -> None:
        self._save_settings(power_supply_resource=resource)

    def get_power_supply_delays(self) -> PowerSupplyDelays:
        raw = self._read_settings()

        def _valid_ms(key: str, default: int) -> int:
            val = raw.get(key)
            if isinstance(val, int) and not isinstance(val, bool) and 0 <= val <= 3000:
                return val
            return default

        return PowerSupplyDelays(
            pre_on_ms=_valid_ms("psu_pre_on_delay_ms", DEFAULT_PSU_PRE_ON_DELAY_MS),
            post_on_ms=_valid_ms("psu_post_on_delay_ms", DEFAULT_PSU_POST_ON_DELAY_MS),
            post_off_ms=_valid_ms("psu_post_off_delay_ms", DEFAULT_PSU_POST_OFF_DELAY_MS),
        )

    def save_power_supply_delays(
        self, pre_on_ms: int, post_on_ms: int, post_off_ms: int
    ) -> None:
        try:
            self._save_settings(
                psu_pre_on_delay_ms=int(pre_on_ms),
                psu_post_on_delay_ms=int(post_on_ms),
                psu_post_off_delay_ms=int(post_off_ms),
            )
        except OSError as exc:
            logger.warning("Unable to save %s: %s", self._path, exc)

    def get_test_items(
        self, labels: tuple[str, ...], defaults: tuple[str, ...]
    ) -> tuple[str, ...]:
        selected = self._read_settings().get("test_items")
        if isinstance(selected, list) and all(isinstance(item, str) for item in selected):
            return tuple(label for label in labels if label in selected)
        return defaults

    def save_test_items(self, selected: list[str]) -> None:
        self._save_settings(test_items=selected)

    def get_daq_channel_settings(self) -> dict[str, object]:
        raw = self._read_settings().get("daq_channels")
        defaults: dict[str, object] = {
            "bgr_channels": ["ai0", "ai1", "ai2", "ai3"],
            "bgr_range_v": 1.0,
            "dac_channels": ["ai4", "ai5", "ai6"],
            "dac_range_v": 10.0,
            "por_channel": "ai7",
            "por_range_v": 10.0,
        }
        if not isinstance(raw, dict):
            return defaults
        for key, default in defaults.items():
            val = raw.get(key)
            if isinstance(default, list) and isinstance(val, list) and len(val) == len(default) and all(isinstance(x, str) and x.strip() for x in val):
                defaults[key] = [x.strip() for x in val]
            elif isinstance(default, str) and isinstance(val, str) and val.strip():
                defaults[key] = val.strip()
            elif isinstance(default, float) and isinstance(val, (int, float)) and not isinstance(val, bool) and val in (0.1, 1.0, 10.0, 15.0):
                defaults[key] = float(val)
        return defaults

    def save_daq_channel_settings(self, config: dict[str, object]) -> None:
        self._save_settings(daq_channels=config)

    def _save_settings(self, **updates: str | int | list[str] | dict[str, object]) -> None:
        settings = self._read_settings()
        settings.update(updates)
        self._path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")

    def save_endpoint(self, ip: str, port: int) -> None:
        ip = ip.strip()
        if not ip or not 1 <= port <= 65535:
            return
        try:
            self._save_settings(ip=ip, port=port)
        except OSError as exc:
            logger.warning("Unable to save %s: %s", self._path, exc)
