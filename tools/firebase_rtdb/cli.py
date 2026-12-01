"""Command-line entrypoint for inspecting and validating HALO Firebase RTDB data."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys
import time

from .client import DEFAULT_DB_URL, FirebaseRtdbClient
from .dut_context import DutIdentity, extract_dut_identity
from .validators import NODE_NAMES, validate_node


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser for `python3 -m tools.firebase_rtdb.cli`."""
    parser = argparse.ArgumentParser(description="Validate HALO telemetry in Firebase RTDB")
    parser.add_argument("--device-id", help="HALO device ID (e.g. halo_0123456789abcdef)")
    parser.add_argument("--device-log", type=Path, help="Optional .device.log to extract device ID")
    parser.add_argument(
        "--node",
        choices=[*NODE_NAMES, "all"],
        default="all",
        help="Firebase node to validate (default: all)",
    )
    parser.add_argument("--lookback-s", type=float, default=1800.0, help="Lookback window in seconds")
    parser.add_argument("--max-skew-s", type=float, default=120.0, help="Allowed clock skew in seconds")
    parser.add_argument("--db-url", default=DEFAULT_DB_URL, help="Firebase RTDB base URL")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run Firebase validation for one or all HALO nodes and print JSON summary."""
    args = build_parser().parse_args(argv)
    identity = extract_dut_identity(args.device_log) if args.device_log else DutIdentity()
    device_id = args.device_id or identity.device_id
    if not device_id:
        sys.stderr.write("Error: pass --device-id or --device-log containing boot output\n")
        return 2

    now_ms = int(time.time() * 1000.0)
    since_ms = now_ms - int(args.lookback_s * 1000.0)
    client = FirebaseRtdbClient(db_url=args.db_url)
    nodes = list(NODE_NAMES) if args.node == "all" else [args.node]
    reports = [
        asdict(validate_node(client, node, device_id, since_ms, now_ms, args.max_skew_s, identity))
        for node in nodes
    ]
    print(json.dumps(reports, indent=2))
    return 0 if all(r["payload_valid"] and r["timestamps_valid"] for r in reports) else 1


if __name__ == "__main__":
    raise SystemExit(main())
