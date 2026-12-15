# Handoff

Max 40 lines. Update before each milestone commit and commit it with the code.

## Current focus
- Polishing phase per `docs/TASKLIST.md` (user delegated all decisions; running phases in order without asking). Phases 0–5 done; next Phase 6 (hill climbing).

## Completed and verified
- M1–M5, moods (crisp, calm), M6a watch folder with `done/`: see git history and SPEC 1–13.
- Phase 1 peak fix: render measures the encoded Reel (`render.settle_loudness`) and walks `render.peak_retries` (audio-only re-encode, `media.replace_audio`). Also fixed: the measuring pass used afade d=0 = 1 s fades (3 dB error on short segments).
- Phase 2 harness: `reelbox eval <job> [--label] [--against] [--no-sheet]`, `--set tuning/clips.yaml` (copy `tuning/clips.example.yaml`; tune/held_out totals), reports + contact sheet in `jobs/<id>/evals/`. Hard checks: size, fps, av_sync, loudness, true_peak, no_cut_inside_word, captions_long_enough, captions_in_safe_zone, hook_first. Soft metrics in `evaluate.DIRECTION`.
- Phase 3 output format: `--resolution 1080p|2k|4k --fps 30|60|source` on run/rerun/watch; one question on a terminal only (`cli._ask_format`); kept on `Job.output_format`; "source" snaps phone VFR (59.87) to 59.94 = 60000/1001; preview ≤ 30 fps; upscale warning only when a smaller size would look the same.
- Phase 4 multi-clip: `reelbox run a.mp4 b.mp4 c.mp4`; watch subfolder = one Reel (moves to `done/` as a folder). Joined timeline (`timeline.clip_bounds/to_local/split_at_clips`); one Whisper pass over joined audio; scenes (`pacing.scenes`, `scene_min_s/max_s`); `JobFraming` per clip, `framing.min_face_px`; render pieces per clip (`media.Piece`, `media.Cut`). No audio / no speech now make a picture-only Reel (SPEC 10 changed, 18).
- Phase 5 themes: moods serene / crisp / calm / playful; `motion:` (key-point punch-ins, drift), `transitions:` (crossfade/dip via `timeline.overlaps`, xfade/acrossfade), `graphics:` (`--title` card, crisp callouts, playful accents spaced ≥ 60/cap s). Captions split at jumps; one caption at a time. Eval adds captions_one_at_a_time, captions_within_a_shot, graphics_in_safe_zone, accents_capped, length_matches_plan.
- Checks: 191 fast + 3 slow tests; `ruff check src tests && mypy src tests` clean.

## Real clips (scratch, not in git)
- Hackathon talk job `f942a9d32d99-v1` in `<scratchpad>/hack/jobs` (`--jobs-dir`): labels baseline / pieces (plain), crisp-v0, playful-v0/v1; now in the playful mood. Worst soft metric: cut loudness jump (crisp 16.9 dB max).
- Multi-clip stand-in `89a68949189a-v1` in `<scratchpad>/multi/jobs`: hackathon 0–22 s + gradient scenery + 38–60 s; serene + title "Codex hackathon, Stuttgart": 37.7 s, 3 crossfades, labels serene-v0/v1, 13/13 hard.

## Next step
1. Phase 6: hill climbing with `reelbox eval --against` (protocol in TASKLIST); first target the cut loudness jump (crisp hackathon), then serene stand-in, calm, playful.

## Open questions
- Real Stuttgart winter-walk clips (D5) still to come; stand-ins in use.
- Default branch still `claude/optimistic-bell-wuzs0p` (user to rename to `main`). Work since PR #3 is on `claude/peaceful-curie-h2vp8g`, no PR yet.
