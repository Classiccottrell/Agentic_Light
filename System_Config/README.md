# System_Config

Scripts and configuration for Agentic Light. **No launchd/cron — every
script here runs by hand; that's the only way it runs in Agentic Light.**

## Scripts (this batch)

- **`spinup.sh`** — `spinup.sh <name> "<prompt>" [--dir <path>]` launches a
  long headless `claude -p` task unattended in a detached tmux session
  (`claude-<name>`) wrapped in `caffeinate -ims`; `ls` / `peek <name>` /
  `attach <name>` / `stop <name>` manage sessions. Still run by hand (no
  scheduler). Output is tee'd to `logs/spinup-<name>.log` (gitignored
  `*.log`). The prompt travels through a private temp file read inside the
  session, never interpolated into the tmux command; session names are
  restricted to `[A-Za-z0-9_-]`; duplicate names and missing tmux/claude
  are refused. Calls `claude` directly — it does not go through
  `config.py`'s provider resolution. Caveat: tmux survives closing the
  terminal, not the Mac sleeping; `caffeinate` only holds on power with the
  lid open, or lid closed in clamshell mode (power plus external display).
  For laptop-independent runs use a remote/cloud agent.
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
  (a context manager) shared by the scripts below. Existing locks are never
  reclaimed automatically; `max_age` is retained for caller compatibility.
  Recovery requires stopping all writers first and deliberately inspecting
  the lock. Release checks the acquired directory identity so an old holder
  cannot remove a replacement lock. Provides `ensure_current_week_raw_folder()`, an idempotent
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
  (override via the `brain=` argument). The Claude adapter uses `--restricted`,
  an exclusive `Read,Write,Edit,Glob,Grep` tool list, empty strict MCP config,
  disabled slash commands and disabled Chrome, plus `acceptEdits` and explicit
  escape-tool denials. Argument fixtures verify the flags; a live outside-brain
  refusal has not been exercised. Gemini uses
  `--add-dir "$BRAIN" --sandbox --approval-mode auto_edit` (`--add-dir` is
  required — `agy` silently ignores process cwd for writes without it,
  landing them in `~/.gemini/antigravity-cli/scratch/` instead); Codex uses
  `exec --sandbox workspace-write`. Ollama is inference-only, so write
  workflows reject it with exit 64 without invoking it. On POSIX, each CLI starts
  in a new session; the wrapper signals its original process group with TERM then
  KILL after a one-second grace, including after the leader exits successfully.
  Only the direct child is reaped; signal delivery does not prove every descendant
  has finished or that pending kernel I/O has completed. Handled TERM/HUP/INT cancellation is cleaned
  when called on the main thread; deliberate session escapes and wrapper SIGKILL
  remain outside this best-effort protection. Unattended Windows execution is refused before provider resolution; native
  descendant containment has not been verified. Watchdog deadline
  and cleanup grace must be finite and positive. Denied or unconfirmed POSIX
  cleanup raises `config.CleanupIncomplete` and latches a failure in the current
  process: later provider launches and lock acquisitions are refused. Held brain
  and pipeline lock directories remain in place, and ingest keeps source modes
  protected while closing its descriptors. Recovery is manual: quiesce all
  writers, inspect/stop surviving descendants, inspect sources and restore their
  intended modes, deliberately remove retained locks, then restart the caller.
  Ingest now persists original source identities/modes/hashes before chmod; other
  provider callers have no source-mode journal. There is no public latch reset. Configured models are passed with each executable CLI's
  native model flag.
  Provider fallback happens only before launch when an executable
  is missing; a launched command's non-zero exit is returned without retry.
  Provider diagnostics merge stdout/stderr into a nonblocking pipe, cap total
  capture at 1 MiB (exit 122 on overflow), and redact before writing a log.
  `diagnostic_redaction.py` buffers at most one 64 KiB record, omits overlong
  records, suppresses multiline private keys and masks shaped tokens, credential
  URLs and credential assignments across arbitrary pipe chunks. Partial records
  are never flushed before sanitization; no raw diagnostic spool is created.
  Terminal escape commands (including OSC/CSI) and C0/C1 controls other than
  newline/tab are removed before secret recognition, so styling cannot split
  a shaped credential and diagnostic output cannot issue clipboard commands.
  This pattern-based hygiene cannot identify every possible secret. Readonly
  proposal stdout remains a separate raw JSON protocol capped at 64 KiB plus one
  overflow-detection byte, written only to an owned, single-link regular mode-600
  file; proposal stderr is discarded. The proposal JSON is never rewritten as
  a diagnostic or copied into the log.
  Provider, daily-ingest, Friday and pipeline logs use `safe_log.py`: owned,
  single-link regular files, nofollow opens, pinned parent/file identities and
  mode 0600. Logs stop at 8 MiB total or 256 KiB per append; archive a full log
  deliberately before retrying. Existing safe regular logs are tightened only
  after descriptor validation. Parent aliases refuse except the exact root-owned
  macOS `/tmp` and `/var` aliases. The POSIX helper and cooperative append lock
  do not isolate a hostile same-user writer between a check and a syscall.
  Friday CLI dry-run returns before log or directory creation.
  Each call runs one foreground task and waits for it. No provider adapter
  schedules work or creates a background retry.
- **`test_providers.py`** — fake-binary shell check for exact Gemini/Codex
  argv and model mapping (both the `--model`-set and default sub-branches),
  strict list validation, pre-launch fallback, single-invocation/no retry
  behavior, no-executable exit 127, and Ollama write-workflow refusal. Chains
  `test_run_agent.py` at the end (as a fresh subprocess), so
  `python3 System_Config/test_providers.py` remains the single entrypoint.
- **`test_run_agent.py`** — isolated Claude capability-argument checks and
  POSIX descendant cleanup fixtures for success, timeout and cancellation,
  plus denied-cleanup/unconfirmed-wait guard retention,
  plus a regression test for the gemini/agy `--add-dir`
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
  `config.acquire_lock` (fail closed on an existing lock); `--dry-run` (or `DRY_RUN=1`)
  preview. `--self-test` covers ISO-week edge cases (a Sunday anchoring back
  to Monday, a month-crossing label, the 2025-12-29 → 2026-W01/Q4 ISO-year
  rollover) plus a real isolated-workspace dry-run/write/idempotency/
  vacation-recovery integration run.
- **`friday_process.py`** — weekly close-out. Requires the matching Master Note
  row and index sentinel before writing. It persists a bounded started transaction
  containing original identities/bytes and expected hashes, verifies the Master
  summary before installing the weekly close-out stamp, then marks completion.
  Missing row/master, validation or write failure returns1; a partial transaction
  blocks retry for deliberate recovery. Completed reruns verify both outputs.
  `--dry-run` previews and `--self-test` uses an isolated workspace. Per-file atomic
  replacement is not a multi-file crash transaction, and same-user ancestor races
  remain outside this cooperative writer contract.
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
  never write into `brain/`) is never auto-created. If
  `monday_init.py` fails or the note is still missing, it prints a warning
  to stderr and exits 0 (logging never fails the pipeline). Monday initialization,
  Friday close-out, ingest and session logging all use `brain_writer_lock()`:
  `System_Config/logs/brain-writer.lock`. A busy writer causes a warning/skip;
  rerun skipped work after it finishes. Logging initializes a missing note before
  acquiring this non-reentrant lock. Ingest holds it across its proposal/verified-write
  children; those children must not reacquire it. Stop all old script processes
  before upgrading from the separate per-script locks. `pipeline/run.py` keeps
  its separate `pipeline/logs/.run.*.lock`. `--self-test` runs
  its own checks against temp fixtures (including a temp copy of the
  workspace scripts for the auto-init path; the real vault is never
  touched). Called once by `pipeline/run.py` after the coder step completes.
- **`route_skill.py`** — deterministic relevance-ranked skill router (no
  LLM call, stdlib only). `route_skill.py "<task description>"` (or pipe the
  task on stdin) scans `skills/*/SKILL.md` frontmatter (`name`/`description`
  only — ignores Claude-specific fields like `disable-model-invocation`, per
  `AGENT_AGNOSTIC_REVIEW.md`) and prints matching skill directory paths, one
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
  a tiny `skills-selected.json` fork routes any token hit); the rest sort by score descending, ties by dir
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
  `ROADMAP.md`, the active preset, the newest weekly log tail, and optional
  semantic matches. `AGENTIC_LIGHT_CONTEXT_MAX_LINES` and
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
  Profiles and includes must remain inside the selected workspace root;
  profile names are single filename components. Symlink paths and hardlinked
  aliases are refused. Context input reads accept regular UTF-8 files up to
  2 MiB and use nonblocking opens where supported, so named pipes cannot hang
  packet assembly. Output limits do not replace these input checks.
- **`context_validate.py`** / **`context_catalog.py`** — validate typed
  `brain/records/` Markdown and build disposable `brain/index/catalog.json`
  and `brain/index/links.json` projections. Markdown stays canonical; broken
  links, duplicate IDs, missing provenance, and invalid record sections fail
  validation. Explicit validation inputs are checked before resolving symlinks;
  outside and aliased sources return clean findings without reading their contents.
- **`context.py`** — app-agnostic entrypoint: `validate`, `catalog`, `packet`,
  and `curate <record> --suggest|--review|--apply`. Profiles restrict packet
  context roots and explicit includes; curation proposes links from human
  records and applies only high-confidence links while recording an AI session.
  Curation validates the source and session-output path before reading or
  editing: only Markdown under `brain/records/`, `brain/wiki/`, and
  `brain/weekly_logs/` is eligible. Raw clips and outside/symlink/hardlinked
  sources are refused. Source updates and session records use atomic replacement;
  these checks do not isolate against unrestricted same-user concurrent changes.
- **`test_context_security.py`** — isolated regressions for outside-root curation,
  symlink/hardlink secret aliases, redirected session output, immutable raw clips,
  profile escapes, bounded inputs, named pipes, ingestion state aliases, and
  cross-process contention between all four cooperating weekly writers.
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
  idempotent re-scans. Both manifest and failure state are preflighted before
  dry-run discovery or any log/folder write, using the same bounded snapshot
  reader as apply: 2 MiB maximum, strict UTF-8, no symlink components,
  single-link regular files, current owner and stable identity. Missing state
  means empty state; unsafe or oversized state fails without persistent changes.
  Every subsequent state read repeats those checks, and failure-state rewrites
  verify the prior snapshot before atomic installation. Raw clips are limited to 2 MiB; SHA256 uses bounded
  64 KiB reads with regular-file and identity checks before and after the model
  call. Unsafe/oversized clips never launch an agent, and unsafe post-call sources
  are not recorded as successes. Quarantines a clip after 3 failed attempts
  (`brain/raw/.failed.log`); stops the run after 2 consecutive failures
  (suspected quota/budget wall — remaining clips retry next run).
  `config.acquire_lock` never reclaims an existing lock automatically;
  `--dry-run` (or `DRY_RUN=1`) preview. Only regular, single-link clips with
  no symlink path components are candidates. Temporary source permission
  changes use preflighted open descriptors and restore the exact original mode
  only while the source path still identifies its original inode. Partial failures
  roll back every changed source; abrupt process death can leave modes protected.
  Platforms without `os.fchmod` (including Windows) retain a portable path chmod
  fallback with an inode identity check; a same-user replacement between the
  check and chmod remains possible. Windows behavior has not been exercised here.
  These permission changes are an accidental-edit
  backstop, not isolation against an unrestricted same-user process.
  RAW, BRAIN and log paths are checked against the workspace before any
  directory, log, manifest or permission write; a redirected raw root is refused.
  The selected provider returns a bounded readonly JSON proposal; it never receives
  live Write/Edit tools in ingestion. The deterministic writer validates the exact
  source identity and installs wiki, index, weekly session and hash manifest inside
  a durable transaction barrier. Backlinks alone never establish completion.
  New destinations install exclusively so concurrent drafts are preserved; existing
  destinations use identity checks and atomic replacement. Ancestor rename races
  by an unrestricted same-user process remain outside this cooperative writer
  contract. Every rendered output and serialized journal/receipt is prebounded
  before the first write. `--self-test` uses JSON-producing fakes without spend.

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
  section, the config-security section — is fixed policy prose maintained in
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
  provider configuration/executable resolution, pipeline log recency, and
  doc currency (including a WARN if `CLAUDE.md`'s Directory Map's
  `System_Config/*` listing drifts from actual `.sh`/`.py`/`.json` files on
  disk).
  Self-heals a stale `microsite/dashboard.html`, stale `microsite/presets/*.html`,
  or stale `GOVERNANCE.md` by calling `gen_site.py` / `gen_preset_pages.py` /
  `gen_governance.py`'s own `main()` functions directly, in-process, for
  real (a deliberate improvement over the bash original's subprocess calls
  now that this script IS Python too — see its own module docstring).
  Writes `microsite/status.json` + `microsite/status.js` (the payload
  `microsite/health.html` renders). Deliberately never raises on a failing
  probe — a failing probe is a result to report, not a reason to abort
  (mirrors bash's `set -uo pipefail` without `-e`) — and always returns 0.
  No launchd/cron trigger and no GitHub Pages publish step — run it by hand.
  On a non-`PASS` result, calls `notify.py` with the overall status and
  pass/warn/fail counts (best-effort — never affects healthcheck's own exit).
  Also runs a heads-up config security scan (AgentShield-lite): regex-scans
  `System_Config/*.py`, `System_Config/*.json` (excluding `*.example` /
  `*.defaults.json` templates), `.mcp.json`, and any `.env`-shaped file for
  likely-exposed secrets (provider key prefixes, bare `Bearer <token>`,
  non-placeholder `*_KEY`/`*_TOKEN`/`*_SECRET` values) — always `WARN`, never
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
  validation logic plus a repo-relocatability check (rejects absolute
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
  architect+coder+creative-director+qa, playwright gate only, all skills,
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
  the target repo's `test:a11y`/`a11y` script and returns missing77 when there is
  none, and the `vpat-lint` gate (`pipeline/lib/vpat_lint_gate.py`) checks
  any `accessibility/vpat-draft.json` against 6 deterministic ITI-discipline
  rules and returns missing77 when there is no draft (see `pipeline/README.md`'s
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

## Conformance v1, proposals and provenance

`python3 System_Config/verify.py --report <explicit-json-path>` is the isolated
current-source verification entry point. It excludes local provider/MCP/webhook
secrets, dependencies, logs and personal brain data, records source hashes/platform
and reports exact outcomes/skips. Pipeline fixtures substitute a fake boundary;
`test_gate_boundary.py --native` separately requires actual macOS Seatbelt.
No live provider, remote PR, notification, scheduler or browser e2e is exercised.

`ingest_proposal.py` validates exact JSON fields, a source SHA-256, bounded inline
text and a lowercase slug. The trusted writer appends preserved wiki content,
updates the index and inserts a weekly session entry, verifies every output and
includes the manifest as the fourth verified output before marking completion. A durable started transaction includes
original bytes/identities and expected output hashes. Do not remove an incomplete
journal by age: quiesce writers, inspect identities and any external edits, then
recover deliberately. Per-file atomic replacement is not multi-file crash atomicity.
`recovery.py --root <workspace> --json` inspects retained writer locks, transaction
outputs and durable source identities/modes/hashes without changing them. It never
proves quiescence or restores files/modes/locks. After stopping every writer, compare
identities and original/expected hashes, preserve external edits, deliberately restore
only matching sources, and retain evidence before manually clearing barriers.
The public curator acquires the brain lock; internal `apply_held` is caller-owned
and must never be invoked without the lock. Ingest no longer delegates live file
writes or curation to a model. Readonly proposal mode supports Claude on
POSIX; Codex/Gemini/Ollama refuse without changing provider after launch.

Shared boundary/identity/proposal contract version 1 was reviewed in parallel with
Agentic_Light_Broadcom on 2026-10-29; source manifests in verification evidence
identify exact copied helper bytes. Further cross-fork changes require rerunning
both contracts and independent review. This is source provenance, not a claim of
native Windows support or live model refusal verification. Gate execution remains
offline macOS only; authoritative browser/server e2e is blocked when it needs
network, Mach IPC or user browser caches. See pipeline README for limits.

Bundled skills retain their existing NOTICE/license metadata. Full dependency and
instruction supply-chain history has not been verified. MCP examples now require
an explicitly installed, reviewed executable; activation/version/integrity/update
review is an operator decision, and no example is an installed capability.
`spinup.sh` routes its foreground child through `run_agent.py`'s watchdog and
provider contract; tmux/caffeinate do not add filesystem isolation or a scheduler.

Codex proposal mode is currently refused: installed `codex exec --help` and the
[official config reference](https://learn.chatgpt.com/docs/config-file/config-reference)
do not establish isolation from every configured MCP/app/plugin catalog. Readonly
filesystem arguments alone are insufficient evidence. Manual Codex retains the
permissions of its own session; its source argv fixture proves argument shape only.
