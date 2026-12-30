# Handoff

Max 40 lines. Update before each milestone commit and commit it with the code.

## Current focus
- Upgrade Phase 1 (visual quality, SPEC 29–33, `docs/features/visual-quality.md`) is built on branch `phase1-visual-quality` (from `claude/optimistic-bell-wuzs0p`), not pushed. Phase 2 (Visual Edit Director: highlight windows, hook->build->payoff order, cues, `--override`/`--job-config`) and Phase 3 (Remotion compositor) are not started; the user's brief is in the 2026-12-30 conversation.
- Christmas market Reel (job `0554b69be3d0-v1`, `--style config/style-xmas-pass3.yaml --mood calm`, title "Christmas Market"): delivered pass 8 in `out/final/Christmas-Market-Reel*`. `config/style-xmas-pass3.yaml` is a one-off copy: never commit it.

## Completed and verified (details: git log, SPEC 1–33, MEMO)
- Phases 0–15 of `docs/TASKLIST.md` (pipeline, eval, moods, GWDG, captions, grade, shots, b-roll, slow motion, NVENC, post).
- Proofread drops sentences only Whisper heard (`proofread.unheard_max_probability`).
- Phase 1: bt709 limited range out (eval `output_color`); HDR PQ/HLG tone map (`color.tonemap` mobius); LUT grades (`grade.lut`, `config/luts/<mood>.cube` baked by `tools/bake_lut.py`) + grain (serene/calm 4); vid.stab for shaky used centre-crop clips (`stabilize.*`, `jobs/<id>/stab/`); two-person `group` framing (`framing.second_face_min_share`, `two_face_ratio`, `group_margin`). Moods are checked against the `Style` schema, so old full style copies take new mood settings.
- Checks: 271 fast tests pass; the one failure is `test_watch_can_leave_recordings_in_place` (Windows symlinks need Developer Mode: WinError 1314). ruff + mypy clean.

## Real clips
- Market clips: `inbox/split/` (escalator-reveal, market-friend, market-you-end; Pixel, 4K HEVC, SDR full range). Stuttgart winter clips are no longer in the inbox. No HDR or shaky centre-crop clip on hand: those paths are tested on generated clips only.

## Next step
1. User reviews the Phase 1 rerun of the market Reel (scratch copy; eval label `phase1b`: all checks pass, same metrics as pass8, framing identical) against pass 8.
2. Phase 2 design doc (`docs/features/`), then contract first (`EditPlan` cues, highlight windows).
3. Measure on a real HDR (Pixel "HDR video" on) and a shaky handheld scenery clip when the user has them.

## Open questions
- Push / PR for `phase1-visual-quality`: the user's call.
- Grain 4: on the market Reel bitrate went 16.0 -> 16.2 Mbit/s (a flat test picture: ~20 Mbit/s). Keep unless the user dislikes the texture.
