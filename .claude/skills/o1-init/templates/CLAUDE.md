<!-- Max 60 lines. General working rules load from ~/.claude/rules/o1-kit.md; don't repeat them here. Delete this line. -->
# <Project name>

<One sentence: what this project is.> Scope and what counts as done: `docs/SPEC.md`.

## Commands
| Task | Command |
| :--- | :--- |
| Install | `<command>` |
| Run | `<command>` |
| Test one file | `<command> <file>` (quiet, short tracebacks) |
| Test all | `<command> 2>&1 \| tail -20` |
| Lint and type check | `<command>` |

## Path table
| Purpose | Path |
| :--- | :--- |
| Scope, acceptance criteria, decisions | `docs/SPEC.md` |
| Layers and what each must not do | `docs/ARCHITECTURE.md` |
| Pipeline flow and symbols | `docs/DAG.md` |
| Feature designs | `docs/features/` |
| Contracts | `<path>` |
| Current state and next step (loaded at start) | `.claude/docs/HANDOFF.md` |
| Verified quirks and tuning log | `.claude/docs/MEMO.md` |
| <area or module> | `<path>` |
| Tests | `<path>` |
| Generated output (don't read) | `<path>` |

## Project rules
- <Only rules specific to this project. At most 8.>
