#!/usr/bin/env python3
"""Suggest or apply conservative cross-links for a human context record."""
import argparse
import hashlib
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import config
from context_catalog import documents
from context_validate import parse_frontmatter, read_context_text, safe_context_path

STOP = {"about", "after", "again", "being", "could", "from", "have", "into", "that", "the", "this", "with", "when"}


def tokens(text):
    return {word for word in re.findall(r"[a-z0-9][a-z0-9-]{2,}", text.lower()) if word not in STOP}


def candidates(root, source):
    source_meta, source_body = parse_frontmatter(source)
    source_text = f"{source_meta.get('title', '')} {source_body}"
    source_tokens = tokens(source_text)
    result = []
    for item in documents(root):
        if str(root / item["path"]) == str(source):
            continue
        if item["path"].startswith("brain/records/sessions/curation-"):
            continue
        target_text = f"{item['title']} {item['excerpt']}"
        overlap = source_tokens & tokens(target_text)
        title_overlap = tokens(item["title"]) & source_tokens
        confidence = "high" if len(title_overlap) >= 1 and len(overlap) >= 2 else "medium" if len(overlap) >= 1 else "low"
        result.append({"id": item["id"], "path": item["path"], "title": item["title"], "confidence": confidence, "overlap": sorted(overlap)})
    return sorted(result, key=lambda item: ({"high": 0, "medium": 1, "low": 2}[item["confidence"]], -len(item["overlap"]), item["id"]))


def session_record(root, source, accepted, rejected):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    digest = hashlib.sha1(str(source).encode()).hexdigest()[:8]
    path = safe_context_path(root, root / "brain" / "records" / "sessions" / f"curation-{stamp}-{digest}.md")
    rel = str(source.relative_to(root))
    lines = [
        "---", f"id: curation-{stamp.lower()}-{digest}", "type: session", "title: Context curation", "status: active", "scope: session",
        f"created: {stamp[:10]}", f"updated: {stamp[:10]}", "author: ai", f"source: [{rel}]", "---", "## Task", f"Curate links for {rel}.",
        "## Outcome", f"Accepted: {', '.join(item['id'] for item in accepted) or 'none'}.", "## Changed", "Applied validated high-confidence links only.",
        "## Unresolved", f"Rejected or review-needed: {', '.join(item['id'] for item in rejected) or 'none'}.", "",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    _replace_text(path, "\n".join(lines), 0o600)


def _replace_text(path, text, mode):
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".curate-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def apply_links(source, accepted):
    text = read_context_text(source)
    new_links = [f"- [[{item['id']}]]" for item in accepted if f"[[{item['id']}]]" not in text]
    if not new_links:
        return False
    suffix = "\n## Related Context\n" + "\n".join(new_links) + "\n"
    mode = source.stat().st_mode & 0o777
    _replace_text(source, text.rstrip() + suffix, mode)
    return True


def apply_held(root, source):
    """Internal operation; caller must own the non-reentrant brain writer lock."""
    found = candidates(root, source)
    accepted = [item for item in found if item["confidence"] == "high"]
    rejected = [item for item in found if item["confidence"] != "high"]
    changed = apply_links(source, accepted)
    session_record(root, source, accepted, rejected)
    print(f"context_curate: applied={len(accepted)} changed={'yes' if changed else 'no'} review={len(rejected)}")
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path)
    parser.add_argument("--root", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--suggest", action="store_true")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--review", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        source = safe_context_path(root, args.path)
        relative = source.relative_to(root)
        if (source.suffix != ".md" or len(relative.parts) < 3
                or relative.parts[:2] not in (("brain", "records"), ("brain", "wiki"), ("brain", "weekly_logs"))):
            raise ValueError("curation requires a brain record, wiki page or weekly log")
        # Validate the audit destination before any source edit as well.
        safe_context_path(root, root / "brain" / "records" / "sessions")
        read_context_text(source)
    except (OSError, ValueError, UnicodeError) as exc:
        print(f"context_curate: unsafe source or session path: {exc}", file=sys.stderr)
        return 1
    found = candidates(root, source)
    if args.suggest or args.review:
        for item in found:
            print(f"{item['confidence']}\t{item['id']}\t{item['title']}\t{','.join(item['overlap'])}")
        return 0
    lock = safe_context_path(root, root / "System_Config/logs/brain-writer.lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with config.acquire_lock(lock) as held:
        if not held:
            print("context_curate: brain writer busy; no changes", file=sys.stderr)
            return 1
        return apply_held(root, source)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
