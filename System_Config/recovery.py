#!/usr/bin/env python3
"""Read-only recovery evidence and durable raw-source permission records.

The CLI never kills processes, restores data/modes, removes locks or clears a
journal. Quiescence and a deliberate manual recovery remain operator decisions.
"""
import argparse
import hashlib
import json
import os
import stat
import sys
from pathlib import Path

import ingest_proposal
from context_validate import MAX_CONTEXT_BYTES, read_context_text, safe_context_path

VERSION = 1
MODE_JOURNAL = "System_Config/logs/ingest-source-modes.json"


def identity(path):
    info = path.lstat()
    return {"device": info.st_dev, "inode": info.st_ino, "owner": info.st_uid,
            "mode": stat.S_IMODE(info.st_mode), "mtime_ns": info.st_mtime_ns}


def _load(root, relative):
    path = safe_context_path(root, root / relative)
    if not path.exists():
        return path, None
    return path, json.loads(read_context_text(path))


def pending_modes(root):
    root = Path(root).resolve()
    path, record = _load(root, MODE_JOURNAL)
    if record is not None and (record.get("version") != VERSION or record.get("state") != "restored"):
        raise ValueError("retained source permission journal requires deliberate recovery")
    return path


def prepare_modes(root, paths):
    """Caller owns brain lock. Persist exact original evidence before chmod."""
    root = Path(root).resolve()
    path = pending_modes(root)
    entries = []
    for source in paths:
        source = safe_context_path(root, source)
        source.relative_to(root / "brain/raw")
        before = identity(source)
        text = read_context_text(source)
        if identity(source) != before:
            raise ValueError("source changed while recording permission evidence")
        entries.append({"path": source.relative_to(root).as_posix(), "identity": before,
                        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()})
    record = {"version": VERSION, "state": "protected", "sources": entries}
    text = json.dumps(record, sort_keys=True)
    if len(text.encode("utf-8")) > MAX_CONTEXT_BYTES:
        raise ValueError("source permission inventory exceeds recovery bound")
    ingest_proposal.replace(root, path, text, ingest_proposal.snapshot(root, path))
    return record



def chmod_source(path, mode, device, inode):
    """Change the verified source inode, refusing final symlink substitutions."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags)
    try:
        current = os.fstat(descriptor)
        if not stat.S_ISREG(current.st_mode) or current.st_nlink != 1 or (current.st_dev, current.st_ino) != (device, inode):
            raise ValueError("source changed before permission update")
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, mode)
        else:
            raise ValueError("verified source permission updates require POSIX fchmod")
    finally:
        os.close(descriptor)

def finish_modes(root, record):
    """Mark restored only if every original identity, content and mode matches."""
    root = Path(root).resolve()
    path, stored = _load(root, MODE_JOURNAL)
    if stored != record:
        raise ValueError("source permission journal changed")
    for entry in record["sources"]:
        source = safe_context_path(root, root / entry["path"])
        current = identity(source)
        before = entry["identity"]
        if any(current[key] != before[key] for key in ("device", "inode", "owner", "mode")):
            raise ValueError("source identity or mode requires manual review")
        if hashlib.sha256(read_context_text(source).encode("utf-8")).hexdigest() != entry["sha256"]:
            raise ValueError("source bytes require manual review")
    complete = {**record, "state": "restored"}
    ingest_proposal.replace(root, path, json.dumps(complete, sort_keys=True), ingest_proposal.snapshot(root, path))


def _file_evidence(root, relative):
    path = safe_context_path(root, root / relative)
    if not path.exists():
        return {"path": relative, "present": False}
    before = identity(path)
    sha = hashlib.sha256(read_context_text(path).encode("utf-8")).hexdigest()
    if identity(path) != before:
        raise ValueError("recovery input changed during inspection")
    return {"path": relative, "present": True, "identity": before, "sha256": sha}


def inspect(root):
    root = Path(root).resolve()
    evidence = {"version": VERSION, "root": str(root), "read_only": True,
                "process_quiescence": "not established by this inspector", "locks": []}
    logdir = safe_context_path(root, root / "System_Config/logs")
    pipeline_logs = safe_context_path(root, root / "pipeline/logs")
    locks = [logdir / "brain-writer.lock"] + sorted(pipeline_logs.glob(".run.*.lock"))
    for path in locks:
        path = safe_context_path(root, path)
        if path.exists():
            before = identity(path)
            if not stat.S_ISDIR(path.lstat().st_mode) or identity(path) != before:
                raise ValueError("unsafe or changing recovery lock")
            evidence["locks"].append({"path": path.relative_to(root).as_posix(), "identity": before})
    for relative, key in (("System_Config/logs/ingest-transaction.json", "ingest_transaction"),
                          ("System_Config/logs/friday-transaction.json", "friday_transaction")):
        journal_path, journal = _load(root, relative)
        if journal is not None:
            rows = []
            for entry in journal["files"]:
                row = _file_evidence(root, entry["path"])
                row["expected_sha256"] = entry["expected_sha256"]
                row["original_sha256"] = ingest_proposal.digest(entry["original"]["text"]) if entry["original"] else None
                row["matches_expected"] = row.get("sha256") == row["expected_sha256"]
                row["matches_original"] = row.get("sha256") == row["original_sha256"]
                rows.append(row)
            evidence[key] = {"path": journal_path.relative_to(root).as_posix(),
                                              "state": journal["state"], "source_sha256": journal["source_sha256"], "files": rows}
    path, modes = _load(root, MODE_JOURNAL)
    if modes is not None:
        rows = []
        for entry in modes["sources"]:
            row = _file_evidence(root, entry["path"])
            row["original_identity"] = entry["identity"]
            row["original_sha256"] = entry["sha256"]
            rows.append(row)
        evidence["source_permissions"] = {"path": path.relative_to(root).as_posix(), "state": modes["state"], "sources": rows}
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--json", action="store_true", help="emit machine-readable evidence")
    args = parser.parse_args()
    try:
        result = inspect(args.root)
    except (OSError, ValueError, KeyError, TypeError, UnicodeError) as exc:
        print("recovery: refused unsafe or incomplete evidence (" + type(exc).__name__ + ")", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
