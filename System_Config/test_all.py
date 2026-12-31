#!/usr/bin/env python3
"""test_all.py — run every test suite in this workspace and print one table.

Runs, one at a time in a fixed order:
  - System_Config/test_*.py (test_support.py is a helper module, not a suite)
  - System_Config/test_*.sh (needs bash; SKIP when bash is not on PATH)
  - pipeline/test_pipeline.py
  - every non-test System_Config script with a `--self-test` mode
    (route_skill.py, white_label_check.py, specialize.py and the rest)

Each suite runs as its own process with this repo as the working directory.
Prints PASS/FAIL/SKIP per suite with its time, shows the tail of each failing
suite's output, and returns nonzero if any suite failed. Usage:

    python3 System_Config/test_all.py            # run everything
    python3 System_Config/test_all.py -k context # only suites whose path contains "context"
"""
import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HELPERS = {"test_support.py", "test_all.py"}
TAIL_LINES = 30


def _suites():
    config_dir = ROOT / "System_Config"
    suites = []
    for path in sorted(config_dir.glob("test_*.py")):
        if path.name not in HELPERS:
            suites.append((path, [sys.executable, str(path)]))
    bash = shutil.which("bash")
    for path in sorted(config_dir.glob("test_*.sh")):
        suites.append((path, [bash, str(path)] if bash else None))
    suites.append((ROOT / "pipeline" / "test_pipeline.py",
                   [sys.executable, str(ROOT / "pipeline" / "test_pipeline.py")]))
    for path in sorted(config_dir.glob("*.py")):
        if path.name.startswith("test_") or path.name in HELPERS:
            continue
        if '"--self-test"' in path.read_text(encoding="utf-8"):
            suites.append((path, [sys.executable, str(path), "--self-test"]))
    return suites


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run every Agentic Light test suite.")
    parser.add_argument("-k", dest="pattern", default="", help="only run suites whose path contains this text")
    args = parser.parse_args(argv)

    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    results = []
    for path, cmd in _suites():
        rel = path.relative_to(ROOT).as_posix()
        if args.pattern and args.pattern not in rel:
            continue
        label = rel + (" --self-test" if cmd and cmd[-1] == "--self-test" else "")
        if cmd is None:
            results.append((label, "SKIP", 0.0, "bash not found"))
            continue
        start = time.monotonic()
        proc = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True,
                              text=True, encoding="utf-8", errors="replace")
        elapsed = time.monotonic() - start
        output = (proc.stdout or "") + (proc.stderr or "")
        lines = output.strip().splitlines()
        if proc.returncode != 0:
            status = "FAIL"
        elif lines and "SKIP" in lines[-1]:
            status = "SKIP"
        else:
            status = "PASS"
        results.append((label, status, elapsed, output))
        print(f"  [{status}] {label} ({elapsed:.1f}s)", flush=True)

    if not results:
        print(f"test_all: no suite matches {args.pattern!r}")
        return 1

    failed = [r for r in results if r[1] == "FAIL"]
    for label, _, _, output in failed:
        tail = "\n".join(output.rstrip().splitlines()[-TAIL_LINES:])
        print(f"\n--- {label} (last {TAIL_LINES} lines) ---\n{tail}")

    counts = {s: sum(1 for r in results if r[1] == s) for s in ("PASS", "FAIL", "SKIP")}
    total = sum(r[2] for r in results)
    print(f"\ntest_all: {counts['PASS']} pass / {counts['FAIL']} fail / {counts['SKIP']} skip "
          f"(of {len(results)}) in {total:.0f}s")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
