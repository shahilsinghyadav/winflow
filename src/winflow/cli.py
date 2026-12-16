"""Winflow CLI helper (`winflow-cli`)."""

from __future__ import annotations

import argparse
import subprocess
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="winflow-cli", description="Winflow CLI helper")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("gui", help="Launch the Winflow desktop tray app")
    sub.add_parser("doctor", help="Check Windows environment, keys, and models")
    sub.add_parser("fixture", help="Launch the Winflow UIA test fixture window")
    run_p = sub.add_parser("run", help="Run an interactive command-line task")
    run_p.add_argument("rest", nargs=argparse.REMAINDER)

    args = parser.parse_args(argv)
    if args.cmd == "gui":
        from .app import main as gui_main

        return gui_main()
    if args.cmd == "fixture":
        from .testing.fixture_app import main as fix_main

        return fix_main()
    if args.cmd == "doctor":
        return subprocess.call([sys.executable, "-m", "freefall", "doctor"])
    if args.cmd == "run":
        return subprocess.call([sys.executable, "-m", "freefall", "run", *args.rest])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
