"""NI-DAQmx analog input helper for ROIC testing (e.g. PXIe-4309)."""

from __future__ import annotations

from instruments.pxi4461 import _load_nidaqmx

ROIC_SAMPLE_RATE_HZ = 1000.0
ROIC_SAMPLES_PER_CHANNEL = 100


def list_roic_daq_devices() -> list[tuple[str, bool]]:
    """List NI devices with ai0 through ai7, including simulated devices."""
    return _roic_daq_devices(_load_nidaqmx())


def _roic_daq_devices(nidaqmx) -> list[tuple[str, bool]]:
    devices = []
    for device in nidaqmx.system.System.local().devices:
        channels = set(device.ai_physical_chans.channel_names)
        if all(f"{device.name}/ai{index}" in channels for index in range(8)):
            devices.append((device.name, device.is_simulated))
    return devices


class RoicDaqSession:
    """Reusable NI-DAQmx Task for ROIC ai0:3 (+/-1 V) and ai4:7 (+/-10 V)."""

    def __init__(self, device_name: str | None = None) -> None:
        self._device_name = device_name
        self._task = None

    @property
    def device_name(self) -> str | None:
        return self._device_name

    def open(self) -> None:
        if self._task is not None:
            return
        nidaqmx = _load_nidaqmx()
        devices = [name for name, _ in _roic_daq_devices(nidaqmx)]
        if self._device_name is not None and self._device_name not in devices:
            raise RuntimeError(
                f"Selected NI DAQ device {self._device_name} is unavailable or lacks ai0 through ai7."
            )
        if not devices:
            raise RuntimeError("No NI DAQ device has analog inputs ai0 through ai7.")
        if self._device_name is None and len(devices) > 1:
            raise RuntimeError(
                f"Multiple NI DAQ devices have ai0 through ai7: {', '.join(devices)}"
            )
        device = self._device_name or devices[0]
        task = nidaqmx.Task()
        try:
            task.ai_channels.add_ai_voltage_chan(
                f"{device}/ai0:3", min_val=-1.0, max_val=1.0
            )
            task.ai_channels.add_ai_voltage_chan(
                f"{device}/ai4:7", min_val=-10.0, max_val=10.0
            )
            task.timing.cfg_samp_clk_timing(
                rate=ROIC_SAMPLE_RATE_HZ,
                samps_per_chan=ROIC_SAMPLES_PER_CHANNEL,
            )
        except Exception:
            task.close()
            raise
        self._task = task

    def read(self) -> list[float]:
        if self._task is None:
            self.open()
        samples = self._task.read(
            number_of_samples_per_channel=ROIC_SAMPLES_PER_CHANNEL,
            timeout=5.0,
        )
        return [float(sum(channel) / len(channel)) for channel in samples]

    def close(self) -> None:
        task = self._task
        self._task = None
        if task is not None:
            task.close()

    def __enter__(self) -> RoicDaqSession:
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def read_roic_voltages(device_name: str | None = None) -> list[float]:
    """Read and average ai0 through ai7 on the selected or only compatible NI device."""
    with RoicDaqSession(device_name) as session:
        return session.read()
