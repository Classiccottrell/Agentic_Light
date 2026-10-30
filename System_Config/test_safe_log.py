#!/usr/bin/env python3
"""Behavioral regressions for private, bounded, identity-checked log append."""
import os
import hashlib
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import safe_log

ROOT = Path(__file__).resolve().parent.parent


@unittest.skipUnless(os.name == "posix", "safe append requires POSIX descriptor checks")
class SafeLogTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.logs = self.root / "logs"
        self.logs.mkdir()
        self.path = self.logs / "run.log"
        self.sentinel = self.root / "private.txt"
        self.sentinel.write_bytes(b"unrelated private sentinel\n")
        self.sentinel.chmod(0o644)

    def sentinel_state(self):
        info = self.sentinel.stat()
        return self.sentinel.read_bytes(), stat.S_IMODE(info.st_mode)

    def test_plain_append_preserves_existing_bytes_and_secures_legacy_mode(self):
        self.path.write_bytes(b"before\n")
        self.path.chmod(0o644)
        with safe_log.open_log(self.path) as log:
            self.assertEqual(log.write(b"after\n"), 6)
            log.flush()
        self.assertEqual(self.path.read_bytes(), b"before\nafter\n")
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_new_log_is_private_under_permissive_umask(self):
        previous = os.umask(0)
        try:
            with safe_log.open_log(self.path, "a") as log:
                self.assertEqual(log.write("caf\u00e9\n"), 5)
                print("line", file=log, flush=True)
        finally:
            os.umask(previous)
        self.assertEqual(self.path.read_bytes(), "caf\u00e9\nline\n".encode("utf-8"))
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_aliases_are_refused_without_changing_sentinel(self):
        for kind in ("symlink", "hardlink"):
            with self.subTest(kind=kind):
                if kind == "symlink":
                    self.path.symlink_to(self.sentinel)
                else:
                    os.link(self.sentinel, self.path)
                try:
                    before = self.sentinel_state()
                    with self.assertRaises(safe_log.LogSafetyError):
                        safe_log.open_log(self.path)
                    self.assertEqual(self.sentinel_state(), before)
                finally:
                    self.path.unlink()

    def test_fifo_and_directory_are_refused_promptly(self):
        for kind in ("fifo", "directory"):
            with self.subTest(kind=kind):
                if kind == "fifo":
                    os.mkfifo(self.path)
                else:
                    self.path.mkdir()
                try:
                    before = self.sentinel_state()
                    with self.assertRaises(safe_log.LogSafetyError):
                        safe_log.open_log(self.path)
                    self.assertEqual(self.sentinel_state(), before)
                finally:
                    if kind == "fifo":
                        self.path.unlink()
                    else:
                        self.path.rmdir()

    def test_fifo_replacement_during_open_never_blocks(self):
        self.path.write_bytes(b"original")
        original_open = os.open

        def replace_at_open(path, flags, *args, **kwargs):
            if path == self.path.name:
                self.path.unlink()
                os.mkfifo(self.path)
            return original_open(path, flags, *args, **kwargs)

        with mock.patch.object(safe_log.os, "open", side_effect=replace_at_open):
            with self.assertRaises(safe_log.LogSafetyError):
                safe_log.open_log(self.path)
        self.assertEqual(self.sentinel.read_bytes(), b"unrelated private sentinel\n")

    def test_oversize_and_full_logs_refused_without_truncation_or_chmod(self):
        for size in (safe_log.MAX_LOG_BYTES, safe_log.MAX_LOG_BYTES + 1):
            with self.subTest(size=size):
                self.path.write_bytes(b"prefix")
                os.truncate(self.path, size)
                self.path.chmod(0o644)
                before = self.path.stat()
                with self.assertRaises(safe_log.LogSafetyError):
                    safe_log.open_log(self.path)
                after = self.path.stat()
                self.assertEqual((after.st_size, after.st_mode, after.st_mtime_ns),
                                 (before.st_size, before.st_mode, before.st_mtime_ns))

    def test_write_and_cumulative_limits_preserve_previous_content(self):
        self.path.write_bytes(b"prefix")
        os.truncate(self.path, safe_log.MAX_LOG_BYTES - 3)
        with safe_log.open_log(self.path) as log:
            with self.assertRaises(safe_log.LogSafetyError):
                log.write(b"x" * (safe_log.MAX_LOG_WRITE_BYTES + 1))
            self.assertEqual(self.path.stat().st_size, safe_log.MAX_LOG_BYTES - 3)
            self.assertEqual(log.write(b"end"), 3)
            with self.assertRaises(safe_log.LogSafetyError):
                log.write(b"!")
        self.assertEqual(self.path.stat().st_size, safe_log.MAX_LOG_BYTES)
        self.assertTrue(self.path.read_bytes().endswith(b"end"))

    def test_text_limit_counts_utf8_bytes(self):
        with safe_log.open_log(self.path, "a") as log:
            with self.assertRaises(safe_log.LogSafetyError):
                log.write("\u00e9" * (safe_log.MAX_LOG_WRITE_BYTES // 2 + 1))
        self.assertEqual(self.path.read_bytes(), b"")

    def test_path_swap_after_open_refuses_write_to_either_inode(self):
        with safe_log.open_log(self.path) as log:
            log.write(b"original")
            saved = self.logs / "saved.log"
            self.path.rename(saved)
            self.path.symlink_to(self.sentinel)
            before = self.sentinel_state()
            with self.assertRaises(safe_log.LogSafetyError):
                log.write(b"unsafe")
            self.assertEqual(saved.read_bytes(), b"original")
            self.assertEqual(self.sentinel_state(), before)

    def test_replacement_after_syscall_refused_before_chmod(self):
        self.path.write_bytes(b"original")
        original_open = os.open
        saved = self.logs / "saved.log"

        def replace_after_open(path, flags, *args, **kwargs):
            fd = original_open(path, flags, *args, **kwargs)
            if path == self.path.name:
                self.path.rename(saved)
                self.path.symlink_to(self.sentinel)
            return fd

        before = self.sentinel_state()
        with mock.patch.object(safe_log.os, "open", side_effect=replace_after_open):
            with self.assertRaises(safe_log.LogSafetyError):
                safe_log.open_log(self.path)
        self.assertEqual(self.sentinel_state(), before)
        self.assertEqual(saved.read_bytes(), b"original")

    def test_added_hardlink_after_open_refuses_write(self):
        with safe_log.open_log(self.path) as log:
            log.write(b"original")
            os.link(self.path, self.logs / "alias.log")
            with self.assertRaises(safe_log.LogSafetyError):
                log.write(b"unsafe")
        self.assertEqual(self.path.read_bytes(), b"original")

    def test_parent_replacement_after_open_refuses_write(self):
        with safe_log.open_log(self.path) as log:
            log.write(b"original")
            saved = self.root / "saved-logs"
            self.logs.rename(saved)
            self.logs.mkdir()
            self.path.write_bytes(b"replacement")
            with self.assertRaises(safe_log.LogSafetyError):
                log.write(b"unsafe")
        self.assertEqual((saved / "run.log").read_bytes(), b"original")
        self.assertEqual(self.path.read_bytes(), b"replacement")

    def test_initial_log_directory_symlink_refused_without_external_changes(self):
        self.logs.rmdir()
        outside = self.root / "outside"
        outside.mkdir()
        target = outside / self.path.name
        target.write_bytes(b"unrelated external log")
        target.chmod(0o644)
        self.logs.symlink_to(outside, target_is_directory=True)
        before = target.stat()
        with self.assertRaises(safe_log.LogSafetyError):
            with safe_log.open_log(self.path):
                pass
        self.assertEqual(target.read_bytes(), b"unrelated external log")
        self.assertEqual(target.stat().st_mode, before.st_mode)

    def test_initial_ancestor_alias_refused(self):
        self.path.write_bytes(b"original")
        alias = self.root / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(safe_log.LogSafetyError):
            with safe_log.open_log(alias / "logs/run.log"):
                pass
        self.assertEqual(self.path.read_bytes(), b"original")

    def test_parent_traversal_is_refused_before_creating_a_log(self):
        with self.assertRaises(safe_log.LogSafetyError):
            safe_log.open_log(self.logs / ".." / "run.log")
        self.assertFalse((self.root / "run.log").exists())

    @unittest.skipUnless(sys.platform == "darwin", "macOS system aliases only")
    def test_exact_macos_system_alias_keeps_private_append_usable(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as temporary:
            aliased = Path("/tmp") / Path(temporary).name / "run.log"
            with safe_log.open_log(aliased) as log:
                log.write(b"ordinary")
            self.assertEqual(aliased.read_bytes(), b"ordinary")
            self.assertEqual(stat.S_IMODE(aliased.stat().st_mode), 0o600)

    def test_permission_widening_after_open_refuses_write_and_flush(self):
        with safe_log.open_log(self.path) as log:
            log.write(b"original")
            self.path.chmod(0o644)
            with self.assertRaises(safe_log.LogSafetyError):
                log.write(b"unsafe")
            with self.assertRaises(safe_log.LogSafetyError):
                log.flush()
        self.assertEqual(self.path.read_bytes(), b"original")
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o644)

    def test_post_write_replacement_detected_without_touching_sentinel(self):
        original_write = os.write
        saved = self.logs / "saved.log"
        with safe_log.open_log(self.path) as log:
            def replace_after_write(fd, payload):
                count = original_write(fd, payload)
                self.path.rename(saved)
                self.path.symlink_to(self.sentinel)
                return count

            before = self.sentinel_state()
            with mock.patch.object(safe_log.os, "write", side_effect=replace_after_write):
                with self.assertRaises(safe_log.LogSafetyError):
                    log.write(b"checked append")
            self.assertEqual(self.sentinel_state(), before)
        self.assertEqual(saved.read_bytes(), b"checked append")

    def test_foreign_owner_is_refused_without_chmod(self):
        self.path.write_bytes(b"original")
        self.path.chmod(0o644)
        before = self.path.stat()
        with mock.patch.object(safe_log.os, "getuid", return_value=os.getuid() + 1):
            with self.assertRaises(safe_log.LogSafetyError):
                safe_log.open_log(self.path)
        self.assertEqual(self.path.read_bytes(), b"original")
        self.assertEqual(self.path.stat().st_mode, before.st_mode)

    def test_multiple_handles_share_cumulative_limit(self):
        self.path.write_bytes(b"prefix")
        os.truncate(self.path, safe_log.MAX_LOG_BYTES - 2)
        with safe_log.open_log(self.path) as first, safe_log.open_log(self.path) as second:
            first.write(b"a")
            second.write(b"b")
            with self.assertRaises(safe_log.LogSafetyError):
                first.write(b"c")
        self.assertEqual(self.path.stat().st_size, safe_log.MAX_LOG_BYTES)


class FridayLogTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        scripts = self.root / "System_Config"
        scripts.mkdir()
        for name in ("friday_process.py", "config.py", "ingest_proposal.py",
                     "context_validate.py", "safe_log.py"):
            shutil.copyfile(ROOT / "System_Config" / name, scripts / name)
        self.weekly = self.root / "brain/weekly_logs/2026"
        self.weekly.mkdir(parents=True)
        (self.weekly / "2026-W10.md").write_text(
            "# Week\n\n## Agent Sessions\n---\n", encoding="utf-8")
        (self.weekly.parent / "2026 Master Note.md").write_text(
            "| [[2026-W10]] | 5 | Q1 | March | pending |\n<!-- WEEKLY-INDEX-INSERT -->\n",
            encoding="utf-8")

    def snapshot(self):
        result = {}
        for path in (self.root, *sorted(self.root.rglob("*"))):
            info = path.lstat()
            payload = (hashlib.sha256(path.read_bytes()).hexdigest()
                       if stat.S_ISREG(info.st_mode) else
                       os.readlink(path) if stat.S_ISLNK(info.st_mode) else None)
            result[str(path.relative_to(self.root))] = (
                info.st_mode, info.st_ino, info.st_size, info.st_mtime_ns, payload)
        return result

    def invoke(self, flag=False, env_dry=False):
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        env.pop("DRY_RUN", None)
        if env_dry:
            env["DRY_RUN"] = "1"
        command = [sys.executable, "-B", str(self.root / "System_Config/friday_process.py"),
                   "2026-W10"]
        if flag:
            command.append("--dry-run")
        return subprocess.run(command, cwd=str(self.root), env=env, capture_output=True,
                              encoding="utf-8", timeout=10)

    def test_cli_dry_run_flag_and_environment_leave_entire_tree_unchanged(self):
        for env_dry in (False, True):
            with self.subTest(env_dry=env_dry):
                before = self.snapshot()
                proc = self.invoke(flag=not env_dry, env_dry=env_dry)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn("DRY RUN", proc.stdout)
                self.assertEqual(self.snapshot(), before)

    @unittest.skipUnless(os.name == "posix", "alias fixtures require POSIX")
    def test_cli_alias_logs_refused_without_note_or_sentinel_changes(self):
        logs = self.root / "System_Config/logs"
        logs.mkdir()
        sentinel = self.root / "private.txt"
        sentinel.write_bytes(b"unrelated private sentinel")
        sentinel.chmod(0o644)
        path = logs / "friday_process.log"
        for kind in ("symlink", "hardlink"):
            with self.subTest(kind=kind):
                if kind == "symlink":
                    path.symlink_to(sentinel)
                else:
                    os.link(sentinel, path)
                try:
                    before = self.snapshot()
                    proc = self.invoke()
                    self.assertEqual(proc.returncode, 1, proc.stderr)
                    self.assertEqual(self.snapshot(), before)
                finally:
                    path.unlink()

    @unittest.skipUnless(os.name == "posix", "alias fixtures require POSIX")
    def test_cli_dry_run_does_not_touch_an_unsafe_existing_log(self):
        logs = self.root / "System_Config/logs"
        logs.mkdir()
        sentinel = self.root / "private.txt"
        sentinel.write_bytes(b"unrelated private sentinel")
        sentinel.chmod(0o644)
        (logs / "friday_process.log").symlink_to(sentinel)
        for env_dry in (False, True):
            with self.subTest(env_dry=env_dry):
                before = self.snapshot()
                proc = self.invoke(flag=not env_dry, env_dry=env_dry)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(self.snapshot(), before)

    @unittest.skipUnless(os.name == "posix", "alias fixtures require POSIX")
    def test_cli_log_directory_alias_refused_without_external_changes(self):
        outside = self.root / "outside"
        outside.mkdir()
        target = outside / "friday_process.log"
        target.write_bytes(b"unrelated external log")
        target.chmod(0o644)
        (self.root / "System_Config/logs").symlink_to(outside, target_is_directory=True)
        before = self.snapshot()
        proc = self.invoke()
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    unittest.main()
