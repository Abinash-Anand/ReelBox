# Handoff

Max 40 lines. Update before each milestone commit and commit it with the code.

## Current focus
- v1 (M1–M5 plus the crisp/calm moods) is built; every in-scope item in `docs/SPEC.md` is done, and the real-model hook check is done. Waiting on the user for a real recording (face + voice). M6 (watch folder, tuning harness, more presets) is outside v1: ask before starting it.

## Completed and verified
- M1 Skeleton; M2 Transcription; M3 First complete Reel; M4 Framing (face path, lift, zooms).
- M5 Hook and story (104 fast + 3 slow tests, ruff + mypy strict clean):
  - `llm.LLMClient`: stdlib HTTP to `{base_url}/chat/completions`, key from `GWDG_API_KEY`, retries 429/5xx/network with backoff (honours Retry-After), fails fast on 401/403/404 with a hint, strips `<think>`, takes the first JSON object.
  - `plan.plan_story`: numbered sentences in the prompt (text only, fillers left out); the model returns sentence numbers; hook first, kept sentences in source order; over-length picks drop their last sentences; padding never shows a left-out word.
  - `cli._story_plan`: answer cached in `jobs/<id>/llm_pick.json` (hash of model + prompt), `--refresh-llm` asks again; no key / API error / bad pick -> rule plan, job `done` with a plain warning.
  - Render plays reordered segments (one input per in-order run, joined); `to_output(..., not_before=)` keeps caption and zoom ends after their starts.
  - End to end (espeak speech, real Whisper tiny, stand-in model picking the last sentence): Reel opens with the hook, re-transcribed audio is in the planned order, all captions shown (frames checked by eye); rerun from plan reused the cached answer.

- Moods (109 fast + 3 slow tests): `config/presets/crisp.yaml` (45 s, tight pauses, zooms every 4 s at 1.12) and `calm.yaml` (looser pauses, zooms every 10 s at 1.05) merged over `style.yaml` by `config.load_style(path, mood)`; unknown keys and moods are plain errors. `--mood` on `run`/`rerun`; `Job.mood` is kept for reruns and shown by `status`. Same speech clip: crisp 11.1 s, 5 cuts, 8 captions, 2 zooms; calm 12.1 s, 1 cut, 5 captions, 1 zoom.
- Real-model check (2026-12-15): 4 SAIA models on 4 espeak clips (EN, DE, hard EN 74 s, hard DE 56 s), Whisper `small`. Kept `deepseek-v4.1-flash-1017` (valid JSON 10/10, 4–19 s, picks the result sentence as hook); Qwen models were slow or timed out (MEMO). End to end with the real key: hard EN -> 48.1 s Reel that opens with "After three months... I passed the B2 exam", tangents and outro cut, captions in sync (frames checked); hard DE -> 36 s preview opening with "weniger Planen hat mich produktiver gemacht".

## Next step
1. With the user's real recording: `reelbox run <clip>`; check the hook and `llm_pick.json`. Tune `plan.STORY_SYSTEM` only if picks are poor (offline, over several clips).
2. With the user's 10–15 s face clip (kept out of git): add a slow test that reads its path from an env var, replacing the synthetic face check.

## Open questions
- Whisper `small` split "No textbook." into "No textbook." + a phantom "book." (0.3 s); the LLM left the phantom out, so the Reel says "No text." Watch for this on real clips; possible fix: merge a 1-word sentence that repeats the end of the previous word into it.
- A 10–15 s face clip from the user to replace the synthetic face test.
- Default branch is still `claude/optimistic-bell-wuzs0p`; user to rename it to `main` on GitHub.
- Start M6 (watch folder, tuning harness, presets)? It is outside v1 in `docs/SPEC.md`.
