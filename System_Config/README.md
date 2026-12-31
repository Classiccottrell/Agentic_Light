# System_Config

Scripts and configuration for Agentic Light. **No launchd/cron — every
script here runs by hand; that's the only way it runs in Agentic Light.**

## Creative director visual guidance

`vendor/taste-skill/` is an unchanged copy of Leonxlnx's MIT-licensed
[design-taste-frontend](https://github.com/Leonxlnx/taste-skill), pinned to commit
`6010f91a9935f1c167dfc500fb1a475681892e6b`; the repository-root `LICENSE` is retained.
Updates are manual after reviewing the upstream diff and scripts.

`agents/creative-director.md` selectively loads it for visual concepts, substantial
redesigns and layout critique. It stays outside `skills/` and the generic router,
so small maintenance and nonvisual tasks do not inherit its broad trigger or full
build loop. Existing brand/design systems and accessibility take precedence.
External searches and implementation scripts stay with the authorized coder
handoff; the creative director's existing risk metadata is unchanged.

Node 22+ is needed for the optional browser scripts. Prefer approved project
preview/browser tooling. The bundled local-file inspector serves cwd, including
dotfiles and symlink targets: use only an isolated static export without secrets
or symlinks. Before a draw, set `TASTE_SKILL_HISTORY` to a project-local
`.taste-skill/history.json`. Asset queries must use public terms; preserve source
licences and credits. Taste checks supplement existing checks and QA. No script,
network request, global installation or background job runs automatically.

## File map

Every `.sh`, `.py` and `.json` file directly under `System_Config/` is named
here. `healthcheck.py` compares this block with the directory and warns on
drift (`agent-roster.json` is a runtime artifact and stays unlisted).

```
config.py · brain_lock.py · test_brain_lock.py · test_brain_lock_adoption.py · test_providers.py · mcp.defaults.json · new_agent.py · logs/.gitkeep
monday_init.py · friday_process.py · daily_ingest.py · run_agent.py · test_run_agent.py
context_collect.sh · context_collect.py · context_discover.py · context_intake.py · context_weekly.py · context_weekly_curate.py · context_auto_summary.py · context_mempalace.py · context_cadence.py
install_context_cadence.sh · test_context_cadence.py · test_context_collect.py · test_context_discover.py · test_context_intake.py · test_context_weekly.py · test_context_weekly_curate.py · test_context_auto_summary.py · test_context_mempalace.py · test_context_schedule.sh
log_session.py · test_session_spool.py · test_session_records.py · route_skill.py · context.py · context_packet.py · context_handoff.py · test_context_packet.py · test_encoding.py · test_healthcheck_map.py · test_all.py (runs every suite)
context_catalog.py · context_curate.py · context_validate.py · test_support.py (shared test-fixture helper, not a test itself) · context-sources.example.json
test_context_catalog.sh · test_context_curate.sh · test_context_curate.py · test_context_layer.sh · test_context_packet_profiles.sh · test_context_search.sh (bash harnesses for the Python context modules, kept as-is)
specialize.py · presets.json
agent-roster.schema.json · agent-roster.example.json
gate-config.schema.json · gate-config.example.json
memory_index.py · memory_search.py · preset_audit.py · white_label_check.py
gen_site.py · gen_preset_pages.py · gen_governance.py · healthcheck.py · dashboard.py
notify.py · .notify.env.example
```

## Scripts (this batch)

- **`config.py`** — shared, relocatable configuration module (a library, not
  a CLI); every script that needs it imports it (`import config`, or, from
  outside `System_Config/`, `sys.path.insert(0, ".../System_Config"); import
  config`). Derives `WORKSPACE`, `BRAIN`, `RAW`, `LOG_DIR` from its own file
  location (`Path(__file__)`). Reads the bootstrap-generated, non-secret
  `.agentic-light.conf` without evaluating it; `resolve_agent_provider()`
  then selects the first enabled, installed provider in explicit priority
  order: Claude, Gemini (`agy` command alias supported), Codex, or Ollama —
  called explicitly by whichever script actually needs a resolved provider
  (e.g. `run_agent.py`), not automatically on import (Python import has no
  side effects, unlike bash's `source`). Environment overrides are
  `AGENTIC_LIGHT_PROVIDERS`, `AGENTIC_LIGHT_PRIORITY`, and
  `AGENTIC_LIGHT_MODEL_<PROVIDER>`. Bootstrap collects the same values with
  terminal checkbox-style yes/no prompts, a comma-separated priority text
  field, and one optional model text field per enabled provider, then writes
  them to ignored `../.agentic-light.conf` with mode `600`. The config is
  parsed as text, never evaluated. Legacy `AGENT_TYPE` and `config.CLAUDE`
  consumers remain supported; after resolution, `config.CLAUDE` aliases the
  selected executable even when the provider is not Claude.
  Enabled and priority lists are validated strictly: priority must contain
  every enabled provider exactly once, in the requested order.
  Provides `validate_config()` (never raises — returns `True`/`False`;
  called explicitly by `monday_init.py`/`daily_ingest.py` before their own
  logic, warning on failure — the explicit equivalent of what bash's
  automatic `source`-time side effect used to give every caller for free).
  Provides `acquire_lock(lock_dir, max_age=3600)`, an atomic-`mkdir` lock
  (a context manager) shared by the scripts below — a lock older than
  `max_age` seconds is treated as abandoned by a killed/crashed run and
  reclaimed once. That helper now guards only `pipeline/run.py`'s
  per-target-repo run lock; every `brain/` writer takes the shared
  `brain_lock.py` instead (below). Provides `ensure_current_week_raw_folder()`, an idempotent
  `mkdir -p` of the current ISO week's `brain/raw/YYYY/Wnn label/` folder;
  called by both `monday_init.py` and `daily_ingest.py` so a note always has
  somewhere to land regardless of which script runs first. `week_info()`
  factors out the shared Monday-anchored ISO week math (year/week/label)
  that `ensure_current_week_raw_folder()` and `monday_init.py`'s own
  Sprint/Quarter/note-path derivation both build on. `date_offset()` and
  `week_info()` compute everything via `datetime`/`date.isocalendar()`
  directly — no shell-out to a `date` binary, so there's no BSD-vs-GNU
  compatibility concern left to keep.
- **`mcp.defaults.json`** — provider-agnostic MCP server template. Copy to
  `../.mcp.json` and populate `mcpServers`; `bootstrap.py` does this
  automatically on first run if `.mcp.json` is absent.
- **`new_agent.py`** — `new_agent.py <name> "<scope>" [--write]`. Scaffolds
  `agents/<name>.md` with frontmatter (`name`/`description`/`tools`/`risk`/
  `model`); `risk` starts all-`false` — set it to the new role's real blast
  radius before relying on it (see `agents/README.md`). Dry-run by default;
  refuses to overwrite an existing file.
- **`logs/`** — script output lands here. `.gitkeep` tracks the empty dir.

- **`run_agent.py`** — library module (not a CLI; `import run_agent as ra`).
  Provides `ra.run_agent("<prompt>", log=None, brain=None)`: a thin wrapper
  around the resolved agent CLI (`config.AGENT_COMMAND`/`config.AGENT_PROVIDER`,
  set by `config.resolve_agent_provider()`, called internally on every
  invocation) with a wall-clock watchdog (`MAX_SECONDS`, default 300s) and a
  Claude-only budget cap (`MAX_BUDGET`). cwd defaults to `config.BRAIN`
  (override via the `brain=` argument). The Claude adapter allows file tools, denies Bash/web and
  other escape tools, and uses `acceptEdits`; Gemini uses
  `--add-dir "$BRAIN" --sandbox --approval-mode auto_edit` (`--add-dir` is
  required — `agy` silently ignores process cwd for writes without it,
  landing them in `~/.gemini/antigravity-cli/scratch/` instead); Codex uses
  `exec --sandbox workspace-write`. Ollama is inference-only, so write
  workflows reject it with exit 64 without invoking it. The watchdog runs
  on a background `threading.Thread` against the actual `subprocess.Popen`
  object (`proc.terminate()`, then `proc.kill()` after a 20s grace period if
  the process hasn't exited) — no raw PID re-signaling, so there's no
  PID-reuse race to guard against (the bash original's sentinel-file
  handshake existed specifically to avoid that race; Python's `Popen`
  handle makes it structurally impossible). Configured models are passed
  with each executable CLI's native model flag.
  Provider fallback happens only before launch when an executable
  is missing; a launched command's non-zero exit is returned without retry.
  Each call runs one foreground task and waits for it. No provider adapter
  schedules work or creates a background retry.
- **`test_providers.py`** — fake-binary shell check for exact Gemini/Codex
  argv and model mapping (both the `--model`-set and default sub-branches),
  strict list validation, pre-launch fallback, single-invocation/no retry
  behavior, no-executable exit 127, and Ollama write-workflow refusal. Chains
  `test_run_agent.py` at the end (as a fresh subprocess), so
  `python3 System_Config/test_providers.py` remains the single entrypoint.
- **`test_run_agent.py`** — regression test for the gemini/agy `--add-dir`
  write-confinement fix: stubs `agy` to emulate the real binary's
  cwd-ignoring write behavior, asserts a write lands in `$BRAIN` with the fix
  present, then filters the `--add-dir` line out of a copy of
  `run_agent.py`'s own source (a plain Python line-filter, not `sed`
  — `--add-dir` is deliberately kept on its own source line specifically so
  this line-deletion mutation stays syntactically valid Python) and asserts
  the write escapes into a scratch stand-in instead (negative control
  proving the test would have caught the original bug). Not run standalone;
  invoked by `test_providers.py`.
- **`monday_init.py`** — weekly initializer. Creates
  `brain/weekly_logs/YYYY/YYYY-Www.md` from the template, creates
  `brain/raw/YYYY/Wnn label/` (via `config.ensure_current_week_raw_folder()`),
  and adds a row to `brain/weekly_logs/YYYY Master Note.md`'s Weekly Index
  (backup → text-replace insert before the sentinel → validate row-count
  didn't drop → rollback). Implements **Vacation Recovery**: if the most
  recently logged week is more than 7 days behind the current week, inserts
  exactly one synthetic catch-up row (`catch-up`, weeks-skipped count) before
  resuming normal weekly notes. Date/week math goes through
  `config.week_info()` (a Monday-anchored ISO week helper, no shell-out to
  `date`); `config.resolve_agent_provider()`/`config.validate_config()` run
  first (warn-only), the explicit equivalent of what bash's automatic
  `source`-time side effect used to give every caller for free.
  Takes the shared brain lock in **wait** mode (`BRAIN_LOCK_WAIT`, default
  900s); on timeout it raises a local notice and exits 75 without writing.
  `--dry-run` (or `DRY_RUN=1`) preview. `--self-test` covers ISO-week edge cases (a Sunday anchoring back
  to Monday, a month-crossing label, the 2025-12-29 → 2026-W01/Q4 ISO-year
  rollover) plus a real isolated-workspace dry-run/write/idempotency/
  vacation-recovery integration run.
- **`friday_process.py`** — weekly close-out. Appends a close-out line to
  the week's `## Agent Sessions` section (or the legacy `## Claude Sessions`
  heading, matched for compatibility with pre-rename notes; a plain Python
  line-scan port of the equivalent awk), fills the Master Note row's
  Summary cell — rewrites every row whose trimmed 2nd `|`-delimited field
  matches the week tag, leaving every other line byte-identical (backup →
  rewrite → validate → rollback, same backup-kept-on-failure discipline as
  `monday_init.py`'s Master Note edit). Differs from `monday_init.py` in
  two ways: validation requires the row count to stay *exactly* equal
  (`monday_init.py` only requires it not to *drop*, since a legitimate
  insert grows it), and a "no row matched the week tag" outcome here
  also keeps the backup (logged as a WARNING, not a validation failure).
  Optional `[YYYY-Www]` positional argument
  (defaults to the current ISO week). Takes the shared brain lock in
  **wait** mode for the whole write phase — the context-cadence hooks, the
  note read, the close-out stamp and the Master Note edit — and the
  "already closed out" check runs under it, so a second run that waited
  sees the first run's stamp and exits; timeout = local notice + exit 75,
  nothing written. `--dry-run` (or `DRY_RUN=1`) takes no lock and writes
  nothing; `--self-test` covers
  the stamp/rewrite logic directly plus a real isolated-workspace run. No
  microsite regen and no GitHub Pages publish here.
- **Private context cadence** — `context_collect.sh` reads only the ignored,
  explicit `context-sources.local.json`, producing hash-only source records
  under ignored `brain/context/`. `context_weekly.py` links existing weekly
  notes separately to extracted AI sessions and gathered context;
  `context_auto_summary.py` writes Friday's count-based overview. The Python
  daily, Monday, and Friday entry points invoke these hooks without blocking
  their primary jobs. `CONTEXT_MEMPALACE_BIN` optionally refreshes a private
  local MemPalace index. `install_context_cadence.sh` installs the three macOS
  launchd jobs, and bootstrap offers the same opt-in installation.
  Intake, weekly views and MemPalace staging audit lexical ancestors and reject user-controlled
  symlinks, hardlinks, special files and files owned by another user. Reads use
  bounded descriptors and verify identity/size/timestamps before returning data;
  directory redirects are checked before creating any weekly output. Limits:
  2 MiB manifests/generated intake files, 64 MiB per raw source, 512 sources and
  128 MiB of initial source sizes per intake or MemPalace batch; weekly record scans stop at
  4096 directory entries, generated archives at 1 MiB and weekly notes at 128 KiB.
  Refused inputs require inspection; they are never silently truncated. These
  checks do not isolate malicious same-user directory races, impose aggregate
  resource quotas or make the multi-file weekly update transactional. External
  vault lock coordination and MemPalace descendant cleanup still need review.
  Miner output is discarded rather than captured; each invocation has a
  300-second direct-child deadline, without aggregate or process-tree limits.
- **`brain_lock.py`** — one shared stdlib write lock for `brain/`, at
  `System_Config/logs/brain.lock.d` (PID file). Modes: skip → rc 1 for any
  existing lock; wait → bounded monotonic timeout, rc 2; config errors → rc 3.
  Existing dead, empty, malformed or special PID entries are never reclaimed
  or swept. Quiesce all writers/children, inspect ownership, then remove only
  the PID and empty directory deliberately; never use age alone or recursive deletion.
  Same-process, same-thread nesting is counted; threads, forked children and
  descendants cannot acquire/release an owner's lock through inherited state
  or environment. A process-local mutex serializes ownership publication/release
  and resets after fork. SIGKILL/power loss can leave a lock for manual recovery.
  `guard(name, mode, timeout)` releases on exceptions; wait timeout produces a
  deduplicated local desktop notice, never a webhook. Test overrides are gated
  by `BRAIN_LOCK_TEST=1` and restricted under the system temporary directory.
  `run --mode wait --timeout N -- <command>` holds the lock for an external
  command; that command must not invoke another lock-taking writer.
  All source-of-truth writers use the shared lock: daily ingest (skip),
  Monday/Friday (wait), context writers (short wait), and session logging
  (brief wait then spool). Derived SQLite/index caches retain their own contracts.
  `context_collect.sh` delegates to `context_collect.py`; fixed known context
  writer mains compose in-process while an outer job owns the lock, preserving
  failure isolation without granting sibling subprocesses lock authority.
- **`test_brain_lock.py`** / **`test_brain_lock_adoption.py`** — isolated
  acquisition/release, bounded waits, fail-closed stale/special entries, thread
  publication, fork/descendant refusal, same-thread nesting, contention, real
  writer adoption, in-process cadence, and session-spool replay regressions.
- **`log_session.py`** — launcher-level session logger (deterministic, no
  AI call). `log_session.py --provider <name> --role <role> --status
  <exit-code> --reason <exit|timeout|signal|refused> [--note <path>]`
  appends one line under the current week's `## Agent Sessions` heading
  (also matches the legacy `## Claude Sessions` heading). If the default
  current-week note doesn't exist yet, it runs `monday_init.py` first
  (stdout redirected to stderr) to create the full templated note — plus
  the same raw folder and Master Note index row a manual run adds — then
  appends. It used to skip instead, to avoid writing a bare stub note
  missing the template's sections, but that silently dropped runs from the
  audit trail. An explicit `--note` path (or its env equivalent
  `LOG_SESSION_NOTE`, which `pipeline/test_pipeline.py` sets so fixtures
  never write into `brain/`) is never auto-created. When supplied with a
  task, target repository, run ID, branch, and pipeline log, it also writes
  one typed `brain/records/sessions/` record and links that record from the
  weekly line. `LOG_SESSION_RECORDS_DIR` provides the equivalent isolated
  fixture destination. Record publication checks lexical ancestors, requires
  owned single-link regular existing records/provenance logs and reads existing
  records through the bounded identity-checked helper. Records are capped at
  64 KiB and normalized metadata fields at 16 KiB each. A closed private temporary
  is installed without replacing an existing or concurrently created human draft.
  These cooperative checks do not provide a cross-vault mutex or protect against
  hostile same-user directory races. Metadata rendering and legacy weekly-note
  writes still require integration review. If
  `monday_init.py` fails or the note is still missing, it prints a warning
  to stderr and exits 0 (logging never fails the pipeline). Writes take the
  shared brain lock with a short wait (`BRAIN_LOCK_HOOK_WAIT`, default 5s).
  If a long ingest holds it, the whole entry (session record + note line)
  is **spooled** as a closed mode-600 JSON file, atomically published as
  `System_Config/logs/log_session.pending.entry.*`
  (outside `brain/`), the script exits 0, and the next writer that holds the
  lock — `log_session.py` itself, `daily_ingest.py`, or `friday_process.py` —
  flushes a snapshot of published entries first (`log_session.flush_pending()`);
  `healthcheck.py` WARNs while any are still waiting. An entry that cannot be replayed
  is parked in `log_session.pending.failed` before acknowledgement. Failed
  publications remain hidden `.log_session.pending.writing.*` files for inspection.
  Legacy append files (including historical `.flushing.<pid>` crash files)
  remain in place, tracked by inode, byte offset, and prefix
  hash so an old open writer can append safely after a drain. A crash between
  note write and acknowledgement can replay an entry; delivery is at least once,
  without a cross-file transaction or fsync durability guarantee. A child of a lock holder
  spools as well; only the owning process/thread may nest directly. `pipeline/run.py`'s own
  `pipeline/logs/.run.*.lock` is a per-target-repo run lock, not a brain
  lock. `--self-test` runs
  its own checks against temp fixtures (including a temp copy of the
  workspace scripts for the auto-init path; the real vault is never
  touched). Called once by `pipeline/run.py` after the coder step completes.
- **`route_skill.py`** — deterministic relevance-ranked skill router (no
  LLM call, stdlib only). `route_skill.py "<task description>"` (or pipe the
  task on stdin) scans `skills/*/SKILL.md` frontmatter (`name`/`description`
  only — ignores Claude-specific fields like `disable-model-invocation`, per
  `docs/AGENT_AGNOSTIC_REVIEW.md`) and prints matching skill directory paths, one
  per line, most relevant first. Task and skill text are lowercased, split
  on non-alphanumerics, lightly stemmed (plurals, `-ing`), and filtered
  through one short `STOPWORDS` list (function words plus generic task
  verbs/nouns like `write`/`fix`/`page`/`file`); tokens of 2+ chars survive,
  so `dbt`/`ui`/`css` still count. Each shared token scores its inverse
  document frequency across the scanned skills (a word in every Figma
  description counts for little, `wcag` for a lot), x3 when it is one of the
  skill's own name tokens (frontmatter `name` or dir name), plus a bonus
  when the whole skill name appears in the task. Skills scoring below
  `MIN_SCORE` are dropped (only once `MIN_SCORE_SET`+ skills are scanned —
  a tiny `skills-selected.json` fork routes any token hit), and so are
  skills scoring under `RELATIVE_FLOOR` (40%) of the top match, which got
  in on one shared word; the rest sort by score descending, ties by dir
  name — so `pipeline/run.py`'s first-N cap keeps the most relevant N.
  `--verbose` prints each match's score on stderr. A skill may declare an optional `requires:` frontmatter field
  (single-line, comma-separated, e.g. `requires: figma-mcp, some-tool`;
  bracketed `[a, b]` also accepted — multi-line YAML list items are not
  parsed, same limitation as `name`/`description`). `--verbose` reports a
  matched skill's declared `requires:` verbatim on stderr; for a skill that
  doesn't declare one, it falls back to noting when the description
  mentions a tool/MCP dependency (e.g. Figma) this script can't verify is
  available. If `System_Config/skills-selected.json` exists (see
  `specialize.py` below), the scan is restricted to only its `"selected"`
  dirs; a missing file scans all of `skills/`. `--self-test` / `--skills-dir
  <path>` for testing against a fixture dir instead of the real `skills/`.
- **`context_packet.py`** — bounded, provider-neutral resume packet. It reads
  `ROADMAP.md`, the active preset, the latest dated weekly note, and
  deterministic keyword matches. `AGENTIC_LIGHT_CONTEXT_MAX_LINES` and
  `AGENTIC_LIGHT_CONTEXT_MAX_BYTES` cap output; Markdown remains the source of
  truth and the packet is derived output. Truncation is byte-exact
  (`text.encode("utf-8")[:max_bytes]`, written to stdout via
  `sys.stdout.buffer` — never `print()` — since the cut can legitimately land
  mid multi-byte UTF-8 sequence), not a character slice — Python's `s[:N]`
  (like bash's `${s:0:N}`) counts characters, so a tiny `MAX_BYTES` override
  against multi-byte content (this repo's own em dashes) could silently
  exceed its budget on a naive port. `pipeline/run.py` prepends this script's
  output to the coder prompt, labeled `Resume context packet:`, opt-in only
  (`AGENTIC_LIGHT_CONTEXT_PACKET=1`, or automatically when the pipeline's
  target repo resolves to this workspace's own root) — never injected into an
  unrelated external target repo by default.
- **`context_validate.py`** / **`context_catalog.py`** — validate typed
  `brain/records/` Markdown and build disposable `brain/index/catalog.json`
  and `brain/index/links.json` projections. Markdown stays canonical; broken
  links, duplicate IDs, missing provenance, and invalid record sections fail
  validation.
- **`context.py`** — app-agnostic entrypoint: `validate`, `catalog`, `packet`,
  `handoff`, and `curate <record> --suggest|--review|--apply`. Profiles restrict packet
  context roots and explicit includes; curation proposes links from records
  and applies only high-confidence AI-authored links while recording an AI
  session. Pipeline-created session records are curated automatically.
- **`test_context_layer.sh`** — end-to-end fixture covering record validation,
  frontmatter/body links, curation, FTS excerpts, bounded packets, unrelated
  profiles, broken links, duplicate IDs, stale embedding dimensions, Ollama
  absence, Unicode byte caps, and raw-source immutability.
- **`test_context_packet.py`** — fixture tests for `context_packet.py`,
  run against a scratch fixture directory via `context_packet.py`'s own
  `--root` flag (no need to copy the script into a fake tree, unlike the
  original bash fixture, which predated that flag): a tiny
  `AGENTIC_LIGHT_CONTEXT_MAX_LINES`/`AGENTIC_LIGHT_CONTEXT_MAX_BYTES`
  budget against a synthetic `ROADMAP.md` with a dense multi-byte (em dash)
  first line stays under budget byte-for-byte (not just character-for-byte —
  the scenario that would have passed on the old buggy line), and the default
  budget preserves every provenance header. Captures the child's stdout as
  raw bytes (no `encoding=` on `subprocess.run`) since the byte-exact cut can
  legitimately land mid multi-byte UTF-8 sequence, which would raise under
  strict text-mode decoding — a deliberate, documented exception to this
  repo's usual "encoding=utf-8 on every subprocess" rule.
- **`test_encoding.py`** — AST-based lint (no test framework, matches this
  repo's own `--self-test` convention) proving CLAUDE.md's Cross-Platform
  Constraints hold across every `.py` under `System_Config/`, `pipeline/`,
  `bootstrap.py`, and `skills/skills.py`: `encoding=` on every text-mode
  `open()`/`os.fdopen()`/`Path.open()`/`read_text()`/`write_text()` and
  text-mode `subprocess.*` call (binary modes exempt); `newline=` on every
  write-mode `open()`/`os.fdopen()` (not `write_text()` — its own `newline`
  parameter is Python 3.10+ only, past this repo's 3.9 floor); and a
  `sys.stdout`/`sys.stderr` UTF-8 `reconfigure()` inside every
  `if __name__ == "__main__":` block, never inside `main()` itself (would
  crash under `healthcheck.py`'s in-process `--check` capture, which
  redirects `sys.stdout` to a `StringIO`). Vendored skill payloads under
  `skills/<dir>/` are out of scope by design — none currently ship any `.py`
  at all (only `skills.py` itself and one vendored `.sh`).
- **`test_all.py`** — runs every suite in one command and prints a
  PASS/FAIL/SKIP line per suite: each `System_Config/test_*.py` (not the
  `test_support.py` helper), each `System_Config/test_*.sh` (SKIP when `bash`
  is not on PATH), `pipeline/test_pipeline.py`, and the `--self-test` mode of
  every other `System_Config/*.py` that has one (`route_skill.py`,
  `white_label_check.py`, `specialize.py` and the rest). Shows the last 30 lines of each failing
  suite and exits nonzero on any failure. `-k TEXT` runs only suites whose
  path contains `TEXT`. `.github/workflows/tests.yml` runs it on every push
  and pull request (Python 3.9 on ubuntu-24.04, 3.13 on ubuntu-latest and
  macos-latest).
- **`preset_audit.py`** — stdlib-only validation of preset roles, gates, skills,
  and focused role-note overlays. For `design-harness`/`wcag-harness`
  specifically, also validates the optional `role_capabilities`/
  `role_handoff` maps: keys must exactly match `role_notes`'s keys, each
  role's capabilities must be a non-empty, duplicate-free subset of
  `agent-roster.schema.json`'s capability enum (read live, falling back to
  the hardcoded 4 if unreadable), and each handoff target must be one of the
  preset's active roles or `"orchestrator"`. Any preset's `role_notes`/
  `role_capabilities`/`role_handoff` map is also checked for an inactive-role
  key. Also validates every `agents/*.md`'s `risk` frontmatter: exactly
  `read_only`/`destructive`/`idempotent`/`external_side_effects`, each
  `true`/`false`, consistent with its `tools` (`read_only: true` forbids
  Write/Edit/Bash/NotebookEdit and `destructive: true`; `read_only: false`
  needs one of them; `external_side_effects: true` needs Bash).
  `healthcheck.py` runs it as a hard contract check.
- **`white_label_check.py`** — non-destructive audit for a specialized fork.
  It checks active roles against the selected preset, pruned agent files,
  selected skills, and old/new identity text — plus, via
  `_check_generated_output()`, that `gen_governance.py`/`gen_site.py`/
  `gen_preset_pages.py --check` all pass inside the fork (each resolves its
  own root via `__file__`, so no cwd gymnastics; a missing generator script is
  itself a finding). It never deletes or rewrites — `_check_generated_output`
  only shells out to each generator's own read-only `--check` mode.
  `--self-test` builds 5 real forks under `_build_clean_fork()` (copies this
  repo's own generator scripts + `microsite/template.html`, renaming the
  literal `"Agentic Light"` baked into their *source* — a naive white-label
  pass that only swept generated output would always fail the old-name check
  — then actually runs all 3 generators): two clean presets (`wcag-harness`
  with `["coder"]` only, `design-harness` with its full live roster — both
  read from the live `presets.json` entry, not a hand-copied paraphrase, so
  the new `role_capabilities`/`role_handoff` overlay is exercised too), a
  deliberately-stale-old-name-text failure, a roster/preset-mismatch failure,
  and a generated-output-staleness failure (an agent's `description:` edited
  post-generation so `gen_site.py --check` disagrees with the already-
  rendered `index.html`).
- **`daily_ingest.py`** — runs `config.resolve_agent_provider()`/
  `config.validate_config()` first (warn-only — same explicit equivalent of
  bash's automatic `source`-time diagnostic noted under `config.py` above;
  daily_ingest genuinely needs a provider, so this also surfaces a
  misconfiguration before scanning rather than mid-loop on the first clip),
  self-heals the current week's `brain/raw/` folder
  via `config.ensure_current_week_raw_folder()` before scanning (so a manual
  run works even if `monday_init.py` hasn't run yet this week), then scans
  `brain/raw/YYYY/Wnn label/*.md` (exactly two
  levels deep; deeper nesting WARNs and is skipped) for new clips and
  ingests each with one `run_agent.run_agent()` call, wikifying it into
  `brain/wiki/`. Its own `MAX_SECONDS`/`MAX_BUDGET` defaults (180s/$1.00,
  different from `run_agent.py`'s own 300s/$2.00 defaults) are set via
  `os.environ.setdefault()` *before* `import run_agent`, since that module
  captures both from the environment once, at import time.
  Content-hash manifest (`brain/raw/.ingested.log`, sha256-keyed) for
  idempotent re-scans; quarantines a clip after 3 failed attempts
  (`brain/raw/.failed.log`); stops the run after 2 consecutive failures
  (suspected quota/budget wall — remaining clips retry next run).
  Takes the shared brain lock in **skip** mode (a repeatable ingest: if
  another writer holds it, the run logs "skipping" and exits 0; the next
  schedule retries). The lock is pid-based, so a long ingest is never
  reclaimed automatically; a crashed owner requires deliberate recovery. `--dry-run` (or `DRY_RUN=1`) preview.
  Each agent call is recorded by `log_session.py`, which creates a typed
  session record and links it from the weekly note; the model is explicitly
  barred from editing weekly logs.
  After a clip's agent call adds a wikilink, runs `context.py ... curate
  <page> --apply` (subprocess, one per newly-linked wiki page) so cross-links
  get suggested/applied — a failed curation call WARNs and continues, never
  blocking the ingest record. (The bash original referenced an undefined
  `$ROOT` at this exact call site — under `set -u` that aborted the instant
  a real ingest ever matched a wikilink, so curation was dead code in
  practice; this port uses `config.WORKSPACE` and is the first version
  where curation actually runs, writing `## Related Context` sections and
  `brain/records/sessions/curation-*.md`.) `--self-test` exercises the same
  dedup/quarantine/wall logic with an injectable fake agent function — no
  real provider call, no spend.

- **`memory_index.py`** — `memory_index.py [--root ROOT] [--force]`. Builds
  SQLite FTS5 over the unified context catalog; `--semantic` additionally
  embeds records, wiki pages, and weekly logs via a local Ollama call
  (`POST /api/embeddings`, model `nomic-embed-text`, stdlib `urllib`) into
  `brain/wiki/.memoryfield.sqlite3` (gitignored cache, not source of
  truth — `brain/wiki/*.md` stays canonical). Incremental: re-embeds only
  pages whose sha256 content hash changed since last index; prunes rows for
  pages deleted on disk; `--force` re-embeds everything. Each cached row also
  records the embedding model name (`model` column, alongside `dim`); a
  content-unchanged page is still re-embedded if its cached row's model
  doesn't match the configured `MODEL` (including legacy rows from before
  this column existed, which read as `NULL` and are always treated as
  stale). This is per-row, incremental invalidation rather than a full wipe
  on model change — simplest correct option given the incremental design
  already in place. Distinct, specific stderr messages for "can't reach
  Ollama at all" vs. "model not pulled" vs. a malformed/unexpected response
  body, each non-zero exit — never hangs, never an uncaught traceback. A file
  deleted between `glob()` and read (concurrent edit) is skipped with a note,
  not a crash; the DB connection sets a 30s busy_timeout for transient
  SQLite locks. `--self-test` exercises the SQLite read/write/incremental/
  prune/model-invalidation logic with a deterministic hash-based fake
  embedder, no live Ollama needed.

- **`memory_search.py`** — `memory_search.py "<query>" [--top N]` (or pipe
  the query via stdin; `N` must be >= 1, rejected otherwise). Embeds the
  query with the same Ollama call, cosine-searches `memory_index.py`'s
  SQLite cache (pure-Python linear scan, no vector-index library) — a
  row's stored `dim` is checked against the query vector's length before
  scoring, and a mismatched row (e.g. left over from a different embedding
  model) is skipped with a stderr note rather than silently truncate-compared
  — prints up to N (default 5) ranked `brain/wiki/` page paths to stdout —
  pipeable into `xargs cat`. Exits non-zero with no output if the index
  doesn't exist yet or Ollama is unreachable; never silently falls back —
  `curator`'s documented Query method (`brain/CLAUDE.md`) is the one that
  decides to fall back to `rg -l`. `--self-test` mirrors `memory_index.py`'s
  fake-embedder pattern and covers the dimension-mismatch case.

- **`gen_site.py`** — regenerates `microsite/dashboard.html`'s preset cards and
  roster-by-preset table from `System_Config/presets.json` and
  `agent-roster.schema.json`. `microsite/index.html` is a static compatibility
  redirect to the dashboard.
  `--check` exits 1 if stale (used by `healthcheck.py`); `--dry-run` prints
  the diff without writing. Stdlib-only Python 3.
- **`gen_preset_pages.py`** — regenerates one page per fork-specialization
  preset at `microsite/presets/<name>.html` (purpose, roster table, gate
  table, skills note, task-flow diagram) from `System_Config/presets.json` and
  `agent-roster.schema.json`'s fixed
  6-role set. Copies `microsite/template.html` as the scaffold (rewriting its
  sibling-relative `index.html`/`health.html` links to `../` since preset
  pages live one level down). Same CLI shape as `gen_site.py`: bare (write),
  `--check` (exit 1 if stale), `--dry-run`. Kept as a separate script from
  `gen_site.py` because it generates whole files from a template rather than
  rewriting marker blocks inside one fixed file. Stdlib-only Python 3.
  If a preset carries an optional `role_notes` object (currently
  `design-harness` and `wcag-harness` only — one or two sentences per active
  role, harness-specific, additive to that role's generic scope in
  `agents/*.md`), renders an extra "Harness-Specific Role Notes" section;
  presets without `role_notes` render byte-identical to before this field
  existed. When a preset also carries the optional `role_capabilities`/
  `role_handoff` maps (currently `design-harness`/`wcag-harness` only), each
  role's note line grows an inline `(capabilities: ...)` / `(hands off to:
  ...)` suffix; a preset lacking either field renders that role's line
  unchanged. Same rule for the optional `requires` list (currently
  `design-harness` only): rendered html-escaped as a "Requires:" line under
  Skills only when present.
- **`gen_governance.py`** — regenerates root `GOVERNANCE.md`: per-role scope
  (`<!-- gen:roles-start/end -->`, from `agents/*.md` frontmatter) and this
  fork's live gate policy (`<!-- gen:gate-policy-start/end -->`, from
  `System_Config/agent-roster.json` + `pipeline/gate-config.json`, or
  "unspecialized fork" text if neither exists yet). Everything outside those
  two marker pairs — the human sign-off gate, the audit-trail/logging
  section, the config-security section, the 4-subagent fan-out ceiling in
  "Delegation and handoff" — is fixed policy prose maintained in
  the script itself, describing mechanism that doesn't vary per fork. Same
  CLI shape as `gen_site.py`: bare (write), `--check` (exit 1 if stale),
  `--dry-run`. Stdlib-only Python 3.
  The roles section also renders a harness-specific overlay, additive below
  the generic scope table, when `System_Config/.active-preset` (written by
  `specialize.py --preset <name>`) names a preset with `role_notes` in
  `presets.json`. Absent `.active-preset` (unspecialized fork, or a fork
  specialized interactively/via env-override rather than by preset name) or
  a preset with no `role_notes` → no overlay, table unchanged. Notes render
  only for roles `active: true` in `agent-roster.json` (roster absent → no
  notes); newlines in a note are collapsed to spaces. When the active
  preset also carries `role_capabilities`/`role_handoff`, each overlay row
  grows an inline `_(capabilities: ...)_` / `_(hands off to: ...)_` suffix;
  a preset without either field renders that row unchanged (no-op guard, so
  output stays byte-identical for any preset lacking the new fields).
- **`healthcheck.py`** — layered PASS/WARN/FAIL check: directory layout,
  agent/skill roster frontmatter completeness, brain scaffolding
  (`wiki/index.md`, current weekly note, Master Note sentinel), read-only
  provider configuration/executable resolution, pipeline log recency, the
  shared brain lock (WARN on a dead holder or spooled/parked session lines), and
  doc currency (including a WARN if this README's `## File map`
  block drifts from the actual `.sh`/`.py`/`.json` files on disk;
  `test_healthcheck_map.py` covers the parser).
  Self-heals a stale `microsite/dashboard.html`, stale `microsite/presets/*.html`,
  or stale `GOVERNANCE.md` by calling `gen_site.py` / `gen_preset_pages.py` /
  `gen_governance.py`'s own `main()` functions directly, in-process, for
  real (a deliberate improvement over the bash original's subprocess calls
  now that this script IS Python too — see its own module docstring).
  Writes `microsite/status.json` + `microsite/status.js` (the payload
  `microsite/health.html` renders); `--no-write` prints the report without
  rewriting those two tracked files. Doc currency compares each file's last
  commit time (file modified time only for untracked or locally edited
  files), so a fresh clone doesn't read as stale. Deliberately never raises
  on a failing probe — a failing probe is a result to report, not a reason
  to abort (mirrors bash's `set -uo pipefail` without `-e`) — and returns 0
  (2 only for an unknown argument).
  No launchd/cron trigger and no GitHub Pages publish step — run it by hand.
  On a non-`PASS` result, calls `notify.py` with the overall status and
  pass/warn/fail counts (best-effort — never affects healthcheck's own exit).
  Also runs a heads-up config security scan (AgentShield-lite): regex-scans
  `System_Config/*.py`, `System_Config/*.json` (excluding `*.example` /
  `*.defaults.json` templates), `.mcp.json`, and any `.env`-shaped file for
  likely-exposed secrets (provider key prefixes, bare `Bearer <token>`,
  non-placeholder `*_KEY`/`*_TOKEN`/`*_SECRET` values; `.py` files get only
  the credential-shaped prefix patterns, since the name pattern flags
  ordinary variables and regex constants in source) — always `WARN`, never
  `FAIL`, and skips any file already covered by `.gitignore` (expected local
  config, not a leak risk). Separately `WARN`s if `.mcp.json`,
  `.agentic-light.conf`, or `System_Config/.notify.env` — each documented
  elsewhere as local-only — isn't actually gitignored. The pattern set lives
  once, in `config.py`'s `looks_like_secret`, shared with
  `pipeline/run.py`'s pre-commit secret scan (see `pipeline/README.md`) —
  not duplicated between the two.
- **`notify.py`** — `notify.py "<title>" "<body>"`. Sends to
  `SLACK_WEBHOOK_URL` and/or `GCHAT_WEBHOOK_URL` (both may be set; each tried
  independently), plus an opt-in local macOS banner
  (`GCHAT_FALLBACK_LOCAL=1`, via `osascript`, no-op elsewhere). Config comes
  from ignored, mode-`600` `.notify.env` (seed from `.notify.env.example`);
  posts via the stdlib `urllib.request` (no `curl`/third-party dependency
  — the webhook URL never appears as a subprocess argv, so there's no
  `ps`-output exposure to guard against in the first place). Every attempt is logged to
  `logs/notify.log`. Never fails its caller for delivery reasons: exit 0 on
  any successful delivery or a deliberate no-config no-op, exit 1 only if
  every configured channel failed. No flags, no severity levels, no dedup —
  deliberately smaller than a scheduled-job notifier, since Agentic Light has
  no recurring background jobs to suppress repeat alerts for. Currently
  called only by `healthcheck.py`; `bootstrap.py` offers an opt-in prompt to
  populate `.notify.env`'s webhook URLs.
- **`specialize.py`** — one-time fork specialization, run after
  `bootstrap.py`. Prompts (same checkbox UX as `bootstrap.py`) for which of
  the 6 roles (read from `agent-roster.schema.json`, never hardcoded), which
  gates (`eslint`/`playwright`/`axe`/`vpat-lint`/one `custom`, read from
  `gate-config.schema.json`), and which `skills/*` dirs (scanned live) to
  keep. Gate prompts default to yes, except `axe` and `vpat-lint`, which
  default to no: they're accessibility-specific, and `wcag-harness` turns
  them on explicitly. Also writes (`--preset` path only) `System_Config/.active-preset`,
  a plain-text file naming the preset — `gen_governance.py` reads it to look
  up that preset's optional `role_notes` overlay in `presets.json`. It is
  removed at the start of every run and written (mktemp + `mv`) only after
  all other outputs succeed, so a failed or interactive/env-override run
  leaves it absent rather than stale.
  Writes canonical `System_Config/agent-roster.json` and
  `pipeline/gate-config.json` — validated by real structural checks against
  their schemas (fields read from the schema files themselves, not a second
  hand-maintained copy), reusing `pipeline/run.py`'s own gate-config
  validation logic and coder launch enforcement (inactive or unsupported
  runtime capabilities fail before a branch is created), plus a repo-relocatability check (rejects absolute
  `script`/`cwd` paths) — and `System_Config/skills-selected.json`, which
  `route_skill.py` reads to restrict its scan to the selected dirs (files
  under `skills/` are never deleted, per the project's leave-files-alone
  philosophy; missing selection file = scan everything). `--preset
  web-app|cli-tool|data-pipeline|design-harness|server-harness|wcag-harness`
  expands a named entry from `System_Config/presets.json` non-interactively
  (`web-app`: full team + eslint/playwright + `react-doctor`/`shadcn` skills;
  `cli-tool`: coder+qa, no gates, `systematic-debugging`/
  `managing-python-dependencies` skills; `data-pipeline`: architect+coder+qa,
  no default gate, `gcp-data-pipelines`/`dbt-bigquery`/
  `discovering-gcp-data-assets` skills; `design-harness`:
  architect+coder+creative-director+qa, playwright gate only, the 12
  `figma-*` skills plus `shadcn`/`react-doctor`/`wcag-audit`,
  plus `"requires": ["figma-mcp"]`;
  `server-harness`: architect+coder+qa, no default gates, `server-review`
  skill; `wcag-harness`: architect+coder+creative-director+qa, playwright
  + axe + vpat-lint gates, `wcag-audit`/`vpat-authoring` skills —
  `design-harness` and `wcag-harness` also
  carry a `role_notes` field in `presets.json`, giving `architect`/
  `creative-director`/`qa` harness-specific scope text additive to their
  generic `agents/*.md` description, rendered by `gen_governance.py` and
  `gen_preset_pages.py`); so do the
  `AGENTIC_LIGHT_ROLES`/`AGENTIC_LIGHT_GATES`/`AGENTIC_LIGHT_SKILLS`
  comma-separated env overrides (mirrors `bootstrap.py`'s
  `AGENTIC_LIGHT_*` convention). `data-pipeline` and `server-harness` ship
  empty gate lists because a project's test command varies too much to guess;
  add a repo-root-relative custom gate only when the target project defines
  one. `server-harness`
  ships `"skills": ["server-review"]` (see `skills/server-review/SKILL.md`) and
  `wcag-harness` ships `["wcag-audit", "vpat-authoring"]`; a preset only carries a
  `skills_gap_note` field when its listed skill selection is a genuinely
  known content gap, not by default — neither preset sets one now that both
  have a shipped skill dir. A preset may also carry an optional `requires`
  list (`design-harness`: `["figma-mcp"]` — all 12 `figma-*` skills need the
  Figma MCP server); `--preset` prints it as an informational `Note:` line
  (not a warning, never a failure, no detection of whether it's installed)
  and `gen_preset_pages.py` renders it on the preset page. `wcag-harness`
  shares `design-harness`'s exact roster; its gates are `["playwright",
  "axe", "vpat-lint"]` — the `axe` gate (`pipeline/lib/axe_gate.py`) runs
  the target repo's `test:a11y`/`a11y` script and WARN-skips when there is
  none, and the `vpat-lint` gate (`pipeline/lib/vpat_lint_gate.py`) checks
  any `accessibility/vpat-draft.json` against 6 deterministic ITI-discipline
  rules and WARN-skips when there is no draft (see `pipeline/README.md`'s
  "Accessibility (axe) gate" and "VPAT draft lint (vpat-lint) gate").
  Beyond that the differentiator is scope: the architect reviews semantic
  HTML structure, creative-director reviews contrast/visual hierarchy,
  `wcag-audit` drives the 4-pass audit/checklist method, and
  `vpat-authoring` turns those findings into an ITI VPAT 2.5Rev conformance
  report. Both harnesses also carry a
  `role_capabilities`/`role_handoff` overlay in `presets.json`, alongside
  `role_notes`: per-role tool capabilities and which role (or
  `"orchestrator"`) receives that role's output. Written `agent-roster.json`
  entries prefer a `--preset`'s own `role_capabilities` value over
  `agent-roster.example.json`'s flat defaults —
  `role_caps_overlay.get(role, default_caps.get(role))` per role, so a role
  the overlay doesn't mention (e.g. `coder` on either harness preset) still
  falls through to the same default it always got. Every other path
  (interactive, `AGENTIC_LIGHT_*` env overrides) passes an empty `{}`
  overlay, so behavior there is unchanged; `preset_audit.py` validates the
  overlay's shape (see that script's entry above).
  Interactive custom-gate field values (script/cwd) are plain Python string
  variables written straight into the JSON via `json.dump()` — no generated
  source/heredoc step exists to inject into (that was the bash original's
  own workaround for shelling out to `python3 -c "..."`; this script IS
  Python now, so the concern doesn't apply). Idempotent: re-running overwrites all three output
  files cleanly, never appends.
- **`dashboard.py`** — read-only terminal status readout: preset/provider
  summary, roster (`System_Config/agent-roster.json`), gates
  (`pipeline/gate-config.json`), current week's most recent
  `## Agent Sessions` line, and the 3 most recent `pipeline/logs/*.log`
  runs (filename + `Task:` header line). Plain `printf`/box-drawing, no
  ncurses; a snapshot, not an interactive app — no input handling.
  Every section degrades to a "not yet configured" / "none yet" message
  on a fresh, unspecialized clone rather than erroring. Provider read
  goes through `config.py`'s `config_value()` (a plain-text line scan;
  `.agentic-light.conf` is never sourced/evaluated). JSON parsed directly
  with the stdlib `json` module — this script IS Python, so there's no
  generated-source/heredoc/argv-injection concern to route around (the bash
  original had to shell out to `python3 -c "..."` just to get JSON support
  at all). Box is 67 display columns, fits an 80-column terminal; long
  values truncate with `…` rather than widening the box. `--self-test`
  exercises both the fresh-clone and specialized-fixture cases against
  scratch JSON/log fixtures.
  Known gaps, not fixed: (1) truncation width (`len(text)`) counts
  characters, not terminal display cells — full-width Unicode in a roster
  name or gate label could misalign the box; not a real risk today since
  generated values are ASCII/Latin. (2) malformed-but-valid JSON in
  `agent-roster.json`/`gate-config.json` (e.g. `"roles"` as a string
  instead of an object) could crash a helper on `.get()`; not a fresh-clone
  failure since these files are always machine-generated by `specialize.py`,
  but there's no defensive validation against hand-edited breakage.


## Selected workspace handoff

From the source Agent Workspace Template, gather one project and thread into a named receiving session. Review the displayed brief before importing it. Use the same project and thread identifiers at both ends.

```bash
python3 System_Config/session_store.py gather --project sample --thread release --provider manual --session-id light-release
```

From the Agentic Light installation, import the saved selection and copy the returned `handoff_id`. A receiver with several different briefs requires `--brief` with the intended brief’s filename stem from the source vault’s `context/briefs/`.

```bash
python3 System_Config/context.py handoff --vault /path/to/source/Vault_Brain --project sample --thread release --session-id light-release
python3 System_Config/context.py packet --handoff HANDOFF_ID --project sample --thread release
python3 System_Config/context.py packet --handoff HANDOFF_ID --project sample --thread release --event EVENT_ID
```

Each cited event resolves offline to the imported excerpts and its original vault-relative event path. Light checks the saved brief’s digest, scope and event identities at import. Its output retains the source’s verification labels and reports omitted evidence as unavailable. A pair of matching context markers frames the imported excerpts as recorded data. The framing and any truncation notice count toward both packet limits. A budget too small to include both markers, their preamble and a truncation notice yields empty output. The selected task prose may itself contain private details. The transfer omits transcript bodies, generated source paths, evidence filenames and optional wiki matches.

Light stores one content-addressed JSON file under `brain/context/.handoffs/` for each distinct transfer. Repeating the import reuses it. Git ignores this folder. Ordinary context profiles, indexes and pipeline prompts do not gather these files. Use the explicit packet command to read one.
