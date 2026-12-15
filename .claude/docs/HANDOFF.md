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
2. Write `src/reelbox/stages/transcribe.py :: transcribe()` behind a `Transcriber` protocol: `media.extract_audio()` -> 16 kHz mono wav, then the backend writes `transcript.json`. Unit tests use a fake backend: `pytest -q --tb=short tests/test_transcribe.py`. Add faster-whisper to `pyproject.toml` and one slow test (marked) on espeak-ng EN and DE speech with the `tiny` model.
3. Add `("transcribe", ...)` to `cli.STAGES`.

## Open questions
- GWDG models for edit planning and light text tasks (user to paste `/v1/models` output). Until then build M5 with a fake LLM and the rule-based fallback.
- A 10–15 s face clip from the user for the M4 framing test.
- Default branch is still `claude/optimistic-bell-wuzs0p`; user to rename it to `main` on GitHub.
