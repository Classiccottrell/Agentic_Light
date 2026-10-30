#!/usr/bin/env python3
"""test_support.py — tiny shared helper for the test_*.py suites (not a
test itself, no --self-test). Python port of the equivalent ad hoc bash
idiom (`rm -rf`, which never had this problem on POSIX)."""
import os
import shutil
from pathlib import Path
import stat


def rmtree_force(path):
    """shutil.rmtree, but recovers from read-only files/dirs. A real
    `git init`/`git commit` fixture leaves packed objects read-only on
    Windows (and occasionally on other platforms too); plain
    shutil.rmtree(path, ignore_errors=True) silently leaves those behind
    instead of raising. Every test fixture that creates a real git repo
    should clean it up with this, not a bare rmtree."""
    def onerror(func, target_path, exc_info):
        os.chmod(target_path, stat.S_IWRITE)
        func(target_path)
    shutil.rmtree(path, onerror=onerror)


def copy_current_source(source, destination):
    """Disposable current-source harness: never includes local credentials/data/logs."""
    import json
    import hashlib
    source, destination = Path(source), Path(destination)
    excluded = {".git", "node_modules", "__pycache__", "logs", ".DS_Store", "brain", ".aws", ".ssh", ".gnupg", ".npm", ".cache"}
    def ignored(directory, names):
        return [name for name in names if name in excluded or name in
                (".agentic-light.conf", ".notify.env", ".mcp.json", ".npmrc", ".netrc", ".pypirc")
                or name.startswith((".env", "id_rsa", "id_ed25519"))
                or name.endswith((".pem", ".key", ".p12", ".pfx", ".log", ".bak"))
                or (Path(directory) / name).is_symlink()]
    shutil.copytree(source, destination, ignore=ignored)
    for relative in ("brain/CLAUDE.md", "brain/weekly_logs/Weekly_Note_Template.md"):
        original = source / relative
        if original.is_file():
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(original, target)
    (destination / "pipeline/logs").mkdir(parents=True, exist_ok=True)
    hashes = {p.relative_to(destination).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
              for p in destination.rglob("*") if p.is_file()}
    (destination / "source-manifest.json").write_text(json.dumps(hashes, sort_keys=True), encoding="utf-8")
    return destination
