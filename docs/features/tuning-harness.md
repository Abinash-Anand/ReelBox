# Feature: tuning harness

Status: approved (user delegated all decisions, 2026-12-15)
Spec link: `docs/SPEC.md`, new acceptance items (added in Phase 0); `docs/TASKLIST.md` Phase 2

## Goal
Score any finished job with the same numbers every time, and compare a Reel before and after
one change, so tuning is a measured hill climb instead of guesswork.

## Behavior
- `reelbox eval <job>` prints hard checks (pass/fail) and soft metrics, and writes
  `jobs/<id>/evals/<label>.json` plus `contact.png` (one frame every 2 s, and the frames
  either side of every cut). The label defaults to the time of the run.
- `reelbox eval <job> --label baseline`, later `--against baseline`: a before/after table,
  each metric marked better, worse or same.
- `reelbox eval --set tuning/clips.yaml`: evaluates every job listed, grouped into `tune`
  and `held_out`, and prints totals per group. The file lists local paths only; real clips
  are never committed.
- A job that isn't done: plain error naming the stage to rerun.

## Contract changes
- New `EvalReport` (`contracts.py`): `hard: dict[str, bool]`, `metrics: dict[str, float]`,
  `job_id`, `label`, `created_at`, `style_digest` (hash of the merged style).
- Metric names and thresholds for hard checks live in `style.yaml` (`eval:` section).

## Work per layer
| Layer | Files | Responsibility in this feature |
| :--- | :--- | :--- |
| Contract | `contracts.py`, `config/style.yaml` | `EvalReport`, `EvalStyle` thresholds |
| Logic | `src/reelbox/evaluate.py` | metrics from job files; no job status changes |
| Media | `media.py` | loudness, short-term loudness around cuts, frame grabs |
| CLI | `cli.py` | `eval` command, table output |

## Metrics
- Hard (SPEC): output size and fps as asked; −14 ±1 LUFS; true peak ≤ −1 dBTP; no cut
  inside a word; captions ≥ 0.7 s and inside the safe zone; hook at 0 s when picked.
- Soft: loudness jump at cuts (dB), shortest segment, cuts per minute, longest kept pause,
  scene holds vs the mood's range, crop speed p95 and direction reversals per second
  (jitter), zooms per minute, caption lag behind words, Reel length vs the limit.

## Edge cases
- Preview-only jobs: evaluated at preview size, flagged in the report.
- Jobs made before a contract change: metrics that can't be computed are left out, not zero.
- Rule-only plans (no model): hook checks are skipped.

## Acceptance checks (each one is a test)
1. Same job evaluated twice gives identical metrics -> `tests/test_evaluate.py`
2. A plan with a cut inside a word fails that hard check -> `tests/test_evaluate.py`
3. `--against` marks an improved and a worsened metric correctly -> `tests/test_cli.py`
4. `--set` keeps tune and held-out totals apart -> `tests/test_evaluate.py`

## Out of scope
- Automatic parameter search (the loop stays: one change at a time, reviewed).
- Judging hook quality by a model; hooks are reviewed by eye.
