"""YAML wrapper (`!Ppk2`) for Nordic PPK2 power control and current validation."""

from __future__ import annotations

import logging
import time
import yaml

from tools.ppk2 import CurrentMeasurement, Ppk2Device, Ppk2Error

from .expression import Expression, compile_expression
from .wrapper import Wrapper

LOGGER = logging.getLogger(__name__)

ACTIONS = ("power_on", "power_off", "power_cycle", "measure")
VARIABLES = ("mean_ma", "min_ma", "max_ma", "samples", "duration_s")


class _PoweredPortsRegistry:
    """Tracks PPK2 ports left powered ON so `cleanup_all()` cuts power on abort."""

    def __init__(self) -> None:
        """Initialize empty set of active PPK2 serial port paths."""
        self.ports: set[str] = set()


_REGISTRY = _PoweredPortsRegistry()


def cleanup_all() -> None:
    """Best-effort power-off on every PPK2 port still energized at scenario exit."""
    for port in list(_REGISTRY.ports):
        try:
            with Ppk2Device(port=port) as dev:
                dev.set_power(False)
            LOGGER.info("PPK2 cleanup: turned off DUT power on %s", port)
        except (Ppk2Error, OSError) as exc:
            LOGGER.warning("PPK2 cleanup could not turn off %s: %s", port, exc)
    _REGISTRY.ports.clear()


class Ppk2Wrapper(Wrapper):
    """Controls Nordic PPK2 source supply (`power_on`/`off`/`cycle`) and `measure`."""

    def __init__(self, command_node: yaml.MappingNode) -> None:
        """Initialize default `!Ppk2` command fields."""
        self.command_node = command_node
        self.name: str | None = None
        self.port: str | None = None
        self.action: str | None = None
        self.voltage_mv: int = 3700
        self.off_s: float = 2.0
        self.duration_s: float = 2.0
        self.settle_s: float = 0.1
        self.validation: str | None = None
        self.expression: Expression | None = None

    def _apply_scalar(self, key: str, val: str) -> None:
        """Populate one YAML attribute on this wrapper."""
        if key == "name":
            self.name = val
        elif key == "port":
            self.port = val
        elif key == "action":
            self.action = val
        elif key == "voltage_mv":
            self.voltage_mv = int(val)
        elif key == "off_s":
            self.off_s = float(val)
        elif key == "duration_s":
            self.duration_s = float(val)
        elif key == "settle_s":
            self.settle_s = float(val)
        elif key == "validation":
            self.validation = val

    def parse(self) -> None:
        """Parse and validate `!Ppk2` attributes at scenario load time."""
        tag_name = self.command_node.tag.lstrip("!").rstrip(":")
        if tag_name != "Ppk2":
            raise ValueError("Expected !Ppk2 tag")
        for key_node, val_node in self.command_node.value:
            if isinstance(key_node, yaml.ScalarNode) and isinstance(val_node, yaml.ScalarNode):
                self._apply_scalar(key_node.value, val_node.value)
        if self.action not in ACTIONS:
            raise ValueError(f"Ppk2: 'action' must be one of {ACTIONS}, got {self.action!r}")
        if self.validation is not None:
            if self.action != "measure":
                raise ValueError("Ppk2: 'validation' is only supported with action: measure")
            self.expression = compile_expression(
                self.validation, VARIABLES, "Ppk2: 'validation'"
            )
        LOGGER.info("Parsed Ppk2: name=%s, action=%s, voltage_mv=%d", self.name, self.action, self.voltage_mv)

    def _evaluate_measurement(self, stats: CurrentMeasurement) -> None:
        """Check `self.expression` against `stats` and populate report fields."""
        variables = {
            "mean_ma": stats.mean_ma,
            "min_ma": stats.min_ma,
            "max_ma": stats.max_ma,
            "samples": stats.samples,
            "duration_s": stats.duration_s,
        }
        LOGGER.info(
            "PPK2 current: mean=%.3f mA, min=%.3f mA, max=%.3f mA (%d samples)",
            stats.mean_ma,
            stats.min_ma,
            stats.max_ma,
            stats.samples,
        )
        if self.expression is None:
            return
        passed = self.expression.evaluate(variables)
        self.validation_expected = self.validation
        self.validation_actual = self.expression.describe(variables)
        if not passed:
            raise ValueError(
                f"Ppk2 current check failed: expected '{self.validation}', got {self.validation_actual}"
            )

    def execute(self) -> None:
        """Execute power control or current sampling on the PPK2."""
        with Ppk2Device(port=self.port) as dev:
            if self.action == "power_on":
                dev.configure_source(self.voltage_mv, power_on=True)
                _REGISTRY.ports.add(dev.port)
            elif self.action == "power_off":
                dev.set_power(False)
                _REGISTRY.ports.discard(dev.port)
            elif self.action == "power_cycle":
                dev.set_power(False)
                time.sleep(self.off_s)
                dev.configure_source(self.voltage_mv, power_on=True)
                _REGISTRY.ports.add(dev.port)
            elif self.action == "measure":
                stats = dev.measure_current(self.duration_s, settle_s=self.settle_s)
                self._evaluate_measurement(stats)
