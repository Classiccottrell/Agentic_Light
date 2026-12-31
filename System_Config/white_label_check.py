#!/usr/bin/env python3
"""Audit a specialized fork after white-label pruning."""
import argparse
import ast
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REAL_ROOT = Path(__file__).resolve().parent.parent
GENERATORS = ["gen_governance.py", "gen_site.py", "gen_preset_pages.py"]
RUNTIME_SCRIPTS = ["config.py", "brain_lock.py", "run_agent.py", "route_skill.py", "context_packet.py"]
CONTEXT_SCRIPTS = ["context.py", "context_catalog.py", "context_curate.py", "context_validate.py", "log_session.py"]


def _with_local_deps(names):
    """Return `names` plus every System_Config module they import, transitively.

    A clean fork must carry the modules its runtime scripts import, including
    imports made inside functions. Deriving them keeps the fixture from
    drifting when a script gains a new local import.
    """
    config_dir = REAL_ROOT / "System_Config"
    local = {path.stem for path in config_dir.glob("*.py")}
    seen, pending = [], list(names)
    while pending:
        name = pending.pop(0)
        if name in seen:
            continue
        seen.append(name)
        tree = ast.parse((config_dir / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                modules = [node.module.split(".")[0]]
            else:
                continue
            pending.extend(f"{module}.py" for module in modules if module in local)
    return seen


def _check_generated_output(root):
    """Shell out to each generator's own --check mode inside the audited
    fork. Each script resolves its own root via __file__, so this needs no
    cwd gymnastics — just the fork's own copy of the script. All three
    --check modes are read-only (writes are gated `if not check_mode and not
    dry_run` in each script), so this never mutates the audited fork. A
    missing generator script is itself a finding, not a silent skip.
    """
    root = Path(root)
    errors = []
    for name in GENERATORS:
        script = root / "System_Config" / name
        if not script.is_file():
            errors.append(f"missing generator script: System_Config/{name}")
            continue
        proc = subprocess.run(
            [sys.executable, str(script), "--check"],
            capture_output=True, text=True, encoding="utf-8",
        )
        if proc.returncode != 0:
            detail = (proc.stdout + proc.stderr).strip().splitlines()
            summary = detail[0] if detail else f"exited {proc.returncode}"
            errors.append(f"generated output stale ({name}): {summary}")
    return errors


def _check_runtime_primitives(root):
    """Prove the fork's own context and prompt-assembly primitives run."""
    root = Path(root)
    errors = []
    for name in RUNTIME_SCRIPTS:
        if not (root / "System_Config" / name).is_file():
            errors.append(f"missing runtime script: System_Config/{name}")
    if errors:
        return errors
    try:
        spec = importlib.util.spec_from_file_location("fork_context_packet", root / "System_Config" / "context_packet.py")
        packet = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(packet)
        result = packet.build_packet(root, "agentic-light", False, "", 1, 120, 12000)
        if not result.startswith(b"# Context Packet"):
            errors.append("fork context packet has unexpected header")
    except Exception as error:
        errors.append(f"fork context packet failed: {error}")
    try:
        spec = importlib.util.spec_from_file_location("fork_pipeline_run", root / "pipeline" / "run.py")
        launcher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(launcher)
        prompt = launcher.assemble_coder_prompt(launcher.role_contract("coder"), "skill guidance", "packet", "task")
        markers = ("[ROLE CONTRACT: coder]", "[SELECTED SKILLS]", "Resume context packet:", "[TASK]")
        if not all(marker in prompt for marker in markers) or [prompt.index(marker) for marker in markers] != sorted(prompt.index(marker) for marker in markers):
            errors.append("fork launcher prompt contract is incomplete or unordered")
    except Exception as error:
        errors.append(f"fork launcher prompt assembly failed: {error}")
    return errors


def _exercise_fork(root):
    """Run the fork's selected coder and default gates against a disposable repo."""
    root = Path(root)
    git = shutil.which("git")
    if git is None:
        return ["git unavailable for fork exercise"]
    target = root / "fixture-target"
    target.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.test",
           "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.test", "PYTHONUTF8": "1"}
    for argv in ([git, "init", "-q", "-b", "main"],):
        if subprocess.run(argv, cwd=target, env=env).returncode != 0:
            return ["could not initialize fork exercise target"]
    (target / "seed.md").write_text("seed\n", encoding="utf-8")
    if subprocess.run([git, "add", "seed.md"], cwd=target, env=env).returncode != 0 or subprocess.run(
            [git, "commit", "-q", "-m", "seed"], cwd=target, env=env).returncode != 0:
        return ["could not seed fork exercise target"]
    coder = root / "fixture_coder.py"
    coder.write_text("import sys\nfrom pathlib import Path\nPath(sys.argv[2], 'PATCHED.md').write_text('patched\\n', encoding='utf-8')\n", encoding="utf-8")
    decline = root / "fixture_decline.py"
    decline.write_text("import sys\nsys.exit(1)\n", encoding="utf-8")
    note = root / "brain" / "weekly_logs" / "2026" / "2026-W43.md"
    env.update({"PIPELINE_CODER_CMD": str(coder), "PIPELINE_HUMAN_GATE_CMD": str(decline),
                "AGENTIC_LIGHT_TEST_MODE": "1", "LOG_SESSION_NOTE": str(note)})
    proc = subprocess.run([sys.executable, str(root / "pipeline" / "run.py"), "fixture task", str(target)],
                          capture_output=True, text=True, encoding="utf-8", env=env)
    output = proc.stdout + proc.stderr
    errors = []
    if proc.returncode != 1 or "human gate declined" not in output:
        errors.append(f"fork pipeline did not stop at the declining human gate: {output[:200]}")
    if not (target / "PATCHED.md").is_file():
        errors.append("fork coder did not modify the target")
    if "[eslint_gate] WARN" not in output or "[playwright_gate] WARN" not in output:
        errors.append("fork default gates did not run")
    if not list((root / "brain" / "records" / "sessions").glob("session-*.md")):
        errors.append("fork pipeline did not write a session record")
    return errors


def audit(root, name, preset, old_name="Agentic Light"):
    root = Path(root)
    errors = []
    config = root / "System_Config"
    try:
        roster = json.loads((config / "agent-roster.json").read_text(encoding="utf-8"))
        presets = json.loads((config / "presets.json").read_text(encoding="utf-8"))
    except Exception as exc:
        return [f"cannot read specialized config: {exc}"]
    active = {role for role, data in roster.get("roles", {}).items() if data.get("active")}
    expected = set(presets.get(preset, {}).get("roles", []))
    if active != expected:
        errors.append(f"active roster {sorted(active)} != preset roster {sorted(expected)}")
    files = {p.stem for p in (root / "agents").glob("*.md") if p.name != "README.md"}
    if files != active:
        errors.append(f"agent files {sorted(files)} != active roster {sorted(active)}")
    selected_path = config / "skills-selected.json"
    if selected_path.exists():
        selected = set(json.loads(selected_path.read_text(encoding="utf-8")).get("selected", []))
        on_disk = {p.name for p in (root / "skills").iterdir() if p.is_dir() and (p / "SKILL.md").exists()}
        if selected != on_disk:
            errors.append(f"selected skills {sorted(selected)} != on-disk skills {sorted(on_disk)}")
    generated = [root / "README.md", root / "CLAUDE.md", root / "GOVERNANCE.md", root / "microsite"]
    for path in generated:
        paths = [path] if path.is_file() else list(path.rglob("*.html"))
        for file in paths:
            text = file.read_text(encoding="utf-8", errors="replace")
            if old_name in text:
                errors.append(f"old identity remains in {file.relative_to(root)}")
            if name not in text:
                errors.append(f"new identity missing from {file.relative_to(root)}")
    errors.extend(_check_generated_output(root))
    errors.extend(_check_runtime_primitives(root))
    return errors


def _build_clean_fork(tmp, fixture_name, preset_name, roles=None):
    """Build a real-enough white-labeled fork under `tmp`.

    Copies this repo's own generator scripts + microsite/template.html and
    renames the literal "Agentic Light" string baked into their *source*
    (a naive white-label pass that only swept generated *output*, not
    generator source, would always fail the old-name check below — see
    presets.json/gen_governance.py/gen_preset_pages.py/template.html).
    Writes a minimal-but-real presets.json (the live preset entry from this
    repo's own System_Config/presets.json, not a hand-copied paraphrase —
    this also exercises the role_capabilities/role_handoff overlay on
    design-harness/wcag-harness) / agent-roster.json / agents/*.md /
    microsite/index.html / microsite/dashboard.html (a minimal stand-in
    with gen_site.py's 3 marker pairs, not a copy of the real prose-heavy
    dashboard.html), then actually runs all 3 generators.

    `roles`, if given, overrides the live preset's own `roles` list — written
    into the fork's own copy of presets.json (not just the roster), so
    audit()'s "active roster == preset roster" check (which reads the
    preset's roles back out of the fork's presets.json, not the real one)
    stays consistent with a smaller/different active roster than this
    workspace's own preset ships. Default (`None`) uses the live roster
    as-is. Returns the fork's root Path.
    """
    root = Path(tmp) / (fixture_name.lower().replace(" ", "-") + "-" + preset_name)
    (root / "System_Config").mkdir(parents=True)
    (root / "agents").mkdir()
    (root / "microsite" / "presets").mkdir(parents=True)
    (root / "skills").mkdir()

    for rel in ("System_Config/gen_governance.py", "System_Config/gen_site.py",
                "System_Config/gen_preset_pages.py", "microsite/template.html"):
        src = (REAL_ROOT / rel).read_text(encoding="utf-8")
        (root / rel).write_text(src.replace("Agentic Light", fixture_name), encoding="utf-8")

    (root / "System_Config" / "agent-roster.schema.json").write_text(
        (REAL_ROOT / "System_Config" / "agent-roster.schema.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    for name in _with_local_deps(RUNTIME_SCRIPTS + CONTEXT_SCRIPTS):
        (root / "System_Config" / name).write_text(
            (REAL_ROOT / "System_Config" / name).read_text(encoding="utf-8"), encoding="utf-8")
    # The real pipeline requires the coordination agreement at the target
    # root before launching any writer, including this acceptance fixture.
    (root / "AGENT_COORDINATION.md").write_text(
        (REAL_ROOT / "AGENT_COORDINATION.md").read_text(encoding="utf-8"), encoding="utf-8")
    (root / "pipeline").mkdir()
    (root / "pipeline" / "run.py").write_text(
        (REAL_ROOT / "pipeline" / "run.py").read_text(encoding="utf-8"), encoding="utf-8")
    (root / "pipeline" / "lib").mkdir()
    for name in ("eslint_gate.py", "playwright_gate.py"):
        (root / "pipeline" / "lib" / name).write_text(
            (REAL_ROOT / "pipeline" / "lib" / name).read_text(encoding="utf-8"), encoding="utf-8")
    (root / "brain" / "weekly_logs" / "2026").mkdir(parents=True)
    (root / "brain" / "weekly_logs" / "2026" / "2026-W43.md").write_text(
        "# W43\n\n## Agent Sessions\n- fixture\n", encoding="utf-8")

    real_presets = json.loads((REAL_ROOT / "System_Config" / "presets.json").read_text(encoding="utf-8"))
    preset = dict(real_presets[preset_name])
    if roles is not None:
        preset["roles"] = roles
    roles = preset.get("roles", [])
    (root / "System_Config" / "presets.json").write_text(
        json.dumps({preset_name: preset}, indent=2), encoding="utf-8"
    )

    all_roles = ("architect", "coder", "creative-director", "curator", "eng-manager", "qa")
    roster = {"roles": {r: {"active": r in roles, "capabilities": ["read", "write"]} for r in all_roles}}
    (root / "System_Config" / "agent-roster.json").write_text(json.dumps(roster, indent=2), encoding="utf-8")
    (root / "System_Config" / ".active-preset").write_text(preset_name, encoding="utf-8")

    for role in roles:
        (root / "agents" / f"{role}.md").write_text(
            "---\n"
            f"name: {role}\n"
            f"description: {role} role for {fixture_name}'s {preset_name} harness.\n"
            "tools: Read, Write\n"
            "---\n"
            f"# {role}\n",
            encoding="utf-8",
        )

    (root / "microsite" / "index.html").write_text(
        "<html><head><title>" + fixture_name + "</title></head><body>\n"
        "<h3>Core Agents</h3>\n"
        "<!-- gen:agents-start -->\n<!-- gen:agents-end -->\n"
        "<!-- gen:agent-count -->0<!-- /gen:agent-count -->\n"
        "<h3>Skills</h3>\n"
        "<!-- gen:skills-start -->\n<!-- gen:skills-end -->\n"
        "<!-- gen:skills-count -->0<!-- /gen:skills-count -->\n"
        "<h3>Presets</h3>\n"
        "<!-- gen:presets-start -->\n<!-- gen:presets-end -->\n"
        "</body></html>\n",
        encoding="utf-8",
    )

    # gen_site.py requires microsite/dashboard.html to already exist (it
    # opens it in place and rewrites only the marker blocks below) — this
    # fixture is not copied+renamed from REAL_ROOT like the generator
    # scripts/template.html above because the real dashboard.html carries a
    # lot of static prose; a minimal stand-in with the same 3 marker pairs
    # is enough for gen_site.py to run and for audit()'s identity check
    # (fixture_name in the title, no old_name text) to hold.
    (root / "microsite" / "dashboard.html").write_text(
        "<html><head><title>Dashboard — " + fixture_name + "</title></head><body>\n"
        "<div class=\"preset-grid\">\n"
        "            <!-- gen:dashboard-presets-start -->\n<!-- gen:dashboard-presets-end -->\n"
        "</div>\n"
        "<table><thead><tr>\n"
        "              <!-- gen:dashboard-roster-head-start -->\n<!-- gen:dashboard-roster-head-end -->\n"
        "</tr></thead><tbody>\n"
        "              <!-- gen:dashboard-roster-body-start -->\n<!-- gen:dashboard-roster-body-end -->\n"
        "</tbody></table>\n"
        "</body></html>\n",
        encoding="utf-8",
    )

    (root / "README.md").write_text(fixture_name + " — README.\n", encoding="utf-8")
    (root / "CLAUDE.md").write_text(fixture_name + " — CLAUDE context.\n", encoding="utf-8")

    for name in GENERATORS:
        proc = subprocess.run(
            [sys.executable, str(root / "System_Config" / name)],
            capture_output=True, text=True, encoding="utf-8",
        )
        if proc.returncode != 0:
            raise RuntimeError(f"_build_clean_fork: {name} failed: {proc.stdout}{proc.stderr}")

    return root


def self_test():
    failures = []

    def check(label, cond, detail=""):
        if not cond:
            failures.append(f"{label}: {detail}")
        else:
            print(f"white_label_check: self-test fixture ok: {label}")

    with tempfile.TemporaryDirectory() as tmp:
        # Fixture 1: clean fork, wcag-harness with a single active role
        # (roles overridden down to just `coder`, written into the fork's
        # own presets.json so the roster/preset-mismatch check stays
        # self-consistent) — a genuinely smaller roster than fixture 2, not
        # just a same-shaped fork under a different preset name.
        root1 = _build_clean_fork(tmp, "CleanOne", "wcag-harness", roles=["coder"])
        errors1 = audit(root1, "CleanOne", "wcag-harness")
        check("clean fork (wcag-harness, coder only)", errors1 == [], errors1)
        exercise_errors = _exercise_fork(root1)
        check("fork runs selected coder and default gates", exercise_errors == [], exercise_errors)

        # Fixture 2: clean fork, design-harness (same overlay, different
        # gate/skill/role_notes content).
        root2 = _build_clean_fork(tmp, "CleanFour", "design-harness")
        errors2 = audit(root2, "CleanFour", "design-harness")
        check("clean fork (design-harness)", errors2 == [], errors2)

        # Fixture 3: deliberately-stale old-name text (a rename pass that
        # missed one file) must be caught.
        root3 = _build_clean_fork(tmp, "StaleName", "wcag-harness")
        (root3 / "README.md").write_text("StaleName — leftover Agentic Light reference.\n", encoding="utf-8")
        errors3 = audit(root3, "StaleName", "wcag-harness")
        check(
            "stale old-name text is caught",
            any("old identity remains in README.md" in e for e in errors3),
            errors3,
        )

        # Fixture 4: roster/preset mismatch (an extra active role not in
        # the preset's own roster) must be caught.
        root4 = _build_clean_fork(tmp, "RosterMismatch", "wcag-harness")
        roster4 = json.loads((root4 / "System_Config" / "agent-roster.json").read_text(encoding="utf-8"))
        roster4["roles"]["curator"]["active"] = True
        (root4 / "System_Config" / "agent-roster.json").write_text(json.dumps(roster4, indent=2), encoding="utf-8")
        (root4 / "agents" / "curator.md").write_text(
            "---\nname: curator\ndescription: curator for RosterMismatch.\ntools: Read\n---\n# curator\n",
            encoding="utf-8",
        )
        errors4 = audit(root4, "RosterMismatch", "wcag-harness")
        check(
            "roster/preset mismatch is caught",
            any("active roster" in e and "!= preset roster" in e for e in errors4),
            errors4,
        )

        # Fixture 5: generated-output staleness (the preset's own
        # description: edited post-generation, so the already-rendered
        # dashboard.html preset card disagrees with presets.json) must be
        # caught by _check_generated_output's gen_site.py --check call.
        # (Not an agents/*.md edit: gen_site.py's dashboard build no longer
        # reads per-agent descriptions -- that table moved to
        # gen_governance.py's GOVERNANCE.md -- so mutating coder.md would
        # only flip gen_governance.py stale, not gen_site.py.)
        root5 = _build_clean_fork(tmp, "StaleOutput", "wcag-harness")
        presets5 = json.loads((root5 / "System_Config" / "presets.json").read_text(encoding="utf-8"))
        presets5["wcag-harness"]["description"] = "a materially different description now."
        (root5 / "System_Config" / "presets.json").write_text(json.dumps(presets5, indent=2), encoding="utf-8")
        errors5 = audit(root5, "StaleOutput", "wcag-harness")
        check(
            "generated-output staleness is caught",
            any("generated output stale (gen_site.py)" in e for e in errors5),
            errors5,
        )

        # Fixture 6: a fork must retain the scripts that build context and
        # assemble the provider-neutral prompt, not only generated pages.
        root6 = _build_clean_fork(tmp, "MissingRuntime", "wcag-harness")
        (root6 / "System_Config" / "context_packet.py").unlink()
        errors6 = audit(root6, "MissingRuntime", "wcag-harness")
        check(
            "missing context runtime is caught",
            any("missing runtime script: System_Config/context_packet.py" in e for e in errors6),
            errors6,
        )

    if failures:
        print("white_label_check: self-test FAILED:")
        for f in failures:
            print(f"  {f}")
        sys.exit(1)
    print("white_label_check: self-test OK")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("root", nargs="?", default=".")
    parser.add_argument("--name")
    parser.add_argument("--preset")
    parser.add_argument("--old-name", default="Agentic Light")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    if not args.name or not args.preset:
        parser.error("--name and --preset are required unless --self-test is used")
    errors = audit(args.root, args.name, args.preset, args.old_name)
    if errors:
        for error in errors:
            print(f"white_label_check: FAIL: {error}")
        return 1
    print(f"white_label_check: PASS: {args.preset} white-label contract valid")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
