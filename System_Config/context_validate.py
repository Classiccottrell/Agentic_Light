#!/usr/bin/env python3
"""Validate typed Markdown context records without third-party dependencies."""
import argparse
import json
import os
import re
import stat
import sys
from pathlib import Path

TYPES = {
    "project": ["Summary", "Goals", "Status", "Links"],
    "decision": ["Decision", "Alternatives", "Rationale", "Consequences"],
    "learning": ["Situation", "Insight", "Evidence", "Reuse When"],
    "reference": ["Summary", "Source Details", "Notes"],
    "session": ["Task", "Outcome", "Changed", "Unresolved"],
}
REQUIRED = {"id", "type", "title", "status", "scope", "created", "updated", "author", "source"}
LINK_RE = re.compile(r"\[\[([^]|#]+)(?:#[^]|]+)?(?:\|[^]]+)?\]\]")
MAX_CONTEXT_BYTES = 2 * 1024 * 1024


def safe_context_path(root, path):
    """Reject escapes and symlink components before touching context data."""
    root = root.resolve()
    path = Path(os.path.abspath(path))
    # macOS exposes /var as an alias of /private/var. Find the caller's
    # spelling of the root before checking components below that boundary.
    lexical_root = next((parent for parent in (path, *path.parents) if parent.resolve() == root), None)
    if lexical_root is None:
        raise ValueError("context path escapes workspace")
    relative = path.relative_to(lexical_root)
    current = lexical_root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("symlink context path refused")
    return root / relative


def read_context_text(path):
    """Read bounded regular context files without blocking on named pipes."""
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise ValueError("non-regular or hardlinked context file refused")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as handle:
        opened = os.fstat(handle.fileno())
        if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                or (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino)):
            raise ValueError("context file changed during open")
        raw = handle.read(MAX_CONTEXT_BYTES + 1)
    if len(raw) > MAX_CONTEXT_BYTES:
        raise ValueError("context file exceeds input limit")
    return raw.decode("utf-8")


def parse_value(raw):
    raw = raw.strip()
    if not raw:
        return ""
    if raw.startswith("[") and raw.endswith("]"):
        inner = raw[1:-1].strip()
        return [] if not inner else [part.strip().strip("'\"") for part in inner.split(",")]
    return raw.strip("'\"")


def parse_frontmatter(path):
    text = read_context_text(path)
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---", 4)
    if end < 0:
        return {}, text
    data = {}
    current = None
    for line in text[4:end].splitlines():
        if line.startswith("  - ") and current:
            data.setdefault(current, []).append(parse_value(line[4:]))
            continue
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        data[key] = parse_value(value)
        current = key if not value.strip() else None
    return data, text[end + 4 :]


def body_sections(body):
    return set(re.findall(r"^##\s+(.+?)\s*$", body, re.MULTILINE))


def record_paths(root):
    directory = safe_context_path(root, root / "brain" / "records")
    return sorted(directory.rglob("*.md"))


def known_targets(root):
    targets = set()
    for path in record_paths(root):
        try:
            path = safe_context_path(root, path)
            meta, _ = parse_frontmatter(path)
        except (OSError, ValueError, UnicodeError):
            continue
        if meta.get("id"):
            targets.add(str(meta["id"]))
        targets.add(path.stem)
    for name in ("wiki", "weekly_logs"):
        try:
            directory = safe_context_path(root, root / "brain" / name)
        except (OSError, ValueError):
            continue
        for path in directory.rglob("*.md"):
            try:
                safe_context_path(root, path)
            except (OSError, ValueError):
                continue
            targets.add(path.stem)
    return targets


def validate_file(path, root, targets=None):
    findings = []
    try:
        path = safe_context_path(root, path)
        meta, body = parse_frontmatter(path)
    except (OSError, ValueError, UnicodeError) as exc:
        return [f"{path}: unsafe or unreadable context: {exc}"]
    missing = sorted(REQUIRED - set(meta))
    if missing:
        findings.append(f"{path}: missing frontmatter: {', '.join(missing)}")
        return findings
    kind = str(meta["type"])
    if kind not in TYPES:
        findings.append(f"{path}: unsupported type: {kind}")
    if not meta.get("source"):
        findings.append(f"{path}: source must contain at least one provenance path")
    for section in TYPES.get(kind, []):
        if section not in body_sections(body):
            findings.append(f"{path}: missing section: {section}")
    targets = targets or known_targets(root)
    for target in LINK_RE.findall(body):
        if target.strip() not in targets:
            findings.append(f"{path}: broken wikilink: [[{target.strip()}]]")
    return findings


def validate(root, path):
    try:
        path = safe_context_path(root, path)
        paths = record_paths(root) if path.is_dir() else [path]
        targets = known_targets(root)
    except (OSError, ValueError, UnicodeError) as exc:
        return [f"{path}: unsafe or unreadable context: {exc}"]
    findings = []
    ids = {}
    for record in paths:
        try:
            record = safe_context_path(root, record)
            meta, _ = parse_frontmatter(record)
        except (OSError, ValueError, UnicodeError) as exc:
            findings.append(f"{record}: unsafe or unreadable context: {exc}")
            continue
        ident = meta.get("id")
        if ident:
            if ident in ids:
                findings.append(f"duplicate id {ident}: {ids[ident]} and {record}")
            ids[ident] = record
    for record in paths:
        findings.extend(validate_file(record, root, targets))
    return findings


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("validate")
    check.add_argument("path", type=Path)
    check.add_argument("--root", type=Path, default=None)
    check.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.command == "validate":
        root = (args.root or Path(__file__).resolve().parent.parent).resolve()
        findings = validate(root, args.path)
        if args.json:
            print(json.dumps({"valid": not findings, "findings": findings}, indent=2))
        else:
            for finding in findings:
                print(finding, file=sys.stderr)
        return 1 if findings else 0
    return 2


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
