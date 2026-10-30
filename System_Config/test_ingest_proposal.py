#!/usr/bin/env python3
"""Current-source full-path JSON proposal and deterministic commit conformance."""
import hashlib
import json
import os
import sys
import tempfile
import subprocess
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import config
import daily_ingest
import ingest_proposal as proposal
import run_agent
import recovery
import friday_process
from test_support import copy_current_source

ROOT = Path(__file__).resolve().parent.parent


class ProposalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.raw = self.root / "brain/raw/2026/W01"
        self.raw.mkdir(parents=True)
        self.clip = self.raw / "clip.md"
        self.clip.write_text("Source facts", encoding="utf-8")
        self.sha = hashlib.sha256(self.clip.read_bytes()).hexdigest()
        self.obj = {"version": 1, "source_sha256": self.sha, "page": {
            "slug": "source-entity", "title": "Source Entity", "summary": "A sourced summary.", "facts": ["A sourced fact."]}}

    def test_complete_success_and_existing_content_preserved(self):
        page = self.root / "brain/wiki/source-entity.md"
        page.parent.mkdir(parents=True)
        page.write_text("# Existing human prose\n", encoding="utf-8")
        paths = proposal.apply(self.root, "2026/W01/clip.md", self.sha, json.dumps(self.obj))
        self.assertEqual(len(paths), 4)
        self.assertTrue(page.read_text(encoding="utf-8").startswith("# Existing human prose\n"))
        for path in paths[:3]:
            self.assertIn("source-entity" if path != page else "raw/2026/W01/clip", path.read_text(encoding="utf-8"))
        self.assertEqual(json.loads(proposal.pending(self.root).read_text(encoding="utf-8"))["state"], "complete")

    def test_rendered_bounds_fail_before_any_write(self):
        page = self.root / "brain/wiki/source-entity.md"
        page.parent.mkdir(parents=True)
        page.write_text("x" * proposal.MAX_CONTEXT_BYTES, encoding="utf-8")
        before = page.read_bytes()
        with self.assertRaises(ValueError):
            proposal.apply(self.root, "2026/W01/clip.md", self.sha, json.dumps(self.obj))
        self.assertEqual(page.read_bytes(), before)
        self.assertFalse((self.root / "System_Config/logs/ingest-transaction.json").exists())

    def test_concurrent_new_draft_preserved(self):
        original_link = proposal.os.link
        page = self.root / "brain/wiki/source-entity.md"
        def concurrent(source, destination, **kwargs):
            if Path(destination) == page:
                page.write_text("Human concurrent draft", encoding="utf-8")
            return original_link(source, destination, **kwargs)
        with mock.patch.object(proposal.os, "link", side_effect=concurrent):
            with self.assertRaises(FileExistsError):
                proposal.apply(self.root, "2026/W01/clip.md", self.sha, json.dumps(self.obj))
        self.assertEqual(page.read_text(encoding="utf-8"), "Human concurrent draft")
        with self.assertRaises(ValueError):
            proposal.pending(self.root)

    def test_provider_stdout_is_hard_bounded(self):
        output = self.root / "bounded.json"
        with output.open("wb") as stream:
            status = run_agent._run_posix([sys.executable, "-c", "import os; os.write(1,b'x'*1000000)"], self.root, stream, -3, 65536)
        self.assertEqual(status, 122)
        self.assertEqual(output.stat().st_size, 65537)

    def test_recovery_inspection_does_not_mutate_and_retains_modes(self):
        original_mode = self.clip.stat().st_mode & 0o777
        record = recovery.prepare_modes(self.root, [self.clip])
        with self.assertRaises(ValueError):
            recovery.pending_modes(self.root)
        self.clip.chmod(0o400)
        before = {str(p): (p.stat().st_mtime_ns, p.read_bytes()) for p in self.root.rglob("*") if p.is_file()}
        report = recovery.inspect(self.root)
        self.assertTrue(report["read_only"])
        self.assertEqual(report["source_permissions"]["state"], "protected")
        self.assertEqual(before, {str(p): (p.stat().st_mtime_ns, p.read_bytes()) for p in self.root.rglob("*") if p.is_file()})
        self.clip.chmod(original_mode)
        recovery.finish_modes(self.root, record)
        recovery.pending_modes(self.root)

    def test_secret_diagnostics_and_published_status_are_redacted(self):
        sentinels = ["ghp_abcdefghijklmnopqrstuvwx", "postgres://person:db-sentinel@example.invalid/db", "-----BEGIN PRIVATE KEY-----"]
        for secret in sentinels:
            hits = config.looks_like_secret(["+credential=" + secret], shaped_only=True)
            self.assertTrue(hits)
            self.assertNotIn(secret, json.dumps(hits))
        fixture = copy_current_source(ROOT, self.root / "health")
        (fixture / "System_Config/notify.py").unlink()
        sentinel = sentinels[0]
        (fixture / "System_Config/credential-fixture.json").write_text(json.dumps({"TOKEN": sentinel, "connection": sentinels[1], "key": sentinels[2]}), encoding="utf-8")
        proc = subprocess.run([sys.executable, str(fixture / "System_Config/healthcheck.py")], capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Possible secret: System_Config/credential-fixture.json", proc.stdout)
        for output in (proc.stdout + proc.stderr, (fixture / "microsite/status.json").read_text(encoding="utf-8"), (fixture / "microsite/status.js").read_text(encoding="utf-8")):
            for secret in sentinels:
                self.assertNotIn(secret, output)

    def test_friday_requires_master_and_retains_partial_barrier(self):
        tag = "2026-W01"
        note = self.root / "brain/weekly_logs/2026" / (tag + ".md")
        note.parent.mkdir(parents=True)
        note.write_text("# Week\n\n## Agent Sessions\n\n---\n", encoding="utf-8")
        with mock.patch.multiple(config, WORKSPACE=self.root, BRAIN=self.root / "brain", LOG_DIR=self.root / "System_Config/logs"):
            self.assertEqual(friday_process.run(tag, False, lambda msg: None), 1)
            self.assertNotIn("Friday close-out", note.read_text(encoding="utf-8"))
            master = self.root / "brain/weekly_logs/2026 Master Note.md"
            master.write_text("| [[2026-W01]] | 1 | Q1 | Label | pending |\n<!-- WEEKLY-INDEX-INSERT -->\n", encoding="utf-8")
            original = proposal.replace
            def fail_note(root, path, text, before):
                if path == note:
                    raise OSError("injected write failure")
                return original(root, path, text, before)
            with mock.patch.object(proposal, "replace", side_effect=fail_note):
                self.assertEqual(friday_process.run(tag, False, lambda msg: None), 1)
            self.assertNotIn("Friday close-out", note.read_text(encoding="utf-8"))
            self.assertEqual(friday_process.run(tag, False, lambda msg: None), 1)
            self.assertEqual(recovery.inspect(self.root)["friday_transaction"]["state"], "started")
            journal = self.root / "System_Config/logs/friday-transaction.json"
            self.assertEqual(json.loads(journal.read_text(encoding="utf-8"))["state"], "started")

    def test_backlink_only_and_missing_fields_rejected(self):
        for text in ('{"page":"[[raw/2026/W01/clip]]"}', json.dumps({**self.obj, "source_sha256": "wrong"})):
            with self.assertRaises(ValueError):
                proposal.apply(self.root, "2026/W01/clip.md", self.sha, text)
        self.assertFalse((self.root / "brain/wiki").exists())

    def test_control_markup_and_aliases(self):
        self.obj["page"]["summary"] = "injected\n## Heading"
        with self.assertRaises(ValueError):
            proposal.parse(json.dumps(self.obj), self.sha)
        self.obj["page"]["summary"] = "Safe [[inline]]"
        self.assertIn(r"\[\[inline\]\]", proposal.parse(json.dumps(self.obj), self.sha)["summary"])
        wiki = self.root / "brain/wiki"
        wiki.mkdir()
        outside = self.root / "outside"
        outside.write_text("untouched", encoding="utf-8")
        (wiki / "source-entity.md").symlink_to(outside)
        with self.assertRaises(ValueError):
            proposal.apply(self.root, "2026/W01/clip.md", self.sha, json.dumps(self.obj))
        self.assertEqual(outside.read_text(encoding="utf-8"), "untouched")

    def test_partial_write_retains_journal_and_blocks_retry(self):
        original = proposal.replace
        def fail_index(root, path, text, before):
            if path.name == "index.md":
                raise OSError("injected failure")
            return original(root, path, text, before)
        with mock.patch.object(proposal, "replace", side_effect=fail_index):
            with self.assertRaises(OSError):
                proposal.apply(self.root, "2026/W01/clip.md", self.sha, json.dumps(self.obj))
        with self.assertRaises(ValueError):
            proposal.pending(self.root)

    def fake(self, prompt, log=None, brain=None, proposal_output=None):
        Path(proposal_output).write_text(json.dumps(self.obj), encoding="utf-8")
        return 0

    def test_full_ingest_manifest_after_verified_outputs_and_pure_dry_run(self):
        with mock.patch.multiple(config, WORKSPACE=self.root, BRAIN=self.root / "brain", RAW=self.root / "brain/raw", LOG_DIR=self.root / "System_Config/logs"):
            before = {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
            self.assertEqual(daily_ingest.run(dry_run=True, run_agent_fn=self.fake), 0)
            self.assertEqual(before, {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
            self.assertFalse(config.LOG_DIR.exists())
            self.assertEqual(daily_ingest.run(run_agent_fn=self.fake), 0)
            manifest = config.RAW / ".ingested.log"
            self.assertEqual(manifest.read_text(encoding="utf-8"), self.sha + "\t2026/W01/clip.md\n")
            self.assertEqual(daily_ingest.run(run_agent_fn=lambda **kwargs: self.fail("unexpected retry")), 0)

    def test_bootstrap_preserves_preferences_and_explicit_empty_model(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("fixture_bootstrap", ROOT / "bootstrap.py")
        bootstrap = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bootstrap)
        conf = self.root / ".agentic-light.conf"
        expected = "PROVIDERS=codex,claude\nPRIORITY=claude,codex\nMODEL_CLAUDE=custom-model\nMODEL_GEMINI=\nMODEL_CODEX=custom-codex\nMODEL_OLLAMA=\n"
        conf.write_text(expected, encoding="utf-8")
        with mock.patch.object(bootstrap, "ROOT", self.root), mock.patch.object(config, "AGENT_CONFIG", conf), mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(sys.stdin, "isatty", return_value=False):
            self.assertEqual(bootstrap._configure_providers(), 0)
            self.assertEqual(bootstrap._configure_providers(), 0)
            self.assertEqual(conf.read_text(encoding="utf-8"), expected)
            with mock.patch.dict(os.environ, {"AGENTIC_LIGHT_MODEL_CODEX": ""}):
                self.assertEqual(bootstrap._configure_providers(), 0)
                self.assertIn("MODEL_CODEX=\n", conf.read_text(encoding="utf-8"))

    def test_pure_dryrun_duplicate_and_modes(self):
        manifest = self.root / "brain/raw/.ingested.log"
        manifest.write_text(self.sha + "\told-name.md\n", encoding="utf-8")
        self.clip.chmod(0o640)
        with mock.patch.multiple(config, WORKSPACE=self.root, BRAIN=self.root / "brain", RAW=self.root / "brain/raw", LOG_DIR=self.root / "absent/logs"):
            def state():
                return {str(p.relative_to(self.root)): (p.stat().st_mode, p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None) for p in self.root.rglob("*")}
            before = state()
            self.assertEqual(daily_ingest.run(dry_run=True, run_agent_fn=lambda *a, **kw: self.fail("provider called")), 0)
            self.assertEqual(before, state())

    def test_manifest_failure_keeps_incomplete_barrier(self):
        original = proposal.replace
        def fail_manifest(root, path, text, before):
            if path.name == ".ingested.log":
                raise OSError("injected manifest failure")
            return original(root, path, text, before)
        with mock.patch.object(proposal, "replace", side_effect=fail_manifest):
            with self.assertRaises(OSError):
                proposal.apply(self.root, "2026/W01/clip.md", self.sha, json.dumps(self.obj))
        self.assertFalse((self.root / "brain/raw/.ingested.log").exists())
        with self.assertRaises(ValueError):
            proposal.pending(self.root)

    def test_readonly_provider_invocations(self):
        claude = run_agent._build_argv("claude", "/fake/claude", "", "prompt", self.root, readonly=True)
        self.assertNotIn("Read,Write,Edit,Glob,Grep", claude)
        self.assertIn("Read,Glob,Grep", claude)
        codex = run_agent._build_argv("codex", "/fake/codex", "", "prompt", self.root, readonly=True)
        self.assertIn("read-only", codex)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    unittest.main()
