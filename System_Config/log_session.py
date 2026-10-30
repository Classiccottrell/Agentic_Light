#!/usr/bin/env python3
"""log_session.py — launcher-level session logger (no AI/LLM call; pure
deterministic formatting/append). Python port of log_session.sh. Called once
by pipeline/run.py after the coder step completes; deliberately independent
of config.py (matches log_session.sh, which never sourced config.sh — it
derives its own ROOT/BRAIN directly).

Usage: log_session.py --provider <name> --role <role> --status <exit-code> --reason <exit|timeout|signal|refused> [--note <path>]
                      [--task <text> --target-repo <path> --run-id <id> --branch <name> --log <path>]
       log_session.py --self-test

Appends one line under the current ISO week's weekly note's
'## Agent Sessions' heading (brain/weekly_logs/YYYY/YYYY-Www.md). Also
matches the legacy '## Claude Sessions' heading still present in notes
created before the rename. --note (or LOG_SESSION_NOTE env var) overrides
the target file (never auto-created). If the default current-week note is
missing, monday_init.py is run first to create it from the template.
"""
import argparse
import contextlib
import io
import json
import hashlib
import time
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from datetime import date
from pathlib import Path

import brain_lock

ROOT = Path(os.path.abspath(__file__)).parent.parent
BRAIN = ROOT / "brain"
PENDING = ROOT / "System_Config" / "logs" / "log_session.pending"


def _child_env():
    """env for a spawned Python child — PYTHONUTF8=1 so its own default I/O
    encoding is UTF-8 regardless of platform."""
    return {**os.environ, "PYTHONUTF8": "1"}


HEADING_RE = re.compile(r'^## (Agent|Claude) Sessions\s*$')
SEP_RE = re.compile(r'^---\s*$')
VALID_REASONS = ("exit", "timeout", "signal", "refused")
SESSION_MARKER = "<!-- generated-session-record-v1 -->"
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
MAX_SESSION_RECORD_BYTES = 64 * 1024
MAX_SESSION_FIELD_BYTES = 16 * 1024


def _atomic_write(path, text):
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp_name, str(path))
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def append_session_line(note_path, provider, role, status, reason, record_id="", ts=None):
    ts = ts or _now_str()
    suffix = f" · [[{record_id}|session record]]" if record_id else ""
    line = f"- {ts}: {provider} / {role} — exit {status} ({reason}){suffix}"
    text = note_path.read_text(encoding="utf-8")
    raw_lines = text.splitlines()

    if any(HEADING_RE.match(l) for l in raw_lines):
        out_lines = []
        incs = False
        done = False
        for current in raw_lines:
            if HEADING_RE.match(current):
                incs = True
            if incs and SEP_RE.match(current) and not done:
                out_lines.append(line)
                done = True
                incs = False
            out_lines.append(current)
        if not done:
            out_lines.append(line)
        new_text = "\n".join(out_lines) + "\n"
    else:
        prefix = text if text.endswith("\n") or not text else text + "\n"
        new_text = (prefix + "\n## Agent Sessions\n"
                    "> Auto-appended after each launcher-completed session.\n"
                    f"{line}\n")
    _atomic_write(note_path, new_text)


def _now_str():
    from datetime import datetime
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _single_line(value, field):
    if len(str(value).encode("utf-8")) > MAX_SESSION_FIELD_BYTES:
        raise ValueError(f"{field} exceeds limit")
    value = " ".join(str(value).split())
    if not value:
        raise ValueError(f"missing {field}")
    return value


def session_record_text(provider, role, status, reason, task, target_repo, run_id, branch, log_path, root=None):
    from context_intake import checked_path, regular_file
    root = Path(root or ROOT)
    checked_path(root, directory=True)
    provider = _single_line(provider, "provider")
    role = _single_line(role, "role")
    task = _single_line(task, "task")
    target_repo = _single_line(target_repo, "target repo")
    branch = _single_line(branch, "branch")
    if not RUN_ID_RE.fullmatch(run_id):
        raise ValueError("invalid run id")
    try:
        source = str(Path(log_path).resolve().relative_to(root.resolve()))
    except ValueError:
        raise ValueError("pipeline log must be inside the workspace")
    regular_file(Path(log_path))
    today = date.today().isoformat()
    record_id = "session-" + run_id
    outcome = f"Coder exited {status} ({reason})."
    unresolved = "Pipeline stopped after the coder step." if str(status) != "0" else "Later pipeline gates and human approval are recorded in the pipeline log."
    text = "\n".join((
        "---", f"id: {record_id}", "type: session",
        f"title: {provider} {role} session {run_id}", "status: archived", "scope: session",
        f"created: {today}", f"updated: {today}", "author: ai", f"source: {source}",
        f"tags: [{provider}, {role}]", "---", "", SESSION_MARKER, "", "## Task", task,
        "", "## Outcome", outcome, "", "## Changed",
        f"Target repository: `{target_repo}`", f"Branch: `{branch}`", f"Pipeline log: `{source}`",
        "", "## Unresolved", unresolved, "",
    ))
    return record_id, text


def write_session_record(provider, role, status, reason, task, target_repo, run_id, branch, log_path, root=None):
    from context_intake import checked_path, read_snapshot
    root = Path(root or ROOT)
    record_id, text = session_record_text(provider, role, status, reason, task, target_repo, run_id, branch, log_path, root)
    data = text.encode("utf-8")
    if len(data) > MAX_SESSION_RECORD_BYTES:
        raise ValueError("session record exceeds limit")
    records_dir = Path(os.environ.get("LOG_SESSION_RECORDS_DIR", root / "brain" / "records" / "sessions"))
    path = records_dir / (record_id + ".md")
    checked_path(path.parent, directory=True, missing=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    checked_path(path.parent, directory=True)
    if os.path.lexists(path):
        if read_snapshot(path, MAX_SESSION_RECORD_BYTES) == data:
            return record_id
        raise ValueError("session record already exists")
    fd, temporary = tempfile.mkstemp(prefix=".session-record-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
        # Publish a closed private file without replacing a concurrent human draft.
        try:
            os.link(temporary, path)
        except FileExistsError:
            if read_snapshot(path, MAX_SESSION_RECORD_BYTES) != data:
                raise ValueError("session record already exists")
    finally:
        Path(temporary).unlink(missing_ok=True)
    return record_id


def current_week_note():
    year, week, _ = date.today().isocalendar()
    return BRAIN / "weekly_logs" / f"{year}" / f"{year}-W{week:02d}.md"


def self_test():
    failures = []

    def check(label, cond, detail=""):
        if not cond:
            failures.append(f"{label}: {detail}")

    tmp = Path(tempfile.mkstemp(suffix=".md")[1])
    tmp.write_text(
        "# W99 — Self-Test\n---\n\n## Decisions\n| Decision | Rationale | Date |\n|----------|-----------|------|\n\n---\n",
        encoding="utf-8",
    )
    append_session_line(tmp, "claude", "coder", "0", "exit")
    text = tmp.read_text(encoding="utf-8")
    check("heading created", "## Agent Sessions" in text)
    check("line 1 appended", text.count("exit 0 (exit)") == 1)

    append_session_line(tmp, "codex", "qa", "1", "timeout")
    text = tmp.read_text(encoding="utf-8")
    check("no duplicate heading", text.count("## Agent Sessions") == 1)
    check("two runs yield two lines", len(re.findall(r'^- \d{4}', text, re.MULTILINE)) == 2)
    tmp.unlink()

    # Legacy-heading compat.
    tmp = Path(tempfile.mkstemp(suffix=".md")[1])
    tmp.write_text(
        "# W99 — Self-Test\n---\n\n## Claude Sessions\n> Auto-appended after each AI work session.\n-\n\n---\n",
        encoding="utf-8",
    )
    append_session_line(tmp, "gemini", "coder", "0", "exit")
    text = tmp.read_text(encoding="utf-8")
    check("legacy heading not duplicated", text.count("## Claude Sessions") == 1)
    check("no unexpected new heading alongside legacy one", "## Agent Sessions" not in text)
    check("line stamped into legacy heading", text.count("exit 0 (exit)") == 1)
    tmp.unlink()

    # Missing current-week note: run a copy of this script + monday_init.py
    # + its fixed writer dependencies + template from a temp workspace, so the real vault is
    # never touched.
    os.environ.pop("LOG_SESSION_NOTE", None)
    os.environ.pop("LOG_SESSION_RECORDS_DIR", None)
    ws = Path(tempfile.mkdtemp())
    (ws / "System_Config").mkdir()
    (ws / "brain" / "weekly_logs").mkdir(parents=True)
    shutil.copy(Path(__file__), ws / "System_Config" / "log_session.py")
    shutil.copy(ROOT / "System_Config" / "monday_init.py", ws / "System_Config" / "monday_init.py")
    shutil.copy(ROOT / "System_Config" / "config.py", ws / "System_Config" / "config.py")
    shutil.copy(ROOT / "System_Config" / "brain_lock.py", ws / "System_Config" / "brain_lock.py")
    shutil.copy(ROOT / "System_Config" / "context_cadence.py", ws / "System_Config" / "context_cadence.py")
    shutil.copy(ROOT / "System_Config" / "context_weekly.py", ws / "System_Config" / "context_weekly.py")
    shutil.copy(ROOT / "System_Config" / "context_intake.py", ws / "System_Config" / "context_intake.py")
    (ws / "brain" / "weekly_logs" / "Weekly_Note_Template.md").write_text(
        "# W{{WEEK_NUM}} {{YEAR}} — TEMPLATE-MARKER\n---\n\n## Agent Sessions\n"
        "> Auto-appended after each launcher-completed session.\n\n---\n",
        encoding="utf-8",
    )
    year, week, _ = date.today().isocalendar()
    note = ws / "brain" / "weekly_logs" / f"{year}" / f"{year}-W{week:02d}.md"
    proc = subprocess.run(
        [sys.executable, str(ws / "System_Config" / "log_session.py"),
         "--provider", "claude", "--role", "coder", "--status", "0", "--reason", "exit"],
        capture_output=True, encoding="utf-8", env=_child_env(), timeout=15,
    )
    check("missing note auto-created via monday_init.py", note.is_file())
    if note.is_file():
        note_text = note.read_text(encoding="utf-8")
        check("auto-created note is from template", "TEMPLATE-MARKER" in note_text)
        section = note_text.split("## Agent Sessions", 1)[-1].split("---", 1)[0]
        check("line landed under ## Agent Sessions in auto-created note", section.count("claude / coder — exit 0 (exit)") == 1)
    check("stdout contract unchanged (empty)", proc.stdout == "", proc.stdout)

    # A launcher with run metadata creates a typed, provenance-linked record
    # and the weekly line points to it.
    log = ws / "pipeline" / "logs" / "session-test.log"
    log.parent.mkdir(parents=True)
    log.write_text("fixture pipeline log\n", encoding="utf-8")
    proc_record = subprocess.run(
        [sys.executable, str(ws / "System_Config" / "log_session.py"),
         "--provider", "codex", "--role", "coder", "--status", "0", "--reason", "exit",
         "--task", "Add a fixture", "--target-repo", str(ws / "target"),
         "--run-id", "fixture-run", "--branch", "agentic-light/fixture-run", "--log", str(log)],
        capture_output=True, encoding="utf-8", env=_child_env(), timeout=15,
    )
    record = ws / "brain" / "records" / "sessions" / "session-fixture-run.md"
    check("typed session record exits successfully", proc_record.returncode == 0, proc_record.stderr)
    check("typed session record created", record.is_file())
    if record.is_file():
        record_text = record.read_text(encoding="utf-8")
        check("typed record has session sections", all(section in record_text for section in ("## Task", "## Outcome", "## Changed", "## Unresolved")), record_text)
        check("typed record points to pipeline log", "source: pipeline/logs/session-test.log" in record_text, record_text)
        validation = subprocess.run(
            [sys.executable, str(ROOT / "System_Config" / "context_validate.py"), "validate",
             str(record), "--root", str(ws)], capture_output=True, encoding="utf-8", env=_child_env())
        check("typed record passes context validation", validation.returncode == 0, validation.stderr)
    check("weekly line links typed record", note.is_file() and "[[session-fixture-run|session record]]" in note.read_text(encoding="utf-8"))

    # monday_init.py fails (no template): still exit 0, no note written.
    shutil.rmtree(ws / "brain" / "weekly_logs")
    (ws / "brain" / "weekly_logs").mkdir(parents=True)
    proc2 = subprocess.run(
        [sys.executable, str(ws / "System_Config" / "log_session.py"),
         "--provider", "claude", "--role", "coder", "--status", "0", "--reason", "exit"],
        capture_output=True, encoding="utf-8", env=_child_env(), timeout=15,
    )
    check("non-zero exit when monday_init.py fails should still be 0", proc2.returncode == 0, proc2.returncode)
    check("note not written despite monday_init.py failure", not note.is_file())

    # Explicit --note that doesn't exist: skip, never auto-create.
    proc3 = subprocess.run(
        [sys.executable, str(ws / "System_Config" / "log_session.py"),
         "--provider", "claude", "--role", "coder", "--status", "0", "--reason", "exit",
         "--note", str(ws / "nope.md")],
        capture_output=True, encoding="utf-8", env=_child_env(), timeout=15,
    )
    check("explicit missing --note exits 0", proc3.returncode == 0, proc3.returncode)
    check("explicit --note does not trigger auto-create", not (ws / "nope.md").exists() and not (ws / "brain" / "weekly_logs" / f"{year}").is_dir())

    shutil.rmtree(ws, ignore_errors=True)

    if failures:
        print("log_session: self-test FAILED:", file=sys.stderr)
        for f in failures:
            print(f"  {f}", file=sys.stderr)
        return 1
    print("self-test OK")
    return 0


def main():
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--provider", default="")
    parser.add_argument("--role", default="")
    parser.add_argument("--status", default="")
    parser.add_argument("--reason", default="")
    parser.add_argument("--note", default=os.environ.get("LOG_SESSION_NOTE", ""))
    parser.add_argument("--task", default="")
    parser.add_argument("--target-repo", default="")
    parser.add_argument("--run-id", default="")
    parser.add_argument("--branch", default="")
    parser.add_argument("--log", default="")
    parser.add_argument("-h", "--help", action="store_true")
    args = parser.parse_args()

    if args.help:
        print(f"Usage: {Path(sys.argv[0]).name} --provider <name> --role <role> --status <exit-code> --reason <exit|timeout|signal|refused> [--note <path>]", file=sys.stderr)
        print(f"       {Path(sys.argv[0]).name} --self-test", file=sys.stderr)
        return 0

    if args.self_test:
        return self_test()

    if not (args.provider and args.role and args.status and args.reason):
        print(f"Usage: {Path(sys.argv[0]).name} --provider <name> --role <role> --status <exit-code> --reason <exit|timeout|signal|refused> [--note <path>]", file=sys.stderr)
        return 1
    if args.reason not in VALID_REASONS:
        print(f"invalid --reason: {args.reason}", file=sys.stderr)
        return 1

    metadata = (args.task, args.target_repo, args.run_id, args.branch, args.log)
    if any(metadata) and not all(metadata):
        print("session metadata requires --task, --target-repo, --run-id, --branch, and --log", file=sys.stderr)
        return 1
    if all(metadata):
        try:   # validate up front so a bad call fails loudly now instead of being spooled and rejected later
            session_record_text(args.provider, args.role, args.status, args.reason, *metadata)
        except ValueError as error:
            print("session record failed: " + str(error), file=sys.stderr)
            return 1

    entry = {"provider": args.provider, "role": args.role, "status": args.status, "reason": args.reason,
             "note": args.note, "metadata": list(metadata) if all(metadata) else [], "ts": _now_str()}

    # Shared brain lock, session-hook budget: wait only BRAIN_LOCK_HOOK_WAIT seconds (default 5). If a long
    # ingest holds it, SPOOL the whole entry to logs/log_session.pending.entry.* (outside brain/) and exit 0; the next
    # run that gets the lock flushes it first. Never dropped, never written unlocked. A child of a lock holder
    # (e.g. a pipeline child of a Friday run) spools instead of inheriting parent authority.
    if brain_lock.acquire("wait", brain_lock.hook_wait_seconds()) != 0:
        _spool(entry)
        print(f"log_session.py: brain lock busy — spooled to {PENDING}; the next run flushes it", file=sys.stderr)
        return 0
    try:
        flush_pending()
        return _process(entry)
    finally:
        brain_lock.release()


def _spool(entry):
    """Publish one complete mode-0600 queue entry without sharing append FDs.

    The flusher only sees .entry.* names after the writer has closed its file.
    Hidden .writing.* files are incomplete evidence, never consumed/deleted here.
    """
    PENDING.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=str(PENDING.parent), prefix="." + PENDING.name + ".writing.")
    ready = PENDING.with_name(PENDING.name + ".entry.%020d.%s" % (time.time_ns(), Path(temporary).name.rsplit(".", 1)[-1]))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(entry, sort_keys=True) + "\n")
        os.replace(temporary, str(ready))
    except BaseException:
        # Keep a failed publication as evidence; it has no ready name and cannot
        # be mistaken for a complete row by a concurrent flusher.
        raise


def _park(raw):
    """Retain malformed/rejected rows; this append-only file is never renamed."""
    fd = os.open(str(PENDING.with_name(PENDING.name + ".failed")), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "ab") as stream:
        stream.write(raw if raw.endswith(b"\n") else raw + b"\n")


def _replay(raw):
    try:
        failed = _process(json.loads(raw.decode("utf-8"))) != 0
    except (ValueError, KeyError, TypeError):
        failed = True
    if failed:
        _park(raw)


def _write_legacy_cursor(cursor, pending):
    path = pending.with_name(pending.name + ".cursor")
    fd, temporary = tempfile.mkstemp(dir=str(path.parent), prefix="." + path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(cursor, sort_keys=True) + "\n")
        os.replace(temporary, str(path))
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _flush_legacy(pending):
    """Replay complete LF records by inode+offset, never rename/unlink legacy.

    An old-version writer may still have its append descriptor open when we
    drain. Keeping the original inode/path and a checkpoint lets later appends
    appear on the next flush. Replacement/truncation/prefix change resets the
    cursor conservatively (at-least-once replay, never skip unseen new bytes).
    """
    if not pending.is_file():
        return
    try:
        cursor = json.loads(pending.with_name(pending.name + ".cursor").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cursor = {}
    if not isinstance(cursor, dict):
        cursor = {}
    with open(pending, "rb") as stream:
        info = os.fstat(stream.fileno())
        data = stream.read()
    identity = [info.st_dev, info.st_ino]
    offset = cursor.get("offset", 0)
    if (cursor.get("identity") != identity or not isinstance(offset, int) or isinstance(offset, bool) or offset < 0 or offset > len(data)
            or cursor.get("prefix_sha256") != hashlib.sha256(data[:offset]).hexdigest()):
        offset = 0
    end = data.rfind(b"\n") + 1
    if end <= offset:
        return
    prefix = hashlib.sha256(data[:offset])
    for line in data[offset:end].split(b"\n")[:-1]:
        raw = line + b"\n"
        if raw.strip():
            _replay(raw)
        offset += len(raw)
        prefix.update(raw)
        _write_legacy_cursor({"identity": identity, "offset": offset,
                              "prefix_sha256": prefix.hexdigest()}, pending)


def _legacy_paths():
    # Old releases renamed the append target to .flushing.<pid>. Keep these
    # inodes too: an old writer may still hold an append descriptor to one.
    historical = [path for path in PENDING.parent.glob(PENDING.name + ".flushing.*")
                  if re.fullmatch(r"[0-9]+", path.name.rsplit(".", 1)[-1])]
    return [PENDING, *sorted(historical)]


def legacy_pending(pending=None):
    """Whether any retained legacy append file has unacknowledged bytes."""
    if pending is None:
        return any(legacy_pending(path) for path in _legacy_paths())
    try:
        with open(pending, "rb") as stream:
            info, data = os.fstat(stream.fileno()), stream.read()
        if not data:
            return False
        cursor = json.loads(pending.with_name(pending.name + ".cursor").read_text(encoding="utf-8"))
        if not isinstance(cursor, dict):
            return True
        return not (cursor.get("identity") == [info.st_dev, info.st_ino]
                    and cursor.get("offset") == len(data)
                    and cursor.get("prefix_sha256") == hashlib.sha256(data).hexdigest())
    except FileNotFoundError:
        return pending.exists()
    except (OSError, ValueError):
        return True


def pending_ready():
    """Return a fixed snapshot of complete published entries only."""
    return sorted(PENDING.parent.glob(PENDING.name + ".entry.*"))


def flush_pending():
    """Replay under the brain lock. Concurrent publications wait for next flush.

    Delivery is at least once across a crash between note write and queue/cursor
    acknowledgement; no cross-file transaction or fsync durability is promised.
    """
    if not brain_lock.owned():
        raise RuntimeError("flush_pending requires the shared brain lock")
    ready = pending_ready()
    for path in _legacy_paths():
        _flush_legacy(path)
    for path in ready:
        _replay(path.read_bytes())
        path.unlink()


def _process(entry):
    """Write one entry (session record + weekly-note line). Caller holds the brain lock."""
    record_id = ""
    if entry["metadata"]:
        task, target_repo, run_id, branch, log_path = entry["metadata"]
        try:
            record_id = write_session_record(entry["provider"], entry["role"], entry["status"], entry["reason"],
                                             task, target_repo, run_id, branch, log_path)
        except ValueError as error:
            print("session record failed: " + str(error), file=sys.stderr)
            return 1

    note = Path(entry["note"]) if entry["note"] else None
    if note is not None:
        if not note.is_file():
            print(f"log_session.py: no weekly note at {note} — skipping (explicit --note is never auto-created)", file=sys.stderr)
            return 0
    else:
        note = current_week_note()
        if not note.is_file():
            print(f"log_session.py: no weekly note at {note} — running monday_init.py to create it", file=sys.stderr)
            # Same-process composition lets Monday nest under this thread's
            # lock; a child process must never inherit lock ownership.
            output, errors = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                try:
                    import monday_init
                    rc = monday_init.run(dry_run=os.environ.get("DRY_RUN", "0") == "1")
                except SystemExit as error:
                    rc = error.code if isinstance(error.code, int) else (0 if error.code is None else 1)
                    if rc and not isinstance(error.code, int):
                        print(error.code, file=sys.stderr)
                except Exception:
                    traceback.print_exc()
                    rc = 1
            print(output.getvalue(), end="", file=sys.stderr)
            print(errors.getvalue(), end="", file=sys.stderr)
            if rc != 0:
                print("log_session.py: monday_init.py exited non-zero", file=sys.stderr)
            if not note.is_file():
                print(f"log_session.py: weekly note still missing at {note} after monday_init.py — skipping", file=sys.stderr)
                return 0

    append_session_line(note, entry["provider"], entry["role"], entry["status"], entry["reason"], record_id, ts=entry["ts"])
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
