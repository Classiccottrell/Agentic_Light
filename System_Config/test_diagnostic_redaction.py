#!/usr/bin/env python3
"""Synthetic current-source diagnostics; never invoke a real provider."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import config
import run_agent

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "ghp_" + "syntheticcredentialvalue123456789"
URL = "https://fixture-user:fixture-password@example.invalid/private"
KEY = "-----BEGIN PRIVATE KEY-----\nsynthetic-key-payload\n-----END PRIVATE KEY-----"


class RunAgentDiagnosticTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.log = self.root / "provider.log"

    def provider(self, script, **kwargs):
        with mock.patch.object(config, "resolve_agent_provider", return_value=True), \
                mock.patch.object(config, "AGENT_PROVIDER", "claude"), \
                mock.patch.object(run_agent, "_build_argv", return_value=[sys.executable, "-c", script]):
            return run_agent.run_agent("synthetic fixture", brain=self.root, log=self.log, **kwargs)

    @unittest.skipUnless(os.name == "posix", "POSIX lifecycle contract")
    def test_stdout_and_stderr_redacted_before_persistence(self):
        payload = ("safe progress\n" + TOKEN + "\n" + KEY + "\n" + URL + "\n").encode("utf-8")
        script = "import os,time; data=" + repr(payload) + "; [(os.write(1 if i % 2 else 2, bytes([b])), time.sleep(.001)) for i,b in enumerate(data)]"
        # stdout and stderr share one pipe; arbitrary provider chunks must not leak.
        self.assertEqual(self.provider(script), 0)
        output = self.log.read_text(encoding="utf-8")
        self.assertIn("safe progress", output)
        for sensitive in (TOKEN, "synthetic-key-payload", "fixture-password"):
            self.assertNotIn(sensitive, output)
        self.assertIn("REDACTED", output)

    @unittest.skipUnless(os.name == "posix", "POSIX lifecycle contract")
    def test_private_proposal_stdout_preserved_and_stderr_discarded(self):
        output = self.root / "proposal.json"
        proposal = ('{"version":1,"literal":' + repr(TOKEN).replace("'", '"') + '}').encode("utf-8")
        script = "import os; os.write(1," + repr(proposal) + "); os.write(2," + repr((TOKEN + "\n" + KEY).encode("utf-8")) + ")"
        self.assertEqual(self.provider(script, proposal_output=output), 0)
        self.assertEqual(output.read_bytes(), proposal)
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(TOKEN.encode("utf-8"), self.log.read_bytes())
        self.assertNotIn(b"synthetic-key-payload", self.log.read_bytes())

    @unittest.skipUnless(os.name == "posix", "POSIX lifecycle contract")
    def test_diagnostic_flood_returns_bounded_output_status(self):
        self.assertEqual(self.provider("import os; os.write(1,b'x' * 3000000)"), 122)
        self.assertLess(self.log.stat().st_size, 1000)

    @unittest.skipUnless(os.name == "posix", "POSIX safe log contract")
    def test_diagnostic_log_aliases_refused_before_provider_launch(self):
        source = self.root / "unrelated.txt"
        source.write_bytes(b"human original\n")
        source.chmod(0o640)
        for kind in ("symlink", "hardlink", "fifo"):
            with self.subTest(kind=kind):
                if kind == "symlink":
                    self.log.symlink_to(source)
                elif kind == "hardlink":
                    os.link(source, self.log)
                else:
                    os.mkfifo(self.log)
                try:
                    with mock.patch.object(run_agent, "_run_posix") as launch:
                        with self.assertRaises((OSError, ValueError)):
                            self.provider("raise AssertionError('must not launch')")
                        launch.assert_not_called()
                    self.assertEqual(source.read_bytes(), b"human original\n")
                    self.assertEqual(source.stat().st_mode & 0o777, 0o640)
                finally:
                    self.log.unlink()

    @unittest.skipUnless(os.name == "posix", "POSIX private protocol contract")
    def test_proposal_output_aliases_refused_before_provider_launch(self):
        source = self.root / "original.txt"
        source.write_text("human original", encoding="utf-8")
        for kind in ("symlink", "hardlink", "fifo"):
            output = self.root / (kind + ".json")
            if kind == "symlink":
                output.symlink_to(source)
            elif kind == "hardlink":
                os.link(source, output)
            else:
                os.mkfifo(output)
            try:
                with self.assertRaises((OSError, ValueError)):
                    self.provider("raise AssertionError('must not launch')", proposal_output=output)
                self.assertEqual(source.read_text(encoding="utf-8"), "human original")
            finally:
                output.unlink()


class StreamingDiagnosticTests(unittest.TestCase):
    def render(self, chunks):
        from diagnostic_redaction import RedactingWriter
        output = []
        writer = RedactingWriter(output.append)
        for chunk in chunks:
            writer.write(chunk)
            writer.flush()
        writer.finish()
        writer.finish()
        self.assertTrue(all(part.endswith(b"\n") for part in output))
        return b"".join(output).decode("utf-8")

    def test_every_chunk_boundary_redacts_shaped_secrets_and_preserves_utf8(self):
        raw = ("résumé — progress\n" + TOKEN + "\n" + URL + "\nAuthorization: Bearer syntheticvalue\napi_key=synthetic-assignment\n").encode("utf-8")
        for split in range(len(raw) + 1):
            output = self.render([raw[:split], raw[split:]])
            self.assertIn("résumé — progress", output)
            for sensitive in (TOKEN, "fixture-password", "syntheticvalue", "synthetic-assignment"):
                self.assertNotIn(sensitive, output)

    def test_private_key_multiline_byte_chunks_and_missing_end(self):
        for key in (KEY, KEY.split("-----END")[0]):
            output = self.render(bytes([byte]) for byte in (key + "\n").encode("utf-8"))
            self.assertNotIn("synthetic-key-payload", output)
            self.assertIn("REDACTED PRIVATE KEY", output)

    def test_quoted_credential_keys_escaped_values_and_headers_at_every_split(self):
        records = [
            '{"token":"synthetic-unshaped-value","normal":"retained"}\n',
            "{'client_secret': 'synthetic spaced credential', 'normal': 'retained'}\n",
            '{"api_key":"synthetic \\\"quoted\\\" credential", "normal":"retained"}\n',
            "{'password': 'synthetic \\'quoted\\' credential', 'normal': 'retained'}\n",
            'X-API-Key: synthetic-header-credential\n',
            '{"access_token":"synthetic incomplete credential with spaces\n',
        ]
        for record in records:
            raw = record.encode("utf-8")
            for split in range(len(raw) + 1):
                output = self.render([raw[:split], raw[split:]])
                self.assertNotIn("synthetic", output)
                self.assertNotIn("credential", output)
                self.assertIn("REDACTED", output)
                if "retained" in record:
                    self.assertIn("retained", output)

    def test_flush_never_releases_partial_token(self):
        from diagnostic_redaction import RedactingWriter
        output = []
        writer = RedactingWriter(output.append)
        writer.write(b"ghp_")
        writer.flush()
        self.assertEqual(output, [])
        writer.write(b"syntheticcredentialvalue123456789")
        writer.finish()
        self.assertNotIn(TOKEN.encode("utf-8"), b"".join(output))

    def test_overlong_records_are_omitted_and_following_records_survive(self):
        output = self.render([b"x" * 4096] * 1000 + [b"\nnormal result\n"])
        self.assertLess(len(output), 200)
        self.assertIn("OMITTED", output)
        self.assertIn("normal result", output)

    def test_private_key_start_after_overlong_prefix_still_hides_body(self):
        output = self.render([b"x" * 70000, (KEY + "\nnormal result\n").encode("utf-8")])
        self.assertNotIn("synthetic-key-payload", output)
        self.assertIn("normal result", output)

    def test_key_markers_split_while_discarding_and_end_line_suffix(self):
        raw = ("x" * 70000 + KEY + " benign tail\nnormal result\n").encode("utf-8")
        output = self.render(raw[i:i + 7] for i in range(0, len(raw), 7))
        self.assertNotIn("synthetic-key-payload", output)
        self.assertIn("benign tail", output)
        self.assertIn("normal result", output)

    def test_redact_text_handles_unterminated_final_record(self):
        from diagnostic_redaction import redact_text
        self.assertEqual(redact_text("progress"), "progress\n")
        self.assertNotIn(TOKEN, redact_text(TOKEN))

    def test_terminal_commands_controls_and_styled_secrets_at_every_split(self):
        styled_token = TOKEN[:10] + "\x1b[8m" + TOKEN[10:] + "\x1b[0m"
        raw = ("résumé — progress\tvalue\n"
               "\x1b]52;c;synthetic-clipboard-payload\x07"
               "\x1b]8;;https://hidden.invalid\x1b\\visible link\x1b]8;;\x1b\\\n"
               "\x9d52;c;synthetic-c1-clipboard\x9c"
               "\x9b8mstyled\x9b0m\n" + styled_token + "\n"
               "-----BEGIN \x1b[31mPRIVATE KEY-----\nsynthetic-key-payload\n-----END PRIVATE KEY-----\n"
               "\x00\x01\x08\r\x7f\x85normal end\n").encode("utf-8")
        for split in range(len(raw) + 1):
            output = self.render([raw[:split], raw[split:]])
            self.assertIn("résumé — progress\tvalue", output)
            self.assertIn("visible link", output)
            self.assertIn("styled", output)
            self.assertIn("normal end", output)
            self.assertNotIn(TOKEN, output)
            for sensitive in ("synthetic-clipboard", "synthetic-c1-clipboard", "synthetic-key-payload", "hidden.invalid"):
                self.assertNotIn(sensitive, output)
            self.assertTrue(all(character in ("\n", "\t") or ord(character) >= 0x20 and not 0x7f <= ord(character) <= 0x9f
                                for character in output))

    def test_terminal_string_spanning_lines_and_omitted_record(self):
        raw = ("before\x1b]52;c;clipboard\npayload\x1b\\after\n" + "x" * 70000
               + "-----BEGIN \x1b[31mPRIVATE KEY-----\nsynthetic-key-payload\n-----END PRIVATE KEY-----\nnormal end\n").encode("utf-8")
        output = self.render(raw[i:i + 7] for i in range(0, len(raw), 7))
        self.assertNotIn("clipboard", output)
        self.assertNotIn("payload", output)
        self.assertIn("after", output)
        self.assertIn("normal end", output)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    unittest.main()
