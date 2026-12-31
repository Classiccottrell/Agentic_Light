# Agentic Light — Orchestrator Context

Lighter sibling of the parent workspace: Obsidian second brain + dev pipeline
+ self-bootstrapping. Private context collection can opt into a macOS daily,
Monday, and Friday cadence. `README.md` is the overview; `System_Config/README.md`
documents every script and keeps the file map.

## Agent Coordination

Read [AGENT_COORDINATION.md](AGENT_COORDINATION.md) before taking ownership,
editing in parallel or handing work to another assistant. It governs task leads,
file ownership, preservation of existing work, handoffs and shared approval gates
for whichever providers this harness already enables.

## Parallel Dispatch Ceiling

At most **4 subagents run concurrently**. Each one carries its own context and
cost, so a wide fan-out multiplies spend while the lead loses the ability to
review results. Run larger jobs in waves of at most 4; do not use forks or
resumes to get around the limit. Raising it needs the workspace owner's
approval. Documented guidance, not enforced: the launcher makes one provider
call per run and has no counting point. Set any provider-side concurrency
option to 4 or fewer.

## Build / Run

On Windows use `python` or `py -3` wherever a command says `python3`.

- `python3 bootstrap.py` — interactive, idempotent scaffold and provider configuration; `--check` is the read-only doctor.
- `python3 System_Config/test_all.py` — every test suite. Run it and `python3 System_Config/healthcheck.py` before a PR; GitHub Actions runs `test_all.py` on each push and PR.
- `python3 pipeline/run.py "<task>" /path/to/target/repo` — skill routing → coder → gates from `pipeline/gate-config.json` (eslint+playwright on an unspecialized fork) → human gate → draft PR. Contract: `pipeline/README.md`.
- `python3 System_Config/specialize.py --preset <name>` — turn the template into one harness (roster, gates, skills).
- Every other `System_Config/` script (`context*.py`, `memory_*.py`, `monday_init.py`, `install_context_cadence.sh`, …): usage and flags are in `System_Config/README.md` under "Scripts".

## Provider Contract

`bootstrap.py` stores enabled providers, priority and optional models in the
ignored, mode-`600` `.agentic-light.conf`, parsed as data and never sourced.
Priority must be an exact ordering of enabled providers; anything else fails
validation. `AGENTIC_LIGHT_PROVIDERS`, `AGENTIC_LIGHT_PRIORITY`, and
`AGENTIC_LIGHT_MODEL_<PROVIDER>` override local values.

Resolution picks the first enabled executable in priority order before
launch. A provider that starts owns that task's result: no retry, queue, or
scheduler. One pipeline task runs in the foreground per target repository.
Legacy `AGENT_TYPE`/`CLAUDE` adapter variables remain for older scripts.

Claude has wrapper-enforced file-tool, permission, time, and budget controls.
Gemini runs with `--sandbox --approval-mode auto_edit --add-dir "$BRAIN"` (the
`--add-dir` flag is required — `agy` silently ignores `cwd` for writes without
it). Codex runs through `codex exec --sandbox workspace-write`. Ollama is
inference-only and the write workflow fails fast with exit 64. Every executed
adapter has a wall-clock watchdog; only Claude has a dollar budget flag.

## Cross-Platform Constraints

`System_Config/test_encoding.py` enforces the encoding rules below.

- Python 3.9+ stdlib only — no third-party dependencies. No `match`
  statements, `X | Y` type hints, or other 3.10+ APIs (`Path.hardlink_to`
  included); `Path.is_relative_to` is fine.
- Every script: `ROOT = Path(__file__).resolve().parent.parent` at the top —
  relocatable, no hardcoded absolute paths; `pathlib.Path` throughout.
- UTF-8 everywhere: `encoding="utf-8"` on every `open()`/`subprocess` call;
  `newline="\n"` on every write; reconfigure stdout/stderr to UTF-8 inside
  each `if __name__ == "__main__":` block, never inside `main()`.
- Atomic writes: `tempfile.mkstemp()` + `os.replace()`.
- Resolve external tools with `shutil.which()` — Windows npm/gh/claude/gemini/
  codex are usually `.cmd` shims.
- Fail fast, fail loud: `main()` returns nonzero on any hard failure, called
  as `sys.exit(main())`; let unexpected exceptions surface as tracebacks.
- Invoke every script as `python script.py`; Windows has no execute bit.

## The 4 Karpathy Agentic Coding Principles

1. **Think Before Coding** — state assumptions and surface trade-offs before editing.
2. **Simplicity First** — write the minimum code required, eliminate speculative abstractions.
3. **Surgical Changes** — touch strictly the requested code, no drive-by refactoring.
4. **Goal-Driven Execution** — define explicit success criteria, verify with tests.

## Agent Roster

Six roles live in `agents/*.md` (architect, coder, creative-director, curator,
eng-manager, qa); scope and risk are rendered in `GOVERNANCE.md`, and the
active set in `System_Config/agent-roster.json`. `archivist` and `rally` are
**excluded by design** — Agentic Light has no archival pipeline and no
rally/broadcast agent; do not add them.

## Creative director visual guidance

For new web/UI concepts, substantial visual redesigns and generic-layout critique,
dispatch `creative-director` with the workspace-local path
`System_Config/vendor/taste-skill/SKILL.md`. The role reads the pinned skill and
only relevant references on demand; do not paste the full payload into every
prompt or add it to the generic coder skill router. Existing design systems,
accessibility, user intent and the role's risk contract govern. Direction-only
work produces a coder handoff; full build loops require that task scope.
See `agents/creative-director.md` for script and verification boundaries.

## `.obsidian/` Is Shipped

Vault config (`app`, `appearance`, `core-plugins`, `community-plugins`,
`graph` JSON) is committed so every clone opens in Obsidian with zero setup;
per-machine `workspace*.json` stays ignored. Obsidian is optional — nothing in
the pipeline depends on it.
