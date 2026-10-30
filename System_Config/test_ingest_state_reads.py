#!/usr/bin/env python3
"""Ingest planning and application reject unsafe state before persistent writes."""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import config
import daily_ingest
from context_validate import MAX_CONTEXT_BYTES

ROOT = Path(__file__).resolve().parent.parent


class IngestStateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.raw = self.root / "brain/raw"
        self.week = self.raw / "2026/W01"
        self.week.mkdir(parents=True)
        (self.week / "clip.md").write_text("ordinary source", encoding="utf-8")

    def invoke(self, dry_run):
        with mock.patch.multiple(config, WORKSPACE=self.root, BRAIN=self.root / "brain", RAW=self.raw,
                                 LOG_DIR=self.root / "System_Config/logs"), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return daily_ingest.run(dry_run=dry_run, run_agent_fn=lambda *args, **kwargs: self.fail("provider called"))

    def tree(self):
        # lstat never follows the deliberately unsafe fixture entries.
        return {str(path.relative_to(self.root)): (path.lstat().st_mode, path.lstat().st_ino,
                path.lstat().st_size, path.lstat().st_mtime_ns) for path in self.root.rglob("*")}

    def test_genuine_missing_state_is_empty_without_writes(self):
        before = self.tree()
        self.assertEqual(self.invoke(True), 0)
        self.assertEqual(before, self.tree())
        with mock.patch.object(config, "WORKSPACE", self.root):
            self.assertFalse(daily_ingest.manifest_name_seen(self.raw / ".ingested.log", "2026/W01/clip.md"))
            self.assertEqual(daily_ingest.fail_attempts_of(self.raw / ".failed.log", "2026/W01/clip.md"), 0)

    @unittest.skipUnless(os.name == "posix", "POSIX safe log contract")
    def test_log_aliases_refused_before_ingest_writes(self):
        logs = self.root / "System_Config/logs"
        logs.mkdir(parents=True)
        log = logs / "daily_ingest.log"
        source = self.root / "unrelated-log.txt"
        source.write_bytes(b"human original\n")
        source.chmod(0o640)
        for kind in ("symlink", "hardlink", "fifo"):
            with self.subTest(kind=kind):
                if kind == "symlink":
                    log.symlink_to(source)
                elif kind == "hardlink":
                    os.link(source, log)
                else:
                    os.mkfifo(log)
                try:
                    before = self.tree()
                    self.assertEqual(self.invoke(True), 0)
                    self.assertEqual(before, self.tree())
                    with self.assertRaises((OSError, ValueError)):
                        self.invoke(False)
                    self.assertEqual(before, self.tree())
                    self.assertEqual(source.read_bytes(), b"human original\n")
                    self.assertEqual(source.stat().st_mode & 0o777, 0o640)
                finally:
                    log.unlink()

    def test_alias_and_oversized_state_refused_in_both_modes_without_changes(self):
        for name in (".ingested.log", ".failed.log"):
            for kind in ("symlink", "hardlink", "oversize", "fifo", "invalid_utf8"):
                if kind == "fifo" and not hasattr(os, "mkfifo"):
                    continue
                with self.subTest(state=name, kind=kind):
                    path = self.raw / name
                    outside = self.root / "untrusted-state.txt"
                    outside.write_text("fixture manifest\n", encoding="utf-8")
                    if kind == "symlink":
                        path.symlink_to(outside)
                    elif kind == "hardlink":
                        os.link(outside, path)
                    elif kind == "oversize":
                        path.write_bytes(b"x" * (MAX_CONTEXT_BYTES + 1))
                    elif kind == "fifo":
                        os.mkfifo(path)
                    else:
                        path.write_bytes(b"\xff")
                    try:
                        before = self.tree()
                        for dry_run in (True, False):
                            self.assertEqual(self.invoke(dry_run), 1)
                            self.assertEqual(before, self.tree())
                    finally:
                        path.unlink()
                        outside.unlink()

    def test_direct_helpers_refuse_aliases_and_preserve_existing_state(self):
        manifest = self.raw / ".ingested.log"
        failures = self.raw / ".failed.log"
        source = self.root / "other-state.txt"
        source.write_text("1\t2026/W01/clip.md\n", encoding="utf-8")
        manifest.symlink_to(source)
        failures.symlink_to(source)
        before = self.tree()
        with mock.patch.object(config, "WORKSPACE", self.root):
            for helper, args in ((daily_ingest.manifest_name_seen, (manifest, "2026/W01/clip.md")),
                                 (daily_ingest.manifest_hash_seen, (manifest, "fixture")),
                                 (daily_ingest.fail_attempts_of, (failures, "2026/W01/clip.md")),
                                 (daily_ingest.fail_clear, (failures, "2026/W01/clip.md"))):
                with self.assertRaises(ValueError):
                    helper(*args)
        self.assertEqual(before, self.tree())

    def test_failure_updates_use_checked_bounded_state(self):
        state = self.raw / ".failed.log"
        with mock.patch.object(config, "WORKSPACE", self.root):
            daily_ingest.fail_bump(state, "2026/W01/clip.md")
            daily_ingest.fail_bump(state, "2026/W01/clip.md")
            self.assertEqual(daily_ingest.fail_attempts_of(state, "2026/W01/clip.md"), 2)
            daily_ingest.fail_clear(state, "2026/W01/clip.md")
            self.assertEqual(state.read_text(encoding="utf-8"), "")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    unittest.main()
