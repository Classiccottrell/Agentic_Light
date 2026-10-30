#!/usr/bin/env python3
"""test_pipeline.py — fixture tests for pipeline/run.py and its lib/
scripts. Python port of test_pipeline.sh. Pattern mirrors
System_Config/test_providers.py: a shared check(label, cond, detail)
accumulator, tempfile scratch dirs, cleanup in a finally block.

Every fixture invokes the real pipeline/run.py as a subprocess (matching
bash's own `bash "$RUN" ...` — this integration test exercises the real
CLI contract end to end, not the internal functions directly).

Simplification vs. the bash original: config.py never reads $HOME (the
PATH-reset that referenced $HOME/.local/bin was deliberately dropped when
porting config.sh, see config.py's module docstring), so fake `gh`/`claude`
binaries only need a plain PATH prepend here — no $HOME juggling.
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

ROOT = Path(os.path.abspath(__file__)).parent.parent
SOURCE_ROOT = ROOT
sys.path.insert(0, str(SOURCE_ROOT / "System_Config"))
from test_support import copy_current_source
HARNESS_TMP = tempfile.TemporaryDirectory(prefix="agentic-current-source-")
ROOT = copy_current_source(SOURCE_ROOT, Path(HARNESS_TMP.name) / "harness")
RUN = ROOT / "pipeline" / "run.py"
LIB = ROOT / "pipeline" / "lib"
GIT = shutil.which("git")

sys.path.insert(0, str(ROOT / "System_Config"))
from test_support import rmtree_force  # noqa: E402

_FAILURES = []


def check(label, cond, detail=""):
    if not cond:
        _FAILURES.append(f"{label}: {detail}")
        print(f"  [FAIL] {label}: {detail}", file=sys.stderr)


BASE_ENV = dict(os.environ)
BASE_ENV.update({
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Agentic Light Test", "GIT_AUTHOR_EMAIL": "test@agentic.light",
    "GIT_COMMITTER_NAME": "Agentic Light Test", "GIT_COMMITTER_EMAIL": "test@agentic.light",
})

TMP_ROOT = Path(tempfile.mkdtemp(prefix="agentic-light-pipeline-test."))
FAKE_BIN = TMP_ROOT / "fakebin"
FAKE_BIN.mkdir()
CALLS = TMP_ROOT / "gh_calls"
GH_DETAILS = TMP_ROOT / "gh_details.jsonl"
GH_CONTROL = TMP_ROOT / "gh_control.json"
CALLS9 = TMP_ROOT / "claude_calls"
LOG_SESSION_NOTE = TMP_ROOT / "weekly-note.md"
LOG_SESSION_NOTE.write_text("", encoding="utf-8")

REAL_GATE_CONFIG = ROOT / "pipeline" / "gate-config.json"
GATE_CONFIG_BACKUP = TMP_ROOT / "gate-config.json.bak"
GATE_CONFIG_TOUCHED = [False]

PRE_LOGS = set((ROOT / "pipeline" / "logs").glob("*.log"))


def write_fake(path, body):
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)


# gh and claude are resolved by BARE NAME via shutil.which() (pr_create.py,
# config.provider_command()) — unlike the .py stubs above (always dispatched
# as [sys.executable, path, ...], so their own shebang/executable bit is
# irrelevant), these two must be genuinely PATH-discoverable: a POSIX
# executable with a real shebang, plus a same-named .cmd wrapper so
# shutil.which() finds it via PATHEXT on Windows too (blueprint §3). The
# shebang embeds sys.executable directly rather than `#!/usr/bin/env
# python3` — robust regardless of what "python3" resolves to (or whether it
# exists at all) on PATH.
def write_path_fake(name, body):
    path = FAKE_BIN / name
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(f"#!{sys.executable}\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    with open(FAKE_BIN / f"{name}.cmd", "w", encoding="utf-8", newline="") as f:
        f.write(f'@echo off\r\n"{sys.executable}" "%~dp0{name}" %*\r\n')


# Fake GitHub API: no transport; map a controlled remote ref to local fixture Git.
# Paths are embedded so the production environment need not allow test variables.
write_path_fake("gh", """import json, os, pathlib, subprocess, sys
from urllib.parse import unquote
calls = pathlib.Path(CALLS_PATH)
with calls.open('a', encoding='utf-8') as handle:
    handle.write('gh ' + ' '.join(sys.argv[1:]) + chr(10))
with open(DETAILS_PATH, 'a', encoding='utf-8') as handle:
    handle.write(json.dumps({'argv': sys.argv[1:], 'env_keys': sorted(os.environ)}) + chr(10))
control_path = pathlib.Path(CONTROL_PATH)
control = json.loads(control_path.read_text(encoding='utf-8')) if control_path.exists() else {}
if sys.argv[1] == 'api':
    if control.get('oversized'):
        print('x' * 1000000)
        raise SystemExit(0)
    branch = unquote(sys.argv[-1].split('/git/ref/heads/', 1)[1])
    kind = 'base' if branch == 'main' else 'head'
    if control.get('missing_' + kind):
        raise SystemExit(4)
    sha = subprocess.check_output([GIT_PATH, '-C', os.getcwd(), 'rev-parse', 'refs/heads/' + branch], encoding='utf-8').strip()
    if control.get('wrong_' + kind):
        sha = '0' * len(sha)
    print(json.dumps({'ref': 'refs/heads/' + branch, 'object': {'type': 'commit', 'sha': sha}}))
elif sys.argv[1:3] == ['pr', 'create']:
    print('https://github.example/test-owner/test-repo/pull/1')
else:
    raise SystemExit('unexpected fake gh command')
""".replace("CALLS_PATH", repr(str(CALLS)))
    .replace("DETAILS_PATH", repr(str(GH_DETAILS)))
    .replace("CONTROL_PATH", repr(str(GH_CONTROL)))
    .replace("GIT_PATH", repr(GIT)))

# Fake claude: logs its full argv (including -p prompt) to $CALLS9 — fixture
# 9 inspects what the real run_agent path actually sent (PIPELINE_CODER_CMD
# bypasses the prompt entirely, so this is the only way to exercise the
# context-packet/skill prepend). Always exits 0.
write_path_fake("claude", "import os, sys\n"
                 "with open(os.environ['CALLS9'], 'a', encoding='utf-8') as f:\n"
                 "    f.write(' '.join(sys.argv[1:]) + chr(10))\n"
                 "sys.exit(0)\n")

# coder stub: modifies a tracked file (seed.txt, exercises `git diff HEAD`)
# and adds an untracked one (PATCHED.txt) so both halves of run.py's
# diff-capture logic are covered.
CODER_STUB = TMP_ROOT / "coder_stub.py"
write_fake(CODER_STUB, "import sys\n"
           "task, target = sys.argv[1], sys.argv[2]\n"
           "with open(target + '/seed.txt', 'a', encoding='utf-8') as f:\n"
           "    f.write('modified\\n')\n"
           "with open(target + '/PATCHED.txt', 'w', encoding='utf-8') as f:\n"
           "    f.write('patched by test\\n')\n")

# no-op coder stub: for the "coder made no changes" fixture.
NOOP_CODER_STUB = TMP_ROOT / "noop_coder_stub.py"
write_fake(NOOP_CODER_STUB, "pass\n")

# human-gate stub: always approves. Exercises the pass-through path without
# faking a TTY.
APPROVE_STUB = TMP_ROOT / "approve_stub.py"
write_fake(APPROVE_STUB, "import sys\n"
           "print('[approve_stub] auto-approving:', sys.argv[1] if len(sys.argv) > 1 else '')\n"
           "sys.exit(0)\n")

# secret coder stub: adds a line shaped like a real credential (ghp_ + 20
# chars) — must hard-stop the secret scan.
SECRET_CODER_STUB = TMP_ROOT / "secret_coder_stub.py"
write_fake(SECRET_CODER_STUB, "import sys\n"
           "target = sys.argv[2]\n"
           "with open(target + '/config.js', 'w', encoding='utf-8') as f:\n"
           "    f.write('const token = \\'ghp_abcdefghijklmnopqrstuvwx\\';\\n')\n")

# benign coder stub: adds ordinary KEY-named lines that are NOT secrets
# (an object property name, an env-var reference) — must NOT trip the
# secret scan (see config.looks_like_secret's shaped_only=True default and
# its docstring on why the broader KEY/TOKEN/SECRET heuristic is unsafe on
# an arbitrary external diff).
BENIGN_CODER_STUB = TMP_ROOT / "benign_coder_stub.py"
write_fake(BENIGN_CODER_STUB, "import sys\n"
           "target = sys.argv[2]\n"
           "with open(target + '/config.js', 'w', encoding='utf-8') as f:\n"
           "    f.write('const query = { sortKey: \\'createdAt\\' };\\n')\n"
           "    f.write('const apiKey = process.env.OPENAI_API_KEY;\\n')\n")


def new_target_repo(name):
    d = TMP_ROOT / name
    d.mkdir(parents=True)
    subprocess.run([GIT, "init", "-q", "-b", "main"], cwd=str(d), check=True, env=BASE_ENV, encoding="utf-8")
    (d / "seed.txt").write_text("seed\n", encoding="utf-8")
    subprocess.run([GIT, "-C", str(d), "add", "seed.txt"], check=True, env=BASE_ENV, encoding="utf-8")
    subprocess.run([GIT, "-C", str(d), "commit", "-q", "-m", "seed"], check=True, env=BASE_ENV, encoding="utf-8")
    subprocess.run([GIT, "-C", str(d), "remote", "add", "origin", "https://github.example/test-owner/test-repo.git"], check=True, env=BASE_ENV, encoding="utf-8")
    return d


def git_current_branch(repo):
    proc = subprocess.run([GIT, "-C", str(repo), "branch", "--show-current"], capture_output=True, encoding="utf-8")
    return proc.stdout.strip()


def git_log_count(repo, range_spec):
    proc = subprocess.run([GIT, "-C", str(repo), "log", "--oneline", range_spec], capture_output=True, encoding="utf-8")
    return len([l for l in proc.stdout.splitlines() if l.strip()])



# The test process substitutes only the OS boundary; generated fixture commands
# are trusted. Native containment has its own separately reported suite.
TEST_LAUNCHER = TMP_ROOT / "pipeline_launcher.py"
TEST_LAUNCHER.write_text("""import importlib.util, os, pathlib, subprocess, sys
root = pathlib.Path(sys.argv.pop(1))
sys.path.insert(0, str(root / 'pipeline'))
sys.path.insert(0, str(root / 'pipeline/lib'))
import run as pipeline
import gate_runner
def fake_boundary(argv, cwd, roots=None, timeout=300, max_output=1048576):
    proc = subprocess.run(argv, cwd=str(cwd), capture_output=True, encoding='utf-8', timeout=10)
    return proc.returncode, proc.stdout + proc.stderr
gate_runner.run = fake_boundary
original = pipeline._dispatch
def dispatch(path, args, cwd=None):
    path = pathlib.Path(path)
    if path.parent == pipeline.LIB and path.name in pipeline.GATE_MODULES.values():
        spec = importlib.util.spec_from_file_location('fixture_adapter', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        previous = sys.argv
        try:
            sys.argv = [str(path), *args]
            return module.main()
        finally:
            sys.argv = previous
    return original(path, args, cwd)
pipeline._dispatch = dispatch
raise SystemExit(pipeline.main())
""", encoding="utf-8")


def run_pipeline(task, target_repo, coder_cmd=CODER_STUB, human_gate_cmd=None, extra_env=None, stdin=None):
    env = dict(BASE_ENV)
    env["PATH"] = f"{FAKE_BIN}{os.pathsep}{env.get('PATH', '')}"
    env["CALLS"] = str(CALLS)
    env["AGENTIC_LIGHT_TEST_MODE"] = "1"
    env["LOG_SESSION_NOTE"] = str(LOG_SESSION_NOTE)
    env["PYTHONUTF8"] = "1"
    if coder_cmd is not None:
        env["PIPELINE_CODER_CMD"] = str(coder_cmd)
    if human_gate_cmd is not None:
        env["PIPELINE_HUMAN_GATE_CMD"] = str(human_gate_cmd)
    if extra_env:
        env.update(extra_env)
    return subprocess.run([sys.executable, str(TEST_LAUNCHER), str(ROOT), task, str(target_repo)],
                           capture_output=True, encoding="utf-8", errors="replace",
                           env=env, stdin=stdin)


def reset_calls():
    CALLS.write_text("", encoding="utf-8")
    GH_DETAILS.write_text("", encoding="utf-8")
    GH_CONTROL.write_text("{}", encoding="utf-8")


def calls_nonempty():
    return CALLS.exists() and CALLS.stat().st_size > 0


def set_gate_config(gates):
    if REAL_GATE_CONFIG.is_file() and not GATE_CONFIG_TOUCHED[0]:
        shutil.copy(REAL_GATE_CONFIG, GATE_CONFIG_BACKUP)
    GATE_CONFIG_TOUCHED[0] = True
    REAL_GATE_CONFIG.write_text(json.dumps({"gates": gates}), encoding="utf-8")


def restore_gate_config():
    if not GATE_CONFIG_TOUCHED[0]:
        return
    if GATE_CONFIG_BACKUP.is_file():
        shutil.move(str(GATE_CONFIG_BACKUP), str(REAL_GATE_CONFIG))
    else:
        REAL_GATE_CONFIG.unlink(missing_ok=True)
    GATE_CONFIG_TOUCHED[0] = False


def cleanup():
    restore_gate_config()
    try:
        rmtree_force(TMP_ROOT)
    except OSError:
        pass
    HARNESS_TMP.cleanup()


def add_package_json(repo, scripts):
    (repo / "package.json").write_text(json.dumps({"scripts": scripts}), encoding="utf-8")
    subprocess.run([GIT, "-C", str(repo), "add", "package.json"], check=True, env=BASE_ENV, encoding="utf-8")
    subprocess.run([GIT, "-C", str(repo), "commit", "-q", "-m", "add package.json"], check=True, env=BASE_ENV, encoding="utf-8")


def write_vpat_draft(repo, mutate=None):
    draft = {
        "schema_version": "1.0",
        "product": {"name": "Example App", "version": "1.0.0"},
        "report": {"title": "Example App Accessibility Conformance Report", "version": "2.5Rev", "date": "2026-09-22"},
        "evaluation_methods": ["axe-core automated scan", "manual keyboard pass"],
        "criteria": [
            {
                "id": "1.4.3", "name": "Contrast (Minimum)", "level": "AA",
                "rating": "Partially Supports",
                "remarks": ("Most text meets the required ratio. What: placeholder text renders at 3.2:1 "
                            "contrast, below the 4.5:1 minimum. Who: low-vision users reading affected "
                            "paragraphs. Where: article body text on the blog pages."),
                "evidence": "automated",
            },
            {
                "id": "4.1.2", "name": "Name, Role, Value", "level": "A",
                "rating": "Supports",
                "remarks": ("Evidence: manual screen-reader pass (NVDA + Chrome) confirmed every interactive "
                            "control exposes an accessible name, role, and state. Evaluated scope: all "
                            "interactive components across the app."),
            },
            {
                "id": "2.1.1", "name": "Keyboard", "level": "A",
                "rating": "Not Applicable",
                "remarks": "Why: this build ships no interactive controls beyond native form elements already covered by 4.1.2.",
            },
        ],
        "limitations": [
            "This document is not an automated accessibility audit, certification, legal opinion, or "
            "guarantee of conformance to WCAG, Section 508, EN 301 549, or any other standard. It does "
            "not replace manual testing, qualified accessibility review, current ITI VPAT instructions, "
            "or legal advice."
        ],
    }
    if mutate:
        mutate(draft)
    a11y_dir = repo / "accessibility"
    a11y_dir.mkdir(exist_ok=True)
    (a11y_dir / "vpat-draft.json").write_text(json.dumps(draft), encoding="utf-8")
    subprocess.run([GIT, "-C", str(repo), "add", "accessibility/vpat-draft.json"], check=True, env=BASE_ENV, encoding="utf-8")
    subprocess.run([GIT, "-C", str(repo), "commit", "-q", "-m", "add vpat draft"], check=True, env=BASE_ENV, encoding="utf-8")


def fixture_1():
    repo1 = new_target_repo("repo1")
    reset_calls()
    proc = run_pipeline("add a widget", repo1, human_gate_cmd=APPROVE_STUB)
    out = proc.stdout + proc.stderr
    check("fixture1: code patch step complete", "code patch step complete" in out, out)
    check("fixture1: human gate approved", "human gate: APPROVED" in out)
    check("fixture1: pipeline complete", "Pipeline complete" in out)
    check("fixture1: rc == 0", proc.returncode == 0, proc.returncode)
    check("fixture1: gh pr create called", calls_nonempty() and any(l.startswith("gh pr create") for l in CALLS.read_text(encoding="utf-8").splitlines()))
    check("fixture1: branch prefixed agentic-light/", git_current_branch(repo1).startswith("agentic-light/"), git_current_branch(repo1))
    check("fixture1: at least one commit ahead of main", git_log_count(repo1, "main..") >= 1)
    check("fixture1: summary shows seed.txt", "seed.txt" in out)
    check("fixture1: summary shows PATCHED.txt", "PATCHED.txt" in out)
    note_text = LOG_SESSION_NOTE.read_text(encoding="utf-8")
    check("fixture1: session logged exactly once", note_text.count("/ coder — exit 0 (exit)") == 1, note_text)
    print("fixture 1 (normal pass): PASS")


def fixture_1b():
    repo1b = new_target_repo("repo1b")
    reset_calls()
    proc = run_pipeline("no-op task", repo1b, coder_cmd=NOOP_CODER_STUB, human_gate_cmd=APPROVE_STUB)
    out = proc.stdout + proc.stderr
    check("fixture1b: rc == 1", proc.returncode == 1, proc.returncode)
    check("fixture1b: produced no changes message", "produced no changes" in out, out)
    check("fixture1b: gh never called", not calls_nonempty())
    print("fixture 1b (coder produces no changes): PASS")


def fixture_1c():
    # Secret scan: a shaped credential (ghp_...) must hard-stop, index left
    # clean, no PR. Regression coverage for the false-negative half of the
    # secret-scan contract.
    repo1c = new_target_repo("repo1c")
    reset_calls()
    proc = run_pipeline("add config", repo1c, coder_cmd=SECRET_CODER_STUB, human_gate_cmd=APPROVE_STUB)
    out = proc.stdout + proc.stderr
    check("fixture1c: rc == 1", proc.returncode == 1, proc.returncode)
    check("fixture1c: secret absent from every sink", "ghp_abcdefghijklmnopqrstuvwx" not in out and all(b"ghp_abcdefghijklmnopqrstuvwx" not in log.read_bytes() for log in (ROOT / "pipeline/logs").glob("*.log")), out)
    check("fixture1c: secret detected message", "likely secret detected" in out, out)
    check("fixture1c: gh never called", not calls_nonempty())
    staged = subprocess.run([GIT, "-C", str(repo1c), "diff", "--cached", "--quiet"], encoding="utf-8")
    check("fixture1c: index left clean after reset", staged.returncode == 0, staged.returncode)
    print("fixture 1c (secret scan blocks a shaped credential): PASS")


def fixture_1d():
    # Secret scan: ordinary KEY-named lines with no real secret value must
    # NOT be blocked — regression coverage for the false-positive half (see
    # config.looks_like_secret's shaped_only=True default).
    repo1d = new_target_repo("repo1d")
    reset_calls()
    proc = run_pipeline("add config", repo1d, coder_cmd=BENIGN_CODER_STUB, human_gate_cmd=APPROVE_STUB)
    out = proc.stdout + proc.stderr
    check("fixture1d: rc == 0", proc.returncode == 0, proc.returncode)
    check("fixture1d: no false-positive secret block", "likely secret detected" not in out, out)
    check("fixture1d: gh pr create called", any(l.startswith("gh pr create") for l in CALLS.read_text(encoding="utf-8").splitlines()))
    print("fixture 1d (benign KEY-named lines are not blocked): PASS")


def fixture_2():
    repo2 = new_target_repo("repo2")
    add_package_json(repo2, {"lint": "exit 1"})
    reset_calls()
    proc = run_pipeline("task", repo2, human_gate_cmd=APPROVE_STUB)
    out = proc.stdout + proc.stderr
    check("fixture2: rc == 1", proc.returncode == 1, proc.returncode)
    check("fixture2: FAILED ESLint gate", "FAILED: gate 1" in out, out)
    check("fixture2: gh never called", not calls_nonempty())
    print("fixture 2 (ESLint gate failure): PASS")


def fixture_3():
    repo3 = new_target_repo("repo3")
    add_package_json(repo3, {"test:e2e": "exit 1"})
    reset_calls()
    proc = run_pipeline("task", repo3, human_gate_cmd=APPROVE_STUB)
    out = proc.stdout + proc.stderr
    check("fixture3: rc == 1", proc.returncode == 1, proc.returncode)
    check("fixture3: FAILED Playwright gate", "FAILED: gate 2" in out, out)
    check("fixture3: gh never called", not calls_nonempty())
    print("fixture 3 (Playwright gate failure): PASS")


def fixture_4():
    repo4 = new_target_repo("repo4")
    reset_calls()
    proc = run_pipeline("task", repo4, human_gate_cmd=None, stdin=subprocess.DEVNULL)
    out = proc.stdout + proc.stderr
    check("fixture4: rc == 2", proc.returncode == 2, proc.returncode)
    check("fixture4: pending message", "PENDING: human gate awaiting interactive review" in out, out)
    check("fixture4: gh never called", not calls_nonempty())
    print("fixture 4 (no-TTY pending): PASS")


def fixture_5():
    # 5a: human_gate.decide() called directly with fakes — no real pty
    # needed for these branches (blueprint §2: the injectable is_tty flag +
    # reader exist precisely so this coverage doesn't depend on a POSIX
    # pty). Import via LIB on sys.path rather than a package-relative
    # import — pipeline/lib has no __init__.py.
    sys.path.insert(0, str(LIB))
    import human_gate
    check("fixture5a: non-tty -> 2 (no reader call)", human_gate.decide(False, lambda: (_ for _ in ()).throw(AssertionError("reader must not be called when is_tty is False"))) == 2)
    check("fixture5a: tty + 'n' -> 1 (declined)", human_gate.decide(True, lambda: "n") == 1)
    check("fixture5a: tty + 'y' -> 0 (approved)", human_gate.decide(True, lambda: "y") == 0)

    def _raise_eof():
        raise EOFError()
    check("fixture5a: tty + EOFError reader -> 1 (declined)", human_gate.decide(True, _raise_eof) == 1)
    print("fixture 5a (human_gate.decide() direct, injectable is_tty/reader): PASS")

    # 5b: real pty end-to-end, POSIX-only fallback per blueprint §2's
    # explicit-SKIP guidance for platforms without one.
    try:
        import pty
    except ImportError:
        print("fixture 5b (declined human gate via pty): SKIP (no pty on this platform)")
        return
    master, slave = pty.openpty()
    env = {**BASE_ENV, "PYTHONUTF8": "1"}
    proc = subprocess.Popen([sys.executable, str(LIB / "human_gate.py"), "declined-fixture summary"],
                             stdin=slave, stdout=slave, stderr=slave, env=env)
    os.close(slave)
    os.write(master, b"n\n")
    time.sleep(0.3)
    data = b""
    while True:
        try:
            chunk = os.read(master, 4096)
        except OSError:
            break
        if not chunk:
            break
        data += chunk
    rc = proc.wait()
    os.close(master)
    out = data.decode("utf-8", errors="replace")
    check("fixture5b: rc == 1", rc == 1, rc)
    check("fixture5b: output shows Declined", "Declined" in out, out)
    print("fixture 5b (declined human gate via pty): PASS")


def fixture_6():
    repo6 = new_target_repo("repo6")
    reset_calls()
    env = dict(BASE_ENV)
    env["PATH"] = f"{FAKE_BIN}{os.pathsep}{env.get('PATH', '')}"
    env["CALLS"] = str(CALLS)
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run([sys.executable, str(LIB / "pr_create.py"), str(repo6)],
                           capture_output=True, encoding="utf-8", env=env)
    out = proc.stdout + proc.stderr
    check("fixture6: rc == 1", proc.returncode == 1, proc.returncode)
    check("fixture6: refusal message", "refusing to run: missing --confirmed guard flag" in out, out)
    check("fixture6: gh never called", not calls_nonempty())
    print("fixture 6 (pr_create.py without --confirmed): PASS")


def fixture_7():
    src = RUN.read_text(encoding="utf-8")
    check("fixture7: pipeline owns git operations phrase present", "the pipeline handles all git operations" in src)
    check("fixture7: stale branch/commit prompt text absent", "Create a feature branch, implement the change, and commit it" not in src)
    print("fixture 7 (coder prompt no longer asks for branch/commit): PASS")


def fixture_8():
    set_gate_config([{"name": "axe", "required": False}])

    repo8a = new_target_repo("repo8a")
    reset_calls()
    proc = run_pipeline("task", repo8a, human_gate_cmd=APPROVE_STUB)
    out = proc.stdout + proc.stderr
    check("fixture8a: rc == 0", proc.returncode == 0, proc.returncode)
    check("fixture8a: axe gate label", "Accessibility (axe) gate" in out)
    check("fixture8a: axe WARN no tooling", "[axe_gate] WARN — no automated accessibility check ran" in out, out)
    check("fixture8a: manual ref shown", "skills/wcag-audit/references/running-axe.md" in out)
    check("fixture8a: human gate approved", "human gate: APPROVED" in out)
    check("fixture8a: gh pr create called", any(l.startswith("gh pr create") for l in CALLS.read_text(encoding="utf-8").splitlines()))
    print("fixture 8a (axe gate, no a11y tooling -> WARN+skip): PASS")

    repo8b = new_target_repo("repo8b")
    add_package_json(repo8b, {"test:a11y": "exit 1"})
    reset_calls()
    proc = run_pipeline("task", repo8b, human_gate_cmd=APPROVE_STUB)
    out = proc.stdout + proc.stderr
    check("fixture8b: rc == 1", proc.returncode == 1, proc.returncode)
    check("fixture8b: axe FAIL", "[axe_gate] FAIL — test:a11y script exited" in out, out)
    check("fixture8b: gate failure message", "FAILED: gate 1" in out, out)
    check("fixture8b: human gate never reached", "[3] Human gate" not in out, out)
    check("fixture8b: gh never called", not calls_nonempty())
    print("fixture 8b (axe gate failure -> hard stop): PASS")

    repo8c = new_target_repo("repo8c")
    add_package_json(repo8c, {"test:a11y": "exit 0"})
    reset_calls()
    proc = run_pipeline("task", repo8c, human_gate_cmd=APPROVE_STUB)
    out = proc.stdout + proc.stderr
    check("fixture8c: rc == 0", proc.returncode == 0, proc.returncode)
    check("fixture8c: axe PASS", "[axe_gate] PASS" in out, out)
    check("fixture8c: human gate approved", "human gate: APPROVED" in out)
    check("fixture8c: gh pr create called", any(l.startswith("gh pr create") for l in CALLS.read_text(encoding="utf-8").splitlines()))
    print("fixture 8c (axe gate pass): PASS")


def fixture_9():
    repo9 = new_target_repo("repo9")
    repo9_p = str(Path(os.path.abspath(repo9)))

    def run_direct(extra_env):
        env = dict(BASE_ENV)
        env.pop("AGENT_TYPE", None)
        env["PATH"] = f"{FAKE_BIN}{os.pathsep}{env.get('PATH', '')}"
        env["CALLS9"] = str(CALLS9)
        env["MAX_SECONDS"] = "3"
        env["AGENTIC_LIGHT_PROVIDERS"] = "claude"
        env["AGENTIC_LIGHT_PRIORITY"] = "claude"
        env["AGENTIC_LIGHT_TEST_MODE"] = "1"
        env["PIPELINE_HUMAN_GATE_CMD"] = str(APPROVE_STUB)
        env["LOG_SESSION_NOTE"] = str(LOG_SESSION_NOTE)
        env["PYTHONUTF8"] = "1"
        env.update(extra_env)
        return subprocess.run([sys.executable, str(RUN), "task", str(repo9)],
                               capture_output=True, encoding="utf-8", errors="replace", env=env)

    CALLS9.write_text("", encoding="utf-8")
    proc9a = run_direct({})
    calls9_text = CALLS9.read_text(encoding="utf-8") if CALLS9.exists() else ""
    check("fixture9a: coder stub invoked with real prompt", f"Target repo: {repo9_p}" in calls9_text, calls9_text)
    check("fixture9a: context packet absent by default", "Resume context packet:" not in calls9_text, calls9_text)
    coordination = (ROOT / "AGENT_COORDINATION.md").read_text(encoding="utf-8")
    check("fixture9a: exact coordination agreement reaches provider", coordination in calls9_text, calls9_text)
    check("fixture9a: coordination precedes task", calls9_text.index("Harness coordination rules") < calls9_text.index("Target repo:"), calls9_text)
    print("fixture 9a (context packet absent by default): PASS")

    CALLS9.write_text("", encoding="utf-8")
    proc9b = run_direct({"AGENTIC_LIGHT_CONTEXT_PACKET": "1"})
    calls9_text = CALLS9.read_text(encoding="utf-8") if CALLS9.exists() else ""
    check("fixture9b: coder stub invoked with real prompt", f"Target repo: {repo9_p}" in calls9_text, calls9_text)
    check("fixture9b: context packet present with opt-in flag", "Resume context packet:" in calls9_text, calls9_text)
    check("fixture9b: packet header present", "# Agentic Light Context Packet" in calls9_text, calls9_text)
    check("fixture9b: coordination precedes reference context", calls9_text.index("Harness coordination rules") < calls9_text.index("Resume context packet:"), calls9_text)
    print("fixture 9b (context packet present with opt-in flag): PASS")


def fixture_coordination_preflight():
    spec = importlib.util.spec_from_file_location("coordination_pipeline_fixture", RUN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name, content in (("missing", None), ("empty", b" \n"), ("invalid-utf8", b"\xff")):
        harness = TMP_ROOT / ("coordination-" + name)
        harness.mkdir()
        if content is not None:
            (harness / "AGENT_COORDINATION.md").write_bytes(content)
        output = io.StringIO()
        with mock.patch.object(module, "ROOT", harness), mock.patch.object(module.ra, "run_agent") as agent, mock.patch.object(module, "_sensitive_hits") as target_scan, contextlib.redirect_stdout(output):
            rc = module._run_body("task", TMP_ROOT / "unused-target", "coordination-test", TMP_ROOT / "unused.log", "unused-branch")
        check("coordination " + name + ": fails before agent", rc == 1 and not agent.called, output.getvalue())
        check("coordination " + name + ": no target work", not target_scan.called, output.getvalue())
        check("coordination " + name + ": actionable failure", "restore a readable, non-empty UTF-8 AGENT_COORDINATION.md" in output.getvalue(), output.getvalue())
    print("fixture coordination (missing/empty/invalid agreement stops before target work): PASS")


def fixture_10():
    set_gate_config([{"name": "vpat-lint", "required": False}])

    repo10a = new_target_repo("repo10a")
    reset_calls()
    proc = run_pipeline("task", repo10a, human_gate_cmd=APPROVE_STUB)
    out = proc.stdout + proc.stderr
    check("fixture10a: rc == 0", proc.returncode == 0, proc.returncode)
    check("fixture10a: vpat WARN no draft", "[vpat_lint_gate] WARN — no VPAT draft found" in out, out)
    check("fixture10a: gh pr create called", any(l.startswith("gh pr create") for l in CALLS.read_text(encoding="utf-8").splitlines()))
    print("fixture 10a (vpat-lint, no draft -> WARN+skip): PASS")

    repo10b = new_target_repo("repo10b")
    write_vpat_draft(repo10b)
    reset_calls()
    proc = run_pipeline("task", repo10b, human_gate_cmd=APPROVE_STUB)
    out = proc.stdout + proc.stderr
    check("fixture10b: rc == 0", proc.returncode == 0, proc.returncode)
    check("fixture10b: vpat PASS", "[vpat_lint_gate] PASS" in out, out)
    check("fixture10b: gh pr create called", any(l.startswith("gh pr create") for l in CALLS.read_text(encoding="utf-8").splitlines()))
    print("fixture 10b (vpat-lint, compliant draft -> PASS): PASS")

    def mutate_10c(d):
        d["criteria"][0]["rating"] = "Compliant"
    repo10c = new_target_repo("repo10c")
    write_vpat_draft(repo10c, mutate_10c)
    reset_calls()
    proc = run_pipeline("task", repo10c, human_gate_cmd=APPROVE_STUB)
    out = proc.stdout + proc.stderr
    check("fixture10c: rc == 1", proc.returncode == 1, proc.returncode)
    check("fixture10c: rule iti_terms_only", "rule iti_terms_only" in out, out)
    check("fixture10c: gate failure message", "FAILED: gate 1" in out, out)
    check("fixture10c: gh never called", not calls_nonempty())
    print("fixture 10c (vpat-lint, non-ITI rating -> FAIL): PASS")

    def mutate_10d(d):
        d["criteria"][0]["rating"] = "Supports"
        d["criteria"][0]["remarks"] = "Evidence: this does not fail in any evaluated scenario."
    repo10d = new_target_repo("repo10d")
    write_vpat_draft(repo10d, mutate_10d)
    reset_calls()
    proc = run_pipeline("task", repo10d, human_gate_cmd=APPROVE_STUB)
    out = proc.stdout + proc.stderr
    check("fixture10d: rc == 1", proc.returncode == 1, proc.returncode)
    check("fixture10d: rule no_supports_contradiction", "rule no_supports_contradiction" in out, out)
    check("fixture10d: gh never called", not calls_nonempty())
    print("fixture 10d (vpat-lint, Supports contradiction -> FAIL): PASS")

    def mutate_10e(d):
        d["criteria"][0]["rating"] = "Supports"
        d["criteria"][0]["evidence"] = "automated"
        d["criteria"][0]["remarks"] = "Evidence: contrast meets the minimum across all evaluated pages."
    repo10e = new_target_repo("repo10e")
    write_vpat_draft(repo10e, mutate_10e)
    reset_calls()
    proc = run_pipeline("task", repo10e, human_gate_cmd=APPROVE_STUB)
    out = proc.stdout + proc.stderr
    check("fixture10e: rc == 1", proc.returncode == 1, proc.returncode)
    check("fixture10e: rule automated_evidence_cap", "rule automated_evidence_cap" in out, out)
    check("fixture10e: gh never called", not calls_nonempty())
    print("fixture 10e (vpat-lint, automated-only Supports -> FAIL): PASS")

    def mutate_10f(d):
        d["criteria"][1]["remarks"] = "This works well for all users across the app."
    repo10f = new_target_repo("repo10f")
    write_vpat_draft(repo10f, mutate_10f)
    reset_calls()
    proc = run_pipeline("task", repo10f, human_gate_cmd=APPROVE_STUB)
    out = proc.stdout + proc.stderr
    check("fixture10f: rc == 1", proc.returncode == 1, proc.returncode)
    check("fixture10f: rule structured_remarks", "rule structured_remarks" in out, out)
    check("fixture10f: gh never called", not calls_nonempty())
    print("fixture 10f (vpat-lint, Supports missing Evidence marker -> FAIL): PASS")

    def mutate_10g(d):
        d["criteria"][1]["remarks"] = ("Evidence: manual review confirmed color does not rely on color alone to "
                                        "convey information; all status indicators pair color with text or icons. "
                                        "Evaluated scope: all interactive components across the app.")
    repo10g = new_target_repo("repo10g")
    write_vpat_draft(repo10g, mutate_10g)
    reset_calls()
    proc = run_pipeline("task", repo10g, human_gate_cmd=APPROVE_STUB)
    out = proc.stdout + proc.stderr
    check("fixture10g: rc == 0", proc.returncode == 0, proc.returncode)
    check("fixture10g: vpat PASS", "[vpat_lint_gate] PASS" in out, out)
    check("fixture10g: gh pr create called", any(l.startswith("gh pr create") for l in CALLS.read_text(encoding="utf-8").splitlines()))
    print("fixture 10g (vpat-lint, Supports with legitimate 'does not' language -> PASS): PASS")

    restore_gate_config()


def fixture_integrity():
    set_gate_config([])
    for kind in ("staged", "unstaged", "untracked"):
        repo = new_target_repo("ownership-" + kind)
        path = repo / ("seed.txt" if kind != "untracked" else "user-work.txt")
        path.write_text("USER_WORK_SENTINEL", encoding="utf-8")
        if kind == "staged":
            subprocess.run([GIT, "-C", str(repo), "add", "seed.txt"], check=True, env=BASE_ENV)
        before = path.read_bytes()
        reset_calls()
        proc = run_pipeline("do nothing", repo, coder_cmd=NOOP_CODER_STUB, human_gate_cmd=APPROVE_STUB)
        check("ownership " + kind, proc.returncode == 1 and git_current_branch(repo) == "main" and path.read_bytes() == before and not calls_nonempty(), proc.stdout + proc.stderr)
    for kind in ("worktree", "index", "commit", "ignored", "policy"):
        repo = new_target_repo("approval-" + kind)
        script = TMP_ROOT / ("approval_mutate_" + kind + ".py")
        code = "import pathlib,subprocess\nr=pathlib.Path(" + repr(str(repo)) + ")\n"
        if kind == "policy":
            code += "pathlib.Path(" + repr(str(REAL_GATE_CONFIG)) + ").write_text('{\"gates\":[] }')\n"
        else:
            code += "(r/'mutation.txt').write_text('changed after review')\n"
            if kind in ("index", "commit"):
                code += "subprocess.run(['" + GIT + "','-C',str(r),'add','mutation.txt'],check=True)\n"
            if kind == "commit":
                code += "subprocess.run(['" + GIT + "','-C',str(r),'commit','-qm','mutation'],check=True)\n"
            if kind == "ignored":
                (repo / ".git/info/exclude").write_text("mutation.txt\n", encoding="utf-8")
        write_fake(script, code)
        reset_calls()
        result = run_pipeline("patch", repo, human_gate_cmd=script)
        check("approval invalidated " + kind, result.returncode == 1 and not calls_nonempty(), result.stdout + result.stderr)
        set_gate_config([])
    repo = new_target_repo("gate-mutates")
    gate = repo / "check.py"
    gate.write_text("from pathlib import Path\nPath('gate-only.txt').write_text('mutation')\n", encoding="utf-8")
    subprocess.run([GIT, "-C", str(repo), "add", "check.py"], check=True, env=BASE_ENV)
    subprocess.run([GIT, "-C", str(repo), "commit", "-qm", "gate"], check=True, env=BASE_ENV)
    set_gate_config([{"name": "custom", "script": "check.py"}])
    reset_calls()
    result = run_pipeline("patch", repo, human_gate_cmd=APPROVE_STUB)
    check("gate mutation invalidates checks", result.returncode == 1 and not calls_nonempty(), result.stdout + result.stderr)
    set_gate_config(["axe"])
    repo = new_target_repo("required-missing")
    reset_calls()
    result = run_pipeline("patch", repo, human_gate_cmd=APPROVE_STUB)
    check("required missing blocks", result.returncode == 1 and not calls_nonempty(), result.stdout + result.stderr)
    print("fixture integrity (ownership, gate mutation, exact approval, required missing): PASS")


def fixture_git_redirects_and_filters():
    set_gate_config([])
    for variable in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_CONFIG_COUNT"):
        repo = new_target_repo("redirect-" + variable.lower())
        reset_calls()
        proc = run_pipeline("patch", repo, human_gate_cmd=APPROVE_STUB, extra_env={variable: "0" if variable == "GIT_CONFIG_COUNT" else str(TMP_ROOT)})
        check("ambient redirect refused " + variable, proc.returncode == 1 and not calls_nonempty(), proc.stdout + proc.stderr)
        check("redirect leaves branch", git_current_branch(repo) == "main")
    repo = new_target_repo("local-worktree-redirect")
    outside = new_target_repo("outside-worktree")
    subprocess.run([GIT, "-C", str(repo), "config", "core.worktree", str(outside)], check=True, env=BASE_ENV)
    reset_calls()
    proc = run_pipeline("patch", repo, human_gate_cmd=APPROVE_STUB)
    check("local worktree redirect refused", proc.returncode == 1 and not calls_nonempty(), proc.stdout + proc.stderr)
    repo = new_target_repo("post-coder-filter")
    callback = TMP_ROOT / "filter-callback.py"
    marker = TMP_ROOT / "filter-callback-marker"
    write_fake(callback, "from pathlib import Path\nPath(" + repr(str(marker)) + ").write_text('executed',encoding='utf-8')\n")
    subprocess.run([GIT, "-C", str(repo), "config", "filter.audit.clean", sys.executable + " " + str(callback)], check=True, env=BASE_ENV)
    coder = TMP_ROOT / "filter-coder.py"
    write_fake(coder, "import sys,pathlib\nr=pathlib.Path(sys.argv[2]);(r/'.gitattributes').write_text('seed.txt filter=audit\\n',encoding='utf-8');(r/'seed.txt').write_text('changed',encoding='utf-8')\n")
    reset_calls()
    proc = run_pipeline("patch", repo, coder_cmd=coder, human_gate_cmd=APPROVE_STUB)
    check("post-coder filter activation refused", proc.returncode == 1 and not calls_nonempty() and not marker.exists(), proc.stdout + proc.stderr)
    print("fixture Git redirects/filter activation: complete")


def fixture_git_callbacks():
    set_gate_config([])
    target = new_target_repo("git-callbacks")
    callback = TMP_ROOT / "git-callback.py"
    marker = TMP_ROOT / "git-callback-marker"
    write_fake(callback, "from pathlib import Path\nPath(" + repr(str(marker)) + ").write_text('executed',encoding='utf-8')\n")
    (target / ".gitattributes").write_text("seed.txt diff=audit\n", encoding="utf-8")
    subprocess.run([GIT, "-C", str(target), "add", ".gitattributes"], check=True, env=BASE_ENV, encoding="utf-8")
    subprocess.run([GIT, "-C", str(target), "-c", "commit.gpgsign=false", "commit", "-qm", "attributes"], check=True, env=BASE_ENV, encoding="utf-8")
    for key, value in (("diff.audit.textconv", sys.executable + " " + str(callback)),
                       ("gpg.program", str(callback)), ("commit.gpgsign", "true")):
        subprocess.run([GIT, "-C", str(target), "config", key, value], check=True, encoding="utf-8")
    reset_calls()
    proc = run_pipeline("task", target, human_gate_cmd=APPROVE_STUB)
    check("fixture14: safe flow completes", proc.returncode == 0, proc.stdout + proc.stderr)
    check("fixture14: textconv/signing callback never runs", not marker.exists())
    print("fixture 14 (Git callback suppression): complete")


def fixture_publication_binding():
    set_gate_config([])
    for name, key, value, append in (
            ("ssh", "remote.origin.url", "git@github.example:test-owner/test-repo.git", False),
            ("credential", "remote.origin.url", "https://token@github.example/test-owner/test-repo.git", False),
            ("query", "remote.origin.url", "https://github.example/test-owner/test-repo.git?redirect=1", False),
            ("multiple", "remote.origin.url", "https://other.example/test-owner/test-repo.git", True),
            ("push", "remote.origin.pushurl", "https://other.example/test-owner/test-repo.git", False),
            ("rewrite", "url.https://other.example/.insteadOf", "https://github.example/", False)):
        repo = new_target_repo("publication-invalid-" + name)
        subprocess.run([GIT, "-C", str(repo), "config", *( ["--add"] if append else []), key, value], check=True, env=BASE_ENV, encoding="utf-8")
        reset_calls()
        result = run_pipeline("patch", repo, human_gate_cmd=APPROVE_STUB)
        check("publication refuses " + name, result.returncode == 1 and git_current_branch(repo) == "main"
              and (repo / "seed.txt").read_text(encoding="utf-8") == "seed\n" and not calls_nonempty(), result.stdout + result.stderr)

    for scenario in ("missing_head", "wrong_head", "wrong_base"):
        repo = new_target_repo("publication-" + scenario)
        reset_calls()
        GH_CONTROL.write_text(json.dumps({scenario: True}), encoding="utf-8")
        result = run_pipeline("patch", repo, human_gate_cmd=APPROVE_STUB)
        calls = CALLS.read_text(encoding="utf-8")
        check("publication blocks " + scenario, result.returncode == 1 and "human gate: APPROVED" in result.stdout
              and "saved approval receipt" in result.stdout + result.stderr and "gh pr create" not in calls, result.stdout + result.stderr)
        if scenario == "missing_head":
            receipts = [path for path in (ROOT / "pipeline/logs").glob("*.approval.json")
                        if json.loads(path.read_text(encoding="utf-8"))["identity"]["target"] == str(repo.resolve())]
            check("publication saves resumable receipt", len(receipts) == 1)
            if receipts:
                reset_calls()
                env = {**BASE_ENV, "PATH": str(FAKE_BIN) + os.pathsep + BASE_ENV.get("PATH", "")}
                resume = subprocess.run([sys.executable, str(LIB / "pr_create.py"), str(repo), "Reviewed title",
                                         "--approval-record", str(receipts[0]), "--confirmed"],
                                        env=env, capture_output=True, encoding="utf-8", timeout=15)
                check("publication resumes after remote push", resume.returncode == 0 and "gh pr create" in CALLS.read_text(encoding="utf-8"), resume.stdout + resume.stderr)

    repo = new_target_repo("publication-oversized-api")
    reset_calls()
    GH_CONTROL.write_text(json.dumps({"oversized": True}), encoding="utf-8")
    result = run_pipeline("patch", repo, human_gate_cmd=APPROVE_STUB)
    check("publication API output is bounded", result.returncode == 1 and "response exceeds" in result.stdout + result.stderr
          and "gh pr create" not in CALLS.read_text(encoding="utf-8"), result.stdout + result.stderr)

    repo = new_target_repo("publication-explicit")
    hook_marker = TMP_ROOT / "pre-push-must-not-run"
    write_fake(repo / ".git/hooks/pre-push", "#!" + sys.executable + "\nfrom pathlib import Path\nPath(" + repr(str(hook_marker)) + ").write_text('called',encoding='utf-8')\n")
    push_marker = TMP_ROOT / "implicit-push-must-not-run"
    write_path_fake("git", "import os,sys,pathlib\n"
                    "if 'push' in sys.argv[1:]:\n"
                    " pathlib.Path(" + repr(str(push_marker)) + ").write_text('called',encoding='utf-8');raise SystemExit(99)\n"
                    "os.execv(" + repr(GIT) + ", [" + repr(GIT) + ", *sys.argv[1:]])\n")
    reset_calls()
    result = run_pipeline("patch", repo, human_gate_cmd=APPROVE_STUB,
                          extra_env={"GH_REPO": "evil.example/attacker/redirect", "GH_HOST": "evil.example",
                                     "GH_DEBUG": "api", "GH_FORCE_TTY": "1", "GH_EDITOR": "malicious-editor",
                                     "GITHUB_REPOSITORY": "attacker/redirect"})
    details = [json.loads(line) for line in GH_DETAILS.read_text(encoding="utf-8").splitlines()]
    creates = [item["argv"] for item in details if item["argv"][:2] == ["pr", "create"]]
    apis = [item["argv"] for item in details if item["argv"][:1] == ["api"]]
    check("publication explicit succeeds", result.returncode == 0 and len(creates) == 1 and len(apis) == 2, result.stdout + result.stderr)
    if creates:
        argv = creates[0]
        check("publication explicit selectors", argv[argv.index("--repo") + 1] == "github.example/test-owner/test-repo"
              and argv[argv.index("--base") + 1] == "main"
              and argv[argv.index("--head") + 1] == git_current_branch(repo), repr(argv))
    check("publication API hostname fixed", all(argv[argv.index("--hostname") + 1] == "github.example" for argv in apis))
    check("publication redirect/debug env absent", all(not set(item["env_keys"]) & {"GH_REPO", "GH_HOST", "GH_DEBUG", "GH_FORCE_TTY", "GITHUB_REPOSITORY"} for item in details))
    check("publication never pushes/hooks", not hook_marker.exists() and not push_marker.exists())
    receipts = [path for path in (ROOT / "pipeline/logs").glob("*.approval.json")
                if json.loads(path.read_text(encoding="utf-8"))["identity"]["target"] == str(repo.resolve())]
    if receipts:
        sys.path.insert(0, str(LIB))
        import pr_create
        original_cleanup = pr_create.gate_runner._cleanup
        def unconfirmed_cleanup(proc, **kwargs):
            original_cleanup(proc, **kwargs)
            return False
        reset_calls()
        with mock.patch.dict(os.environ, {**BASE_ENV, "PATH": str(FAKE_BIN) + os.pathsep + BASE_ENV.get("PATH", "")}), \
                mock.patch.object(sys, "argv", [str(LIB / "pr_create.py"), str(repo), "--approval-record", str(receipts[0]), "--confirmed"]), \
                mock.patch.object(pr_create.gate_runner, "_cleanup", side_effect=unconfirmed_cleanup), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            status = pr_create.main()
        check("publication cleanup uncertainty returns125", status == 125 and "gh pr create" not in CALLS.read_text(encoding="utf-8"))

    repo = new_target_repo("publication-cleanup-retention")
    launcher = TMP_ROOT / "publication_cleanup_launcher.py"
    launcher.write_text("import pathlib,sys\nr=pathlib.Path(sys.argv.pop(1));sys.path[:0]=[str(r/'pipeline'),str(r/'pipeline/lib')]\n"
                        "import run as pipeline\noriginal=pipeline._dispatch\n"
                        "def dispatch(path,args,cwd=None):\n"
                        " if pathlib.Path(path).name=='pr_create.py':return 125\n"
                        " return original(path,args,cwd)\n"
                        "pipeline._dispatch=dispatch\nraise SystemExit(pipeline.main())\n", encoding="utf-8")
    env = {**BASE_ENV, "PATH": str(FAKE_BIN) + os.pathsep + BASE_ENV.get("PATH", ""),
           "AGENTIC_LIGHT_TEST_MODE": "1", "PIPELINE_CODER_CMD": str(CODER_STUB),
           "PIPELINE_HUMAN_GATE_CMD": str(APPROVE_STUB), "LOG_SESSION_NOTE": str(LOG_SESSION_NOTE)}
    result = subprocess.run([sys.executable, str(launcher), str(ROOT), "patch", str(repo)],
                            env=env, capture_output=True, encoding="utf-8", timeout=15)
    import zlib
    key = zlib.crc32(os.path.normcase(str(repo)).encode("utf-8"))
    retained = ROOT / "pipeline/logs" / (".run." + str(key) + ".lock")
    check("publication parent retains cleanup guards", result.returncode == 125 and retained.exists(), result.stdout + result.stderr)
    print("fixture publication (static origin, explicit selectors, remote commits, no push): complete")


def fixture_identity_inventory():
    spec = importlib.util.spec_from_file_location("finite_identity", LIB / "run_identity.py")
    identity = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(identity)
    root = TMP_ROOT / "finite-identity"
    root.mkdir()
    initial = identity.files_digest(root)
    empty = root / "empty"
    empty.mkdir(mode=0o700)
    with_empty = identity.files_digest(root)
    check("identity covers empty directory names", initial != with_empty)
    empty.chmod(0o755)
    with_mode = identity.files_digest(root)
    check("identity covers empty directory modes", with_empty != with_mode)
    check("identity inventory deterministic", with_mode == identity.files_digest(root))

    observed = []
    class Entry:
        name = "empty"
        def stat(self, follow_symlinks):
            check("identity never follows entry symlinks", follow_symlinks is False)
            return type("Metadata", (), {"st_mode": stat.S_IFDIR | 0o700})()
    def entries():
        for index in range(5):
            observed.append(index)
            if index == 4:
                raise AssertionError("identity consumed past limit+1")
            yield Entry()
    with mock.patch.object(identity, "MAX_IDENTITY_ENTRIES", 3), \
            mock.patch.object(identity.os, "scandir", return_value=contextlib.closing(entries())):
        try:
            identity.files_digest(root)
            check("identity entry limit refused", False)
        except ValueError as exc:
            check("identity entry limit refused", "entry inventory" in str(exc))
    check("identity stops iterator at limit+1", observed == [0, 1, 2, 3], repr(observed))
    nested = empty
    for _ in range(3):
        nested = nested / "next"
        nested.mkdir()
    with mock.patch.object(identity, "MAX_IDENTITY_DEPTH", 3):
        try:
            identity.files_digest(root)
            check("identity depth limit refused", False)
        except ValueError as exc:
            check("identity depth limit refused", "directory depth" in str(exc))
    print("fixture identity inventory (bounded iterator, depth, empty directories): complete")


def fixture_diagnostic_sinks():
    set_gate_config([])
    token = "ghp_" + "A" * 30
    repo = new_target_repo("diagnostic-git-filename")
    for key, value in (("core.autocrlf", "input"), ("core.safecrlf", "true")):
        subprocess.run([GIT, "-C", str(repo), "config", key, value], check=True, env=BASE_ENV)
    coder = TMP_ROOT / "diagnostic_git_coder.py"
    coder.write_text("import pathlib,sys\n(pathlib.Path(sys.argv[2])/" + repr(token + ".txt")
                     + ").write_bytes(b'crlf\\r\\n')\n", encoding="utf-8")
    reset_calls()
    result = run_pipeline("patch", repo, coder_cmd=coder, human_gate_cmd=APPROVE_STUB)
    output = result.stdout + result.stderr
    check("diagnostic real Git unsafe filename rejected", result.returncode == 1 and "CRLF" in output
          and "could not stage" in output and not calls_nonempty(), output)
    check("diagnostic real Git filename redacted", token not in output and "REDACTED" in output, output)
    check("diagnostic real Git log filename redacted", all(token.encode("ascii") not in path.read_bytes()
          for path in (ROOT / "pipeline/logs").glob("*.log")))
    spec = importlib.util.spec_from_file_location("diagnostic_pipeline", RUN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if os.name == "posix":
        source = TMP_ROOT / "log-unrelated.txt"
        source.write_bytes(b"human original\n")
        source.chmod(0o640)
        log_path = ROOT / "pipeline/logs" / ("log-alias-fixture-" + str(os.getpid()) + ".log")
        for kind in ("symlink", "hardlink", "fifo"):
            if kind == "symlink":
                log_path.symlink_to(source)
            elif kind == "hardlink":
                os.link(source, log_path)
            else:
                os.mkfifo(log_path)
            try:
                with mock.patch.object(module.time, "strftime", return_value="log-alias-fixture"), \
                        mock.patch.object(module, "_run_body") as body:
                    try:
                        module._run("fixture", repo)
                    except (OSError, ValueError):
                        pass
                    else:
                        check("pipeline log alias refused " + kind, False)
                    check("pipeline log refuses before work " + kind, not body.called)
                check("pipeline log alias preserves unrelated bytes/mode " + kind,
                      source.read_bytes() == b"human original\n" and source.stat().st_mode & 0o777 == 0o640)
            finally:
                log_path.unlink()
    if os.name == "posix":
        class FailingSink:
            def write(self, _data):
                raise OSError("synthetic diagnostic sink failure")
            def flush(self):
                pass
        lock = TMP_ROOT / "diagnostic-sink-fault.lock"
        launches = []
        real_popen = module.subprocess.Popen
        def launch(*args, **kwargs):
            child = real_popen(*args, **kwargs)
            launches.append(child)
            return child
        with mock.patch.object(module.config, "_PROCESS_CLEANUP_FAILURE", None), \
                mock.patch.object(module.subprocess, "Popen", side_effect=launch):
            try:
                with module.config.acquire_lock(lock), contextlib.redirect_stdout(FailingSink()):
                    module._spawn([sys.executable, "-c", "import os,time;os.write(1,b'visible progress\\n');time.sleep(30)"])
            except module.config.CleanupIncomplete:
                pass
            else:
                check("diagnostic sink fault refuses cleanup claim", False)
            check("diagnostic sink fault latches and retains lock", module.config.process_cleanup_failed() and lock.is_dir())
            check("diagnostic sink fault reaps direct child", len(launches) == 1 and launches[0].poll() is not None)
            try:
                module._spawn([sys.executable, "-c", "raise AssertionError('must not launch')"])
            except module.config.CleanupIncomplete:
                pass
            check("diagnostic sink latch blocks later helper", len(launches) == 1)
        lock.rmdir()
        lock = TMP_ROOT / "diagnostic-cleanup-fault.lock"
        actual_cleanup = module.gate_runner._cleanup
        def cleanup_fault(child, expected_completion=False):
            actual_cleanup(child, expected_completion=expected_completion)
            raise OSError("synthetic cleanup interruption")
        with mock.patch.object(module.config, "_PROCESS_CLEANUP_FAILURE", None), \
                mock.patch.object(module.gate_runner, "_cleanup", side_effect=cleanup_fault):
            try:
                with module.config.acquire_lock(lock), contextlib.redirect_stdout(FailingSink()):
                    module._spawn([sys.executable, "-c", "import os,time;os.write(1,b'progress\\n');time.sleep(30)"])
            except module.config.CleanupIncomplete:
                pass
            else:
                check("diagnostic cleanup interruption refuses cleanup claim", False)
            check("diagnostic cleanup interruption retains guard", module.config.process_cleanup_failed() and lock.is_dir())
        lock.rmdir()
        lock = TMP_ROOT / "diagnostic-finish-fault.lock"
        with mock.patch.object(module.config, "_PROCESS_CLEANUP_FAILURE", None), \
                mock.patch.object(module, "_run_body", return_value=0), \
                mock.patch.object(module.Tee, "finish", side_effect=OSError("synthetic finish failure")):
            try:
                with module.config.acquire_lock(lock):
                    module._run("fixture", repo)
            except module.config.CleanupIncomplete:
                pass
            else:
                check("diagnostic finalization fault refuses cleanup claim", False)
            check("diagnostic finalization fault retains guard", module.config.process_cleanup_failed() and lock.is_dir())
        lock.rmdir()
    terminal, log = io.StringIO(), io.BytesIO()
    tee = module.Tee(log, terminal)
    token = "ghp_" + "A" * 30
    tee.write("partial token=" + token[:12])
    tee.flush()
    check("diagnostic partial token withheld", terminal.getvalue() == "" and log.getvalue() == b"")
    tee.buffer.write((token[12:] + "\n").encode("utf-8"))
    tee.finish()
    check("diagnostic Tee byte/text sinks redacted", token not in terminal.getvalue()
          and token.encode("ascii") not in log.getvalue() and "REDACTED" in terminal.getvalue())
    child = TMP_ROOT / "diagnostic_child.py"
    child.write_text("import os\n"
                     "os.write(1,b'prefix ghp_');os.write(1,b'" + ("A" * 30) + "\\n')\n"
                     "os.write(2,b'-----BEGIN PRIVATE KEY-----\\nPRIVATE_PAYLOAD_SENTINEL\\n-----END PRIVATE KEY-----\\n')\n"
                     "os.write(1,b'x'*70000+b'\\n');os.write(1,'done café\\n'.encode('utf-8'))\n", encoding="utf-8")
    terminal, log = io.StringIO(), io.BytesIO()
    tee = module.Tee(log, terminal)
    with contextlib.redirect_stdout(tee):
        status = module._spawn([sys.executable, str(child)])
    tee.finish()
    text = terminal.getvalue()
    check("diagnostic child succeeds", status == 0)
    check("diagnostic child redacted at both sinks", token not in text and "PRIVATE_PAYLOAD_SENTINEL" not in text
          and token.encode("ascii") not in log.getvalue() and b"PRIVATE_PAYLOAD_SENTINEL" not in log.getvalue())
    check("diagnostic child bounded UTF8 output", "RECORD OMITTED" in text and "done café" in text and len(log.getvalue()) < 1000, text[:1000])

    if os.name != "posix":
        print("fixture diagnostic prompt: SKIP (POSIX PTY unavailable)")
        return
    import pty
    import select
    import signal
    wrapper = TMP_ROOT / "diagnostic_prompt.py"
    prompt_log = TMP_ROOT / "diagnostic_prompt.log"
    wrapper.write_text("import pathlib,sys\nr=pathlib.Path(sys.argv[1]);sys.path.insert(0,str(r/'pipeline'))\n"
                       "import run as pipeline\nlog=open(sys.argv[2],'wb');real=sys.stdout;tee=pipeline.Tee(log,real);sys.stdout=tee\n"
                       "status=pipeline._spawn([sys.executable,str(r/'pipeline/lib/human_gate.py'),'token=" + token + "'])\n"
                       "tee.finish();sys.stdout=real;log.close();raise SystemExit(status)\n", encoding="utf-8")
    master, slave = pty.openpty()
    proc = subprocess.Popen([sys.executable, str(wrapper), str(ROOT), str(prompt_log)], stdin=slave,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    os.close(slave)
    output = bytearray()
    saw_prompt = False
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            ready, _, _ = select.select([proc.stdout], [], [], .1)
            if ready:
                chunk = os.read(proc.stdout.fileno(), 4096)
                if not chunk:
                    break
                output.extend(chunk)
                if b"Approve and create PR? [y/N]:\n" in output:
                    saw_prompt = True
                    break
        check("diagnostic prompt visible before input", saw_prompt, output.decode("utf-8", errors="replace"))
        os.write(master, b"n\n")
        tail, _ = proc.communicate(timeout=5)
        output.extend(tail)
        check("diagnostic prompt reply reaches child", proc.returncode == 1 and b"Declined" in output)
        check("diagnostic interactive secret absent", token.encode("ascii") not in output and token.encode("ascii") not in prompt_log.read_bytes())
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
        proc.stdout.close()
        os.close(master)
    print("fixture diagnostics (split secrets, private keys, floods, UTF8, interactive prompt): complete")


def main():
    set_gate_config([{"name": "eslint", "required": False}, {"name": "playwright", "required": False}])
    try:
        fixture_1()
        fixture_1b()
        fixture_1c()
        fixture_1d()
        fixture_2()
        fixture_3()
        fixture_4()
        fixture_5()
        fixture_6()
        fixture_7()
        fixture_8()
        fixture_9()
        fixture_coordination_preflight()
        fixture_10()
        fixture_integrity()
        fixture_git_callbacks()
        fixture_git_redirects_and_filters()
        fixture_publication_binding()
        fixture_identity_inventory()
        fixture_diagnostic_sinks()
    finally:
        cleanup()

    if _FAILURES:
        print("pipeline test: FAILED:", file=sys.stderr)
        for f in _FAILURES:
            print(f"  {f}", file=sys.stderr)
        return 1
    print("pipeline test: PASS")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
