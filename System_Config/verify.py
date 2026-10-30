#!/usr/bin/env python3
"""Conformance contract v1: isolated CURRENT source, fake providers, exact evidence."""
import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

from test_support import copy_current_source

ROOT = Path(__file__).resolve().parent.parent
CONTRACT_VERSION = 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, help="write exact JSON evidence to this explicit destination")
    parser.add_argument("--native", action="store_true", help="require macOS native offline boundary checks")
    args = parser.parse_args()
    checks = [
        ["System_Config/test_encoding.py"], ["System_Config/test_providers.py"],
        ["System_Config/test_run_agent.py"],
        ["System_Config/test_context_security.py"], ["System_Config/test_context_packet.py"],
        ["System_Config/test_ingest_proposal.py"], ["System_Config/test_gate_boundary.py"],
        ["System_Config/test_diagnostic_redaction.py"], ["System_Config/test_ingest_state_reads.py"],
        ["System_Config/test_safe_log.py"],
        ["System_Config/monday_init.py", "--self-test"], ["System_Config/friday_process.py", "--self-test"],
        ["System_Config/log_session.py", "--self-test"], ["System_Config/daily_ingest.py", "--self-test"],
        ["pipeline/test_pipeline.py"], ["System_Config/preset_audit.py"],
        ["System_Config/gen_governance.py", "--check"],
    ]
    if args.native:
        checks.append(["System_Config/test_gate_boundary.py", "--native"])
    evidence = {"contract_version": CONTRACT_VERSION, "platform": platform.platform(),
                "python": platform.python_version(), "results": [],
                "skips": ["native Windows/Linux gate backend unsupported",
                          "live providers, browser e2e, remote PR, notification and recovery deployment not run"]}
    if not args.native:
        evidence["skips"].append("native macOS sandbox checks not requested")
    with tempfile.TemporaryDirectory(prefix="agentic-conformance-") as temporary:
        root = copy_current_source(ROOT, Path(temporary) / "harness")
        manifest = (root / "source-manifest.json").read_bytes()
        evidence["source_sha256"] = hashlib.sha256(manifest).hexdigest()
        evidence["source_manifest"] = json.loads(manifest)
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        # Fixtures explicitly install fake providers. Never allow configured live resolution.
        env.pop("AGENTIC_LIGHT_PROVIDERS", None)
        env.pop("AGENTIC_LIGHT_PRIORITY", None)
        for check in checks:
            command = [sys.executable, *check]
            try:
                proc = subprocess.run(command, cwd=str(root), env=env, capture_output=True,
                                      encoding="utf-8", errors="replace", timeout=180)
                result = {"command": ["python3", *check], "exit": proc.returncode,
                          "stdout": proc.stdout, "stderr": proc.stderr}
            except subprocess.TimeoutExpired as exc:
                def text_output(value):
                    return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else value or ""
                result = {"command": ["python3", *check], "exit": 124, "timeout_seconds": 180,
                          "stdout": text_output(exc.stdout), "stderr": text_output(exc.stderr)}
            evidence["results"].append(result)
            print(("PASS " if result["exit"] == 0 else "FAIL ") + "python3 " + " ".join(check), flush=True)
    if args.report:
        with open(args.report, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(evidence, handle, indent=2)
    return 1 if any(result["exit"] for result in evidence["results"]) else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
