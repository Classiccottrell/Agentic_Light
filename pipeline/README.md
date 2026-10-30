# pipeline

Task runner: **Task Input → Code Patch (coder) → Gates (ESLint + Playwright,
or `gate-config.json` if present) → [Human Gate] → GitHub PR Creation
(`gh pr create`)**.

This pipeline operates against an **external target repo** you point it at —
not against Agentic_Light itself.

## Run it

```
python3 pipeline/run.py "<task description>" /path/to/target/repo
python3 pipeline/run.py --help   # print usage and exit
```

`target-repo-path` defaults to `$PWD` if omitted.

## Flow

0. **Coordination agreement** — before gate validation or target work, read the
   harness-root [AGENT_COORDINATION.md](../AGENT_COORDINATION.md) as UTF-8. A
   missing, unreadable, invalid or empty agreement stops the run with an actionable
   error. The normal provider coder prompt receives its exact text before the
   task, skill guidance and optional reference context. Provider configuration and
   the existing custom-coder command interface stay unchanged.
0. **Pre-flight sensitive-file scan** — before the coder step, `run.py` scans
   the target repo for filenames matching `.env*`, `*.key`, `*.pem`,
   `id_rsa*` (including gitignored files — that's normally where a real
   `.env` lives). A match hard-stops the run (`FAILED: ...`) unless
   `AGENTIC_LIGHT_ALLOW_SENSITIVE_REPO=1` is set. **This is advisory
   filename screening, not a security boundary** — a check on filenames,
   not access control. It catches common accidental-secret-file patterns
   sitting in the target repo; it is not a guarantee the coder can't reach
   a secret some other way. The
   coder's `--allowedTools "Read,...Grep"` (`System_Config/run_agent.py`)
   still has no path restriction within its cwd once it launches — this
   check doesn't stop it reading a sensitive file that doesn't match these
   globs, a file created mid-run, or anything the coder can reach some other
   way. It only closes the "obviously-named credential file sitting in the
   target repo" gap.
0. **Gate-config validation** — before anything else runs (before the coder
   step), if `pipeline/gate-config.json` exists it's validated up front:
   valid JSON, and every entry either a known gate name (`eslint`,
   `playwright`, `axe` — read from `System_Config/gate-config.schema.json`'s
   enum, which must be readable) or a well-formed `custom` object (`script` required,
   `cwd`/`args` optional, no unknown fields). A malformed config prints a
   `FAILED: ...` message and exits 1 immediately — no coder run, no gates,
   no opaque mid-run failure under `set -u`. See "Gate configuration" below.
0. **Skill routing** — `System_Config/route_skill.py "<task description>"`
   runs before the coder step. Each matched skill's `SKILL.md` is prepended
   to the coder prompt (capped at the first `AGENTIC_LIGHT_SKILL_MATCH_LIMIT`
   matches, default 3 — the router returns matches ranked by relevance, so
   the cap keeps the most relevant N and stops the prompt from ballooning). Override with `AGENTIC_LIGHT_SKILL_MATCH_LIMIT=<N>` (a
   non-negative integer; `0` injects no skill context); a malformed or unset
   value falls back to 3 with a stderr note. No match, or the router being
   unavailable, is a silent no-op.
0. **Context packet (opt-in)** — `System_Config/context_packet.py` (run from
   `$ROOT`, never from inside `$TARGET_REPO`) is prepended to the coder
   prompt, labeled `Resume context packet:`, only when
   `AGENTIC_LIGHT_CONTEXT_PACKET=1` is set, or automatically when
   `$TARGET_REPO` resolves (symlink-safe, `Path(...).resolve()` on both
   sides, matching bash's `pwd -P`) to this
   workspace's own root — i.e. a run dogfooding the pipeline against
   Agentic Light itself. Default-off otherwise: this pipeline runs against
   an **external target repo** (see top of this file), and unconditionally
   injecting Agentic Light's own roadmap/session context into every coder
   prompt would leak unrelated-workspace context into someone else's repo.
   Fails silently, same as skill routing above — never blocks the coder
   step. Set `AGENTIC_LIGHT_CONTEXT_PROFILE=<name>` to use the profile-driven
   packet interface; without it, the legacy Agentic Light packet remains the
   compatibility path.
1. **Code Patch** — `run.py` itself creates the feature branch
   (`git checkout -b agentic-light/<run-id>`) in the target repo, then
   invokes the `coder` step via `System_Config/run_agent.py`, scoped to the
   target repo (cwd), with the task description (plus any routed skill
   guidance from step 0) as the prompt. The prompt tells the coder to
   implement the change only — it does not ask it to branch or commit,
   because the `claude` invocation in `run_agent.py` runs with
   `--disallowedTools "Bash,..."` and can't do either. Exactly one call to
   `System_Config/log_session.py` follows the coder process, logging
   provider/role/exit-status/reason (success, timeout, or refusal alike) —
   see "Session logging" below. A `64` exit only maps to `refused` when the
   resolved provider for that run was `ollama`; any other provider exiting
   64 is logged as a generic `exit`. `run.py` then stages the coder's
   changes (`git add -A`) and diffs `--cached` — staging first, not just
   `git diff HEAD`, so a brand-new file's full content is visible, not just
   its filename. Before committing, it scans the added lines of that staged
   diff for likely secrets with `config.py`'s `looks_like_secret` (the same
   pattern set `System_Config/healthcheck.py`'s Config Security Scan uses —
   one regex definition, not two); a hit hard-stops the run (`git reset` +
   `FAILED: ...`, no commit, no PR). This reset is safe because step 1 also
   asserts, before creating the feature branch, that `$TARGET_REPO`'s index
   is empty at the start of the run — the pipeline's contract is "coder
   starts on a clean index, pipeline commits only what it added," and a
   dirty index at launch is a hard `FAILED: ...`, not silently overridden.
   A coder run that produces no changes also fails this step (no commit,
   no PR).
   Swappable for testing: set `PIPELINE_CODER_CMD` to a single executable
   path (no shell tokenizing — not an arbitrary command string; a `.py`
   path runs under this same Python interpreter, anything else is invoked
   directly); if set, `run.py` calls it with `["<task>", "<target-repo>"]`
   appended as argv instead of the live agent call — no agent CLI
   round-trip needed to test the rest of the pipeline.
2. **Gates** — `lib/eslint_gate.py <target-repo>` and
   `lib/playwright_gate.py <target-repo>`, run in order, unless
   `pipeline/gate-config.json` exists (see "Gate configuration" below).
   `lib/axe_gate.py <target-repo>` (the accessibility gate) runs only when
   listed in `gate-config.json` — it is not part of the default pair. See
   "Accessibility (axe) gate" below.
3. **Human Gate** (`lib/human_gate.py "<summary>"`) — renders the already-
   committed diff + gate summary, blocks on interactive `[y/N]`. Swappable
   for testing the same way as the coder step: set `PIPELINE_HUMAN_GATE_CMD`
   to any command taking a summary string as its only argument; `run.py`
   calls that instead of `lib/human_gate.py` — but **only** when
   `AGENTIC_LIGHT_TEST_MODE=1` is also set. `PIPELINE_HUMAN_GATE_CMD` is
   test-only: it exists so `test_pipeline.py` can drive the approved path
   without faking a TTY, not as a way to skip human approval on a real run.
   Setting it alone, without the guard flag, is ignored (with a stderr
   warning) and the real interactive gate still runs.
4. **PR creation** (`lib/pr_create.py <target-repo> --approval-record PATH --confirmed`) —
   after explicit approval and exact remote commit preflight. An unpushed branch
   stops with its receipt saved for the manual reviewed-push/resume flow below.

`agents/qa.md` and `agents/eng-manager.md` are not part of this chain —
they're orchestrator-dispatched (Agent-tool) roles for optional gap-review,
not steps `run.py` invokes. See `agents/README.md`.

## Gate configuration

If `pipeline/gate-config.json` exists (see `System_Config/gate-config.schema.json`
/ `.example.json`), its ordered `gates` array replaces the default
eslint+playwright pair — entries are `"eslint"`, `"playwright"`, `"axe"`, or a
`custom` object (`{"name": "custom", "script": "...", "cwd": "...",
"args": [...]}`). `script`/`cwd` are resolved relative to the **target
repo**, matching how `eslint_gate.py`/`playwright_gate.py` already run
their subprocess with that directory as `cwd`. Parsed with the stdlib
`json` module directly (this script IS Python, so there's no
shell-out-to-python3-for-JSON step, and no "python3 not found" failure
mode left to guard against — that was bash's own concern); a malformed
`gate-config.json` is a hard `FAILED: ...` — running the wrong gate set
would defeat the "100% pass before a human sees the diff" contract. No
config file (an un-specialized fork) keeps the original hardcoded
eslint+playwright behavior.

A custom gate's resolved `script` and `cwd` are contained to the target
repo: both are resolved with `Path(...).resolve()` (symlink-safe, matches
bash's `cd ... && pwd -P`) and rejected with a clear
`FAILED: ...` if the resolved path doesn't fall under the target repo.
`pipeline/gate-config.json` is read from the **Agentic Light workspace**
(`$PIPELINE_DIR/gate-config.json`), not from the target repo's own tree —
so this containment check is what stops a traversal path like `"script":
"../../evil.sh"`, or a legitimate-looking relative path resolving through a
symlink, from reaching outside `$TARGET_REPO`; without it, a
malicious/compromised fork's `gate-config.json` could point a gate
anywhere on disk. The script path is additionally rejected outright if its
final component is a symlink (not just if its parent directory resolves
outside the target repo) — resolving only the parent directory would let a
symlinked script pass containment while still executing whatever it
points at.

Before any of this runs, the file is validated in full (see "Flow" step 0
above) — an unknown gate name or a malformed `custom` object fails the run
immediately with a clear `FAILED: ...` message, rather than surfacing
partway through gate execution. An empty `"gates": []` array is valid (no
gates configured, not malformed) and simply runs zero gates.

## Accessibility (axe) gate

`lib/axe_gate.py` (gate name `axe`; the `wcag-harness` preset sets
`["playwright", "axe"]`) checks the target repo, in this order:

1. `package.json` `scripts["test:a11y"]`, then `scripts.a11y` → runs
   `npm run <key>`. Exit 0 → `PASS`; non-zero → `FAIL`, propagated, and
   `run.py` hard-stops before the human gate.
2. Otherwise `@axe-core/cli`, `@axe-core/playwright`, or `pa11y` in
   `dependencies`/`devDependencies` → `MISSING`, exit 77, **nothing runs**. The
   CLI tools need a URL to scan, and `@axe-core/playwright` is a library
   called from the repo's own specs (which the `playwright` gate already
   runs). The gate never guesses a URL or starts a server; the WARN tells you
   to add a `test:a11y` script that does.
3. Neither → `MISSING`, exit 77, stating plainly that no automated accessibility
   check ran and pointing to `skills/wcag-audit/references/running-axe.md`
   for the manual path.

No browser driver, no dependency added to this repo. A passing axe gate is
one machine-detectable pass (roughly a third of WCAG AA failures), not a
conformance claim.

## VPAT draft lint (vpat-lint) gate

`lib/vpat_lint_gate.py` (gate name `vpat-lint`; the `wcag-harness` preset
sets `["playwright", "axe", "vpat-lint"]`) checks the target repo's VPAT
draft — `accessibility/vpat-draft.json` by default, `VPAT_DRAFT_PATH`
overrides (repo-root-relative) — against 6 deterministic, structural rules:
ITI terms only, one rating per criterion, no `Supports`/defect
contradiction, rating-aware `What:`/`Who:`/`Where:`/`Evidence:`/`Why:`
markers, no Markdown leak in remarks/limitations, and automated-only
evidence capped below `Supports`/`Does Not Support`. Full rule list:
`skills/vpat-authoring/references/lint-rules.md`.

- No draft file at the resolved path → `MISSING`, exit 77, points to
  `skills/vpat-authoring/SKILL.md`. Skipping.
- Draft present and passes all 6 rules → `PASS`, exit 0. Proves structure
  and ITI-discipline compliance only — not semantic accuracy; human
  accessibility review is still required before the draft becomes a
  customer-facing VPAT.
- Draft present and violates any rule → `FAIL`, propagated, `run.py`
  hard-stops before the human gate.
- Draft present but `python3` unavailable → `FAIL` (hard stop, not a WARN —
  a missing interpreter when a draft actually exists to check is a real
  gap, not an absent-tool no-op).

## Session logging

After the coder step completes (success, watchdog timeout, or an Ollama
write-workflow refusal), `run.py` calls `System_Config/log_session.py`
exactly once with the resolved provider, `--role coder`, the exit status,
and a reason (`exit`/`timeout`/`signal`/`refused`). This is the sole
launcher-level call site — `run_agent()` itself is not instrumented, since
it's also called once per clip by `daily_ingest.py`, which already logs its
own line per clip.

## Contract: 100% pass before the patch is even shown to a human

Every required gate runs and must pass; only explicitly optional missing checks may skip **before** the diff
is rendered at the Human Gate. The patch is never presented for human review
if a gate actually failed.

## Concurrency lock

`run.py` takes an `acquire_lock` (see `System_Config/config.py`) keyed by a
checksum of `target-repo-path` before doing anything else. A second run
against the *same* target repo while one is already in flight is refused
outright (exit 1) — without this, two concurrent runs could interleave the
coder agent's git operations (branch creation, commits) in the same working
tree and corrupt it. Runs against different target repos are unaffected. A
lock older than 2h is treated as abandoned (crashed run) and reclaimed.

## Halt-on-failure guarantee

A failing gate (ESLint, Playwright, axe, or custom) makes `run.py` print `FAILED: ...`,
write it to the run log, and `exit 1` immediately. No later step runs — in
particular `pr_create.py` is never invoked on any failure path. Every step's
outcome is visible in `pipeline/logs/<run-id>.log` (the whole run is teed to
it).

## Missing and failing checks

Missing tooling/setup returns77. Every string gate and every object without
`required:false` is required, so a missing check blocks readiness. Optional
missing outcomes remain explicit in approval evidence. A configured check that
fails always blocks. The pipeline never acquires tools with npx.

## Human Gate exit codes

`lib/human_gate.py` returns a 3-way result so `run.py` can distinguish
"declined" from "no one was there to ask":

- `0` — approved (`y`/`Y` typed at an interactive TTY)
- `1` — declined (anything else typed at an interactive TTY)
- `2` — pending (non-interactive session, e.g. no TTY on stdin) — the report
  is printed but the gate **never auto-approves**; `run.py` exits 2 without
  creating a PR

## pr_create.py guard

`lib/pr_create.py` requires `--confirmed --approval-record <private-json>`.
The receipt binds the approved base/head/tree/diff, complete target inventory,
Git config, publication destination/base branch and harness gate policy plus
required/optional outcomes. It is verified before remote preflight and immediately
before draft PR creation. Same-user
receipt/harness rewrites remain outside this cooperative accident guard.

Target inventory includes ignored files, symlinks and empty directory names/modes,
excluding Git database directories. It stops after 100,000 entries, 128 directory
levels, 1 GiB of file/link bytes or 64 MiB per file. Directory enumeration is bounded
before sorting or descent; exceeding a limit refuses approval/publication.

Publication v1 requires one locally configured static HTTPS `origin` URL and at
most one push URL with the same host/owner/repository. SSH, credentials in URLs,
Git includes and URL rewrites require manual publication review and are refused
before the coder runs. The original symbolic base branch/SHA and origin are bound
before branch creation. `gh api --hostname` checks the approved remote base and
tested head commits; `gh pr create` receives explicit `--repo`, `--base` and
`--head` selectors. Ambient host/repository/debug/UI overrides are excluded from
these calls, while the existing token/config credential source is preserved.

The pipeline does not push or fork. A newly created branch must be manually
reviewed and pushed to the approved origin before PR creation can succeed. A
missing or changed remote ref stops with the saved approval receipt intact.
After the reviewed push, resume with
`python3 pipeline/lib/pr_create.py /path/to/target "Approved title" --approval-record /path/to/run.approval.json --confirmed`.
Changes to approved files, local Git config, base commit or harness policy require
fresh checks and approval. Remote queries are limited to 30 seconds and 64 KiB;
raw authentication diagnostics are withheld.

Helper output failures stop the pipeline and retain writer guards after bounded
cleanup attempts. An interrupted adapter may own nested sessions; their cleanup
requires manual inspection before recovery. Local trusted Git commands used to
capture identity still have no general time/output bound; the finite inventory
and GitHub CLI limits do not cover those commands.

## Tests

`python3 pipeline/test_pipeline.py` — fixture coverage: a normal pass through
`run.py` to `gh pr create` (via `PIPELINE_CODER_CMD` +
`PIPELINE_HUMAN_GATE_CMD` overrides and a stubbed `gh`, asserting the gate
summary shows both the tracked and untracked changes that actually get
committed), a coder run that produces no changes, an ESLint gate failure, a
Playwright gate failure, no-TTY pending behavior, a declined human-gate
response (exercised directly against `lib/human_gate.py` via a pty, since a
declined *interactive* response needs a real TTY), a direct
`lib/pr_create.py` call without `--confirmed`, and three axe-gate runs
(optional missing a11y tooling → missing77 and continue; failing `test:a11y` → hard stop
before the human gate; passing `test:a11y` → pass). The axe fixtures write a
temporary fixture-harness `pipeline/gate-config.json` (`[{"name":"axe","required":false}]`), never editing
any existing one on exit. Every failure/pending/decline
case asserts the stubbed `gh` never received a `pr create` call. A pair of
fixtures drives the real `System_Config/run_agent.py` path (a fake
`claude` binary on `$FAKE_HOME/.local/bin`, `AGENTIC_LIGHT_PROVIDERS`/
`_PRIORITY` pinned to `claude`) — `PIPELINE_CODER_CMD` bypasses `$PROMPT`
entirely, so the context-packet opt-in wiring above can only be exercised
this way — asserting the packet is absent from the coder prompt by default
and present only with `AGENTIC_LIGHT_CONTEXT_PACKET=1`. A final seven
fixtures (10a-10g) cover the `vpat-lint` gate via a temporary
`pipeline/gate-config.json` (`[{"name":"vpat-lint","required":false}]` in an isolated current-source snapshot): no draft → missing77 and continue; a compliant draft →
PASS and continue; four distinct rule violations (`iti_terms_only`,
`no_supports_contradiction`, `automated_evidence_cap`, `structured_remarks`)
each → hard stop before the human gate, with the stubbed `gh` never
receiving a `pr create` call; and a `Supports` row using legitimate
compliant language containing "does not" → PASS (regression test proving
the narrowed `no_supports_contradiction` word list doesn't false-positive
on genuine compliant remarks).

`python3 System_Config/test_context_packet.py` — fixture coverage for
`System_Config/context_packet.py` directly: a tiny
`AGENTIC_LIGHT_CONTEXT_MAX_LINES`/`AGENTIC_LIGHT_CONTEXT_MAX_BYTES` budget
against a synthetic `ROADMAP.md` with a dense multi-byte (em dash) first
line is respected byte-for-byte (not character-for-byte — see
`context_packet.py`'s header comment), and the default budget still
contains every provenance header (`# Agentic Light Context Packet`,
`Generated:`, `## Roadmap`, `## Active Preset`, `## Recent Session Facts`).

## Files

| File | Purpose |
|---|---|
| `run.py` | Main orchestrator, flow above |
| `gate-config.json` | Optional; see "Gate configuration" above |
| `lib/eslint_gate.py` | ESLint gate — explicit missing77 or hard-stop |
| `lib/playwright_gate.py` | Playwright E2E gate — explicit missing77 or hard-stop |
| `lib/axe_gate.py` | Accessibility gate — runs `test:a11y`/`a11y`, else explicit missing77 |
| `lib/vpat_lint_gate.py` | VPAT draft lint gate — 6 rules, else explicit missing77 if no draft |
| `lib/human_gate.py` | Renders summary/diff, blocks on `[y/N]` |
| `lib/pr_create.py` | Guarded `gh pr create --draft` wrapper |
| `test_pipeline.py` | Fixture tests — see Tests above |
| `logs/` | One timestamped log per run (`<run-id>.log`) |

## Boundary and approval contract v1

Targets must have no staged, unstaged or untracked changes before branch/coder
activity. Git hooks/fsmonitor are disabled and configured filters require review.
Checks and approval bind base SHA, final HEAD/tree/branch, binary diff digest,
all target files (including ignored outputs), local Git config and gate/harness
policy digest. Every gate, approval and PR preflight rechecks that identity.
The policy digest includes the diagnostic redactor and safe log append helper.
The mode-0600 approval receipt records exact per-check outcome/reason/required
status. Same-user code that can edit the harness can forge these local receipts;
they prevent accidental stale approval, not hostile local administrator changes.

Known gate strings are required. An object such as
`{"name":"eslint","required":false}` makes a check optional. Missing tooling
returns 77 and is recorded as missing, never passed. All other failures block.
Empty gate arrays mean no application checks were requested.

Repository/custom commands execute inside `lib/gate_runner.py`'s offline macOS
Seatbelt policy. Source and Git are readonly; writes go only to private scratch
(`AGENTIC_GATE_ARTIFACTS`). Reads allow target, adapters, narrow Python runtime
and fixed system/Homebrew runtime roots; user configuration/credentials are absent
from the environment and outside allowed read roots. Network and Mach IPC are
denied. Windows/Linux and missing/denied sandbox installation block with no host
fallback. ESLint/Playwright fallback uses installed project binaries only.
`npm run` retains its `pre`/`post` lifecycle hooks (`ignore-scripts=false`),
and any failing hook blocks the gate. Those hooks run under the same boundary;
package acquisition stays offline and the harness does not install dependencies.
Node/npm startup may read the exact page-size and OS-identity sysctls required
by `getpagesize`/`uname`; the policy grants no general sysctl access.
Browser e2e requiring loopback, cached user browser installs or IPC needs a future
reviewed policy; current checks do not prove that integration works.

Default command deadline is 300 seconds, output limit 1 MiB. Process groups receive
TERM/KILL; cleanup uncertainty (125) latches guard retention for all gate kinds.
Setsid descendants retain the readonly/offline sandbox, but descendant reaping and
SIGKILL recovery are not guaranteed. Ingest persists original source identity/mode evidence before permission changes;
`System_Config/recovery.py --json` inspects it without changing state.

`test_pipeline.py` snapshots CURRENT source and substitutes a fake boundary only
for controlled fixture commands; it fakes providers/approval/PR. Native containment
is separately tested by `python3 System_Config/test_gate_boundary.py --native`.
Native acceptance includes actual npm lifecycle order and failing-hook propagation;
a Node/npm runtime crash is a failed check, not evidence that project hooks passed.
Live configuration, logs, index, HEAD and brain notes are never test destinations.

Diagnostics pass through the shared bounded redactor before terminal or log
writes, including relayed subprocess chunks and standalone native gate output.
It suppresses recognized credentials and multiline private keys; records above
64 KiB are omitted. Pattern matching cannot identify every possible secret.
Approval prompts end with a newline so safe line buffering can show the prompt
before waiting for TTY input. Tests exercise split chunks, UTF-8, oversized output
and the prompt through a real PTY/pipe relay.

Run logs use the POSIX safe append helper: nofollow, owned single-link regular
files, pinned parent/file identities and mode 0600. The limits are 8 MiB per log
and 256 KiB per append. A full or unsafe log blocks work; archival is manual,
with no automatic truncation. Parent aliases are refused except exact root-owned
macOS `/tmp` and `/var` aliases. Cooperative checks do not exclude hostile
same-user filesystem races.

Host Git operations disable hooks, fsmonitor, signing, external diff and textconv;
active clean/smudge filters are refused before branch creation and again after
coding. Ambient Git overrides are refused, and canonical Git show-toplevel must
match the target. Legitimate worktree metadata may live outside the target and is
written by trusted host Git; this is not gate source write permission. Target and
harness directories must be disjoint. The optional user Node closure permits only
an owned resolved `~/.nvm/versions/node/vX.Y.Z` runtime with its bin on private PATH;
no home-wide access is granted. Same-user runtime tampering remains outside policy.
