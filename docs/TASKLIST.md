# Task list: polishing the Reels factory

The single plan for the polishing phase (after v1 and the watch folder). Phases run in order:
each one depends on the ones before it. Big features have a design doc in `docs/features/`;
small fixes don't.

- Status: `[ ]` todo · `[~]` in progress (only one at a time) · `[x]` done and committed with passing tests.
- Where things go: scope and acceptance checks in `docs/SPEC.md`; the current task in `.claude/docs/HANDOFF.md`; findings and every tuning iteration (kept or reverted) in `.claude/docs/MEMO.md`. This file holds only the plan and its ticks.

## Open decisions (user)
- [ ] D1. Confirm the phase order below.
- [ ] D2. Default output format for `watch`, `rerun` and scripts: resolution (1080p, 2K, 4K) and fps (30, 60, source). Proposed: 1080p, source fps capped at 60.
- [ ] D3. Text for title cards ("Stuttgart · Winter"): from a `--title` flag, or suggested by the model from the transcript (none for speechless clips)?
- [ ] D4. Multi-clip in the watch folder: is a subfolder dropped in = one multi-clip Reel?
- [ ] D5. Upload 3–4 "Stuttgart in winter" clips for the serene test batch.

## Phase 0: Housekeeping
- [ ] Fix the mypy error in `tests/test_frame.py:103` (`list` passed where `Sequence` is wanted). Done when: `mypy src tests` is clean.
- [ ] Make the pre-commit check `ruff check src tests && mypy src tests` (CLAUDE.md command table).
- [ ] SPEC: move themes, multi-clip assembly, output formats and the tuning harness into scope, with acceptance checks taken from the feature docs.
- [x] PR [#3](https://github.com/Abinash-Anand/ReelBox/pull/3) merged (user).
- [ ] Default branch renamed to `main` (user, GitHub settings).

## Phase 1: Audio peak fix (SPEC check 5)
- [ ] True peak ≤ −1 dBTP after AAC encoding. In `media.render_reel`: measure the encoded file; if over, re-encode only the audio with a correction and copy the video stream; at most 2 tries, then a warning. Done when: the hackathon clip and every fixture pass both loudness checks (`tests/test_render.py`, slow test on a quiet fixture).

## Phase 2: Tuning harness → `docs/features/tuning-harness.md`
- [ ] Contract `EvalReport`; `evaluate.py` computes the metrics from a job's files and its Reel.
- [ ] `reelbox eval <job> [--label name] [--against name]`, contact sheet, before/after table.
- [ ] Clip set file (tune / held-out split) and `reelbox eval --set <file>`.
- [ ] Baseline report for the hackathon clip logged in MEMO.

## Phase 3: Output format → `docs/features/output-format.md`
- [ ] Contract: `OutputFormat` on `Job`; `render.resolution` and `render.fps` (incl. `source`) in `style.yaml`.
- [ ] `--resolution` / `--fps` flags; one upfront question in `reelbox run` on a terminal only.
- [ ] Render at 1080p, 2K, 4K and 30/60 fps; upscale and fake-60 warnings.
- [ ] Checks: sizes, fps, A/V sync at 60, captions and safe zones at the same relative place.

## Phase 4: Multi-clip and general video → `docs/features/multi-clip.md`
- [ ] Contract: `SourceClip` list on `Job`, a joined source timeline; `Segment.kind` (`speech` / `scene`).
- [ ] Ingest and transcribe several clips; `timeline.py` maps joined time to (clip, local time).
- [ ] Plan keeps speechless stretches as scenes (per-mood holds), never silence-trimmed.
- [ ] Frame per clip; no-face and distant-face fallbacks (steady centre or slow drift, no hunting).
- [ ] Render joins clips of different sizes, fps and rotations.

## Phase 5: Themes → `docs/features/themes.md`
- [ ] Contract: `MotionStyle`, `TransitionStyle`, `GraphicsStyle`; caption accents.
- [ ] Moods `serene` and `playful` added; `crisp` and `calm` extended.
- [ ] Transitions (crossfade / dip) with `timeline.py` accounting for overlaps.
- [ ] Graphics via the caption file (title card, callout marker, caption accents), scaled with the frame.

## Phase 6: Hill-climbing loops
Protocol per iteration: run → read the eval and contact sheet → name one issue and the stage or
setting behind it → change one thing → rerun from the earliest affected stage (`--from plan` or
`--from frame`, model answers stay cached) → keep only if hard checks hold and the target metric
or the frames improve on both the tuning and held-out clips; otherwise revert. One MEMO row each.
- [ ] Hackathon talk, `crisp`: baseline, then iterations until no open issue.
- [ ] Stuttgart winter batch, `serene`: baseline, then iterations.
- [ ] A `calm` and a `playful` clip (from the user): baseline, then iterations.
- [ ] Results and final settings recorded in MEMO and SPEC.
