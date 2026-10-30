#!/usr/bin/env python3
"""Version 1 gate boundary: macOS Seatbelt, offline, bounded, fail closed.

Only target, private scratch and this adapter directory are readable alongside
fixed runtime roots. No home-wide/user configurable read roots are accepted.
POSIX group cleanup is best effort; Seatbelt restrictions survive setsid escapes.
"""
import os
import selectors
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CONTRACT_VERSION = 1
ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "System_Config"))
from diagnostic_redaction import redact_text


def minimal_env(scratch, tool_bin=None):
    return {"PATH": (str(tool_bin) + ":" if tool_bin else "") + "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin",
            "HOME": str(scratch), "TMPDIR": str(scratch), "TMP": str(scratch),
            "TEMP": str(scratch), "PYTHONUTF8": "1", "PYTHONNOUSERSITE": "1",
            "LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8",
            "npm_config_offline": "true", "npm_config_update_notifier": "false",
            # npm run must include its pre/post hooks; confinement, not hook
            # suppression, contains project code. Package acquisition stays offline.
            "npm_config_ignore_scripts": "false", "CI": "1",
            "AGENTIC_GATE_ARTIFACTS": str(scratch / "artifacts")}


def _profile():
    return '''(version 1)
(deny default)
(allow process-exec (subpath "/usr/bin") (subpath "/bin")
 (subpath "/opt/homebrew/Cellar") (subpath "/opt/homebrew/bin")
 (subpath (param "TARGET")) (subpath (param "RUNTIME")) (subpath (param "NODE_RUNTIME")))
(allow process-fork)
; Node's allocator needs getpagesize; its OS module needs uname. Permit only
; their exact read-only sysctls, never the broader sysctl-read operation.
(allow sysctl-read (sysctl-name "hw.ncpu") (sysctl-name "hw.memsize")
 (sysctl-name "hw.pagesize_compat") (sysctl-name "hw.machine")
 (sysctl-name "kern.osrelease") (sysctl-name "kern.ostype")
 (sysctl-name "kern.version") (sysctl-name "kern.hostname"))
(allow file-read-metadata)
; dyld-support.sb requires opening the root directory for openat. This literal
; permits the directory itself, never a subtree or any file beneath it.
(allow file-read* (literal "/"))
(allow file-read* (subpath "/System") (subpath "/usr/bin") (subpath "/usr/lib") (subpath "/usr/libexec") (subpath "/usr/share")
 (subpath "/bin") (subpath "/sbin") (subpath "/opt/homebrew/Cellar") (subpath "/opt/homebrew/opt") (subpath "/opt/homebrew/bin")
 (subpath "/Library/Apple/System/Library")
 (subpath "/private/var/db/dyld")
 (subpath (param "TARGET")) (subpath (param "ADAPTERS"))
 (subpath (param "RUNTIME")) (subpath (param "NODE_RUNTIME")) (subpath (param "SCRATCH"))
 (literal "/dev/null") (literal "/dev/random") (literal "/dev/urandom"))
(allow file-write* (subpath (param "SCRATCH"))
 (literal "/dev/null"))
'''


def node_runtime():
    """Reviewed nvm version closure only; never permit a user home/config root."""
    command = shutil.which("node")
    if not command:
        return None
    node = Path(command).resolve()
    prefix = node.parent.parent
    if node.name == "node" and node.parent.name == "bin" and prefix.parent == Path.home() / ".nvm/versions/node" and re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", prefix.name):
        if hasattr(os, "getuid") and prefix.stat().st_uid != os.getuid():
            return None
        return prefix
    return None


def _cleanup(proc, expected_completion=False):
    """Return false on denied/unconfirmed group cleanup; never claim reaping grandchildren."""
    if expected_completion:
        try:
            proc.wait(timeout=0.2)
        except subprocess.TimeoutExpired:
            pass
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            break
        except OSError:
            return False
        try:
            proc.wait(timeout=0.2)
        except subprocess.TimeoutExpired:
            pass
        time.sleep(0.05)
    try:
        proc.wait(timeout=0.5)
    except subprocess.TimeoutExpired:
        return False
    try:
        os.killpg(proc.pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return False


def run(argv, cwd, roots=None, timeout=300, max_output=1048576):
    """Return (status, redaction-ready output). 78=boundary unavailable,
    124=deadline, 122=output cap, 125=cleanup uncertain. No host fallback.
    `roots` may only repeat the target; arbitrary read/write roots are refused.
    """
    working = Path(os.path.abspath(cwd))
    target = Path(os.path.abspath(roots[0])) if roots else working
    if working != target and target not in working.parents:
        return 78, "BLOCKED: working directory escapes target\n"
    if sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file():
        return 78, "BLOCKED: reviewed macOS sandbox-exec gate boundary unavailable\n"
    if not target.is_dir() or target.resolve() != target:
        return 78, "BLOCKED: gate target must be an existing canonical directory\n"
    if roots and any(Path(root).resolve() != target for root in roots):
        return 78, "BLOCKED: additional gate roots are not reviewed\n"
    if not isinstance(timeout, (int, float)) or not 0 < timeout <= 3600:
        return 78, "BLOCKED: gate timeout must be positive and at most 3600 seconds\n"
    if not isinstance(max_output, int) or not 0 < max_output <= 10485760:
        return 78, "BLOCKED: invalid gate output bound\n"
    executable = Path(argv[0]).resolve() if Path(argv[0]).is_absolute() else None
    if executable is None or not executable.is_file():
        return 78, "BLOCKED: gate executable must be a resolved installed file\n"
    runtime = Path(sys.base_prefix).resolve()
    if runtime in (Path("/"), Path("/usr"), Path("/usr/local"), Path("/opt/homebrew"), Path.home(), Path("/Users")) or len(runtime.parts) < 4:
        return 78, "BLOCKED: interpreter runtime prefix is not a narrow reviewed read root\n"
    with tempfile.TemporaryDirectory(prefix="agentic-gate-") as temporary:
        scratch = Path(temporary).resolve()
        (scratch / "artifacts").mkdir()
        profile = scratch / "boundary.sb"
        profile.write_text(_profile(), encoding="utf-8")
        tools = node_runtime()
        command = ["/usr/bin/sandbox-exec", "-D", "TARGET=" + str(target),
                   "-D", "ADAPTERS=" + str(Path(__file__).resolve().parent),
                   "-D", "RUNTIME=" + str(runtime),
                   "-D", "NODE_RUNTIME=" + str(tools or scratch / "no-node-runtime"),
                   "-D", "SCRATCH=" + str(scratch), "-f", str(profile), *map(str, argv)]
        proc = subprocess.Popen(command, cwd=str(working), env=minimal_env(scratch, tools / "bin" if tools else None),
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, start_new_session=True)
        output = bytearray()
        status = None
        deadline = time.monotonic() + timeout
        selector = selectors.DefaultSelector()
        os.set_blocking(proc.stdout.fileno(), False)
        selector.register(proc.stdout, selectors.EVENT_READ)
        try:
            while selector.get_map():
                if time.monotonic() >= deadline:
                    status = 124
                    break
                for key, _event in selector.select(min(0.05, max(0, deadline - time.monotonic()))):
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    remaining = max_output - len(output)
                    output.extend(chunk[:remaining])
                    if len(chunk) > remaining:
                        status = 122
                        break
                if status is not None:
                    break
                if proc.poll() is not None:
                    # A surviving child holding the pipe must not extend the deadline.
                    break
        finally:
            selector.close()
            clean = _cleanup(proc, expected_completion=status is None)
            proc.stdout.close()
        if not clean:
            return 125, "BLOCKED: gate process-group cleanup unconfirmed; retain writer locks\n"
        result = status if status is not None else proc.returncode
        message = output.decode("utf-8", errors="replace")
        if result in (122, 124):
            message += "\nBLOCKED: gate output limit or deadline reached\n"
        return result, redact_text(message)
