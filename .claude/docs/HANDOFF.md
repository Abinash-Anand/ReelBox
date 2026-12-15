# Handoff

Max 40 lines. Update before each milestone commit and commit it with the code.

## Current focus
- Phases 0–6 done, including the user's Stuttgart clips. Phase 7+ planned in `docs/TASKLIST.md` (GWDG first: video/frames/audio may go to GWDG; music parked, the user adds the song in Instagram). Phase 7 item 1 waits for the user's verdict on the Stuttgart Reel.

## Completed and verified
- M1–M5, moods (crisp, calm), M6a watch folder with `done/`: see git history and SPEC 1–13.
- Phase 1 peak fix: render measures the encoded Reel (`render.settle_loudness`) and walks `render.peak_retries` (audio-only re-encode, `media.replace_audio`). Also fixed: the measuring pass used afade d=0 = 1 s fades (3 dB error on short segments).
- Phase 2 harness: `reelbox eval <job> [--label] [--against] [--no-sheet]`, `--set tuning/clips.yaml` (copy `tuning/clips.example.yaml`; tune/held_out totals), reports + contact sheet in `jobs/<id>/evals/`. Hard checks: size, fps, av_sync, loudness, true_peak, no_cut_inside_word, captions_long_enough, captions_in_safe_zone, hook_first. Soft metrics in `evaluate.DIRECTION`.
- Phase 3 output format: `--resolution 1080p|2k|4k --fps 30|60|source` on run/rerun/watch; one question on a terminal only (`cli._ask_format`); kept on `Job.output_format`; "source" snaps phone VFR (59.87) to 59.94 = 60000/1001; preview ≤ 30 fps; upscale warning only when a smaller size would look the same.
- Phase 4 multi-clip: `reelbox run a.mp4 b.mp4 c.mp4`; watch subfolder = one Reel (moves to `done/` as a folder). Joined timeline (`timeline.clip_bounds/to_local/split_at_clips`); one Whisper pass over joined audio; scenes (`pacing.scenes`, `scene_min_s/max_s`); `JobFraming` per clip, `framing.min_face_px`; render pieces per clip (`media.Piece`, `media.Cut`). No audio / no speech now make a picture-only Reel (SPEC 10 changed, 18).
- Phase 5 themes: moods serene / crisp / calm / playful; `motion:` (key-point punch-ins, drift), `transitions:` (crossfade/dip via `timeline.overlaps`, xfade/acrossfade), `graphics:` (`--title` card, crisp callouts, playful accents spaced ≥ 60/cap s). Captions split at jumps; one caption at a time. Eval adds captions_one_at_a_time, captions_within_a_shot, graphics_in_safe_zone, accents_capped, length_matches_plan.
- Phase 6 tuning (MEMO tuning log, SPEC decisions): Whisper `medium` + `transcribe.tighten_words` (noise-floor trimming of word edges), `framing.min_face_share` 0.06, `plan._borrow` for short captions, eval `jump_level_step_db` replaces the misleading `cut_jump_db`.
- Stuttgart (user's 6 clips, serene, title "Winter evenings in Stuttgart"): `transcription.vad` stops Whisper inventing words in wind; `render.ambient_lufs` -30 for speechless Reels (`render.audio_style`); serene title 84 px + halo (`title_outline_px`, `title_blur`), `_wrap_title` balances lines. 12/12, 28.2 s, sent to the user.
- Checks: 199 fast + 3 slow tests; `ruff check src tests && mypy src tests` clean.

## Real clips (scratch, not in git; `<scratchpad>` = /tmp/claude-0/s/492970451187/scratchpad)
- Tuning set `<scratchpad>/tune/clips.yaml`: talkA (hackathon 0–30 s) tune, talkB (30–60 s) held-out, crisp; labels base, it1 … it6b, it7-vad.
- Stuttgart `dfa9c60e463e-v1` in `<scratchpad>/stgt/jobs` (clips in `stgt/clips`, c1–c6 in capture order; labels serene-v0 … v3; Reel `stgt/Winter_evenings_in_Stuttgart.mp4`).
- Full talk `f942a9d32d99-v1` in `<scratchpad>/hack/jobs` (playful now; labels crisp-v0, playful-*); multi-clip stand-in `89a68949189a-v1` in `<scratchpad>/multi/jobs` (serene + title; calm-v0, serene-final2).

## Next step
1. Get the user's verdict on the Stuttgart Reel vs their CapCut edit; gaps go in MEMO (Phase 7 item 1).
2. Phase 7: `--length`, `--brief`. Then Phase 8 (GWDG transcription endpoint `/v1/audio/transcriptions` exists, models unknown; media client).
3. Seen on Stuttgart, for later phases: 720p sources upscaled; handheld shake (no stabiliser); no colour grade.

## Open questions
- Default branch still `claude/optimistic-bell-wuzs0p` (user to rename to `main`). Work since PR #3 is on `claude/peaceful-curie-h2vp8g`, no PR yet.
