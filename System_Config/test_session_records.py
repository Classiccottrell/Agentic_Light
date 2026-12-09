#!/usr/bin/env python3
"""Filesystem regressions for typed session-record publication."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import log_session


class SessionRecordFiles(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.log = self.root / "pipeline/logs/run.log"
        self.log.parent.mkdir(parents=True)
        self.log.write_text("synthetic log\n", encoding="utf-8")
        self.path = self.root / "brain/records/sessions/session-fixture.md"
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("LOG_SESSION_RECORDS_DIR", None)

    def write(self, task="synthetic task", log=None):
        return log_session.write_session_record("codex", "coder", "0", "exit", task,
                                                "target", "fixture", "fixture-branch",
                                                str(log or self.log), self.root)

    def test_idempotent_closed_private_record(self):
        self.assertEqual(self.write(), "session-fixture")
        before = self.path.read_bytes()
        inode = self.path.stat().st_ino
        self.assertEqual(self.write(), "session-fixture")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.path.stat().st_ino, inode)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.path.stat().st_nlink, 1)
        self.assertEqual(list(self.path.parent.glob(".session-record-*")), [])

    def test_parent_alias_preserves_outside_directory(self):
        outside = self.root / "outside"
        outside.mkdir()
        self.path.parent.parent.mkdir(parents=True)
        self.path.parent.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.write()
        self.assertEqual(list(outside.iterdir()), [])

    def test_existing_alias_special_or_oversized_record_is_refused(self):
        self.path.parent.mkdir(parents=True)
        human = self.root / "human.md"
        human.write_bytes(b"human draft\n")
        for kind in ("symlink", "hardlink", "fifo", "oversize"):
            with self.subTest(kind=kind):
                if kind == "symlink":
                    self.path.symlink_to(human)
                elif kind == "hardlink":
                    os.link(human, self.path)
                elif kind == "fifo":
                    if not hasattr(os, "mkfifo"):
                        continue
                    os.mkfifo(self.path)
                else:
                    self.path.write_bytes(b"x" * (log_session.MAX_SESSION_RECORD_BYTES + 1))
                with self.assertRaises(ValueError):
                    self.write()
                self.assertEqual(human.read_bytes(), b"human draft\n")
                self.path.unlink()

    def test_oversized_metadata_and_aliased_provenance_precede_publication(self):
        with self.assertRaises(ValueError):
            self.write(task="x" * (log_session.MAX_SESSION_FIELD_BYTES + 1))
        alias = self.root / "alias.log"
        alias.symlink_to(self.log)
        with self.assertRaises(ValueError):
            self.write(log=alias)
        self.assertFalse(self.path.parent.exists())

    def test_concurrent_human_draft_wins_without_overwrite(self):
        def create_draft(source, target):
            Path(target).write_bytes(b"concurrent human draft\n")
            raise FileExistsError()
        with mock.patch.object(log_session.os, "link", side_effect=create_draft):
            with self.assertRaises(ValueError):
                self.write()
        self.assertEqual(self.path.read_bytes(), b"concurrent human draft\n")
        self.assertEqual(list(self.path.parent.glob(".session-record-*")), [])


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    unittest.main()
