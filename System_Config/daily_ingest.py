#!/usr/bin/env python3
"""daily_ingest.py — brain/ raw-clip ingestion. Python port of
daily_ingest.sh.

Scans brain/raw/YYYY/Wnn label/*.md (two directory levels deep under
raw/: YYYY/, then "Wnn label"/) for new .md clips and runs the agent CLI
headlessly to wikify them (create/update brain/wiki/ pages, update
wiki/index.md, log to the current weekly note). Processes ONE clip per
agent call so a partial failure only retries that clip. Manual-trigger
only.

Usage: python3 System_Config/daily_ingest.py
       python3 System_Config/daily_ingest.py --dry-run   (or DRY_RUN=1)
"""
import argparse
import contextlib
import hashlib
import os
import stat
import subprocess
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

import config
import safe_log
import ingest_proposal
from context_validate import read_context_text, safe_context_path

# daily_ingest's OWN defaults (180s / $1.00) differ from run_agent.py's
# (300s / $2.00) — run_agent captures MAX_SECONDS/MAX_BUDGET from
# os.environ at IMPORT TIME (module-level, once per process), so these
# must be set before `import run_agent` or every clip would silently get
# run_agent's own watchdog/budget instead of daily_ingest's.
os.environ.setdefault("MAX_SECONDS", "180")
os.environ.setdefault("MAX_BUDGET", "1.00")

import recovery
import run_agent as ra  # noqa: E402

MAX_CLIPS_PER_RUN = int(os.environ.get("MAX_CLIPS_PER_RUN", "10"))


def _ts():
    return time.strftime("%Y-%m-%d %H:%M:%S")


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


def has_descriptor_chmod():
    return hasattr(os, "fchmod")


def _source_chmod(path, fd, info, mode):
    if has_descriptor_chmod():
        os.fchmod(fd, mode)
        return
    # Windows does not expose fchmod. Preserve portable behavior with an
    # identity-checked path update; this remains a best-effort backstop.
    current = path.lstat()
    if (not stat.S_ISREG(current.st_mode) or current.st_nlink != 1
            or (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino)):
        raise ValueError("source changed before permission update")
    os.chmod(path, mode)


@contextlib.contextmanager
def protected_sources(paths, root, journal_root=None):
    """Best-effort mode backstop; same-user edits and process death remain possible."""
    opened = []
    changed = []
    cleanup_errors = []
    mode_record = None
    try:
        # Preflight every source before mutating any mode; keep descriptors
        # open so chmod cannot follow a replaced path or symlink.
        for path in paths:
            path = safe_context_path(root, path)
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
            info = os.fstat(fd)
            opened.append((path, fd, info))
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("unsafe source file refused")
        if journal_root is not None:
            mode_record = recovery.prepare_modes(journal_root, [item[0] for item in opened])
            for (_path, _fd, info), entry in zip(opened, mode_record["sources"]):
                identity = entry["identity"]
                if (info.st_dev, info.st_ino, stat.S_IMODE(info.st_mode)) != (identity["device"], identity["inode"], identity["mode"]):
                    raise ValueError("source changed before durable permission protection")
        for item in opened:
            path, fd, info = item
            _source_chmod(path, fd, info, stat.S_IMODE(info.st_mode) & ~0o222)
            changed.append(item)
        yield
    finally:
        # Attempt every rollback even when one fails. A replacement at the
        # original path must not inherit the old source's permission mode.
        restore = [] if config.process_cleanup_failed() else changed
        for path, fd, info in restore:
            try:
                current = path.lstat()
                if (stat.S_ISREG(current.st_mode) and current.st_nlink == 1
                        and (current.st_dev, current.st_ino) == (info.st_dev, info.st_ino)):
                    _source_chmod(path, fd, info, stat.S_IMODE(info.st_mode))
            except (OSError, ValueError) as exc:
                cleanup_errors.append(exc)
        for _path, fd, _info in opened:
            os.close(fd)
        if mode_record is not None and not cleanup_errors and not config.process_cleanup_failed():
            recovery.finish_modes(journal_root, mode_record)
        if cleanup_errors:
            raise OSError("source permission restoration incomplete") from cleanup_errors[0]


MAX_CLIP_BYTES = 2 * 1024 * 1024


def hash_clip(path, root):
    """Hash a bounded regular source without following aliases or blocking on pipes."""
    path = safe_context_path(root, path)
    before = path.lstat()
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
            or before.st_size > MAX_CLIP_BYTES):
        raise ValueError("unsafe or oversized raw clip refused")
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as handle:
        opened = os.fstat(handle.fileno())
        if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)):
            raise ValueError("raw clip changed during open")
        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = handle.read(min(65536, MAX_CLIP_BYTES + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_CLIP_BYTES:
                raise ValueError("raw clip exceeds input limit")
            digest.update(chunk)
        after = os.fstat(handle.fileno())
        safe_context_path(root, path)
        current = path.lstat()
        if ((opened.st_size, opened.st_mtime_ns) != (after.st_size, after.st_mtime_ns)
                or (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino)
                or current.st_nlink != 1):
            raise ValueError("raw clip changed during hashing")
    return digest.hexdigest()


def find_candidate_clips(raw_dir, workspace=None):
    """raw/YYYY/Wnn label/*.md — exactly depth 3 under raw/ (mindepth 3
    maxdepth 3 in the original find). Sorted for determinism — bash's
    plain `find` had arbitrary filesystem order; dedup/quarantine logic
    below doesn't depend on order, so this is a harmless, testable
    improvement, not a parity break."""
    try:
        safe_context_path(workspace or config.WORKSPACE, raw_dir)
    except (OSError, ValueError):
        return []
    if not raw_dir.is_dir():
        return []
    found = []
    for path in raw_dir.rglob("*.md"):
        if len(path.relative_to(raw_dir).parts) != 3:
            continue
        try:
            safe_context_path(raw_dir, path)
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                found.append(path)
        except (OSError, ValueError):
            continue
    return sorted(found, key=str)


def count_deep_files(raw_dir):
    """.md files nested deeper than raw/YYYY/Wnn label/ (depth 4+)."""
    try:
        safe_context_path(config.WORKSPACE, raw_dir)
    except (OSError, ValueError):
        return 0
    if not raw_dir.is_dir():
        return 0
    return sum(1 for p in raw_dir.rglob("*.md") if p.is_file() and len(p.relative_to(raw_dir).parts) >= 4)


def _state_lines(path):
    """Use the same bounded, owned, no-alias snapshot in planning and apply."""
    before = ingest_proposal.snapshot(config.WORKSPACE, path)
    return (before["text"] if before else "").splitlines()


def manifest_name_seen(manifest_path, rel):
    for line in _state_lines(manifest_path):
        fields = line.split("\t")
        if fields and fields[-1] == rel:
            return True
    return False


def manifest_hash_seen(manifest_path, h):
    for line in _state_lines(manifest_path):
        fields = line.split("\t")
        if len(fields) >= 2 and fields[0] == h:
            return True
    return False


def manifest_append(manifest_path, h, rel):
    before = ingest_proposal.snapshot(config.WORKSPACE, manifest_path)
    text = before["text"] if before else ""
    ingest_proposal.replace(config.WORKSPACE, manifest_path, text + f"{h}\t{rel}\n", before)


def fail_attempts_of(fail_path, rel):
    for line in _state_lines(fail_path):
        fields = line.split("\t")
        if len(fields) >= 2 and fields[1] == rel:
            try:
                return int(fields[0])
            except ValueError:
                return 0
    return 0


def _fail_rewrite(fail_path, rel, new_line):
    before = ingest_proposal.snapshot(config.WORKSPACE, fail_path)
    lines = []
    for line in (before["text"] if before else "").splitlines():
        fields = line.split("\t")
        if len(fields) >= 2 and fields[1] == rel:
            continue
        lines.append(line)
    if new_line is not None:
        lines.append(new_line)
    ingest_proposal.replace(config.WORKSPACE, fail_path, ("\n".join(lines) + "\n") if lines else "", before)


def fail_bump(fail_path, rel):
    count = fail_attempts_of(fail_path, rel) + 1
    _fail_rewrite(fail_path, rel, f"{count}\t{rel}")


def fail_clear(fail_path, rel):
    if ingest_proposal.snapshot(config.WORKSPACE, fail_path) is not None:
        _fail_rewrite(fail_path, rel, None)


def safe_wiki_pages(root, wiki_dir):
    try:
        safe_context_path(root, wiki_dir)
    except (OSError, ValueError):
        return
    for p in sorted(wiki_dir.rglob("*.md"), key=str):
        try:
            safe_context_path(root, p)
            yield p, read_context_text(p)
        except (OSError, ValueError, UnicodeError):
            continue


def wiki_has_link(wiki_dir, needle):
    return any(needle in text for _path, text in safe_wiki_pages(config.WORKSPACE, wiki_dir))


def run(dry_run=False, run_agent_fn=None):
    """Core routine. `run_agent_fn` is injectable (default ra.run_agent) so
    --self-test can simulate agent outcomes without a real provider call or
    spending any budget."""
    run_agent_fn = run_agent_fn or ra.run_agent
    # The workspace is the trust boundary; RAW itself must not become a
    # trusted root by resolving an attacker-controlled directory symlink.
    # Validate before ensure_current_week_raw_folder or any log/state write.
    try:
        brain = safe_context_path(config.WORKSPACE, config.BRAIN)
        raw = safe_context_path(config.WORKSPACE, config.RAW)
        raw.relative_to(brain)
        safe_context_path(config.WORKSPACE, config.LOG_DIR)
        # State must be preflighted before dry-run discovery or any log/folder
        # write. Missing files are empty; aliases, invalid text, pipes and input
        # floods are rejected by the same snapshot reader used for updates.
        for state in (raw / ".ingested.log", raw / ".failed.log"):
            ingest_proposal.snapshot(config.WORKSPACE, state)
    except (OSError, ValueError, UnicodeError) as exc:
        print(f"daily_ingest: unsafe configured path or ingest state ({type(exc).__name__})", file=sys.stderr)
        return 1
    if dry_run:
        # Planning is strictly read-only, including absent state and duplicate content.
        manifest = raw / ".ingested.log"
        pending = []
        for clip in find_candidate_clips(raw, config.WORKSPACE):
            relative = clip.relative_to(raw).as_posix()
            if not clip.name.startswith(("_", ".")) and not manifest_name_seen(manifest, relative):
                digest = hash_clip(clip, config.WORKSPACE)
                if not manifest_hash_seen(manifest, digest):
                    pending.append(relative)
        print(f"DRY RUN: {len(pending)} proposed clip(s)")
        for relative in pending:
            print(relative)
        return 0
    log_dir = config.LOG_DIR
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "daily_ingest.log"

    def log(msg):
        with safe_log.open_log(log_path, "a") as f:
            f.write(f"[{_ts()}] {msg}\n")

    log(f"daily_ingest start (scanning: {config.RAW})")

    iso_year, iso_week, _unused = date.today().isocalendar()
    year, week = f"{iso_year:04d}", f"{iso_week:02d}"
    today = date.today().isoformat()
    weekly_note = f"weekly_logs/{year}/{year}-W{week}.md"

    lock_dir = config.brain_writer_lock()
    lock_max_age = (int(os.environ.get("MAX_SECONDS", ra.MAX_SECONDS)) + 30) * MAX_CLIPS_PER_RUN + 300
    with config.acquire_lock(lock_dir, max_age=lock_max_age) as held:
        if not held:
            log(f"another daily_ingest holds {lock_dir} — skipping")
            return 0

        try:
            ingest_proposal.pending(config.WORKSPACE)
            recovery.pending_modes(config.WORKSPACE)
        except (ValueError, OSError) as exc:
            log(f"BLOCKED: {exc}")
            return 1
        config.ensure_current_week_raw_folder()

        if not config.RAW.is_dir():
            log(f"no raw dir at {config.RAW} — nothing to ingest; exiting")
            return 0

        deep_count = count_deep_files(config.RAW)
        if deep_count > 0:
            log(f"WARN: {deep_count} .md file(s) nested deeper than raw/YYYY/Wnn label/ — skipped (flatten to two levels to ingest)")

        manifest = config.RAW / ".ingested.log"
        failmf = config.RAW / ".failed.log"
        for state in (manifest, failmf):
            try:
                ingest_proposal.snapshot(config.WORKSPACE, state)
            except (OSError, ValueError, UnicodeError) as exc:
                log(f"unsafe ingest state ({type(exc).__name__})")
                return 1

        new_list = []
        for f in find_candidate_clips(config.RAW):
            rel = f.relative_to(config.RAW).as_posix()
            base = f.name
            if base.startswith("_") or base.startswith("."):
                continue
            if manifest_name_seen(manifest, rel):
                continue
            try:
                h = hash_clip(f, config.WORKSPACE)
            except (OSError, ValueError) as exc:
                log(f"skip unsafe raw clip {rel}: {exc}")
                continue
            if manifest_hash_seen(manifest, h):
                log(f"skip (duplicate content of an already-ingested clip): {rel} [{h[:12]}]")
                manifest_append(manifest, h, rel)
                continue
            new_list.append(rel)

        total_new = len(new_list)
        if total_new == 0:
            log(f"no new clips in {config.RAW}")
            return 0
        log(f"new clips ({total_new}): {' '.join(new_list)}")

        if dry_run:
            print(f"── DRY RUN — would ingest {total_new} clip(s) from {config.RAW}, one agent call each ──")
            for rel in new_list:
                print(rel)
            print(f"── weekly note: {weekly_note} ──")
            print(f"── per-clip flags: --allowedTools Read,Write,Edit,Glob,Grep --disallowedTools Bash,... "
                  f"--permission-mode acceptEdits --max-budget-usd {ra.MAX_BUDGET} (watchdog {ra.MAX_SECONDS}s) ──")
            log("dry run — no agent call")
            return 0

        # Lock raw/ notes read-only while agent calls run (restored below,
        # always, even on an exception mid-loop).
        candidates = find_candidate_clips(config.RAW)
        with protected_sources(candidates, config.RAW, journal_root=config.WORKSPACE):
            total_ingested = 0
            consecutive_bad = 0
            attempted = 0
            wall_hit = False

            for rel in new_list:
                if wall_hit:
                    break
                if attempted >= MAX_CLIPS_PER_RUN:
                    log(f"PER-RUN CLIP CAP reached (MAX_CLIPS_PER_RUN={MAX_CLIPS_PER_RUN}) — stopping; remaining clips retry next run")
                    break
                fc = fail_attempts_of(failmf, rel)
                if fc >= 3:
                    log(f"QUARANTINED ({fc} failed attempts): {rel} — fix or remove the clip, then delete its line from raw/.failed.log")
                    continue
                attempted += 1
                src_link = f"raw/{rel.removesuffix('.md')}"
                clip = config.RAW / rel
                try:
                    source_hash = hash_clip(clip, config.WORKSPACE)
                    clip_text = read_context_text(clip)
                    proposal_prompt = ingest_proposal.prompt(rel, source_hash, clip_text)
                    with tempfile.TemporaryDirectory(prefix="agentic-proposal-") as temporary:
                        output = Path(temporary) / "proposal.json"
                        output.touch(mode=0o600)
                        log(f"requesting readonly proposal: {rel}")
                        rc = run_agent_fn(proposal_prompt, log=str(log_path), brain=str(config.BRAIN), proposal_output=str(output))
                        if rc != 0:
                            raise ValueError(f"proposal provider exited {rc}")
                        if hash_clip(clip, config.WORKSPACE) != source_hash:
                            raise ValueError("source changed after proposal")
                        ingest_proposal.apply(config.WORKSPACE, rel, source_hash, read_context_text(output))
                    # Completion is recorded only after all required writes verified.
                    total_ingested += 1
                    log(f"OK: {rel}")
                    consecutive_bad = 0
                    fail_clear(failmf, rel)
                except (OSError, ValueError, UnicodeError) as exc:
                    # Never copy model output into diagnostics.
                    log(f"FAILED: proposal or required output validation ({type(exc).__name__}); NOT recorded: {rel}")
                    consecutive_bad += 1
                    fail_bump(failmf, rel)
                    try:
                        ingest_proposal.pending(config.WORKSPACE)
                    except (OSError, ValueError):
                        log("BLOCKED: incomplete transaction retained for deliberate recovery")
                        return 1

                if consecutive_bad >= 2:
                    log(f"QUOTA/BUDGET WALL suspected after {attempted} clips — stopping this run; remaining clips retry next run")
                    wall_hit = True
                    break

            pending = total_new - total_ingested
            log(f"daily_ingest done — ingested {total_ingested}/{total_new} clip(s); {pending} still pending")
            return 0


def self_test():
    import shutil

    failures = []

    def check(label, cond, detail=""):
        if not cond:
            failures.append(f"{label}: {detail}")
            print(f"FAIL: {label}: {detail}", file=sys.stderr)

    ws = Path(tempfile.mkdtemp(prefix="agentic-light-daily-ingest-test."))
    try:
        (ws / "brain" / "wiki").mkdir(parents=True)
        (ws / "brain" / "weekly_logs").mkdir(parents=True)
        raw_week = ws / "brain" / "raw" / "2026" / "W01 Jan 5-9"
        raw_week.mkdir(parents=True)

        # JSON-producing fakes exercise the real deterministic writer below.
        syscfg = ws / "System_Config"
        syscfg.mkdir(exist_ok=True)

        import config as _cfg  # same cached module object as the top-level import
        orig = (_cfg.WORKSPACE, _cfg.BRAIN, _cfg.RAW, _cfg.LOG_DIR)
        _cfg.WORKSPACE = ws
        _cfg.BRAIN = ws / "brain"
        _cfg.RAW = raw_week.parent.parent
        _cfg.LOG_DIR = ws / "System_Config" / "logs"

        clip_a = raw_week / "clip-a.md"
        clip_a.write_text("Clip A content.", encoding="utf-8")
        clip_b = raw_week / "clip-b.md"
        clip_b.write_text("Clip B content.", encoding="utf-8")
        deep_dir = raw_week / "nested"
        deep_dir.mkdir()
        (deep_dir / "too-deep.md").write_text("x", encoding="utf-8")

        calls = []

        def fake_agent_ok(prompt, log=None, brain=None, proposal_output=None):
            calls.append(prompt)
            import json
            import re
            source_hash = re.search(r'"source_sha256":"([a-f0-9]{64})"', prompt).group(1)
            relative = json.loads(prompt.split("Source filename is data: ", 1)[1].split("\nBEGIN", 1)[0])
            value = {"version": 1, "source_sha256": source_hash, "page": {
                "slug": Path(relative).stem, "title": "Clip entity", "summary": "A sourced summary.", "facts": ["A sourced fact."]}}
            Path(proposal_output).write_text(json.dumps(value), encoding="utf-8")
            return 0

        def fake_agent_noop(prompt, log=None, brain=None, proposal_output=None):
            calls.append(prompt)
            return 0  # exit 0 without a valid proposal

        def fake_agent_fail(prompt, log=None, brain=None, proposal_output=None):
            calls.append(prompt)
            return 1

        # Dry run: lists both candidates, no agent calls, no writes.
        rc = run(dry_run=True, run_agent_fn=fake_agent_ok)
        check("dry-run returns 0", rc == 0, rc)
        check("dry-run makes no agent calls", len(calls) == 0, len(calls))

        # Real run with a successful proposal: all required outputs verified.
        if os.name != "nt":
            clip_a.chmod(0o400)
        rc = run(dry_run=False, run_agent_fn=fake_agent_ok)
        check("real run returns 0", rc == 0, rc)
        check("both clips triggered an agent call", len(calls) == 2, len(calls))
        if os.name != "nt":
            check("read-only source original mode restored", stat.S_IMODE(clip_a.stat().st_mode) == 0o400)
        manifest = _cfg.RAW / ".ingested.log"
        check("manifest has 2 entries", len(manifest.read_text(encoding="utf-8").splitlines()) == 2)

        check("required index output exists", (ws / "brain/wiki/index.md").is_file())
        check("required transaction completed", '"state": "complete"' in (ws / "System_Config/logs/ingest-transaction.json").read_text(encoding="utf-8"))

        # Re-run: nothing new (name-seen dedup), no additional agent calls.
        calls.clear()
        rc = run(dry_run=False, run_agent_fn=fake_agent_ok)
        check("idempotent re-run returns 0", rc == 0, rc)
        check("idempotent re-run makes no agent calls", len(calls) == 0, len(calls))

        # Duplicate-content clip: same bytes as clip_a under a new name -> hash-dedup skip.
        clip_c = raw_week / "clip-c.md"
        clip_c.write_text("Clip A content.", encoding="utf-8")
        calls.clear()
        rc = run(dry_run=False, run_agent_fn=fake_agent_ok)
        check("duplicate-content clip triggers no agent call", len(calls) == 0, len(calls))
        check("duplicate-content clip recorded in manifest", manifest_name_seen(manifest, "2026/W01 Jan 5-9/clip-c.md"))

        # Failure path: quarantine after 3 attempts, wall after 2 consecutive.
        raw_week2 = _cfg.RAW / "2026" / "W02 Jan 12-16"
        raw_week2.mkdir(parents=True)
        bad1 = raw_week2 / "bad1.md"
        bad1.write_text("bad1", encoding="utf-8")
        bad2 = raw_week2 / "bad2.md"
        bad2.write_text("bad2", encoding="utf-8")
        calls.clear()
        rc = run(dry_run=False, run_agent_fn=fake_agent_fail)
        check("failure run returns 0 (never raises)", rc == 0, rc)
        check("wall stops after 2 consecutive failures", len(calls) == 2, len(calls))
        check("bad1 recorded one failed attempt", fail_attempts_of(_cfg.RAW / ".failed.log", "2026/W02 Jan 12-16/bad1.md") == 1)

        calls.clear()
        rc = run(dry_run=False, run_agent_fn=fake_agent_fail)
        rc = run(dry_run=False, run_agent_fn=fake_agent_fail)
        fc = fail_attempts_of(_cfg.RAW / ".failed.log", "2026/W02 Jan 12-16/bad1.md")
        check("bad1 attempts accumulate across runs", fc >= 3, fc)

        # NO-OP path: exit 0 but no wikilink written -> counted as a failure, not ingested.
        raw_week3 = _cfg.RAW / "2026" / "W03 Jan 19-23"
        raw_week3.mkdir(parents=True)
        noop_clip = raw_week3 / "noop.md"
        noop_clip.write_text("noop", encoding="utf-8")
        calls.clear()
        rc = run(dry_run=False, run_agent_fn=fake_agent_noop)
        check("no-op clip not recorded as ingested",
              not manifest_name_seen(manifest, "2026/W03 Jan 19-23/noop.md"))

        # Deep-nesting warning: too-deep.md never gets scanned as a candidate.
        check("nested-too-deep file excluded from candidates",
              all("too-deep" not in c.name for c in find_candidate_clips(_cfg.RAW)))
    finally:
        _cfg.WORKSPACE, _cfg.BRAIN, _cfg.RAW, _cfg.LOG_DIR = orig
        from test_support import rmtree_force
        try:
            rmtree_force(ws)
        except OSError:
            pass

    if failures:
        print("daily_ingest: self-test FAILED:", file=sys.stderr)
        for f in failures:
            print(f"  {f}", file=sys.stderr)
        return 1
    print("self-test OK")
    return 0


def main():
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("-h", "--help", action="store_true")
    args = parser.parse_args()

    if args.help:
        print(f"Usage: {Path(sys.argv[0]).name} [--dry-run]", file=sys.stderr)
        print(f"       {Path(sys.argv[0]).name} --self-test", file=sys.stderr)
        return 0

    if args.self_test:
        return self_test()

    # Mirrors config.sh's automatic `source`-time side effects (resolve then
    # warn-only validate), which ran unconditionally for every script that
    # sourced config.sh — daily_ingest genuinely does need a provider
    # (run_agent_fn below), so this also gives an early, explicit signal if
    # none is configured, rather than discovering it mid-loop on the first
    # clip. Kept out of run() so --self-test's direct, in-process calls
    # (which inject their own fake run_agent_fn and never need a real
    # provider) don't trigger it repeatedly.
    config.resolve_agent_provider()
    if not config.validate_config():
        print("config.py: configuration warnings above — some scripts may misbehave", file=sys.stderr)

    dry_run = args.dry_run or os.environ.get("DRY_RUN", "0") == "1"
    return run(dry_run=dry_run)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
