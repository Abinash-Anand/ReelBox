# Handoff

Max 40 lines. Update before each milestone commit and commit it with the code.

## Current focus
- All phases in `docs/TASKLIST.md` (0–15) are built. GWDG first (user's rule, 2026-12-15): video, frames and audio may go to GWDG; the laptop only where GWDG can't. Music and sound effects parked: the user adds the song in Instagram.
- Waiting on the user: their verdict on the Stuttgart Reel v2 vs their CapCut edit (`reelbox verdict dfa9c60e463e-v1 reelbox|mine|tie --note ..`), then turn their notes into eval checks.

## Completed and verified (details: git log, SPEC 1–28, MEMO tuning log)
- M1–M6 + Phases 0–6: pipeline, eval harness (`reelbox eval`, `--set`), output format, multi-clip, moods (serene/crisp/calm/playful), tuning (Whisper medium + VAD, tighten_words, min_face_share).
- 7 `--length`/`--brief`; 8 GWDG backend (story deepseek-v4.1-flash, vision gemma-4-31b-it, Whisper large-v3; cached in `jobs/<id>/llm/`); 9 voice cleanup; 10 CapCut-style captions.
- 11 grade per mood, transitions (crossfade/dip/zoom/whip/blur), level matching. 12 shots (shake + GWDG look weights + clip notes), eval face_in_frame_share.
- 13 slow motion for 60 fps scenery (`motion.scene_speed`), `--broll <folder>` (GWDG matches clips/photos to the word they illustrate).
- 14 NVENC + CUDA Whisper with CPU fallback (not measured on the laptop yet: no GPU here).
- 15 stage `post`: `<reel>_cover.jpg` (GWDG picks; shot frames rebuilt from the clip with crop + grade, no captions) and `<reel>_post.txt` (creator's voice, ≤ 8 hashtags); `reelbox verdict`.
- Checks: 252 fast + 3 slow tests; ruff + mypy clean. Tune / held-out 14/14 / 14/14 (label p15).

## Real clips (scratch, not in git; `<scratchpad>` = /tmp/claude-0/s/492970451187/scratchpad)
- Tuning set `<scratchpad>/tune/clips.yaml` (talkA tune, talkB held-out, crisp).
- Stuttgart `dfa9c60e463e-v1` in `<scratchpad>/stgt/jobs` (serene, title, --length 20): `stgt/Winter_evenings_in_Stuttgart_v2.mp4` + `_cover.jpg` + `_post.txt`.
- Full talk `f942a9d32d99-v1` in `<scratchpad>/hack/jobs` (playful, --length 30, --broll `<scratchpad>/broll`).
- Multi-clip stand-in `89a68949189a-v1` in `<scratchpad>/multi/jobs`.

## Next step
1. User's verdicts -> MEMO -> eval checks where a note is measurable.
2. On the user's laptop: time NVENC vs libx264 and CUDA Whisper (TASKLIST Phase 14 note).
3. Parked, ask the user first: music, sound effects, emoji, text behind the subject (needs a segmentation model), speed ramps.

## Open questions
- Default branch still `claude/optimistic-bell-wuzs0p` (user to rename to `main`). Work since PR #3 is on `claude/peaceful-curie-h2vp8g`.
