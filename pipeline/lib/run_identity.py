#!/usr/bin/env python3
"""Bind checks and interactive approval to one exact local repository state.

Receipts are cooperative accident protection, not authenticated authorization
against a same-user process able to rewrite the harness and the receipt.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import stat
import re
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent.parent
MAX_IDENTITY_ENTRIES = 100000
MAX_IDENTITY_DEPTH = 128
MAX_IDENTITY_BYTES = 1024 * 1024 * 1024
MAX_IDENTITY_FILE_BYTES = 64 * 1024 * 1024


def _read(path, limit):
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > limit:
        raise ValueError("unsafe or oversized identity input")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as handle:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1 or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise ValueError("identity input changed during open")
        data = handle.read(limit + 1)
        after = os.fstat(handle.fileno())
        current = path.lstat()
        if len(data) > limit or (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns) != (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns) or (opened.st_size, opened.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError("identity input changed while reading")
    return data


def check_git_environment():
    allowed = {"GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_AUTHOR_DATE", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "GIT_COMMITTER_DATE"}
    for name, value in os.environ.items():
        if not name.startswith("GIT_") or name in allowed:
            continue
        if name == "GIT_PAGER" and value in ("", "cat"):
            continue
        if name == "GIT_CONFIG_GLOBAL" and value == os.devnull:
            continue
        if name == "GIT_CONFIG_NOSYSTEM" and value == "1":
            continue
        raise ValueError("ambient Git configuration/location override refused: " + name)


def _git(target, *arguments):
    check_git_environment()
    git = shutil.which("git")
    if git is None:
        raise ValueError("git is required")
    result = subprocess.run([git, "--no-pager", "-c", "core.hooksPath=" + os.devnull, "-c", "core.fsmonitor=false", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false",
                             "-C", str(target), *arguments], capture_output=True, check=True)
    return result.stdout


def clean(target):
    return not _git(target, "status", "--porcelain=v1", "--untracked-files=all").strip()


def preflight(target):
    """Git filters are executable input, including clean filters during add."""
    actual = Path(_git(target, "rev-parse", "--show-toplevel").decode("utf-8").strip()).resolve()
    if actual != Path(target).resolve():
        raise ValueError("Git worktree redirects outside requested target")
    paths = _git(target, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
    git = shutil.which("git")
    attributes = subprocess.run([git, "--no-pager", "-c", "core.hooksPath=" + os.devnull, "-c", "core.fsmonitor=false", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false",
                                 "-C", str(target), "check-attr", "--stdin", "-z", "filter"],
                                input=paths, capture_output=True, check=True).stdout.split(b"\0")
    if any(value not in (b"unspecified", b"unset") for value in attributes[2::3]):
        raise ValueError("executable git filters require independent review; pipeline refused")


def policy_digest(root):
    root = Path(root)
    paths = [root / "pipeline" / "gate-config.json", root / "System_Config" / "gate-config.schema.json",
             root / "System_Config" / "diagnostic_redaction.py",
             root / "System_Config" / "safe_log.py",
             root / "pipeline" / "run.py"]
    paths += sorted((root / "pipeline" / "lib").glob("*.py"))
    digest = hashlib.sha256()
    for path in paths:
        digest.update(path.relative_to(root).as_posix().encode("utf-8") + b"\0")
        digest.update(_read(path, 4 * 1024 * 1024) if path.exists() or path.is_symlink() else b"<absent>")
    return digest.hexdigest()


def files_digest(target):
    """Finite sorted inventory, including ignored outputs and empty directories."""
    target = Path(target)
    digest = hashlib.sha256()
    total = count = 0
    digest.update(b"finite-files-v2\0")

    def visit(parent, depth):
        nonlocal total, count
        if depth > MAX_IDENTITY_DEPTH:
            raise ValueError("target identity directory depth exceeds limits")
        children = []
        with os.scandir(parent) as entries:
            for entry in entries:
                count += 1
                if count > MAX_IDENTITY_ENTRIES:
                    raise ValueError("target identity entry inventory exceeds limits")
                before = entry.stat(follow_symlinks=False)
                if entry.name == ".git" and stat.S_ISDIR(before.st_mode):
                    continue
                # Collection is bounded before sorting; unexpected trees cannot
                # force os.walk/list(scandir) to materialize an unlimited directory.
                children.append((entry.name, before))
        for name, before in sorted(children, key=lambda item: item[0]):
            path = parent / name
            mode = before.st_mode
            kind = "directory" if stat.S_ISDIR(mode) else "symlink" if stat.S_ISLNK(mode) else "file"
            header = {"path": path.relative_to(target).as_posix(), "mode": mode, "kind": kind}
            digest.update(json.dumps(header, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\0")
            if stat.S_ISDIR(mode):
                visit(path, depth + 1)
                continue
            if not (stat.S_ISLNK(mode) or stat.S_ISREG(mode)):
                raise ValueError("nonregular target file refused")
            total += before.st_size
            if total > MAX_IDENTITY_BYTES:
                raise ValueError("target identity byte inventory exceeds limits")
            if stat.S_ISLNK(mode):
                data = os.readlink(path).encode("utf-8")
            else:
                data = _read(path, MAX_IDENTITY_FILE_BYTES)
            digest.update(len(data).to_bytes(8, "big") + data)
    visit(target, 0)
    return digest.hexdigest()


def _config_entries(target, local=False):
    arguments = ["config"] + (["--local"] if local else []) + ["--null", "--list"]
    raw = _git(target, *arguments)
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("Git configuration exceeds publication limits")
    return [entry.decode("utf-8").partition("\n")[::2] for entry in raw.split(b"\0") if entry]


def _https_destination(value):
    if len(value) > 512 or any(ord(char) < 33 or ord(char) > 126 for char in value):
        raise ValueError("origin must be a static HTTPS GitHub URL without credentials or controls")
    parsed = urlsplit(value)
    host = parsed.hostname or ""
    if (parsed.scheme != "https" or parsed.netloc.lower() != host or parsed.query or parsed.fragment
            or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?", host)
            or ".." in host):
        raise ValueError("origin must be a static HTTPS GitHub URL without credentials or indirection")
    parts = parsed.path.removesuffix(".git").split("/")
    if len(parts) != 3 or parts[0] or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", item) or item in (".", "..") for item in parts[1:]):
        raise ValueError("origin must identify exactly one host/owner/repository")
    return {"host": host, "owner": parts[1], "repo": parts[2]}


def publication_destination(target):
    """Local configuration only; never resolve, fetch, push or guess a remote."""
    effective = _config_entries(target)
    for key, _value in effective:
        key = key.lower()
        if (key == "include.path" or key.startswith("includeif.")
                or key.startswith("url.") and key.endswith((".insteadof", ".pushinsteadof"))):
            raise ValueError("Git include/URL rewriting requires manual publication review")
    local = _config_entries(target, local=True)
    values = lambda entries, key: [value for name, value in entries if name.lower() == key]
    fetch = values(local, "remote.origin.url")
    push = values(local, "remote.origin.pushurl")
    if (len(fetch) != 1 or len(push) > 1
            or fetch != values(effective, "remote.origin.url")
            or push != values(effective, "remote.origin.pushurl")):
        raise ValueError("publication requires one local origin URL and at most one local push URL")
    destination = _https_destination(fetch[0])
    if push and _https_destination(push[0]) != destination:
        raise ValueError("origin fetch and push destinations differ; manual publication required")
    return {**destination, "fetch_url": fetch[0], "push_url": push[0] if push else None}


def publication_plan(target):
    branch = _git(target, "symbolic-ref", "--short", "HEAD").decode("utf-8").strip()
    _git(target, "check-ref-format", "refs/heads/" + branch)
    if len(branch.encode("utf-8")) > 255 or any(ord(char) < 33 for char in branch):
        raise ValueError("base branch exceeds publication limits")
    return {"version": 1, "origin": publication_destination(target), "base_branch": branch,
            "base_sha": _git(target, "rev-parse", "HEAD").decode("ascii").strip()}


def capture(target, base, root=ROOT, publication=None):
    target = Path(target).resolve()
    preflight(target)
    if not clean(target):
        raise ValueError("target index/worktree is dirty")
    if (not isinstance(publication, dict) or publication.get("version") != 1 or publication.get("base_sha") != base
            or publication_destination(target) != publication.get("origin")
            or _git(target, "rev-parse", "refs/heads/" + publication["base_branch"]).decode("ascii").strip() != base):
        raise ValueError("publication destination or original base changed; restart checks and approval")
    diff = _git(target, "diff", "--no-ext-diff", "--no-textconv", "--binary", base, "HEAD")
    return {"version": 2, "target": str(target), "base": base, "publication": publication,
            "head": _git(target, "rev-parse", "HEAD").decode("ascii").strip(),
            "tree": _git(target, "rev-parse", "HEAD^{tree}").decode("ascii").strip(),
            "branch": _git(target, "symbolic-ref", "--short", "HEAD").decode("utf-8").strip(),
            "diff_sha256": hashlib.sha256(diff).hexdigest(),
            "files_sha256": files_digest(target), "policy_sha256": policy_digest(root),
            "git_config_sha256": hashlib.sha256(_git(target, "config", "--local", "--null", "--list")).hexdigest()}


def verify(identity, root=ROOT):
    if capture(identity["target"], identity["base"], root, identity.get("publication")) != identity:
        raise ValueError("tested repository or gate policy changed; checks and fresh approval required")


def approved_receipt(identity, outcomes):
    if not isinstance(outcomes, list) or any(not isinstance(item, dict) or item.get("outcome") not in ("pass", "missing")
            or not isinstance(item.get("required"), bool) or (item["required"] and item["outcome"] != "pass")
            or item.get("exit") != (0 if item["outcome"] == "pass" else 77) for item in outcomes):
        raise ValueError("approval cannot contain failed or missing required checks")
    return {"identity": identity, "outcomes": outcomes, "approved": True,
            "approval": "interactive-human-gate", "approval_sha256": hashlib.sha256(
                json.dumps({"identity": identity, "outcomes": outcomes}, sort_keys=True).encode("utf-8")).hexdigest()}


def verify_receipt(path, target, root=ROOT):
    receipt = json.loads(_read(Path(path), 1024 * 1024).decode("utf-8"))
    if receipt.get("approved") is not True or receipt != approved_receipt(receipt["identity"], receipt["outcomes"]):
        raise ValueError("invalid approval receipt")
    if Path(target).resolve() != Path(receipt["identity"]["target"]):
        raise ValueError("approval receipt target mismatch")
    verify(receipt["identity"], root)
    return receipt


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit("Import run_identity; standalone approval is unsupported")
