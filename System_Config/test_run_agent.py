#!/usr/bin/env python3
"""test_run_agent.py — regression test for the gemini/agy --add-dir write-
confinement bug: agy silently ignores process cwd for writes unless
--add-dir <target> is passed, landing writes in
~/.gemini/antigravity-cli/scratch/ instead of $BRAIN. Python port of
test_run_agent.sh. Stubs agy to emulate that exact contract, so a future
edit that drops the flag fails this test instead of silently regressing
Agentic Light's write workflows.
"""
import importlib.util
import json
import os
import shutil
import stat
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

SYSCFG = Path(os.path.abspath(__file__)).parent
FIXTURE = Path(tempfile.mkdtemp(prefix="agentic-light-run-agent-test."))

BRAIN_DIR = FIXTURE / "brain"
FAKE_SCRATCH = FIXTURE / "fake_scratch"
BIN_DIR = FIXTURE / "bin"
for d in (BRAIN_DIR, FAKE_SCRATCH, FIXTURE / "logs", BIN_DIR):
    d.mkdir(parents=True)

# Stub agy: writes a marker into --add-dir's target if present, else into a
# stand-in for ~/.gemini/antigravity-cli/scratch/ — the real binary's
# documented behavior. Always exits 0: assertions below are filesystem-
# based, not exit-code-based. Writes to the ABSOLUTE FAKE_SCRATCH path (via
# the FAKE_SCRATCH env var, not a relative one) because run_agent already
# sets cwd=BRAIN before invoking this stub — a relative-path stub would
# land inside BRAIN even without --add-dir and silently defeat the control.
_AGY_STUB = '''#!''' + sys.executable + '''
import os, sys
args = sys.argv[1:]
target = None
for i, a in enumerate(args):
    if a == "--add-dir" and i + 1 < len(args):
        target = args[i + 1]
if target:
    with open(os.path.join(target, "write-marker.txt"), "w", encoding="utf-8") as f:
        f.write("WRITE-NONCE\\n")
else:
    with open(os.path.join(os.environ["FAKE_SCRATCH"], "write-marker.txt"), "w", encoding="utf-8") as f:
        f.write("WRITE-NONCE\\n")
sys.exit(0)
'''

agy_path = BIN_DIR / "agy"
with open(agy_path, "w", encoding="utf-8", newline="\n") as f:
    f.write(_AGY_STUB)
agy_path.chmod(agy_path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
with open(BIN_DIR / "agy.cmd", "w", encoding="utf-8", newline="") as f:
    f.write('@echo off\r\n"' + sys.executable + '" "%~dp0agy" %*\r\n')

# resolve_agent_provider() re-derives AGENT_COMMAND from PATH on every
# run_agent call, so the stub must be discoverable as "agy" on PATH rather
# than passed as an explicit bin path.
os.environ["PATH"] = os.pathsep.join([str(BIN_DIR), "/usr/bin", "/bin"])
os.environ["LOG"] = str(FIXTURE / "logs" / "run.log")
os.environ["FAKE_SCRATCH"] = str(FAKE_SCRATCH)
os.environ["MAX_SECONDS"] = "5"
os.environ["AGENTIC_LIGHT_PROVIDERS"] = "gemini"
os.environ["AGENTIC_LIGHT_PRIORITY"] = "gemini"
os.environ["AGENTIC_LIGHT_MODEL_GEMINI"] = "gemini-test"
os.environ["BRAIN"] = str(BRAIN_DIR)

sys.path.insert(0, str(SYSCFG))
import config          # noqa: E402
import run_agent as ra  # noqa: E402

_FAILURES = []


def check(label, cond, detail=""):
    if not cond:
        _FAILURES.append(f"{label}: {detail}")
        print(f"  [FAIL] {label}: {detail}", file=sys.stderr)


def security_checks():
    argv = ra._build_argv("claude", "fixture", "", "probe", BRAIN_DIR)
    check("Claude exclusive tools", argv[argv.index("--tools") + 1] == "Read,Write,Edit,Glob,Grep")
    check("Claude empty strict MCP", "--strict-mcp-config" in argv and json.loads(argv[argv.index("--mcp-config") + 1]) == {"mcpServers": {}})
    check("Claude restricted integrations", all(flag in argv for flag in ("--restricted", "--disable-slash-commands", "--no-chrome")))
    if os.name != "posix":
        print("  [skip] POSIX process-group fixtures; Windows direct-child behavior retained")
        return
    tree = FIXTURE / "tree.py"
    tree.write_text('''import os,signal,sys,time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
child=os.fork()
if child == 0:
    os.fork()
    with open(sys.argv[1], 'a', encoding='utf-8', newline='\\n') as f: f.write(str(os.getpid())+'\\n')
    while True:
        with open(sys.argv[1]+'.'+str(os.getpid()), 'w', encoding='utf-8', newline='\\n') as f: f.write(str(time.monotonic_ns()))
        time.sleep(.01)
while not os.path.exists(sys.argv[1]) or len(open(sys.argv[1], encoding='utf-8').read().splitlines()) < 2: time.sleep(.01)
if sys.argv[2] == 'exit': sys.exit(0)
while True: time.sleep(.05)
''', encoding="utf-8")
    def assert_stopped(pids, label):
        paths = [Path(str(pids) + '.' + pid) for pid in pids.read_text(encoding="utf-8").splitlines()]
        before = [path.read_bytes() for path in paths]
        time.sleep(.1)
        check(label, before == [path.read_bytes() for path in paths])
    for mode, expected in (("exit", 0), ("wait", 137)):
        pids = FIXTURE / (mode + '.pids')
        with mock.patch.object(ra, "MAX_SECONDS", .3), mock.patch.object(ra, "CLEANUP_GRACE", .1):
            rc = ra._run_posix([sys.executable, str(tree), str(pids), mode], BRAIN_DIR, subprocess.DEVNULL, subprocess.DEVNULL)
        check("POSIX normal/timeout status " + mode, rc == expected, rc)
        assert_stopped(pids, "POSIX descendants stopped " + mode)
    for sig in (signal.SIGTERM, signal.SIGHUP):
        pids = FIXTURE / (str(sig) + '.pids')
        code = ("import sys;sys.path.insert(0,sys.argv[1]);import run_agent as r;"
                "r.MAX_SECONDS=10;r.CLEANUP_GRACE=.1;"
                "raise SystemExit(r._run_posix([sys.executable,sys.argv[2],sys.argv[3],'wait'],sys.argv[4],None,None))")
        child = subprocess.Popen([sys.executable, "-c", code, str(SYSCFG), str(tree), str(pids), str(BRAIN_DIR)],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        until = time.monotonic() + 3
        while time.monotonic() < until:
            if pids.exists() and len(pids.read_text(encoding="utf-8").splitlines()) == 2:
                break
            time.sleep(.01)
        child.send_signal(sig)
        _out, errors = child.communicate(timeout=4)
        check("POSIX cancellation status " + str(sig), child.returncode == 128 + sig, errors)
        assert_stopped(pids, "POSIX cancellation descendants stopped " + str(sig))


def cleanup_failure_checks():
    if os.name != "posix":
        return
    for failure in ("denied", "unconfirmed", "group-survives-kill", "post-kill-denied"):
        lock = FIXTURE / ("cleanup-" + failure + ".lock")
        process = mock.Mock(pid=424242)
        process.poll.return_value = 0
        process.wait.return_value = 0
        if failure == "unconfirmed":
            process.wait.side_effect = subprocess.TimeoutExpired("fixture", .1)
        with mock.patch.object(config, "_PROCESS_CLEANUP_FAILURE", None):
            with mock.patch.object(ra.subprocess, "Popen", return_value=process) as launch:
                killed = []
                def signal_group(_pid, signum):
                    if signum == signal.SIGKILL:
                        killed.append(True)
                    if failure == "denied" or failure == "post-kill-denied" and signum == 0 and killed:
                        raise PermissionError("synthetic denied signal")
                    if failure != "group-survives-kill" and failure != "post-kill-denied":
                        raise ProcessLookupError()
                with mock.patch.object(ra.os, "killpg", side_effect=signal_group), \
                        mock.patch.object(ra, "CLEANUP_GRACE", .01):
                    try:
                        with config.acquire_lock(lock):
                            ra._run_posix(["fixture"], BRAIN_DIR, None, None)
                    except config.CleanupIncomplete:
                        pass
                    else:
                        check("cleanup failure raises " + failure, False)
                check("cleanup failure latch " + failure, config.process_cleanup_failed())
                check("cleanup failure retains lock " + failure, lock.is_dir())
                with mock.patch.object(config, "resolve_agent_provider") as resolve:
                    try:
                        ra.run_agent("must not launch")
                    except config.CleanupIncomplete:
                        pass
                    else:
                        check("subsequent provider refused " + failure, False)
                    check("provider resolution skipped " + failure, not resolve.called)
                check("exactly one launch on cleanup failure " + failure, launch.call_count == 1)
        lock.rmdir()


def main():
    marker = BRAIN_DIR / "write-marker.txt"
    scratch_marker = FAKE_SCRATCH / "write-marker.txt"

    ra.run_agent("regression probe")
    check("fixed gemini branch: write landed in $BRAIN", marker.is_file())
    check("fixed gemini branch: write did not leak into scratch dir", not scratch_marker.is_file())
    if marker.exists():
        marker.unlink()

    # Negative control: strip --add-dir from a copy of run_agent.py and
    # confirm the write escapes into the scratch dir instead. Proves this
    # test would have caught the original bug (silent mis-write), not just
    # that agy is reachable.
    original_src = (SYSCFG / "run_agent.py").read_text(encoding="utf-8")
    mutated_lines = [line for line in original_src.splitlines() if "--add-dir" not in line]
    mutated_path = FIXTURE / "run_agent_no_add_dir.py"
    mutated_path.write_text("\n".join(mutated_lines) + "\n", encoding="utf-8")

    spec = importlib.util.spec_from_file_location("run_agent_no_add_dir", mutated_path)
    mutated = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mutated)
    mutated.run_agent("regression probe")
    check("negative control: write escaped into scratch dir when --add-dir is stripped", scratch_marker.is_file())
    check("negative control: write should not have landed in $BRAIN without --add-dir", not marker.is_file())

    security_checks()
    cleanup_failure_checks()
    if _FAILURES:
        print("test_run_agent: FAILED", file=sys.stderr)
        return 1
    print("  [ok] gemini/agy --add-dir write-confinement regression test")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        sys.exit(main())
    finally:
        from test_support import rmtree_force
        try:
            rmtree_force(FIXTURE)
        except OSError:
            pass
