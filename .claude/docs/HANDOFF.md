# Handoff

Max 40 lines. Update before each milestone commit and commit it with the code.

## Current focus
- M2 Transcription: words with start/end times, language detected per video (EN or DE). SPEC acceptance 3.

## Completed and verified
- M1 Skeleton (24 tests pass, ruff + mypy strict clean):
  - `contracts.py`: `Job`, `JobStatus`, `MediaInfo`, `StageRecord`, `StageError`.
  - `stages/ingest.py`: `create_job` (sha256 dedupe, resume unfinished, `--new-version` -> v2), `check_input` (no audio, < 5 s, non-video -> plain error).
  - `media.py :: probe` (ffprobe), `store.py` (atomic `job.json`), `cli.py` (`run`, `rerun --from`, `status`; only place that sets status).
  - Verified by hand: `pip install -e ".[dev]"`, `reelbox run`, duplicate message, `status`, missing-file error.

## Next step
1. Add `Word`, `Transcript` to `src/reelbox/contracts.py` (test in `tests/test_contracts.py`).
2. Write `src/reelbox/stages/transcribe.py :: transcribe()` behind a `Transcriber` protocol: `media.extract_audio()` -> 16 kHz mono wav, then the backend writes `transcript.json`. Test with a fake backend: `pytest -q --tb=short tests/test_transcribe.py`.
3. Add `("transcribe", ...)` to `cli.STAGES`.

## Open questions
- Transcription backend: local faster-whisper (default plan) or GWDG Whisper, which must return word timestamps. The cloud environment can't download Whisper models (huggingface.co isn't allowed), so the real model is tested on the laptop.
- GWDG models for edit planning and light text tasks (user to paste `/v1/models` output).
- Laptop OS and GPU; default max Reel length; caption font.
- Default branch is still `claude/optimistic-bell-wuzs0p`; user to rename it to `main` on GitHub.
