# Handoff

Max 40 lines. Update before each milestone commit and commit it with the code.

## Current focus
- M4 Framing: face-aware 9:16 crop that follows the speaker smoothly, captions and face clear of Instagram UI, subtle zooms at beats. SPEC acceptance 7 (face centre inside crop and outside bottom/right UI zones in >= 95% of sampled frames).

## Completed and verified
- M1 Skeleton; M2 Transcription (faster-whisper word times, EN/DE).
- M3 First complete Reel (68 fast + 2 slow tests, ruff + mypy strict clean):
  - `plan.py`: cuts only in gaps, pauses > 350 ms shortened (550 ms after . ! ?), EN/DE fillers dropped, 60 s limit cut at a sentence end, caption chunks (<= 2 x 18 chars, >= 0.7 s, never across a sentence).
  - `frame.py`: centre crop, phone rotation. `render.py`: Pillow-measured caption layout inside the safe zone, ASS captions (Montserrat Bold), ffmpeg cut/crop/scale, two-pass loudnorm (-14 LUFS verified), preview 540x960.
  - CLI: 5 stages, `--preview`, `--out-dir`; preview-only job + `run` renders the final from `render` without re-transcribing.
  - End to end with real Whisper: 19.8 s recording with long pauses -> 12.0 s 1080x1920 Reel; frame checked by eye.

## Next step
1. Pick a face detector that installs on Python 3.12/3.13 without extra hosts: OpenCV `FaceDetectorYN` (YuNet, model from GitHub) or Haar cascades bundled in opencv-python; record the choice in `docs/SPEC.md` Decisions.
2. `Framing` contract: crop keyframes over time (`t`, `cx`, `cy`, `scale`) + `zooms`; `media.sample_frames()` to read frames at ~5 fps.
3. `frame.py :: plan_framing()`: detect faces, smooth the path (no jitter, max speed), keep the face above the bottom UI zone; zoom 1.0 -> ~1.08 at sentence starts every `framing.zoom_every_s`. Test with a moving-face fixture: `pytest -q --tb=short tests/test_frame.py`.
4. `media.render_reel`: drive crop and zoom from keyframes (sendcmd or a crop expression).

## Open questions
- GWDG models for edit planning and light text tasks (user to paste `/v1/models` output). Until then build M5 with a fake LLM and the rule-based fallback.
- A 10–15 s face clip from the user for the M4 framing test (until then: a synthetic moving face built from a public test photo).
- Default branch is still `claude/optimistic-bell-wuzs0p`; user to rename it to `main` on GitHub.
