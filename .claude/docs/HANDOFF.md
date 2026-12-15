# Handoff

Max 40 lines. Update before each milestone commit and commit it with the code.

## Current focus
- M5 Hook and story: an LLM (GWDG / SAIA, OpenAI-compatible) picks the hook line and the strongest segment; rule-based fallback when the LLM fails or no key is set. SPEC acceptance 8.

## Completed and verified
- M1 Skeleton; M2 Transcription; M3 First complete Reel (pacing, captions, loudness, preview).
- M4 Framing (82 fast + 3 slow tests, ruff + mypy strict clean):
  - YuNet face detection (`config/models/`), median + dead-zone + speed-capped path, gaps filled, centre-crop fallback with warning below 30% face frames.
  - `lift_scale` zooms (<= 1.3) so a low face clears the bottom UI zone; zooms 1.08 at sentence starts, >= 6 s apart.
  - `geometry.crop_at` shared by frame and render; render moves a fixed-size crop with `sendcmd` and zooms with `zoompan`.
  - Captions: balanced two-line wrap, no lone-word captions.
  - End to end: talking clip with a moving face -> preview follows the face, zoom visible, captions clear of it (frames checked by eye).

## Next step
1. Contracts: `LLMStyle` (`base_url`, `plan_model`, `light_model`, `timeout_s`, `max_retries`) in `config/style.yaml`; `StoryPick` (hook word range, kept word ranges, reason) in `contracts.py`.
2. `src/reelbox/llm.py :: LLMClient` (stdlib HTTP, `GWDG_API_KEY` env, retries with backoff on 429/5xx, JSON-only answers), fake client in tests: `pytest -q --tb=short tests/test_llm.py`.
3. `plan.py`: prompt with numbered sentences, validate the pick (indices, order, length <= max), build segments hook-first, cache the answer in `jobs/<id>/llm_pick.json` (`--refresh-llm` to redo); on any failure use the rule plan and add a warning; `EditPlan.source = "llm"`.
4. Real-model check needs the key and model names (see Open questions); everything else runs with the fake client.

## Open questions
- GWDG models for edit planning and light text tasks (user to paste `/v1/models` output). Until then M5 uses placeholder model names in `config/style.yaml` and is tested with a fake LLM.
- A 10–15 s face clip from the user to replace the synthetic face test.
- Default branch is still `claude/optimistic-bell-wuzs0p`; user to rename it to `main` on GitHub.
