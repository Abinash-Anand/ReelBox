# O1-Kit working rules (all projects)

If a file named below doesn't exist in this project, skip the rule that uses it.

## Finding things
- Before searching, use the path table in the project `CLAUDE.md`, an `@file` mention, or a symbol name. Grep for the symbol; don't scan directories.
- In large files, read the relevant symbol or a line range, not the whole file.

## Short output
- Use the project's capped commands (in `CLAUDE.md` or `.claude/docs/MEMO.md`). Otherwise use quiet test flags with short tracebacks, and append `2>&1 | tail -20` to long-running commands.

## Session state
- `.claude/docs/HANDOFF.md` and `git status` are injected at session start. Don't read `HANDOFF.md` again unless you are about to edit it.
- Commit only code whose tests pass, so HEAD is always the last working state.
- At a milestone, follow `/o1-handoff`: update `HANDOFF.md`, commit code and handoff together, then tell the user whether to `/clear`. Say yes if the next task uses different files or context is heavy; no between closely linked edits.

## Building
- `docs/SPEC.md` defines scope and what counts as done. Ask before adding anything outside it.
- One module or feature at a time: write, run its narrow test, fix, commit.
- Change the contract first (schemas, shared types, `openapi.yaml`), then the code on each side of it.
- The layer rules in `docs/ARCHITECTURE.md` are hard rules. Business logic goes only in the layer it names.
- If the project has `docs/features/`, write or read the feature's design doc there before building it (`/o1-feature`).

## Debugging
- Start from the exact error or failing assertion.
- Use the boundary (`docs/DAG.md`, `docs/ARCHITECTURE.md`, the contract) to decide which side is wrong before reading code.
- One hypothesis at a time. Never repeat a failed fix unchanged.
- After a verified, non-obvious fix, add one line to `.claude/docs/MEMO.md`: `[area] symptom -> cause -> fix`.

## Subagents
- Use subagents for broad research or reading many files. Run tests yourself with capped output.

## Tuning
- Tune only after the end-to-end path works: an offline script over fixtures with a held-out set, not turn by turn. Log results in `MEMO.md`.
