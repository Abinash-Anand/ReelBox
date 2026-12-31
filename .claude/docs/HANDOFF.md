# Handoff

Max 40 lines. Update before each milestone commit and commit it with the code.

## Current focus
- The 3-phase upgrade (2026-12-30 brief) is built on branch `phase1-visual-quality` (from `claude/optimistic-bell-wuzs0p`), not pushed: Phase 1 visual quality (SPEC 29–33), Phase 2 Visual Edit Director (SPEC 34–37, `docs/features/edit-director.md`), Phase 3 Remotion compositor (SPEC 38–39, `docs/features/compositor.md`). The user reviews `out/phase3/Christmas-Market-Reel-{remotion,ffmpeg}.mp4`.
- Christmas market Reel (job `0554b69be3d0-v1`): delivered pass 8 stays in `out/final/`. The job's output now points to the scratch Phase 3 render; its patch is stored in `job.style_patch` (the xmas look + `render.compositor: remotion`). `config/style-xmas-pass3.yaml` is a one-off copy: never commit it (same look as patch: `pacing.scenes clip_edges, scene_max_s 14; graphics.title_font_size 84, title_max_chars 18, title_blur 4`).

## Completed and verified (details: git log, SPEC 1–39, MEMO)
- Phases 0–15 of `docs/TASKLIST.md`; Phase 1: bt709 limited out, HDR tone map, LUT + grain, vid.stab, two-person framing.
- Phase 2: `--override key=value` / `--job-config patch.yaml` (kept by the job); `pacing.scene_windows` highlight windows; story arc (`plan_blocks` -> GWDG `llm/arc.json` -> `arrange`, `Segment.beat`, `pacing.arc llm|source`); `EditPlan.cues` (`src/reelbox/cues.py`: zoom_punch drives the crop, keyword_pop, stat_card, broll_cut, speed_ramp; GWDG picks words in `llm/cues.json`); ASS draws pops/cards in the safe zone.
- Phase 3: `render.compositor: remotion` (default). ffmpeg plates per piece -> `compositor/props.json` (`CompositorProps`, `props.schema.json`) -> Remotion 4 (`compositor/`, React 19 + TS, Framer Motion bezier) -> `media.finish_reel` (final encode, grain, two-pass loudnorm). Fallback to ffmpeg with a warning. Text sizes match libass (`libass_scale`); plates map 1:1 to the output.
- Real checks: market Reel eval `phase2` and `phase3b` = pass8 on every metric and hard check; Remotion detail matches the ffmpeg path; all 4 other transitions checked on generated clips.
- Checks: 302 fast tests pass, 3 Remotion tests pass (`pytest -m remotion`); the one failure is `test_watch_can_leave_recordings_in_place` (Windows symlinks need Developer Mode: WinError 1314). ruff + mypy + tsc clean.

## Real clips
- Market clips: `inbox/split/` (Pixel, 4K HEVC, SDR full range). No HDR or shaky centre-crop clip on hand: those paths are tested on generated clips only.

## Next step
1. User reviews the Remotion vs ffmpeg market Reels (`out/phase3/`); tune `compositor:` in style.yaml (scrim, active_scale, progress bar) from their notes.
2. A talking-head Reel with many captions would exercise kinetic captions, keyword pops and stat cards on real speech (the market Reel has one word).
3. Measure on a real HDR and a shaky handheld clip when the user has them.

## Open questions
- Push / PR for `phase1-visual-quality`: the user's call.
- Remotion needs Node + `npm install` in `compositor/` on any new machine (else the ffmpeg fallback warns).
