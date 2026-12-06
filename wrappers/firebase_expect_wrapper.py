"""YAML wrapper (`!FirebaseExpect`) for validating HALO telemetry in Firebase RTDB."""

from __future__ import annotations

import logging
import os
import time
from typing import Any
import yaml

from tools.firebase_rtdb import (
    DEFAULT_DB_URL,
    NODE_NAMES,
    DutIdentity,
    FirebaseRtdbClient,
    NodeValidationReport,
    extract_dut_identity,
    validate_node,
)

from .expression import Expression, compile_expression
from .wrapper import Wrapper

LOGGER = logging.getLogger(__name__)

# Fallback device id for a DUT whose boot log does not print it (HALO 0.6.5 and
# 0.7.0 log "Cloud unique device id:" before the id is derived, so it is empty).
DEVICE_ID_ENV = "FIREBASE_DEVICE_ID"

VARIABLES = (
    "count",
    "valid",
    "payload_valid",
    "timestamps_valid",
    "latest_valid",
    "seq_contiguous",
    "epoch_leaks",
    "fix_count",
    "boot_times_valid",
    "cycle_seqs",
    "min_gap_s",
    "max_gap_s",
    "max_skew_s",
    "errors",
    "records",
    "checkpoints",
)


class _RunClock:
    """Tracks scenario start epoch and named wall-clock checkpoints across commands."""

    def __init__(self) -> None:
        """Record process start epoch in milliseconds."""
        self.run_start_ms = int(time.time() * 1000.0)
        self.checkpoints_ms: dict[str, int] = {}

    def mark(self, name: str, at_ms: int | None = None) -> int:
        """Save and return `at_ms` (default: now) as epoch ms under `name`."""
        stamp_ms = int(time.time() * 1000.0) if at_ms is None else at_ms
        self.checkpoints_ms[name] = stamp_ms
        return stamp_ms

    def resolve(self, since: str, command_start_ms: int) -> int:
        """Resolve `'run'`, `'command'`, or a named checkpoint to epoch ms."""
        if since == "run":
            return self.run_start_ms
        if since == "command":
            return command_start_ms
        if since in self.checkpoints_ms:
            return self.checkpoints_ms[since]
        known = ", ".join(sorted(["run", "command", *self.checkpoints_ms]))
        raise ValueError(f"FirebaseExpect: unknown checkpoint {since!r} (known: {known})")

    def snapshot(self) -> dict[str, int]:
        """Return `run` and every named checkpoint as epoch ms, for `{checkpoints}`."""
        return {"run": self.run_start_ms, **self.checkpoints_ms}


_CLOCK = _RunClock()


def mark_checkpoint(name: str, at_ms: int | None = None) -> int:
    """Save a named checkpoint for later `since:` / `{checkpoints}` use.

    Lets other tags (e.g. !DutLogExpect) stamp a checkpoint with the time an
    event was observed rather than the time a later command ran.
    """
    return _CLOCK.mark(name, at_ms)


def _report_to_variables(report: NodeValidationReport) -> dict[str, Any]:
    """Convert `NodeValidationReport` into the `{var}` dict evaluated by `Expression`."""
    return {
        "count": report.count,
        "valid": report.valid,
        "payload_valid": report.payload_valid,
        "timestamps_valid": report.timestamps_valid,
        "latest_valid": report.latest_valid,
        "seq_contiguous": report.seq_contiguous,
        "epoch_leaks": report.epoch_leaks,
        "fix_count": report.fix_count,
        "boot_times_valid": report.boot_times_valid,
        "cycle_seqs": report.cycle_seqs,
        "min_gap_s": report.min_gap_s,
        "max_gap_s": report.max_gap_s,
        "max_skew_s": report.max_skew_s,
        "errors": report.errors,
        "records": report.records,
    }


class FirebaseExpectWrapper(Wrapper):
    """Polls Firebase RTDB and evaluates a `validation` expression on HALO data."""

    def __init__(self, command_node: yaml.MappingNode) -> None:
        """Initialize default field values before `parse()` runs."""
        self.command_node = command_node
        self.name: str | None = None
        self.node: str | None = None
        self.device_id: str | None = None
        self.db_url: str = DEFAULT_DB_URL
        self.since: str = "run"
        self.lookback_s: float | None = None
        self.since_grace_s: float = 10.0
        self.mark_checkpoint: str | None = None
        self.max_skew_s: float = 120.0
        self.poll_interval_s: float = 5.0
        self.timeout_s: float = 30.0
        self.validation: str | None = None
        self.expression: Expression | None = None

    def _apply_scalar(self, key: str, val: str) -> None:
        """Assign one scalar YAML attribute onto this wrapper instance."""
        if key == "name":
            self.name = val
        elif key == "node":
            self.node = val
        elif key == "device_id":
            self.device_id = val
        elif key == "db_url":
            self.db_url = val
        elif key == "since":
            self.since = val
        elif key == "lookback_s":
            self.lookback_s = float(val)
        elif key == "since_grace_s":
            self.since_grace_s = float(val)
        elif key == "mark_checkpoint":
            self.mark_checkpoint = val
        elif key == "max_skew_s":
            self.max_skew_s = float(val)
        elif key == "poll_interval_s":
            self.poll_interval_s = float(val)
        elif key == "timeout_s":
            self.timeout_s = float(val)
        elif key == "validation":
            self.validation = val

    def parse(self) -> None:
        """Parse and statically validate `!FirebaseExpect` YAML attributes."""
        tag_name = self.command_node.tag.lstrip("!").rstrip(":")
        if tag_name != "FirebaseExpect":
            raise ValueError("Expected !FirebaseExpect tag")
        for key_node, val_node in self.command_node.value:
            if isinstance(key_node, yaml.ScalarNode) and isinstance(val_node, yaml.ScalarNode):
                self._apply_scalar(key_node.value, val_node.value)
        self._validate_parsed()
        LOGGER.info(
            "Parsed FirebaseExpect: name=%s, node=%s, since=%s, validation=%r",
            self.name,
            self.node,
            self.since,
            self.validation,
        )

    def _validate_parsed(self) -> None:
        """Verify field combinations and compile the `validation` AST at parse time."""
        if self.node is None and self.mark_checkpoint is None:
            raise ValueError("FirebaseExpect: specify 'node' (or 'mark_checkpoint')")
        if self.node is not None:
            if self.node not in NODE_NAMES:
                raise ValueError(
                    f"FirebaseExpect: unknown node {self.node!r}; expected one of {NODE_NAMES}"
                )
            if self.validation is None:
                raise ValueError("FirebaseExpect: 'validation' field is required when 'node' is set")
            self.expression = compile_expression(
                self.validation, VARIABLES, "FirebaseExpect: 'validation'"
            )
            if self.device_id is None:
                self.requires_dut_log = True
        if self.timeout_s <= 0 or self.poll_interval_s <= 0:
            raise ValueError("FirebaseExpect: timeout_s and poll_interval_s must be > 0")

    def _resolve_identity(self) -> tuple[str, DutIdentity]:
        """Determine target `device_id` and boot versions from YAML or DUT log."""
        identity = DutIdentity()
        if self.log_session is not None:
            mem_lines = (item.text for item in self.log_session.device_lines())
            identity = extract_dut_identity(self.log_session.device_path, mem_lines)
        dev_id = self.device_id or identity.device_id or os.environ.get(DEVICE_ID_ENV)
        if not dev_id:
            raise ValueError(
                "FirebaseExpect: could not find 'Cloud unique device id:' in DUT log "
                f"(and neither 'device_id' nor ${DEVICE_ID_ENV} was set)"
            )
        return dev_id, identity

    def _resolve_since_ms(self, cmd_start_ms: int) -> int:
        """Calculate the lower-bound timestamp in ms for timeline queries."""
        if self.lookback_s is not None:
            return cmd_start_ms - int(self.lookback_s * 1000.0)
        anchor_ms = _CLOCK.resolve(self.since, cmd_start_ms)
        return max(0, anchor_ms - int(self.since_grace_s * 1000.0))

    def _poll_until_valid(
        self,
        client: FirebaseRtdbClient,
        device_id: str,
        since_ms: int,
        identity: DutIdentity,
    ) -> tuple[bool, dict[str, Any], str | None]:
        """Poll `validate_node` until `self.expression` holds or `timeout_s` expires."""
        assert self.node is not None and self.expression is not None
        deadline = time.monotonic() + self.timeout_s
        last_vars: dict[str, Any] = {}
        last_err: str | None = None
        while True:
            try:
                report = validate_node(
                    client, self.node, device_id, since_ms, int(time.time() * 1000.0), self.max_skew_s, identity
                )
                last_vars = _report_to_variables(report)
                last_vars["checkpoints"] = _CLOCK.snapshot()
                last_err = None
                if self.expression.evaluate(last_vars):
                    return (True, last_vars, None)
            except ConnectionError as exc:
                last_err = str(exc)
                LOGGER.warning("FirebaseExpect poll transient error: %s", exc)
            if time.monotonic() >= deadline:
                return (False, last_vars, last_err)
            time.sleep(min(self.poll_interval_s, max(0.1, deadline - time.monotonic())))

    def execute(self) -> None:
        """Record optional checkpoint and poll Firebase until `validation` passes."""
        cmd_start_ms = int(time.time() * 1000.0)
        if self.mark_checkpoint is not None:
            stamped = _CLOCK.mark(self.mark_checkpoint)
            LOGGER.info("FirebaseExpect: marked checkpoint %r at %d ms", self.mark_checkpoint, stamped)
            if self.node is None or self.expression is None:
                return

        assert self.node is not None and self.expression is not None
        device_id, identity = self._resolve_identity()
        since_ms = self._resolve_since_ms(cmd_start_ms)
        passed, last_vars, last_err = self._poll_until_valid(
            FirebaseRtdbClient(db_url=self.db_url), device_id, since_ms, identity
        )
        self.validation_expected = self.validation
        actual = self.expression.describe(last_vars) if last_vars else f"error={last_err}"
        if not passed and last_vars.get("errors"):
            actual = f"{actual} | errors={last_vars['errors'][:3]}"
        self.validation_actual = actual
        if not passed:
            raise ValueError(
                f"FirebaseExpect failed on node {self.node!r} for {device_id}: "
                f"expected '{self.validation}', got {actual}"
            )
        LOGGER.info("FirebaseExpect PASS on %s/%s: %s", self.node, device_id, actual)
