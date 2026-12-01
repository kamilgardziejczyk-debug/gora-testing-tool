"""Serial driver for Nordic PPK2 source-mode power switching and current measurement."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import queue
import threading
import time

import serial
from serial.tools import list_ports

from .protocol import (
    CMD_AVERAGE_START,
    CMD_AVERAGE_STOP,
    CMD_DEVICE_RUNNING_SET,
    CMD_GET_META_DATA,
    CMD_REGULATOR_SET,
    CMD_SET_POWER_MODE,
    CMD_SPIKE_FILTERING_ON,
    MODE_SOURCE,
    NORDIC_VID,
    PPK2_PID,
    SAMPLE_RATE_HZ,
    SAMPLE_SIZE,
    VDD_MAX_MV,
    VDD_MIN_MV,
    Ppk2Error,
    SampleConverter,
    default_modifiers,
    parse_metadata,
)

DEFAULT_UDEV_SYMLINK = Path("/dev/ppk2")


@dataclass(frozen=True)
class Ppk2PortInfo:
    """Discovered USB CDC data port for one Nordic PPK2 unit."""

    port: str
    serial_number: str
    location: str


@dataclass(frozen=True)
class CurrentMeasurement:
    """Summary statistics in milliamps for one PPK2 sampling window."""

    samples: int
    duration_s: float
    mean_ma: float
    min_ma: float
    max_ma: float


def list_ppk2_ports() -> list[Ppk2PortInfo]:
    """List PPK2 USB CDC data interfaces (`1915:c00a`, interface `:1.1`)."""
    found: list[Ppk2PortInfo] = []
    for info in list_ports.comports():
        if info.vid != NORDIC_VID or info.pid != PPK2_PID:
            continue
        loc = info.location or ""
        if loc and not loc.endswith("1"):
            continue
        found.append(Ppk2PortInfo(info.device, info.serial_number or "", loc))
    found.sort(key=lambda item: item.port)
    return found


def discover_ppk2_port(port: str | None = None) -> str:
    """Resolve explicit `port`, `/dev/ppk2` udev symlink, or single USB PPK2 port."""
    if port:
        return port
    if DEFAULT_UDEV_SYMLINK.exists():
        return str(DEFAULT_UDEV_SYMLINK)
    devices = list_ppk2_ports()
    if not devices:
        raise Ppk2Error("No Nordic PPK2 detected (check USB or pass explicit port)")
    if len(devices) > 1:
        names = ", ".join(f"{d.serial_number} ({d.port})" for d in devices)
        raise Ppk2Error(f"Multiple PPK2 devices detected, specify port explicitly: {names}")
    return devices[0].port


def _clear_hupcl(ser: serial.Serial) -> None:
    """Prevent Linux POSIX close() from dropping DTR and turning off PPK2 DUT power."""
    try:
        import termios

        attrs = termios.tcgetattr(ser.fd)
        if attrs[2] & termios.HUPCL:
            attrs[2] &= ~termios.HUPCL
            termios.tcsetattr(ser.fd, termios.TCSANOW, attrs)
    except (ImportError, OSError, AttributeError):
        return


class Ppk2Device:
    """Context-managed controller for a single Nordic PPK2 device."""

    def __init__(self, port: str | None = None, timeout_s: float = 1.0) -> None:
        """Open the PPK2 serial port exclusively and preserve DTR on close."""
        self.port = discover_ppk2_port(port)
        try:
            self._ser = serial.Serial(
                self.port,
                timeout=timeout_s,
                write_timeout=timeout_s,
                exclusive=True,
            )
        except serial.SerialException as exc:
            raise Ppk2Error(f"Cannot open PPK2 on {self.port}: {exc}") from exc
        _clear_hupcl(self._ser)
        self.modifiers = default_modifiers()
        self.vdd_mv: int = 3700

    def __enter__(self) -> Ppk2Device:
        """Enter context manager."""
        return self

    def __exit__(self, *_: object) -> None:
        """Close the serial port on context exit."""
        self.close()

    def close(self) -> None:
        """Close the underlying serial handle if open."""
        if self._ser.is_open:
            self._ser.close()

    def _write(self, *cmd: int) -> None:
        """Write raw command bytes to PPK2 and flush."""
        self._ser.write(bytes(cmd))
        self._ser.flush()

    def _drain(self, settle_s: float = 0.05) -> None:
        """Discard residual bytes buffered from an earlier capture."""
        time.sleep(settle_s)
        while self._ser.in_waiting:
            self._ser.read(self._ser.in_waiting)
            time.sleep(settle_s)

    def read_metadata(self, timeout_s: float = 5.0) -> None:
        """Read factory calibration constants and current VDD setting from PPK2."""
        self._write(CMD_AVERAGE_STOP)
        self._drain()
        self._write(CMD_GET_META_DATA)
        buf = b""
        deadline = time.monotonic() + timeout_s
        while b"END" not in buf:
            if time.monotonic() > deadline:
                raise Ppk2Error(f"Timeout reading PPK2 metadata on {self.port}")
            buf += self._ser.read(max(1, self._ser.in_waiting))
        text = buf.decode("utf-8", errors="replace")
        self.modifiers = parse_metadata(text[: text.find("END")])
        if isinstance(self.modifiers.get("VDD"), int):
            self.vdd_mv = int(self.modifiers["VDD"])

    def configure_source(self, voltage_mv: int, power_on: bool) -> None:
        """Configure PPK2 in source-meter mode at `voltage_mv` and set DUT power."""
        if not VDD_MIN_MV <= voltage_mv <= VDD_MAX_MV:
            raise Ppk2Error(f"PPK2 voltage_mv must be in [{VDD_MIN_MV}, {VDD_MAX_MV}]")
        self.read_metadata()
        self._write(CMD_REGULATOR_SET, (voltage_mv >> 8) & 0xFF, voltage_mv & 0xFF)
        self.vdd_mv = voltage_mv
        self._write(CMD_SET_POWER_MODE, MODE_SOURCE)
        self._write(CMD_SPIKE_FILTERING_ON)
        # The PPK2 drops a DEVICE_RUNNING_SET sent right behind SET_POWER_MODE
        # (DUT stays at 0 mA), so give it time to apply the mode first.
        time.sleep(0.1)
        self.set_power(power_on)

    def set_power(self, power_on: bool) -> None:
        """Switch PPK2 DUT output power on (`True`) or off (`False`)."""
        self._write(CMD_AVERAGE_STOP)
        self._drain(0.02)
        self._write(CMD_DEVICE_RUNNING_SET, 1 if power_on else 0)

    def _capture_bytes(self, target_bytes: int) -> list[bytes]:
        """Stream `target_bytes` from PPK2 on a reader thread without overflowing USB."""
        chunks: queue.Queue[bytes | None] = queue.Queue()
        stop = threading.Event()
        errors: list[BaseException] = []

        def _reader() -> None:
            """Read fixed-size byte stream from serial into `chunks`."""
            got = 0
            try:
                while not stop.is_set() and got < target_bytes:
                    data = self._ser.read(max(SAMPLE_SIZE, self._ser.in_waiting))
                    if not data:
                        continue
                    take = min(len(data), target_bytes - got)
                    chunks.put(data[:take])
                    got += take
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                chunks.put(None)

        self._drain()
        self._write(CMD_AVERAGE_START)
        worker = threading.Thread(target=_reader, name="ppk2-reader", daemon=True)
        worker.start()
        collected: list[bytes] = []
        try:
            while (item := chunks.get(timeout=5.0)) is not None:
                collected.append(item)
        finally:
            stop.set()
            worker.join(timeout=2.0)
            self._write(CMD_AVERAGE_STOP)
            self._drain()
        if errors:
            raise Ppk2Error(f"PPK2 stream error: {errors[0]}")
        return collected

    def measure_current(self, duration_s: float, settle_s: float = 0.1) -> CurrentMeasurement:
        """Measure calibrated current for `duration_s` and return mA summary stats."""
        if duration_s <= 0:
            raise Ppk2Error(f"duration_s must be > 0, got {duration_s}")
        self.read_metadata()
        if settle_s > 0:
            time.sleep(settle_s)
        target_bytes = int(duration_s * SAMPLE_RATE_HZ) * SAMPLE_SIZE
        converter = SampleConverter(self.modifiers, float(self.vdd_mv))
        count = 0
        total_a = 0.0
        min_a = float("inf")
        max_a = float("-inf")
        for chunk in self._capture_bytes(target_bytes):
            for amps in converter.feed(chunk):
                count += 1
                total_a += amps
                if amps < min_a:
                    min_a = amps
                if amps > max_a:
                    max_a = amps
        if count == 0:
            raise Ppk2Error("PPK2 returned 0 samples")
        mean_ma = (total_a / count) * 1000.0
        return CurrentMeasurement(
            samples=count,
            duration_s=round(count / SAMPLE_RATE_HZ, 4),
            mean_ma=round(mean_ma, 4),
            min_ma=round(min_a * 1000.0, 4),
            max_ma=round(max_a * 1000.0, 4),
        )
