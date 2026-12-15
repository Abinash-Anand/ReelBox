# ReelBox

A personal CLI studio that turns raw talking-head recordings into captioned vertical Instagram Reels. Scope and what counts as done: `docs/SPEC.md`.

## Commands (planned until M1 exists)
| Task | Command |
| :--- | :--- |
| Install | `pip install -e ".[dev]"` (also needs `ffmpeg` on PATH) |
| Run | `reelbox run <video>` (`--preview`, `--new-version`); `reelbox rerun <job-id> --from <stage>` |
| Test one file | `pytest -q --tb=short <file>` |
| Test all | `pytest -q --tb=short 2>&1 \| tail -20` |
| Lint and type check | `ruff check src tests && mypy src` |

## Path table
| Purpose | Path |
| :--- | :--- |
| Scope, acceptance criteria, decisions | `docs/SPEC.md` |
| Pipeline flow and symbols | `docs/DAG.md` |
| Contracts (pydantic schemas) | `src/reelbox/contracts.py` (planned) |
| Current state and next step (loaded at start) | `.claude/docs/HANDOFF.md` |
| Verified quirks and tuning log | `.claude/docs/MEMO.md` |
| Stages | `src/reelbox/stages/` (planned) |
| LLM client (GWDG / SAIA) | `src/reelbox/llm.py` (planned) |
| Style guide and moods | `config/style.yaml`, `config/presets/` (planned) |
| Tests and fixture clips | `tests/`, `tests/fixtures/` (planned) |
| Generated output (don't read) | `jobs/`, `out/` |

## Project rules
- All video and audio work goes through ffmpeg via `src/reelbox/media.py` (planned); no other module builds ffmpeg commands.
- Times are seconds as floats in the source video's timeline; only `render.py` maps them to output time.
- Look and pacing numbers live in `config/style.yaml`, never as constants in code.
- The GWDG API key comes from the env var `GWDG_API_KEY`; never commit it or write it to job files.
- Cache every LLM response in the job folder; a rerun reuses it unless `--refresh-llm` is given.
- Test fixtures are short clips (≤ 15 s); never commit real recordings or rendered output.
