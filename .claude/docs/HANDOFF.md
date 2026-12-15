# Handoff

Max 40 lines. Update before each milestone commit and commit it with the code.

## Current focus
- M3 First complete Reel: trim pauses and fillers (keep natural pauses), caption chunks, centre crop to 9:16, loudness -14 LUFS, burned-in captions, `--preview`. SPEC acceptance 1, 4, 5, 6 (box inside safe zone), 9.

## Completed and verified
- M1 Skeleton: CLI (`run`, `rerun --from`, `status`), jobs, sha256 dedupe, input checks.
- M2 Transcription (37 fast + 2 slow tests pass, ruff + mypy strict clean):
  - `Word`, `Transcript`, `Style.transcription` contracts; `config/style.yaml` + `config.load_style`.
  - `media.extract_audio` (16 kHz mono wav), `media.load_pcm16`; `stages/transcribe.py` with `FasterWhisperBackend`.
  - Real Whisper `tiny` on espeak EN + DE: right language, ordered word times (`pytest -m slow`).
  - End to end: `reelbox --style tiny.yaml run talk_de.mp4` -> `transcript.json`, 22 German words.
  - Stage warnings live on `StageRecord.warnings`; `job.warnings` = latest run of each stage.

## Next step
1. Contracts: `EditPlan` (keep ranges, caption chunks), `Framing` (crop box per output), style sections `pacing`, `captions`, `safe_zone`, `render` in `contracts.py` + `config/style.yaml`.
2. `stages/plan.py :: plan_edit()` rules only: cut only in gaps between words; shorten gaps > `pacing.max_pause_ms`; drop filler words (EN/DE lists in style); caption chunks <= 2 lines x `captions.max_chars`, >= 0.7 s. Test: `pytest -q --tb=short tests/test_plan.py`.
3. `stages/frame.py :: plan_framing()` centre crop to 9:16.
4. `media.render()` + `stages/render.py`: trim/concat, loudnorm two-pass, ASS captions with Montserrat Bold (download OFL font into `config/fonts/`), 1080x1920 H.264/AAC to `out/<name>_v<n>.mp4`; `--preview` 540x960.

## Open questions
- GWDG models for edit planning and light text tasks (user to paste `/v1/models` output). Until then build M5 with a fake LLM and the rule-based fallback.
- A 10–15 s face clip from the user for the M4 framing test.
- Default branch is still `claude/optimistic-bell-wuzs0p`; user to rename it to `main` on GitHub.
