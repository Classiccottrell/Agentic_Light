#!/usr/bin/env python3
"""run_agent.py — provider-agnostic headless agent invocation (library
module, not a CLI). Python port of run_agent.sh, retargeted at BRAIN (not
VAULT). Callers: `import run_agent as ra; ra.run_agent("<prompt>")`.

Runs with each provider's edit-capable sandbox; cwd defaults to config.BRAIN
and a wall-clock watchdog bounds the run. POSIX uses process-group cleanup;
Unattended Windows execution is refused. Ollama is inference-only and
rejected (exit 64).
"""
import math
import os
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import config
import safe_log
from diagnostic_redaction import RedactingWriter

# MAX_SECONDS/MAX_BUDGET are captured ONCE, at import time — mirrors
# run_agent.sh's top-level `${MAX_SECONDS:-300}` assignment, executed once
# per bash `source`. A fresh `python3 ...` process (as every test fixture
# and every pipeline/run.py invocation is) gives the same "once per process"
# semantics. LOG/BRAIN below are the opposite: read fresh on every
# run_agent() call, matching run_agent.sh's live re-read of the ambient
# shell environment (callers like pipeline/run.sh set them via `LOG=...
# BRAIN=... run_agent "$PROMPT"` immediately before each call).
MAX_SECONDS = int(os.environ.get("MAX_SECONDS", "300"))
MAX_BUDGET = os.environ.get("MAX_BUDGET", "2.00")
CLEANUP_GRACE = 1.0
MAX_DIAGNOSTIC_BYTES = 1024 * 1024


def _build_argv(provider, command, model, prompt, brain, readonly=False):
    if provider == "gemini":
        argv = [command, "-p", prompt]
        if model:
            argv += ["--model", model]
        # --add-dir must stay on its own line/list-append (not folded into
        # one multi-arg literal) — test_run_agent.py's negative-control
        # fixture line-deletes this exact statement to prove the write-
        # confinement regression is still catchable. Do not refactor.
        argv += ["--add-dir", str(brain)]
        argv += ["--sandbox", "--approval-mode", "auto_edit"]
        return argv
    if provider == "codex":
        argv = [command, "exec", "--sandbox", "read-only" if readonly else "workspace-write"]
        if model:
            argv += ["--model", model]
        argv += [prompt]
        return argv
    # Claude's exclusive tool set and empty MCP config bound capabilities;
    # the pipeline, not the coder, owns git and shell.
    argv = [command, "-p", prompt]
    if model:
        argv += ["--model", model]
    argv += [
        "--restricted", "--tools", "Read,Write,Edit,Glob,Grep",
        "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
        "--disable-slash-commands", "--no-chrome",
        "--allowedTools", "Read,Write,Edit,Glob,Grep",
        "--disallowedTools", "Bash,KillShell,Task,WebFetch,WebSearch,NotebookEdit",
        "--permission-mode", "acceptEdits",
        "--max-budget-usd", MAX_BUDGET,
    ]
    if readonly:
        argv = ["Read,Glob,Grep" if item == "Read,Write,Edit,Glob,Grep" else item for item in argv]
        argv[argv.index("--permission-mode") + 1] = "default"
    return argv


def _run_posix(argv, brain, stdout_target, stderr_target, output_limit=None):
    """Clean the original Unix process group, even after its leader exits.

    Deliberate setsid escapes and SIGKILL of this wrapper remain outside this
    best-effort lifecycle guard. Only the direct child can be reaped here.
    """
    config.require_clean_process_state()
    cancelled = []
    handlers = {}
    proc = None
    timed_out = False
    escalated = False
    output_exceeded = False
    def cancel(signum, _frame):
        if not cancelled:
            cancelled.append(signum)
    if threading.current_thread() is threading.main_thread():
        for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            handlers[signum] = signal.signal(signum, cancel)
    try:
        proc = subprocess.Popen(argv, cwd=str(brain), stdout=subprocess.PIPE if output_limit else stdout_target,
                                stderr=stderr_target, start_new_session=True)
        captured = 0
        if output_limit:
            os.set_blocking(proc.stdout.fileno(), False)
        def capture_output():
            nonlocal captured, output_exceeded
            if not output_limit:
                return
            try:
                chunk = os.read(proc.stdout.fileno(), min(65536, output_limit + 1 - captured))
            except BlockingIOError:
                return
            stdout_target.write(chunk)
            stdout_target.flush()
            captured += len(chunk)
            output_exceeded = captured > output_limit
        until = time.monotonic() + MAX_SECONDS
        while proc.poll() is None and not cancelled and time.monotonic() < until:
            capture_output()
            if output_exceeded:
                break
            time.sleep(.025)
        timed_out = proc.poll() is None and not cancelled
        rc = proc.poll()
    finally:
        try:
            if proc is not None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                    until = time.monotonic() + CLEANUP_GRACE
                    while time.monotonic() < until:
                        proc.poll()
                        try:
                            os.killpg(proc.pid, 0)
                        except ProcessLookupError:
                            break
                        except PermissionError:
                            pass  # Unconfirmed while exiting; retry within grace.
                        time.sleep(.025)
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                        escalated = True
                    except ProcessLookupError:
                        pass
                except ProcessLookupError:
                    pass
                finally:
                    proc.wait(timeout=CLEANUP_GRACE)
                    # Reaping the leader does not confirm that its original
                    # group disappeared. Surviving descendants (or denied
                    # confirmation) must retain writer guards after SIGKILL.
                    until = time.monotonic() + CLEANUP_GRACE
                    while True:
                        try:
                            os.killpg(proc.pid, 0)
                        except ProcessLookupError:
                            break
                        except PermissionError:
                            pass  # Never interpret denied confirmation as absence.
                        if time.monotonic() >= until:
                            raise subprocess.TimeoutExpired("provider process-group cleanup", CLEANUP_GRACE)
                        time.sleep(.025)
                    if output_limit:
                        while not output_exceeded:
                            previous = captured
                            capture_output()
                            if previous == captured:
                                break
                        proc.stdout.close()
        except BaseException as exc:
            config.mark_process_cleanup_failed(exc)
            raise config.CleanupIncomplete("provider group cleanup failed; writer guards retained") from exc
        finally:
            if proc is not None and output_limit and proc.stdout is not None:
                proc.stdout.close()
            for signum, handler in handlers.items():
                signal.signal(signum, handler)
    if output_exceeded:
        return 122
    if cancelled:
        return 128 + cancelled[0]
    if timed_out:
        return 137 if escalated else 143
    return 128 - rc if rc < 0 else rc


def run_agent(prompt, log=None, brain=None, proposal_output=None):
    """Returns the coder process's shell-style exit status: 127 if no
    provider resolves, 64 if the resolved provider is ollama, 137/143 on
    watchdog kill/term, 128+N on any other signal, else the process's own
    exit code — same vocabulary run.sh's reason_for_status() expects.

    log: path for bounded, redacted combined diagnostics (None uses LOG).
    Exit 122 means output exceeded the wrapper's byte limit. Proposal stdout
    is a private raw protocol; its stderr is discarded rather than logged.
    brain: cwd for the child process (None = os.environ["BRAIN"], falling
    back to config.BRAIN) — see the module docstring on why this is a
    per-call parameter rather than a cached default.
    """
    config.require_clean_process_state()
    if os.name != "posix":
        print("[run_agent] unattended execution unsupported: reviewed descendant lifecycle requires POSIX.", file=sys.stderr)
        return 64
    if not math.isfinite(MAX_SECONDS) or MAX_SECONDS <= 0 or not math.isfinite(CLEANUP_GRACE) or CLEANUP_GRACE <= 0:
        raise ValueError("watchdog deadline and cleanup grace must be finite and positive")
    if brain is None:
        brain = os.environ.get("BRAIN") or str(config.BRAIN)
    if log is None:
        log = os.environ.get("LOG")

    if not config.resolve_agent_provider():
        return 127
    provider = config.AGENT_PROVIDER
    if provider == "ollama":
        print("[run_agent] Ollama is inference-only and cannot run write workflows.", file=sys.stderr)
        return 64

    if proposal_output and (provider != "claude" or os.name != "posix"):
        print("[run_agent] readonly JSON proposal mode supports Claude on POSIX only; selected provider is not retried.", file=sys.stderr)
        return 64
    argv = _build_argv(provider, config.AGENT_COMMAND, config.AGENT_MODEL, prompt, brain, readonly=bool(proposal_output))

    log_f = None
    proposal_f = None
    diagnostic_writer = None
    try:
        if log:
            log_f = safe_log.open_log(log, "ab")
        if proposal_output:
            flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            fd = os.open(proposal_output, flags, 0o600)
            try:
                info = os.fstat(fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or (hasattr(os, "getuid") and info.st_uid != os.getuid())):
                    raise ValueError("unsafe proposal output refused")
                os.fchmod(fd, 0o600)
                os.ftruncate(fd, 0)
                proposal_f = os.fdopen(fd, "wb")
            except BaseException:
                os.close(fd)
                raise
            # Raw JSON is a private machine protocol, not a diagnostic log.
            # Discard stderr rather than persist a second untrusted channel.
            return _run_posix(argv, brain, proposal_f, subprocess.DEVNULL, 65536)
        diagnostic_writer = RedactingWriter(log_f.write if log_f is not None else lambda _data: None)
        # Merge both diagnostic channels before bounded redaction; no raw spool
        # is ever created, including on deadline/cancellation/output overflow.
        return _run_posix(argv, brain, diagnostic_writer, subprocess.STDOUT, MAX_DIAGNOSTIC_BYTES)
    finally:
        try:
            if diagnostic_writer is not None:
                diagnostic_writer.finish()
        finally:
            if log_f is not None:
                log_f.close()
            if proposal_f is not None:
                proposal_f.close()



if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    # Library module — smoke-test only.
    sys.exit(run_agent(sys.argv[1] if len(sys.argv) > 1 else "smoke test"))
