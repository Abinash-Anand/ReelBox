# Handoff

Max 40 lines. Update before each milestone commit and commit it with the code.

## Current focus
- v1 (M1–M5 plus the crisp/calm moods) is built; every in-scope item in `docs/SPEC.md` is done. Waiting on the user for the real-model check (GWDG key + model name) and a real face clip. M6 (watch folder, tuning harness, more presets) is outside v1: ask before starting it.

## Completed and verified
- M1 Skeleton; M2 Transcription; M3 First complete Reel; M4 Framing (face path, lift, zooms).
- M5 Hook and story (104 fast + 3 slow tests, ruff + mypy strict clean):
  - `llm.LLMClient`: stdlib HTTP to `{base_url}/chat/completions`, key from `GWDG_API_KEY`, retries 429/5xx/network with backoff (honours Retry-After), fails fast on 401/403/404 with a hint, strips `<think>`, takes the first JSON object.
  - `plan.plan_story`: numbered sentences in the prompt (text only, fillers left out); the model returns sentence numbers; hook first, kept sentences in source order; over-length picks drop their last sentences; padding never shows a left-out word.
  - `cli._story_plan`: answer cached in `jobs/<id>/llm_pick.json` (hash of model + prompt), `--refresh-llm` asks again; no key / API error / bad pick -> rule plan, job `done` with a plain warning.
  - Render plays reordered segments (one input per in-order run, joined); `to_output(..., not_before=)` keeps caption and zoom ends after their starts.
  - End to end (espeak speech, real Whisper tiny, stand-in model picking the last sentence): Reel opens with the hook, re-transcribed audio is in the planned order, all captions shown (frames checked by eye); rerun from plan reused the cached answer.

- Moods (109 fast + 3 slow tests): `config/presets/crisp.yaml` (45 s, tight pauses, zooms every 4 s at 1.12) and `calm.yaml` (looser pauses, zooms every 10 s at 1.05) merged over `style.yaml` by `config.load_style(path, mood)`; unknown keys and moods are plain errors. `--mood` on `run`/`rerun`; `Job.mood` is kept for reruns and shown by `status`. Same speech clip: crisp 11.1 s, 5 cuts, 8 captions, 2 zooms; calm 12.1 s, 1 cut, 5 captions, 1 zoom.

## Next step
1. User: paste the output of `curl -s -H "Authorization: Bearer $GWDG_API_KEY" https://chat-ai.academiccloud.de/v1/models`, then set `llm.plan_model` in `config/style.yaml` (placeholder `qwen3-235b-a22b`).
2. With the key set (laptop env, or the "reelbox" cloud environment's settings): `reelbox run <real clip>`; check the hook choice and `llm_pick.json`. Tune `plan.STORY_SYSTEM` only if picks are poor (offline, over several clips).
3. With the user's 10–15 s face clip (kept out of git): add a slow test that reads its path from an env var, replacing the synthetic face check.

## Open questions
- GWDG model for edit planning (needs the `/v1/models` list); a light model is not needed yet.
- A 10–15 s face clip from the user to replace the synthetic face test.
- Default branch is still `claude/optimistic-bell-wuzs0p`; user to rename it to `main` on GitHub.
- Start M6 (watch folder, tuning harness, presets)? It is outside v1 in `docs/SPEC.md`.
