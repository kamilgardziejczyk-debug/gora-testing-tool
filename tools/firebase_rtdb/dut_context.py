"""Extract HALO device identity and firmware metadata from captured UART logs."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Iterable

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
DEVICE_ID_RE = re.compile(r"Cloud unique device id:\s*(halo_[A-Za-z0-9_-]+)")
PATCH_ID_RE = re.compile(r"/(halo_[0-9a-f]{16})(?:\.json|/)")
APP_VERSION_RE = re.compile(r"Equihealth App\s+(\S+)")
SLM_VERSION_RE = re.compile(r"SLM version:\s*(.+?)\s*$")
MODEM_VERSION_RE = re.compile(r"Modem version:\s*(\S+)")
SLM_PREFIX = "Kinetix "


@dataclass(frozen=True)
class DutIdentity:
    """Device ID and firmware strings advertised by the DUT on boot."""

    device_id: str | None = None
    app_version: str | None = None
    slm_version: str | None = None
    modem_version: str | None = None


def _normalize_slm_version(raw: str) -> str:
    """Match `versioning.c`, which strips leading `'Kinetix '` before cloud upload."""
    cleaned = raw.strip().strip('"')
    if cleaned.startswith(SLM_PREFIX):
        return cleaned[len(SLM_PREFIX):]
    return cleaned


def extract_identity_from_lines(lines: Iterable[str]) -> DutIdentity:
    """Scan log lines (stripping ANSI codes) for HALO identity and version strings."""
    device_id: str | None = None
    app_version: str | None = None
    slm_version: str | None = None
    modem_version: str | None = None

    for raw_line in lines:
        line = ANSI_RE.sub("", raw_line)
        if match := DEVICE_ID_RE.search(line):
            device_id = match.group(1)
        elif device_id is None and (match := PATCH_ID_RE.search(line)):
            device_id = match.group(1)
        elif match := APP_VERSION_RE.search(line):
            app_version = match.group(1)
        elif match := SLM_VERSION_RE.search(line):
            slm_version = _normalize_slm_version(match.group(1))
        elif match := MODEM_VERSION_RE.search(line):
            modem_version = match.group(1)

    return DutIdentity(
        device_id=device_id,
        app_version=app_version,
        slm_version=slm_version,
        modem_version=modem_version,
    )


def extract_dut_identity(
    device_log_path: Path | None,
    fallback_lines: Iterable[str] = (),
) -> DutIdentity:
    """Read full disk `.device.log` first (survives 8h runs), falling back to memory lines."""
    if device_log_path is not None and device_log_path.is_file():
        with device_log_path.open("r", encoding="utf-8", errors="replace") as handle:
            identity = extract_identity_from_lines(handle)
        if identity.device_id is not None:
            return identity
    return extract_identity_from_lines(fallback_lines)
