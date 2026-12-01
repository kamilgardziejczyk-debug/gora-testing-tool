"""Standalone CLI for Nordic PPK2 power control and current measurement."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import time

from .device import Ppk2Device, list_ppk2_ports


def build_parser() -> argparse.ArgumentParser:
    """Build argument parser for `python3 -m tools.ppk2.cli`."""
    parser = argparse.ArgumentParser(description="Nordic PPK2 control and measurement CLI")
    parser.add_argument("--port", help="Serial port (default: /dev/ppk2 or USB auto-detect)")
    sub = parser.add_subparsers(dest="subcmd", required=True)

    sub.add_parser("list", help="List connected PPK2 USB data ports")

    pwr = sub.add_parser("power", help="Configure source mode and switch DUT power")
    pwr.add_argument("state", choices=["on", "off", "cycle"])
    pwr.add_argument("--voltage-mv", type=int, default=3700)
    pwr.add_argument("--off-s", type=float, default=2.0)

    meas = sub.add_parser("measure", help="Measure DUT current in mA")
    meas.add_argument("--duration-s", type=float, default=2.0)
    meas.add_argument("--settle-s", type=float, default=0.1)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Execute the requested PPK2 subcommand."""
    args = build_parser().parse_args(argv)
    if args.subcmd == "list":
        print(json.dumps([asdict(p) for p in list_ppk2_ports()], indent=2))
        return 0

    with Ppk2Device(port=args.port) as dev:
        if args.subcmd == "power":
            if args.state == "on":
                dev.configure_source(args.voltage_mv, power_on=True)
            elif args.state == "off":
                dev.set_power(False)
            else:
                dev.set_power(False)
                time.sleep(args.off_s)
                dev.configure_source(args.voltage_mv, power_on=True)
        elif args.subcmd == "measure":
            stats = dev.measure_current(args.duration_s, settle_s=args.settle_s)
            print(json.dumps(asdict(stats), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
