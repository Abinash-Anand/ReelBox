# Handoff

Max 40 lines. Update before each milestone commit and commit it with the code.

## Current focus
- M1 Skeleton: CLI, job folders and statuses, duplicate detection, input probe.

## Completed and verified
- (nothing yet; list an item only after its tests pass)

## Next step
1. Write `pyproject.toml` and `src/reelbox/contracts.py` (`Job`, `Style`), then `stages/ingest.py :: create_job()` with `tests/test_ingest.py`; run `pytest -q --tb=short tests/test_ingest.py`.

## Open questions
- GWDG models for edit planning and light text tasks (user to paste `/v1/models` output).
- Transcription: local faster-whisper or GWDG Whisper (needs word timestamps).
- Laptop OS and GPU; default max Reel length; caption font.
