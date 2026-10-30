#!/usr/bin/env python3
"""Isolated regressions for context path, input and ingestion boundaries."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path
from datetime import date

import context_packet
import context_validate
import config
import daily_ingest


class ContextSecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "root"
        (self.root / "brain/wiki").mkdir(parents=True)
        (self.root / "brain/records/learnings").mkdir(parents=True)
        (self.root / "System_Config/context_profiles").mkdir(parents=True)
        (self.root / "brain/wiki/target.md").write_text(
            "---\nid: deployment\ntitle: Deployment Pipeline\n---\ndeployment pipeline", encoding="utf-8")
        self.source = self.root / "brain/records/learnings/source.md"
        self.source.write_text("deployment pipeline", encoding="utf-8")
        self.secret = self.base / "secret.md"
        self.secret.write_text("SECRET_TOKEN deployment pipeline", encoding="utf-8")

    def curate(self, path):
        return subprocess.run(
            [sys.executable, str(Path(__file__).with_name("context_curate.py")),
             "--root", str(self.root), str(path), "--apply"],
            capture_output=True, encoding="utf-8", timeout=3)

    def packet(self, profile="agentic-light", explicit=False):
        return context_packet.build_packet(self.root, profile, explicit, "", 5, 120, 12000)

    def write_profile(self, **values):
        (self.root / "System_Config/context_profiles/test.json").write_text(
            json.dumps({"context_root": "brain", **values}), encoding="utf-8")

    def test_standalone_curation_obeys_public_writer_lock(self):
        lock = self.root / "System_Config/logs/brain-writer.lock"
        lock.parent.mkdir(parents=True)
        before = self.source.read_bytes()
        with config.acquire_lock(lock) as held:
            self.assertTrue(held)
            result = self.curate(self.source)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("writer busy", result.stderr)
            self.assertEqual(self.source.read_bytes(), before)
            self.assertFalse((self.root / "brain/records/sessions").exists())
        self.assertEqual(self.curate(self.source).returncode, 0)

    def test_outside_source_refused_before_write(self):
        before = self.secret.read_bytes()
        self.assertNotEqual(self.curate(self.secret).returncode, 0)
        self.assertEqual(self.secret.read_bytes(), before)

    def test_validator_refuses_outside_and_symlink_inputs_without_disclosure(self):
        alias = self.root / "brain/wiki/alias.md"
        alias.symlink_to(self.secret)
        record_alias = self.root / "brain/records/learnings/alias.md"
        record_alias.symlink_to(self.secret)
        for path in (alias, self.secret, self.root / "brain/records"):
            result = subprocess.run(
                [sys.executable, str(Path(__file__).with_name("context_validate.py")),
                 "validate", str(path), "--root", str(self.root), "--json"],
                capture_output=True, encoding="utf-8", timeout=3)
            self.assertEqual(result.returncode, 1)
            self.assertNotIn("SECRET_TOKEN", result.stdout + result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertFalse(json.loads(result.stdout)["valid"])

    @unittest.skipUnless(hasattr(os, "symlink"), "symlinks unavailable")
    def test_symlink_source_and_session_directory_refused_before_write(self):
        self.source.unlink()
        self.source.symlink_to(self.secret)
        self.assertNotEqual(self.curate(self.source).returncode, 0)
        self.assertNotIn(b"[[deployment]]", self.secret.read_bytes())
        self.source.unlink()
        self.source.write_text("deployment pipeline", encoding="utf-8")
        (self.root / "brain/records/sessions").symlink_to(self.base, target_is_directory=True)
        self.assertNotEqual(self.curate(self.source).returncode, 0)
        self.assertEqual(self.source.read_text(encoding="utf-8"), "deployment pipeline")

    def test_raw_source_is_immutable(self):
        raw = self.root / "brain/raw/source.md"
        raw.parent.mkdir()
        raw.write_text("deployment pipeline", encoding="utf-8")
        self.assertNotEqual(self.curate(raw).returncode, 0)
        self.assertEqual(raw.read_text(encoding="utf-8"), "deployment pipeline")

    def test_successful_curation_and_audit(self):
        self.assertEqual(self.curate(self.source).returncode, 0)
        self.assertIn(b"[[deployment]]", self.source.read_bytes())
        self.assertEqual(len(list((self.root / "brain/records/sessions").glob("curation-*.md"))), 1)

    def test_profile_path_escapes_refused(self):
        for values in ({"context_root": str(self.base)}, {"include_paths": [str(self.secret)]},
                       {"include_paths": ["../secret.md"]}, {"include_paths": "secret.md"}):
            self.write_profile(**values)
            with self.assertRaises(RuntimeError):
                self.packet("test", True)
        with self.assertRaises(RuntimeError):
            self.packet("../../secret", True)

    @unittest.skipUnless(hasattr(os, "symlink"), "symlinks unavailable")
    def test_packet_does_not_follow_secret_symlinks(self):
        (self.root / "brain/wiki/secret.md").symlink_to(self.secret)
        (self.root / "brain/weekly_logs").symlink_to(self.base, target_is_directory=True)
        self.assertNotIn(b"SECRET_TOKEN", self.packet())
        self.write_profile(include_paths=["brain/wiki/secret.md"])
        with self.assertRaises(RuntimeError):
            self.packet("test", True)

    def test_hardlinked_and_oversized_sources_refused(self):
        alias = self.root / "brain/wiki/alias.md"
        os.link(self.secret, alias)
        self.assertNotIn(b"SECRET_TOKEN", self.packet())
        self.source.write_bytes(b"x" * (context_validate.MAX_CONTEXT_BYTES + 1))
        self.assertNotEqual(self.curate(self.source).returncode, 0)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "named pipes unavailable")
    def test_named_pipe_does_not_block_curation_or_packet(self):
        self.source.unlink()
        os.mkfifo(self.source)
        self.assertNotEqual(self.curate(self.source).returncode, 0)
        os.mkfifo(self.root / "ROADMAP.md")
        # Packet also runs as a child so a regression times out cleanly.
        result = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("context_packet.py")), "--root", str(self.root)],
            capture_output=True, timeout=3)
        self.assertEqual(result.returncode, 0)

    @unittest.skipUnless(hasattr(os, "symlink"), "symlinks unavailable")
    def test_ingest_rejects_symlink_and_hardlink_clips(self):
        week = self.root / "brain/raw/2026/W01"
        week.mkdir(parents=True)
        (week / "symlink.md").symlink_to(self.secret)
        os.link(self.secret, week / "hardlink.md")
        good = week / "safe.md"
        good.write_text("safe clip", encoding="utf-8")
        self.assertEqual(daily_ingest.find_candidate_clips(self.root / "brain/raw", self.root), [good])

    @unittest.skipUnless(hasattr(os, "symlink"), "symlinks unavailable")
    def test_ingest_rejects_redirected_raw_root_before_any_writes(self):
        outside = self.base / "outside"
        (outside / "2026/W01").mkdir(parents=True)
        secret = outside / "2026/W01/secret.md"
        secret.write_text("private source", encoding="utf-8")
        before_mode = secret.stat().st_mode
        raw = self.root / "brain/raw"
        raw.symlink_to(outside, target_is_directory=True)
        before = sorted(str(path.relative_to(outside)) for path in outside.rglob("*"))
        self.assertEqual(daily_ingest.find_candidate_clips(raw, self.root), [])
        with mock.patch.multiple(config, WORKSPACE=self.root, BRAIN=self.root / "brain", RAW=raw,
                                 LOG_DIR=self.root / "System_Config/logs"):
            with mock.patch.object(config, "ensure_current_week_raw_folder") as ensure:
                self.assertEqual(daily_ingest.run(run_agent_fn=lambda *args, **kwargs: self.fail("agent launched")), 1)
                ensure.assert_not_called()
        self.assertEqual(before, sorted(str(path.relative_to(outside)) for path in outside.rglob("*")))
        self.assertEqual(secret.read_text(encoding="utf-8"), "private source")
        self.assertEqual(secret.stat().st_mode, before_mode)
        self.assertFalse((self.root / "System_Config/logs").exists())

    @unittest.skipUnless(hasattr(os, "symlink"), "symlinks unavailable")
    def test_ingest_rejects_redirected_brain_ancestor(self):
        outside = self.base / "outside"
        (outside / "raw/2026/W01").mkdir(parents=True)
        (outside / "raw/2026/W01/private.md").write_text("private", encoding="utf-8")
        alias = self.root / "redirected-brain"
        alias.symlink_to(outside, target_is_directory=True)
        self.assertEqual(daily_ingest.find_candidate_clips(alias / "raw", self.root), [])

    def test_ingest_refuses_state_and_wiki_aliases(self):
        raw = self.root / "brain/raw"
        raw.mkdir()
        (raw / ".ingested.log").symlink_to(self.secret)
        (self.root / "brain/wiki/alias.md").symlink_to(self.secret)
        before = self.secret.read_bytes()
        with mock.patch.multiple(config, WORKSPACE=self.root, BRAIN=self.root / "brain", RAW=raw,
                                 LOG_DIR=self.root / "System_Config/logs"):
            self.assertFalse(daily_ingest.wiki_has_link(self.root / "brain/wiki", "SECRET_TOKEN"))
            self.assertEqual(daily_ingest.run(run_agent_fn=lambda *a, **kw: self.fail("agent launched")), 1)
        self.assertEqual(self.secret.read_bytes(), before)

    @unittest.skipUnless(hasattr(os, "fchmod"), "descriptor chmod unavailable")
    def test_source_modes_preserve_readonly_and_reject_replacement(self):
        original = self.source
        original.chmod(0o400)
        with daily_ingest.protected_sources([original], self.root):
            self.assertEqual(original.stat().st_mode & 0o777, 0o400)
        self.assertEqual(original.stat().st_mode & 0o777, 0o400)
        original.chmod(0o640)
        with daily_ingest.protected_sources([original], self.root):
            self.assertEqual(original.stat().st_mode & 0o777, 0o440)
            original.rename(original.with_suffix(".moved"))
            original.write_text("replacement", encoding="utf-8")
            original.chmod(0o600)
        self.assertEqual(original.stat().st_mode & 0o777, 0o600)

    @unittest.skipUnless(hasattr(os, "fchmod"), "descriptor chmod unavailable")
    def test_source_preflight_rejects_alias_before_chmod(self):
        self.source.chmod(0o640)
        alias = self.root / "brain/wiki/alias.md"
        alias.symlink_to(self.secret)
        with self.assertRaises(ValueError):
            with daily_ingest.protected_sources([self.source, alias], self.root):
                self.fail("unsafe sources entered")
        self.assertEqual(self.source.stat().st_mode & 0o777, 0o640)

    @unittest.skipUnless(hasattr(os, "fchmod"), "descriptor chmod unavailable")
    def test_source_partial_chmod_failure_rolls_back(self):
        self.source.chmod(0o640)
        second = self.root / "brain/wiki/second.md"
        second.write_text("second", encoding="utf-8")
        chmod = os.fchmod
        calls = []
        def injected(fd, mode):
            calls.append(mode)
            if len(calls) == 2:
                raise OSError("injected chmod failure")
            return chmod(fd, mode)
        with mock.patch.object(os, "fchmod", side_effect=injected):
            with self.assertRaises(OSError):
                with daily_ingest.protected_sources([self.source, second], self.root):
                    self.fail("failed source protection entered")
        self.assertEqual(self.source.stat().st_mode & 0o777, 0o640)
        self.assertEqual(len(calls), 3)

    @unittest.skipUnless(hasattr(os, "fchmod"), "descriptor chmod unavailable")
    def test_source_rollback_attempts_all_files_after_failure(self):
        second = self.root / "brain/wiki/second.md"
        second.write_text("second", encoding="utf-8")
        self.source.chmod(0o640)
        second.chmod(0o600)
        chmod = os.fchmod
        calls = []
        def injected(fd, mode):
            calls.append(mode)
            if len(calls) == 3:
                raise OSError("injected rollback failure")
            return chmod(fd, mode)
        try:
            with mock.patch.object(os, "fchmod", side_effect=injected):
                with self.assertRaises(OSError):
                    with daily_ingest.protected_sources([self.source, second], self.root):
                        pass
            self.assertEqual(second.stat().st_mode & 0o777, 0o600)
            self.assertEqual(len(calls), 4)
        finally:
            self.source.chmod(0o640)

    def test_portable_source_protection_preserves_mode_and_replacement(self):
        original_mode = self.source.stat().st_mode & 0o777
        with mock.patch.object(daily_ingest, "has_descriptor_chmod", return_value=False):
            with daily_ingest.protected_sources([self.source], self.root):
                pass
            self.assertEqual(self.source.stat().st_mode & 0o777, original_mode)
            with daily_ingest.protected_sources([self.source], self.root):
                self.source.rename(self.source.with_suffix(".moved"))
                self.source.write_text("replacement", encoding="utf-8")
                replacement_mode = self.source.stat().st_mode & 0o777
            self.assertEqual(self.source.stat().st_mode & 0o777, replacement_mode)

    def test_raw_hash_preserves_sha256_and_bounds_inputs(self):
        import hashlib
        for data in (b"", b"\x00\xffraw bytes\r\n", b"x" * daily_ingest.MAX_CLIP_BYTES):
            self.source.write_bytes(data)
            self.assertEqual(daily_ingest.hash_clip(self.source, self.root), hashlib.sha256(data).hexdigest())
        self.source.write_bytes(b"x" * (daily_ingest.MAX_CLIP_BYTES + 1))
        before = self.source.stat()
        with self.assertRaises(ValueError):
            daily_ingest.hash_clip(self.source, self.root)
        after = self.source.stat()
        self.assertEqual((before.st_mode, before.st_size, before.st_mtime_ns),
                         (after.st_mode, after.st_size, after.st_mtime_ns))

    def test_oversized_raw_clip_never_launches_agent(self):
        raw = self.root / "brain/raw"
        clip = raw / "2026/W01/large.md"
        clip.parent.mkdir(parents=True)
        clip.write_bytes(b"x" * (daily_ingest.MAX_CLIP_BYTES + 1))
        before = clip.stat()
        with mock.patch.multiple(config, WORKSPACE=self.root, BRAIN=self.root / "brain", RAW=raw,
                                 LOG_DIR=self.root / "System_Config/logs"):
            self.assertEqual(daily_ingest.run(run_agent_fn=lambda *a, **kw: self.fail("agent launched")), 0)
        after = clip.stat()
        self.assertEqual((before.st_mode, before.st_size, before.st_mtime_ns),
                         (after.st_mode, after.st_size, after.st_mtime_ns))
        self.assertFalse((raw / ".ingested.log").exists())

    @unittest.skipUnless(hasattr(os, "mkfifo"), "named pipes unavailable")
    def test_raw_hash_refuses_aliases_and_pipes_without_blocking(self):
        alias = self.root / "brain/wiki/alias.md"
        alias.symlink_to(self.secret)
        fifo = self.root / "brain/wiki/pipe.md"
        os.mkfifo(fifo)
        before = self.secret.stat()
        script = ("import sys; from pathlib import Path; import daily_ingest; "
                  "daily_ingest.hash_clip(Path(sys.argv[1]), Path(sys.argv[2]))")
        for path in (alias, fifo):
            result = subprocess.run([sys.executable, "-c", script, str(path), str(self.root)],
                                    cwd=str(Path(__file__).parent), capture_output=True, timeout=3)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn(b"SECRET_TOKEN", result.stdout + result.stderr)
        after = self.secret.stat()
        self.assertEqual((before.st_mode, before.st_size, before.st_mtime_ns),
                         (after.st_mode, after.st_size, after.st_mtime_ns))

    def test_raw_hash_rechecked_after_successful_agent(self):
        raw = self.root / "brain/raw"
        clip = raw / "2026/W01/source.md"
        clip.parent.mkdir(parents=True)
        clip.write_text("source", encoding="utf-8")
        original_hash = daily_ingest.hash_clip
        calls = []
        def checked(path, root):
            calls.append(path)
            if len(calls) == 2:
                raise ValueError("source became unsafe during agent")
            return original_hash(path, root)
        with mock.patch.multiple(config, WORKSPACE=self.root, BRAIN=self.root / "brain", RAW=raw,
                                 LOG_DIR=self.root / "System_Config/logs"):
            with mock.patch.object(daily_ingest, "hash_clip", side_effect=checked):
                self.assertEqual(daily_ingest.run(run_agent_fn=lambda *a, **kw: 0), 0)
        self.assertEqual(len(calls), 2)
        self.assertFalse((raw / ".ingested.log").exists())
        self.assertIn("source.md", (raw / ".failed.log").read_text(encoding="utf-8"))

    def test_incomplete_provider_cleanup_retains_sources_and_writer_lock(self):
        raw = self.root / "brain/raw"
        week = raw / "2026/W01"
        week.mkdir(parents=True)
        clips = [week / "first.md", week / "second.md"]
        for clip in clips:
            clip.write_text("safe fixture " + clip.name, encoding="utf-8")
            clip.chmod(0o640)
        def incomplete(*args, **kwargs):
            config.mark_process_cleanup_failed("synthetic unconfirmed group")
            raise config.CleanupIncomplete("synthetic unconfirmed group")
        try:
            with mock.patch.object(config, "_PROCESS_CLEANUP_FAILURE", None):
                with mock.patch.multiple(config, WORKSPACE=self.root, BRAIN=self.root / "brain", RAW=raw,
                                         LOG_DIR=self.root / "System_Config/logs"):
                    agent = mock.Mock(side_effect=incomplete)
                    with self.assertRaises(config.CleanupIncomplete):
                        daily_ingest.run(run_agent_fn=agent)
                    self.assertEqual(agent.call_count, 1)
                    self.assertTrue(config.brain_writer_lock().is_dir())
                    for clip in clips:
                        self.assertEqual(clip.stat().st_mode & 0o222, 0)
                    with self.assertRaises(config.CleanupIncomplete):
                        daily_ingest.run(run_agent_fn=agent)
                    self.assertEqual(agent.call_count, 1)
                    # A fresh process also sees the surviving lock and skips.
                    with mock.patch.object(config, "_PROCESS_CLEANUP_FAILURE", None):
                        with config.acquire_lock(config.brain_writer_lock()) as held:
                            self.assertFalse(held)
        finally:
            for clip in clips:
                clip.chmod(0o640)

    def test_old_lock_never_reclaimed_while_owner_active(self):
        lock = self.root / "writer.lock"
        with config.acquire_lock(lock) as first:
            self.assertTrue(first)
            os.utime(lock, (1, 1))
            with config.acquire_lock(lock, max_age=0) as second:
                self.assertFalse(second)
            self.assertTrue(lock.is_dir())
        self.assertFalse(lock.exists())

    def test_all_weekly_writers_respect_one_cross_process_lock(self):
        scripts = self.root / "System_Config"
        for name in ("config.py", "monday_init.py", "friday_process.py", "log_session.py",
                    "daily_ingest.py", "run_agent.py", "diagnostic_redaction.py", "safe_log.py", "context_validate.py", "ingest_proposal.py", "recovery.py"):
            shutil.copyfile(Path(__file__).with_name(name), scripts / name)
        tag = date.today().strftime("%G-W%V")
        note = self.root / "brain/weekly_logs" / tag[:4] / f"{tag}.md"
        note.parent.mkdir(parents=True)
        note.write_text("# Fixture\n\n## Agent Sessions\n\n---\n", encoding="utf-8")
        before = note.read_bytes()
        logs = scripts / "logs"
        logs.mkdir()
        commands = (["monday_init.py"], ["friday_process.py", tag], ["daily_ingest.py"],
                    ["log_session.py", "--note", str(note), "--provider", "test", "--role", "qa",
                     "--status", "0", "--reason", "exit"])
        with config.acquire_lock(logs / "brain-writer.lock"):
            for command in commands:
                result = subprocess.run([sys.executable, str(scripts / command[0]), *command[1:]],
                                        capture_output=True, encoding="utf-8", timeout=5)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(note.read_bytes(), before)
                self.assertFalse((self.root / "brain/raw").exists())
        master = self.root / "brain/weekly_logs" / (tag[:4] + " Master Note.md")
        master.write_text("| Week | Sprint | Q | Label | Summary |\n| [[" + tag + "]] | 1 | Q1 | Fixture | pending |\n<!-- WEEKLY-INDEX-INSERT -->\n", encoding="utf-8")
        # Once the holder exits, logging and close-out can both retain edits.
        for command in (commands[-1], commands[1]):
            result = subprocess.run([sys.executable, str(scripts / command[0]), *command[1:]],
                                    capture_output=True, encoding="utf-8", timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("test / qa", note.read_text(encoding="utf-8"))
        self.assertIn("Friday close-out", note.read_text(encoding="utf-8"))

    def test_replaced_lock_not_released_by_previous_owner(self):
        lock = self.root / "writer.lock"
        moved = self.root / "old.lock"
        with config.acquire_lock(lock):
            lock.rename(moved)
            lock.mkdir()
        self.assertTrue(lock.is_dir())


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    unittest.main()
