#!/usr/bin/env python3
"""human_gate.py — render a summary/diff and block on interactive [y/N].
Mirrors bootstrap's --uninstall TTY-check pattern: never auto-approves.
Usage: human_gate.py "<summary text>"   (falls back to stdin if no arg)
Exit codes: 0 approved | 1 declined | 2 pending (non-interactive)

decide(is_tty, read_line) holds the core y/N decision logic behind an
injectable is_tty flag and an injectable line-reader, so it's callable
directly from a test without a real pty (blueprint §2) — main() wires it to
the real terminal (sys.stdin.isatty(), input).
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "System_Config"))
from diagnostic_redaction import redact_text


def decide(is_tty, read_line):
    """Core y/N decision, fully injectable (is_tty flag + line-reader) so a
    test can exercise every branch — including the non-interactive "2"
    path — without a real pty or a subprocess. Never raises: read_line()
    raising EOFError is treated as an empty reply (declined), matching
    bash's `read -r || REPLY=""`."""
    if not is_tty:
        return 2
    print("Approve and create PR? [y/N]:", flush=True)
    try:
        reply = read_line()
    except EOFError:
        reply = ""
    if reply[:1] in ("y", "Y"):
        print("-> Approved.")
        return 0
    print("-> Declined. No PR will be created.")
    return 1


def main():
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("summary", nargs="?", default="")
    args, _ = parser.parse_known_args()

    is_tty = sys.stdin.isatty()
    summary = args.summary
    if not summary and not is_tty:
        summary = sys.stdin.read()

    print("=" * 50)
    print(" Human Gate — review before PR creation")
    print("=" * 50)
    print()
    print(redact_text(summary or "<no summary provided>"), end="")
    print()
    print("=" * 50)

    if not is_tty:
        print("Non-interactive session — cannot prompt for approval. Pending human review.")

    return decide(is_tty, input)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
