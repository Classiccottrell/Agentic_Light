#!/usr/bin/env python3
"""run.py — Agentic Light pipeline orchestrator. Python port of run.sh.
Task Input -> coder -> configured gates -> Human Gate -> gh pr create
Usage: run.py "<task description>" [target-repo-path]
  target-repo-path defaults to the current directory. This pipeline operates
  against an EXTERNAL target repo, not against Agentic_Light itself.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import zlib
import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "System_Config"))
import config              # noqa: E402  resolve_agent_provider(), acquire_lock(), looks_like_secret(), WORKSPACE
import run_agent as ra     # noqa: E402  run_agent()
import route_skill         # noqa: E402  route() — imported and called directly, not subprocessed (nothing overrides it via env var)
import context_packet      # noqa: E402  build_packet() — same reasoning
import diagnostic_redaction
import safe_log

PIPELINE_DIR = ROOT / "pipeline"
LIB = PIPELINE_DIR / "lib"
sys.path.insert(0, str(LIB))
import run_identity
import gate_runner

GATE_MODULES = {
    "eslint": "eslint_gate.py",
    "playwright": "playwright_gate.py",
    "axe": "axe_gate.py",
    "vpat-lint": "vpat_lint_gate.py",
}


class Tee:
    """Sanitize bounded records before either terminal or binary log writes."""

    def __init__(self, log_f, real_stream):
        self._log_f = log_f
        self._real = real_stream
        self._writer = diagnostic_redaction.RedactingWriter(self._emit)

    def _emit(self, data):
        self._real.write(data.decode("utf-8", errors="replace"))
        self._real.flush()
        self._log_f.write(data)
        self._log_f.flush()

    def write(self, text):
        data = text if isinstance(text, bytes) else text.encode("utf-8", errors="replace")
        self._writer.write(data)
        return len(text)

    def flush(self):
        self._writer.flush()
        self._real.flush()
        self._log_f.flush()

    def finish(self):
        self._writer.finish()

    def isatty(self):
        return self._real.isatty()

    @property
    def buffer(self):
        return self

    @property
    def log_f(self):
        return self._log_f


def _child_env():
    """env for a spawned Python child — PYTHONUTF8=1 so its own default I/O
    encoding is UTF-8 regardless of platform. Harmless (an unused env var)
    for a non-Python child (a custom gate script, or a PIPELINE_*_CMD
    override pointing at an arbitrary binary)."""
    return {**os.environ, "PYTHONUTF8": "1"}


def _spawn(argv, cwd=None):
    """Relay available bytes through redaction; stdin remains the user's TTY.

    Interactive children must newline-terminate their prompts. Reading available
    bytes avoids waiting for a 4096-byte buffer while the child waits for input.
    """
    config.require_clean_process_state()
    env = _child_env()
    cwd_str = str(cwd) if cwd else None
    proc = subprocess.Popen(argv, cwd=cwd_str, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            start_new_session=True)
    def emit(data):
        sys.stdout.write(data.decode("utf-8", errors="replace"))
        sys.stdout.flush()
    writer = diagnostic_redaction.RedactingWriter(emit)
    interrupted = True
    try:
        for chunk in iter(lambda: os.read(proc.stdout.fileno(), 4096), b""):
            writer.write(chunk)
        writer.finish()
        proc.wait()
        interrupted = False
    finally:
        uncertain = interrupted or proc.returncode == 125
        def retain_guards():
            try:
                config.mark_process_cleanup_failed("helper interrupted or cleanup unconfirmed")
            except BaseException:
                # The latch is set before its diagnostic write, which can fail.
                pass
        if uncertain:
            retain_guards()
        try:
            clean = gate_runner._cleanup(proc, expected_completion=not interrupted)
        except BaseException:
            clean = False
        if not clean:
            uncertain = True
            retain_guards()
        try:
            proc.stdout.close()
        except BaseException:
            uncertain = True
            retain_guards()
        # An interrupted adapter may have started a nested session. Killing
        # this helper group alone cannot prove those descendants stopped.
        if uncertain:
            raise config.CleanupIncomplete("helper cleanup unconfirmed; retain guards and inspect descendants")
    return proc.returncode


def _dispatch(script_path, args, cwd=None):
    """Custom-gate / PIPELINE_CODER_CMD / PIPELINE_HUMAN_GATE_CMD dispatch:
    a .py path is run under this same interpreter; anything else is invoked
    directly. No shell tokenizing — a narrowed, documented contract (single
    executable path only), matching blueprint §2. Returns the exit code
    (int), not a CompletedProcess — see _spawn()."""
    script_path = Path(script_path)
    argv = [sys.executable, str(script_path), *args] if script_path.suffix == ".py" else [str(script_path), *args]
    return _spawn(argv, cwd=cwd)


def run_custom_gate(gate, target_repo):
    target_p = target_repo.resolve()
    cwd_abs = target_repo / gate.get("cwd", ".")
    if not cwd_abs.is_dir():
        print(f"FAILED: custom gate cwd does not resolve to a directory: {cwd_abs}")
        return 1
    cwd_p = cwd_abs.resolve()
    if cwd_p != target_p and target_p not in cwd_p.parents:
        print(f"FAILED: custom gate cwd escapes target repo: {gate.get('cwd')} (resolved: {cwd_p})")
        return 1
    script_abs = target_repo / gate["script"]
    if not script_abs.is_file():
        print(f"FAILED: custom gate script not found: {script_abs}")
        return 1
    if script_abs.is_symlink():
        print(f"FAILED: custom gate script is a symlink, refusing (its target may resolve outside the target repo): {gate['script']}")
        return 1
    script_p = script_abs.resolve()
    if script_p != target_p and target_p not in script_p.parents:
        print(f"FAILED: custom gate script escapes target repo: {gate['script']} (resolved: {script_p})")
        return 1
    print(f"-> custom gate: {gate['script']}")
    return _contained_dispatch(script_p, gate.get("args", []), target_repo, cwd=cwd_p)


def _contained_dispatch(script, args, target, cwd=None):
    script = Path(script)
    argv = [sys.executable, str(script), *args] if script.suffix == ".py" else [str(script), *args]
    status, output = gate_runner.run(argv, cwd or target, roots=[target])
    if status == 125:
        config.mark_process_cleanup_failed("gate cleanup unconfirmed")
        raise config.CleanupIncomplete("gate cleanup unconfirmed")
    print(output, end="")
    return status


def run_gate(gate, n, target_repo):
    """gate is a known gate name (str) or a custom-gate dict. Returns the
    gate's exit code."""
    if isinstance(gate, dict) and gate.get("name") != "custom":
        gate = gate["name"]
    if isinstance(gate, str):
        label = {"eslint": "ESLint gate", "playwright": "Playwright E2E gate",
                  "axe": "Accessibility (axe) gate", "vpat-lint": "VPAT draft lint gate"}[gate]
        print(f"-> [gate {n}] {label}")
        script = LIB / GATE_MODULES[gate]
        return _contained_dispatch(script, [str(target_repo)], target_repo) if gate == "vpat-lint" else _dispatch(script, [str(target_repo)])
    print(f"-> [gate {n}] custom gate: {gate.get('script')}")
    return run_custom_gate(gate, target_repo)


def reason_for_status(status, provider=""):
    """Maps a completed coder process's exit status to log_session.py's
    --reason vocabulary (exit|timeout|signal|refused)."""
    if status == 64:
        return "refused" if provider == "ollama" else "exit"
    if status in (137, 143):
        return "timeout"
    if status > 128:
        return "signal"
    return "exit"


def validate_gate_config(gate_config_path, schema_path):
    """Raises ValueError with a "FAILED: ..." message on any structural
    problem; returns the validated `gates` list on success. Direct
    transliteration of run.sh's embedded python validation heredoc — no
    subprocess/heredoc dance needed now that this script IS Python."""
    try:
        cfg = json.loads(gate_config_path.read_text(encoding="utf-8"))
    except Exception as e:
        raise ValueError(f"FAILED: pipeline/gate-config.json is not valid JSON: {e}")
    if not isinstance(cfg, dict) or "gates" not in cfg:
        raise ValueError('FAILED: pipeline/gate-config.json must be an object with a "gates" array')
    gates = cfg["gates"]
    if not isinstance(gates, list):
        raise ValueError('FAILED: pipeline/gate-config.json "gates" must be an array')
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        known = tuple(schema["definitions"]["gate"]["oneOf"][0]["enum"])
    except Exception as e:
        raise ValueError(f"FAILED: cannot read known gate names from System_Config/gate-config.schema.json: {e}")
    for i, gate in enumerate(gates):
        if isinstance(gate, str):
            if gate not in known:
                raise ValueError(f"FAILED: pipeline/gate-config.json gates[{i}] unknown gate name {gate!r} (expected one of {known} or a custom object)")
            continue
        if isinstance(gate, dict):
            if not isinstance(gate.get("required", True), bool):
                raise ValueError("FAILED: gate required must be boolean")
            if gate.get("name") in known and set(gate) <= {"name", "required"}:
                continue
            if gate.get("name") != "custom":
                raise ValueError(f'FAILED: pipeline/gate-config.json gates[{i}] object gate must have "name": "custom"')
            script = gate.get("script")
            if not isinstance(script, str) or not script:
                raise ValueError(f'FAILED: pipeline/gate-config.json gates[{i}] custom gate missing required string "script"')
            cwd = gate.get("cwd", ".")
            if not isinstance(cwd, str):
                raise ValueError(f'FAILED: pipeline/gate-config.json gates[{i}] custom gate "cwd" must be a string')
            args = gate.get("args", [])
            if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
                raise ValueError(f'FAILED: pipeline/gate-config.json gates[{i}] custom gate "args" must be an array of strings')
            extra = set(gate.keys()) - {"name", "script", "cwd", "args", "required"}
            if extra:
                raise ValueError(f"FAILED: pipeline/gate-config.json gates[{i}] custom gate has unknown fields: {sorted(extra)}")
            continue
        raise ValueError(f"FAILED: pipeline/gate-config.json gates[{i}] must be a known gate name or a custom gate object")
    return gates


def _sensitive_hits(target_repo):
    import re
    patterns = [re.compile(r'^\.env.*$'), re.compile(r'.*\.key$'), re.compile(r'.*\.pem$'), re.compile(r'^id_rsa.*$')]
    hits = []
    for dirpath, dirnames, filenames in os.walk(target_repo):
        dirnames[:] = [d for d in dirnames if d not in (".git", "node_modules")]
        for fname in filenames:
            if any(p.match(fname) for p in patterns):
                hits.append(str(Path(dirpath) / fname))
    return sorted(hits)


def _env_nonneg_int(name, default):
    if name not in os.environ:
        return default, None
    raw = os.environ[name]
    if raw.isdigit():
        return int(raw), None
    return default, f'  {name}="{raw}" is not a non-negative integer — falling back to {default}'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("task_desc")
    parser.add_argument("target_repo", nargs="?", default=".")
    args = parser.parse_args(argv)

    target_repo = Path(os.path.abspath(args.target_repo))
    (PIPELINE_DIR / "logs").mkdir(parents=True, exist_ok=True)

    lock_key = zlib.crc32(os.path.normcase(str(target_repo)).encode("utf-8"))
    lock_dir = PIPELINE_DIR / "logs" / f".run.{lock_key}.lock"

    with config.acquire_lock(lock_dir, max_age=7200) as held:
        if not held:
            print(f"[run.py] another pipeline run holds the lock for {target_repo} ({lock_dir}) — refusing to run concurrently.", file=sys.stderr)
            return 1
        return _run(args.task_desc, target_repo)


def _run(task_desc, target_repo):
    run_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
    run_log_path = PIPELINE_DIR / "logs" / f"{run_id}.log"
    branch_name = f"agentic-light/{run_id}"

    log_f = safe_log.open_log(run_log_path, "ab")
    real_stdout, real_stderr = sys.stdout, sys.stderr
    tee = Tee(log_f, real_stdout)
    sys.stdout = tee
    sys.stderr = Tee(log_f, real_stderr)
    try:
        return _run_body(task_desc, target_repo, run_id, run_log_path, branch_name)
    finally:
        try:
            sys.stdout.finish()
            sys.stderr.finish()
            log_f.close()
        except BaseException as exc:
            try:
                config.mark_process_cleanup_failed("diagnostic sink finalization failed")
            finally:
                raise config.CleanupIncomplete("diagnostic sink failed; retain guards and inspect descendants") from exc
        finally:
            sys.stdout, sys.stderr = real_stdout, real_stderr


def _run_body(task_desc, target_repo, run_id, run_log_path, branch_name):
    print("=" * 50)
    print(" Agentic Light Pipeline — run " + run_id)
    print(" Task:        " + task_desc)
    print(" Target repo: " + str(target_repo))
    print(" Branch:      " + branch_name)
    print(" Log:         " + str(run_log_path))
    print("=" * 50)
    print()

    # Harness rules must reach providers running in an external target's cwd.
    try:
        coordination_text = (ROOT / "AGENT_COORDINATION.md").read_text(encoding="utf-8")
        if not coordination_text.strip():
            raise ValueError("empty agreement")
    except (OSError, UnicodeError, ValueError):
        print("FAILED: restore a readable, non-empty UTF-8 AGENT_COORDINATION.md in the harness root before running the pipeline.")
        return 1

    if target_repo == ROOT or target_repo in ROOT.parents or ROOT in target_repo.parents:
        print("FAILED: target repository overlaps the harness; use a disjoint checkout")
        return 1

    # Gate-config validation up front — before anything runs.
    gate_config_path = PIPELINE_DIR / "gate-config.json"
    gates_from_config = None
    if gate_config_path.is_file():
        try:
            gates_from_config = validate_gate_config(gate_config_path, ROOT / "System_Config" / "gate-config.schema.json")
        except ValueError as e:
            print(str(e))
            return 1

    print(f"-> [0] Pre-flight sensitive-file scan: {target_repo}")
    hits = _sensitive_hits(target_repo)
    if hits:
        print(f"WARNING: {target_repo} contains file(s) matching sensitive-file patterns (.env*, *.key, *.pem, id_rsa*):")
        for h in hits:
            print(f"  {h}")
        if os.environ.get("AGENTIC_LIGHT_ALLOW_SENSITIVE_REPO") != "1":
            print("FAILED: refusing to launch the coder with these files present in its cwd (advisory filename screening, not a security boundary) — its Read/Grep tools have no path restriction beyond cwd.")
            print("  Set AGENTIC_LIGHT_ALLOW_SENSITIVE_REPO=1 to proceed anyway (e.g. once you've confirmed these are dummy/fixture files).")
            return 1
        print("  AGENTIC_LIGHT_ALLOW_SENSITIVE_REPO=1 set — proceeding despite the match(es) above.")
    print()

    git = shutil.which("git")
    if git is None:
        print("FAILED: git not found on PATH")
        return 1

    safe_git = [git, "--no-pager", "-c", "core.hooksPath=" + os.devnull, "-c", "core.fsmonitor=false", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false"]
    try:
        run_identity.preflight(target_repo)
    except (ValueError, subprocess.CalledProcessError) as exc:
        print("FAILED: Git executable filter preflight refused: " + str(exc))
        return 1
    print("-> [1] Code patch step")
    ownership = subprocess.run([*safe_git, "-C", str(target_repo), "status", "--porcelain=v1", "--untracked-files=all"], capture_output=True, encoding="utf-8")
    if ownership.returncode != 0 or ownership.stdout.strip():
        print(f"FAILED: {target_repo} has existing staged, unstaged or untracked changes before the pipeline started — refusing to run. Commit or unstage them first; this pipeline assumes a clean index so its own rollback/commit steps don't touch changes it doesn't own.")
        return 1

    try:
        publication = run_identity.publication_plan(target_repo)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print("FAILED: publication destination/base preflight refused: " + str(exc))
        return 1
    base_sha = publication["base_sha"]
    print(f"  creating feature branch: {branch_name}")
    branch_rc = _spawn([*safe_git, "-C", str(target_repo), "checkout", "-b", branch_name])
    if branch_rc != 0:
        print(f"FAILED: could not create feature branch {branch_name} in {target_repo}")
        return 1

    # Skill routing — best-effort, capped at SKILL_MATCH_LIMIT matches.
    skill_match_limit, warn = _env_nonneg_int("AGENTIC_LIGHT_SKILL_MATCH_LIMIT", 3)
    if warn:
        print(warn, file=sys.stderr)
    skill_context = ""
    try:
        matched_skills = route_skill.route(task_desc)
    except Exception:
        matched_skills = []
    for i, skill_dir in enumerate(matched_skills, start=1):
        skill_md = skill_dir / "SKILL.md"
        if not skill_md.is_file():
            continue
        if i > skill_match_limit:
            print(f"  routed skill: {skill_dir} (skipped — over {skill_match_limit}-match cap)")
            continue
        print(f"  routed skill: {skill_dir}")
        skill_context += skill_md.read_text(encoding="utf-8") + "\n"

    # Context packet — opt-in only (see context_packet.py's module docstring).
    context_packet_text = ""
    root_p = ROOT.resolve()
    target_p = target_repo.resolve()
    if os.environ.get("AGENTIC_LIGHT_CONTEXT_PACKET") == "1" or target_p == root_p:
        try:
            profile_env = os.environ.get("AGENTIC_LIGHT_CONTEXT_PROFILE")
            max_lines, _ = _env_nonneg_int("AGENTIC_LIGHT_CONTEXT_MAX_LINES", 120)
            max_bytes, _ = _env_nonneg_int("AGENTIC_LIGHT_CONTEXT_MAX_BYTES", 12000)
            packet_bytes = context_packet.build_packet(
                ROOT, profile_env or "agentic-light", bool(profile_env), "", 5, max_lines, max_bytes)
            context_packet_text = packet_bytes.decode("utf-8", errors="replace")
        except Exception:
            context_packet_text = ""

    coder_rc = 0
    coder_cmd = os.environ.get("PIPELINE_CODER_CMD")
    if coder_cmd:
        print(f"  using PIPELINE_CODER_CMD override: {coder_cmd}")
        coder_rc = _dispatch(coder_cmd, [task_desc, str(target_repo)])
        coder_provider = os.environ.get("AGENT_PROVIDER") or "override"
    else:
        print("  invoking coder via System_Config/run_agent.py")
        # Kept on one physical source line (not wrapped) — test_pipeline.py's
        # fixture 7 greps this .py file's raw source text for the literal
        # phrase "the pipeline handles all git operations" as a regression
        # guard; splitting it across adjacent string literals would still
        # concatenate correctly at runtime but would break that source-text
        # search.
        prompt = f"Target repo: {target_repo}. Task: {task_desc}. Implement the change on the current branch. Do not run shell commands, create branches, or commit — the pipeline handles all git operations."
        if skill_context:
            prompt = f"Relevant skill guidance:\n{skill_context}\n{prompt}"
        if context_packet_text:
            prompt = f"Resume context packet:\n{context_packet_text}\n\n{prompt}"
        prompt = f"Harness coordination rules (AGENT_COORDINATION.md):\n{coordination_text}\n\nTask and reference context:\n{prompt}"
        coder_rc = ra.run_agent(prompt, log=str(run_log_path), brain=str(target_repo))
        coder_provider = config.AGENT_PROVIDER or "unknown"

    _spawn([sys.executable, str(ROOT / "System_Config" / "log_session.py"),
                     "--provider", coder_provider, "--role", "coder",
                     "--status", str(coder_rc), "--reason", reason_for_status(coder_rc, coder_provider)])

    if coder_rc != 0:
        print(f"FAILED: code patch step (coder exited {coder_rc})")
        return 1

    try:
        run_identity.preflight(target_repo)
    except (ValueError, subprocess.CalledProcessError) as exc:
        print("FAILED: coder activated an executable Git filter: " + str(exc))
        return 1

    print("  staging coder's changes")
    add_rc = _spawn([*safe_git, "-C", str(target_repo), "add", "-A"])
    if add_rc != 0:
        print(f"FAILED: could not stage coder's changes in {target_repo}")
        return 1
    diff_proc = subprocess.run([*safe_git, "-C", str(target_repo), "diff", "--no-ext-diff", "--no-textconv", "--cached"], capture_output=True, encoding="utf-8", errors="replace")
    diff = diff_proc.stdout or ""
    if not diff.strip():
        print("FAILED: code patch step produced no changes — nothing to commit, no PR will be created")
        return 1

    # Secret scan (hard stop) — reuses config.looks_like_secret, the same
    # pattern set healthcheck.py's Config Security Scan will use once
    # ported. Scanned lines only (added lines, excluding the "+++ b/..."
    # diff header).
    added_lines = [l for l in diff.splitlines() if l.startswith("+") and not l.startswith("+++")]
    secret_hits = config.looks_like_secret(added_lines, shaped_only=True)
    if secret_hits:
        print("FAILED: likely secret detected in staged changes — refusing to commit.")
        print(f"  match: {secret_hits[0]}")
        _spawn([*safe_git, "-C", str(target_repo), "reset", "-q"])
        return 1

    print("  committing coder's changes")
    commit_rc = _spawn([*safe_git, "-C", str(target_repo), "commit", "-q", "-m", f"Agentic Light: {task_desc}"])
    if commit_rc != 0:
        print(f"FAILED: could not commit coder's changes in {target_repo}")
        return 1
    print("  code patch step complete")
    print()

    # Freeze the exact artifact and executable policy before any check.
    try:
        identity = run_identity.capture(target_repo, base_sha, ROOT, publication)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print("FAILED: publication identity changed: " + str(exc))
        return 1
    outcomes = []
    gates = gates_from_config if gates_from_config is not None else ["eslint", "playwright"]
    print("-> [2] Configured checks")
    for n, gate in enumerate(gates, 1):
        required = isinstance(gate, str) or gate.get("required", True)
        status = run_gate(gate, n, target_repo)
        if status == 125:
            config.mark_process_cleanup_failed("gate cleanup unconfirmed")
            raise config.CleanupIncomplete("gate cleanup unconfirmed")
        outcome = {"gate": gate, "required": required,
                   "outcome": "pass" if status == 0 else "missing" if status == 77 else "fail",
                   "reason": "executed" if status == 0 else "tooling unavailable" if status == 77 else "execution failed",
                   "exit": status}
        outcomes.append(outcome)
        try:
            run_identity.verify(identity, ROOT)
        except ValueError as exc:
            print("FAILED: " + str(exc))
            return 1
        if status != 0 and not (status == 77 and not required):
            print(f"FAILED: gate {n}; required checks cannot skip, no PR will be created")
            return 1
    diff = subprocess.run([*safe_git, "-C", str(target_repo), "diff", "--no-ext-diff", "--no-textconv", "--binary", base_sha, "HEAD"],
                          capture_output=True, encoding="utf-8", check=True).stdout

    # Human Gate — blocks on TTY y/N; never auto-approves.
    print("-> [3] Human gate")
    summary = (f"Task: {task_desc}\nTarget repo: {target_repo}\nBranch:      {branch_name}\n"
               f"Identity: {json.dumps(identity, sort_keys=True)}\nChecks: {json.dumps(outcomes, sort_keys=True)}\n\n"
               f"--- diff (already committed to {branch_name} in step 1) ---\n{diff or '<no diff available>'}")

    human_gate_cmd = LIB / "human_gate.py"
    override = os.environ.get("PIPELINE_HUMAN_GATE_CMD")
    if override:
        if os.environ.get("AGENTIC_LIGHT_TEST_MODE") == "1":
            human_gate_cmd = override
        else:
            print("WARNING: PIPELINE_HUMAN_GATE_CMD is set but AGENTIC_LIGHT_TEST_MODE=1 is not — ignoring override, using the real human gate (PIPELINE_HUMAN_GATE_CMD is test-only).", file=sys.stderr)
    gate_rc = _dispatch(human_gate_cmd, [summary])

    if gate_rc == 0:
        try:
            run_identity.verify(identity, ROOT)
        except ValueError as exc:
            print("FAILED: " + str(exc))
            return 1
        receipt_path = run_log_path.with_suffix(".approval.json")
        fd = os.open(receipt_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(run_identity.approved_receipt(identity, outcomes), handle, sort_keys=True)
        print("  human gate: APPROVED")
    elif gate_rc == 2:
        print("PENDING: human gate awaiting interactive review — exiting without creating a PR")
        return 2
    else:
        print("FAILED: human gate declined — no PR will be created")
        return 1
    print()

    # PR creation — only reachable after explicit approval above. Bash's
    # `set -euo pipefail` aborts run.sh immediately, with no completion
    # banner, if this step fails — the banner below is only ever reached on
    # success, and run.sh's own overall exit code in that case is always 0
    # (the last command run is a successful `echo`), never pr_create's own
    # code. Mirror both halves explicitly rather than always returning
    # pr_create's return code.
    print("-> [4] PR creation")
    # --confirmed must be the LAST argv element — see pr_create.py's module
    # docstring on the argparse chunk-matching quirk this order avoids.
    pr_rc = _dispatch(LIB / "pr_create.py", [str(target_repo), task_desc, "--approval-record", str(receipt_path), "--confirmed"])
    if pr_rc == 125:
        config.mark_process_cleanup_failed("publication cleanup unconfirmed")
        print("FAILED: publication cleanup unconfirmed; writer guards retained")
        return 125
    if pr_rc != 0:
        return pr_rc
    print()
    print("=" * 50)
    print(f" Pipeline complete — run {run_id}")
    print("=" * 50)
    return 0


if __name__ == "__main__":
    # Reconfigure the REAL streams before main() ever swaps sys.stdout/
    # sys.stderr for a Tee instance (Tee has no .reconfigure() of its own —
    # this must happen first).
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
