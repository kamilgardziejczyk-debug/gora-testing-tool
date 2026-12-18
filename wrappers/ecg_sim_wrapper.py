"""!EcgSim - set the Pico ECG simulator (~/Projects/ecg_simulator) on the DUT's ECG leads."""

from __future__ import annotations

import logging
from typing import Any

import yaml

from tools.ecg_sim import SETTINGS, EcgSim

from .expression import Expression, compile_expression
from .wrapper import Wrapper

LOGGER = logging.getLogger(__name__)

VARIABLES = ("status",)
_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


class EcgSimWrapper(Wrapper):
    """Applies `settings` to the simulator, then checks its reported config.

    The simulator keeps running between commands (it is a free-running Pico),
    so one !EcgSim at the start of a scenario sets the signal for the whole run.
    `validation` (optional) sees `{status}`, the simulator's config as a dict.
    """

    def __init__(self, command_node: yaml.MappingNode) -> None:
        self.command_node = command_node
        self.name: str | None = None
        self.port: str | None = None
        self.settings: dict[str, Any] = {}
        self.validation: str | None = None
        self.expression: Expression | None = None
        self.status: dict[str, Any] = {}

    def parse(self) -> None:
        tag_name = self.command_node.tag.lstrip("!").rstrip(":")
        if tag_name != "EcgSim":
            raise ValueError("Expected !EcgSim tag")
        for key_node, value_node in self.command_node.value:
            if not isinstance(key_node, yaml.ScalarNode):
                continue
            key = key_node.value
            if key == "settings":
                self.settings = self._parse_settings(value_node)
            elif isinstance(value_node, yaml.ScalarNode):
                if key == "name":
                    self.name = value_node.value
                elif key == "port":
                    self.port = value_node.value
                elif key == "validation":
                    self.validation = value_node.value
        if not self.settings and self.validation is None:
            raise ValueError("EcgSim: give 'settings', 'validation' or both")
        if self.validation is not None:
            self.expression = compile_expression(self.validation, VARIABLES, "EcgSim")
        LOGGER.info("Parsed EcgSim: name=%s, settings=%s, validation=%r",
                    self.name, self.settings, self.validation)

    @staticmethod
    def _parse_settings(node: yaml.Node) -> dict[str, Any]:
        if not isinstance(node, yaml.MappingNode):
            raise ValueError("EcgSim: 'settings' must be a mapping")
        out: dict[str, Any] = {}
        for key_node, value_node in node.value:
            key = key_node.value
            raw = str(value_node.value).strip()
            kind = SETTINGS.get(key)
            if kind is None:
                raise ValueError(f"EcgSim: unknown setting {key!r} (one of: {', '.join(SETTINGS)})")
            if kind is bool:
                if raw.lower() not in _TRUE | _FALSE:
                    raise ValueError(f"EcgSim: {key!r} must be true/false, got {raw!r}")
                out[key] = raw.lower() in _TRUE
            else:
                try:
                    out[key] = float(raw)
                except ValueError:
                    raise ValueError(f"EcgSim: {key!r} needs a number, got {raw!r}") from None
        return out

    def execute(self) -> None:
        sim = EcgSim(self.port)
        self.status = sim.apply(self.settings) if self.settings else sim.status()
        LOGGER.info("EcgSim on %s: %s", sim.port, self.status)
        if self.expression is None:
            return
        variables = {"status": self.status}
        self.validation_expected = self.validation
        self.validation_actual = self.expression.describe(variables)
        if not self.expression.evaluate(variables):
            raise ValueError(f"EcgSim: expected '{self.validation}', got {self.validation_actual}")
