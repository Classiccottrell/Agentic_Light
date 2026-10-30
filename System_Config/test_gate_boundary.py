#!/usr/bin/env python3
"""Gate boundary contract v1. --native requires a functioning macOS boundary."""
import os
import json
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline/lib"))
import gate_runner


class BoundaryUnitTests(unittest.TestCase):
    def test_environment_is_explicit(self):
        with mock.patch.dict(os.environ, {"INJECTED_CREDENTIAL": "sentinel", "PYTHONPATH": "/private",
                                          "npm_config_ignore_scripts": "true"}):
            env = gate_runner.minimal_env(Path("/private/tmp/fixture"))
        self.assertNotIn("INJECTED_CREDENTIAL", env)
        self.assertNotIn("PYTHONPATH", env)
        self.assertEqual(env["HOME"], "/private/tmp/fixture")
        self.assertEqual(env["npm_config_offline"], "true")
        self.assertEqual(env["npm_config_ignore_scripts"], "false")

    def test_unsupported_platform_is_blocked(self):
        with mock.patch.object(gate_runner.sys, "platform", "win32"), mock.patch.object(gate_runner.subprocess, "Popen") as launch:
            status, _ = gate_runner.run([sys.executable, "-c", "pass"], ROOT)
        self.assertEqual(status, 78)
        launch.assert_not_called()


class NativeBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="gate-native-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.repo = self.base / "repo"
        self.repo.mkdir()

    def run_code(self, code, **kwargs):
        return gate_runner.run([sys.executable, "-c", code], self.repo, **kwargs)

    def test_sibling_and_source_and_git_writes_denied(self):
        (self.repo / ".git").mkdir()
        for path in (self.base / "outside", self.repo / "source", self.repo / ".git/config"):
            status, output = self.run_code("from pathlib import Path; Path(" + repr(str(path)) + ").write_text('forbidden')")
            self.assertNotEqual(status, 0, output)
            self.assertFalse(path.exists())

    def test_credential_file_env_and_network_denied(self):
        secret = self.base / "secret"
        secret.write_text("FILE_SENTINEL", encoding="utf-8")
        with mock.patch.dict(os.environ, {"INJECTED_CREDENTIAL": "ENV_SENTINEL"}):
            status, output = self.run_code("import os; print(os.getenv('INJECTED_CREDENTIAL','absent'))")
        self.assertEqual(status, 0, output)
        self.assertEqual(output.strip(), "absent")
        status, output = self.run_code("print(open(" + repr(str(secret)) + ").read())")
        self.assertNotEqual(status, 0)
        self.assertNotIn("FILE_SENTINEL", output)
        status, output = self.run_code("import socket; socket.create_connection(('127.0.0.1',9),timeout=1)")
        self.assertNotEqual(status, 0)
        self.assertIn("Operation not permitted", output)

    def test_detached_descendant_keeps_readonly_boundary(self):
        outside = self.base / "detached-outside"
        source = self.repo / "detached-source"
        code = ("import os,time,pathlib,socket\n"
                "pid=os.fork()\n"
                "if pid == 0:\n"
                " os.setsid(); os.write(1,b'detached\\n'); os.close(1); os.close(2); time.sleep(1.7)\n"
                " for name in " + repr([str(outside), str(source)]) + ":\n"
                "  try: pathlib.Path(name).write_text('escape')\n"
                "  except OSError: pass\n"
                " try: socket.create_connection(('127.0.0.1',9),timeout=.1)\n"
                " except OSError: pass\n"
                " os._exit(0)\n"
                "time.sleep(5)\n")
        status, output = self.run_code(code, timeout=1.5)
        self.assertEqual(status, 124, output)
        self.assertIn("detached", output)
        time.sleep(.4)
        self.assertFalse(outside.exists())
        self.assertFalse(source.exists())

    def test_scratch_writes_allowed(self):
        status, output = self.run_code("import os,pathlib; p=pathlib.Path(os.environ['AGENTIC_GATE_ARTIFACTS'])/'result'; p.write_text('ok'); print(p.read_text())")
        self.assertEqual(status, 0, output)
        self.assertEqual(output.strip(), "ok")

    def test_gate_output_is_redacted_before_return(self):
        token = "ghp_" + "A" * 30
        status, output = self.run_code("import os;os.write(1,b'ghp_');os.write(1,b'" + "A" * 30 + "\\n');print('password=private-value')")
        self.assertEqual(status, 0, output)
        self.assertNotIn(token, output)
        self.assertNotIn("private-value", output)
        self.assertIn("REDACTED", output)

    def test_npm_lifecycle_hooks_run_and_fail_closed(self):
        npm = shutil.which("npm")
        self.assertIsNotNone(npm, "native npm lifecycle acceptance requires installed npm")
        for failure, expected, stages in (
                (None, 0, ["pre", "main", "post"]),
                ("pre", 7, ["pre"]),
                ("post", 9, ["pre", "main", "post"])):
            with self.subTest(failing_hook=failure):
                scripts = {}
                for name, stage in (("prelint", "pre"), ("lint", "main"), ("postlint", "post")):
                    command = "echo AGENTIC_LIFECYCLE_" + stage
                    if stage == failure:
                        command += "; exit " + str(expected)
                    scripts[name] = command
                (self.repo / "package.json").write_text(
                    json.dumps({"name": "gate-lifecycle-fixture", "version": "1.0.0", "scripts": scripts}),
                    encoding="utf-8")
                with mock.patch.dict(os.environ, {"npm_config_ignore_scripts": "true"}):
                    status, output = gate_runner.run(
                        [str(Path(npm).resolve()), "run", "--silent", "lint"], self.repo, timeout=15)
                self.assertEqual(status, expected, output)
                observed = [line.removeprefix("AGENTIC_LIFECYCLE_") for line in output.splitlines()
                            if line.startswith("AGENTIC_LIFECYCLE_")]
                self.assertEqual(observed, stages, output)

    def test_deadline_output_and_closed_stdout_child(self):
        status, _ = self.run_code("import time; time.sleep(5)", timeout=0.15)
        self.assertEqual(status, 124)
        status, _ = self.run_code("import os; os.write(1,b'x'*100000); import time; time.sleep(5)", max_output=1024)
        self.assertEqual(status, 122)
        status, _ = self.run_code("import os,time; os.close(1); os.close(2); time.sleep(5)", timeout=0.15)
        self.assertNotEqual(status, 0)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    native = "--native" in sys.argv
    if native:
        sys.argv.remove("--native")
        with tempfile.TemporaryDirectory(prefix="gate-probe-") as path:
            status, output = gate_runner.run([sys.executable, "-c", "print('ready')"], Path(path).resolve())
        if status != 0:
            print("Native boundary unavailable: " + output, file=sys.stderr)
            raise SystemExit(78)
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(BoundaryUnitTests)
    if native:
        suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(NativeBoundaryTests))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)
