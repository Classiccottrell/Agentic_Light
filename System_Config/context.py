#!/usr/bin/env python3
"""Dispatch context.py [--root ROOT] packet|validate|catalog|curate|handoff ..."""
import argparse
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent


def _child_env():
    """env for a spawned Python child — PYTHONUTF8=1 so its own default I/O
    encoding is UTF-8 regardless of platform (Windows otherwise defaults a
    piped child's stdio to the console codepage, e.g. cp1252)."""
    return {**os.environ, "PYTHONUTF8": "1"}


def main():
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--root", default=None)
    parser.add_argument("command", nargs="?", default="")
    parser.add_argument("rest", nargs=argparse.REMAINDER)
    args = parser.parse_args()

    root = Path(args.root) if args.root else ROOT

    if args.command == "packet":
        argv = [sys.executable, str(SCRIPT_DIR / "context_packet.py"), "--root", str(root), *args.rest]
    elif args.command == "handoff":
        argv = [sys.executable, str(SCRIPT_DIR / "context_handoff.py"), "--root", str(root), *args.rest]
    elif args.command == "validate":
        target = args.rest[0] if args.rest else str(root / "brain" / "records")
        rest = args.rest[1:] if args.rest else []
        argv = [sys.executable, str(SCRIPT_DIR / "context_validate.py"), "validate", target, "--root", str(root), *rest]
    elif args.command == "catalog":
        argv = [sys.executable, str(SCRIPT_DIR / "context_catalog.py"), "build", "--root", str(root),
                "--out-dir", str(root / "brain" / "index"), *args.rest]
    elif args.command == "curate":
        file_arg = args.rest[0] if args.rest else ""
        rest = args.rest[1:] if args.rest else []
        argv = [sys.executable, str(SCRIPT_DIR / "context_curate.py"), file_arg, "--root", str(root), *rest]
    else:
        print("usage: context.py [--root ROOT] packet|validate|catalog|curate|handoff", file=sys.stderr)
        return 2

    proc = subprocess.run(argv, env=_child_env())
    return proc.returncode


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
