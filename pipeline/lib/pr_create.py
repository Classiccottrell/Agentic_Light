#!/usr/bin/env python3
"""pr_create.py — receipt-bound destination and remote-commit preflight.
Only invoked after human-gate approval; the --confirmed guard is an accident guard
against a stray standalone call skipping the gate, not a security boundary
— anyone who can run this script can also pass --confirmed.
Usage: pr_create.py <target-repo-path> [title] [body] --approval-record PATH --confirmed

--confirmed MUST come after any title/body positional values, not between
target_repo and title — argparse's positional-matching does not correctly
distribute a later positional chunk across `nargs='?'` slots once an
optional flag has split the argv into more than one chunk (reproducible:
parse_args(['x', '--confirmed', 'a b']) misparses 'a b' as unrecognized,
parse_args(['x', 'a b', '--confirmed']) parses correctly). Callers: put
--confirmed last.
"""
import argparse
import json
import os
import selectors
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote
import run_identity
import gate_runner


class PublicationCleanupIncomplete(RuntimeError):
    """Caller must retain writer guards and stop future launches."""


def publication_env():
    """Preserve credential sources, excluding repository/host/UI/debug overrides."""
    allowed = ("HOME", "PATH", "SYSTEMROOT", "WINDIR", "TMP", "TEMP", "TMPDIR",
               "XDG_CONFIG_HOME", "GH_CONFIG_DIR", "GH_TOKEN", "GITHUB_TOKEN",
               "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "SSL_CERT_FILE", "SSL_CERT_DIR")
    env = {name: os.environ[name] for name in allowed if name in os.environ}
    env.update({"GH_PROMPT_DISABLED": "1", "GIT_TERMINAL_PROMPT": "0", "GH_PAGER": "cat",
                "PAGER": "cat", "GH_EDITOR": os.devnull, "GIT_EDITOR": os.devnull,
                "GH_BROWSER": os.devnull, "BROWSER": os.devnull,
                "GH_NO_UPDATE_NOTIFIER": "1", "GH_NO_EXTENSION_UPDATE_NOTIFIER": "1"})
    return env


def bounded_gh(argv, target, env):
    """Trusted CLI only; finite response/deadline and no raw diagnostic output."""
    if os.name != "posix":
        raise ValueError("reviewed publication subprocess boundary requires POSIX")
    proc = subprocess.Popen(argv, cwd=str(target), env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
    output = bytearray()
    deadline = time.monotonic() + 30
    selector = selectors.DefaultSelector()
    os.set_blocking(proc.stdout.fileno(), False)
    selector.register(proc.stdout, selectors.EVENT_READ)
    try:
        while selector.get_map():
            if time.monotonic() >= deadline:
                raise ValueError("GitHub CLI deadline exceeded; publication stopped")
            for key, _event in selector.select(min(.1, max(0, deadline - time.monotonic()))):
                chunk = os.read(key.fd, 4096)
                if not chunk:
                    selector.unregister(key.fileobj)
                elif len(output) + len(chunk) > 65536:
                    raise ValueError("GitHub CLI response exceeds publication limit")
                else:
                    output.extend(chunk)
    finally:
        selector.close()
        clean = gate_runner._cleanup(proc, expected_completion=True)
        proc.stdout.close()
        if not clean:
            raise PublicationCleanupIncomplete("GitHub CLI cleanup unconfirmed; retain guards and inspect processes before retry")
    return proc.returncode, output.decode("utf-8", errors="replace")


def verify_remote(gh, identity, env):
    plan = identity["publication"]
    origin = plan["origin"]
    for branch, expected in ((plan["base_branch"], plan["base_sha"]),
                             (identity["branch"], identity["head"])):
        endpoint = "repos/" + origin["owner"] + "/" + origin["repo"] + "/git/ref/heads/" + quote(branch, safe="")
        status, output = bounded_gh([gh, "api", "--hostname", origin["host"], "--method", "GET", endpoint], identity["target"], env)
        try:
            data = json.loads(output) if status == 0 else {}
            actual = data.get("object", {})
            valid = data.get("ref") == "refs/heads/" + branch and actual.get("type") == "commit" and actual.get("sha") == expected
        except (ValueError, AttributeError):
            valid = False
        if not valid:
            raise ValueError("remote base/head is missing or differs from approved commits; manually review and push the tested branch to the approved origin, then resume with the saved approval receipt (restart checks/approval if base changed)")


def main():
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("target_repo")
    # --confirmed is a real argparse flag (not a positional literal) so it
    # can appear before the positional title/body — matches the bash
    # original's `pr_create.sh <target-repo> --confirmed [title] [body]`
    # call shape, which argparse can't parse as a bare positional (any
    # "--..." token is treated as an option, not a positional value).
    parser.add_argument("--confirmed", action="store_true")
    parser.add_argument("--approval-record")
    parser.add_argument("title", nargs="?", default="Automated patch via Agentic Light pipeline")
    parser.add_argument("body", nargs="?",
                         default="Generated by Agentic Light pipeline/run.py after the configured gates passed and explicit human approval.")
    args = parser.parse_args()

    if not args.confirmed:
        print("[pr_create] refusing to run: missing --confirmed guard flag (must be invoked by run.py after human gate approval)", file=sys.stderr)
        return 1

    try:
        if not args.approval_record:
            raise ValueError("approval receipt required")
        receipt = run_identity.verify_receipt(args.approval_record, args.target_repo)
    except (ValueError, OSError, KeyError) as exc:
        print("[pr_create] refusing: " + str(exc), file=sys.stderr)
        return 1

    gh = shutil.which("gh")
    if gh is None:
        print("[pr_create] gh CLI not found — install: https://cli.github.com/", file=sys.stderr)
        return 1

    try:
        env = publication_env()
        identity = receipt["identity"]
        verify_remote(gh, identity, env)
        run_identity.verify_receipt(args.approval_record, args.target_repo)
        plan = identity["publication"]
        origin = plan["origin"]
        selector = origin["host"] + "/" + origin["owner"] + "/" + origin["repo"]
        status, output = bounded_gh(
            [gh, "pr", "create", "--draft", "--repo", selector,
             "--base", plan["base_branch"], "--head", identity["branch"],
             "--title", args.title, "--body", args.body], args.target_repo, env)
        if status == 0:
            print("[pr_create] Draft PR created in the approved repository.")
        else:
            print("[pr_create] GitHub CLI refused PR creation; inspect destination/authentication without sharing credentials", file=sys.stderr)
        return status
    except PublicationCleanupIncomplete as exc:
        print("[pr_create] refusing: " + str(exc), file=sys.stderr)
        return 125
    except (ValueError, OSError, KeyError) as exc:
        print("[pr_create] refusing: " + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
