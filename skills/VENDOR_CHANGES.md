# Local changes to vendored skills

Skills copied from elsewhere are kept close to their source. These are the
deliberate local edits, so an update from upstream can keep them.

## react-doctor

- The `/doctor` workflow no longer fetches and follows the playbook at
  react.doctor, and `references/explain.md` no longer points to per-rule
  prompts there. The pipeline coder edits code unattended, so it should only
  follow instructions that live in this repository. The workflow is now a
  local scan, filter, triage, fix and validate loop.
- `npx react-doctor@latest` is pinned to `react-doctor@0.9.23` (current on npm
  on Dec 30, 2026). Raise the pin on purpose, after reading the changelog.

## shadcn

- The `` !`npx shadcn@latest info --json` `` line only runs inside Claude
  Code; injected into a pipeline prompt it was plain text, and the next line
  pointed at JSON that wasn't there. It is now an instruction to run the
  command first.
- `shadcn@latest` is pinned to `shadcn@4.24.1` (current on npm on Dec 30,
  2026) across `SKILL.md` and its reference files.
- Community registries are used only when the task or the project's
  `components.json` names them.
