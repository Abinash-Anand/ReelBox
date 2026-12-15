# Handoff

Max 40 lines. Update before each milestone commit and commit it with the code.

## Current focus
- Polishing phase, planned in `docs/TASKLIST.md` (Phases 0–6) with designs in `docs/features/` (all `draft`). Waiting on the user's open decisions D1–D5 there (phase order, default output format, title text source, watch subfolders, Stuttgart clips). Next: Phase 0 housekeeping, then Phase 1 peak fix. Feature code starts only after its doc is approved (`/o1-feature`).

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
- Whisper echo fix (116 fast + 3 slow tests): `transcribe.merge_echoes` joins a low-confidence word that repeats the end of the touching word before it ("textbook." + "book.") into that word. Hard EN rerun: the Reel now says "No textbook." in full.
- M6a Watch folder (130 fast + 3 slow tests; SPEC criteria 11–13): `reelbox watch <folder> [--once] [--preview]`, global `--mood/--style/--out-dir` apply. `watch.FolderWatcher` polls every `watch.poll_interval_s` (2 s), hands out a video once size + mtime stayed the same for `watch.settle_s` (5 s); top level only, hidden/empty/non-video skipped; each file once per session unless it changes. `cli.make_reel` is shared with `run`. Finished recordings (made or already made) move to `<folder>/done/` (`watch.done_folder`, "" = leave them; never overwrites: talk-2.mp4); jobs reading them follow (`cli._put_away`), so `rerun` still works; failed ones stay. Real check: a clip copied in 6 chunks over 6 s was taken only after it settled; an identical copy said "Already made"; Ctrl+C prints "Stopped watching.".
- First real recording (2026-12-15): user's Codex hackathon stage talk (60 s, vertical 1080×1920 HEVC 60 fps, full-body presenter). Face found, no warnings; 42.2 s Reel, hook "…the staircase can be a major issue…", rambling start and cut-off end dropped, captions clear. Found + fixed: unpunctuated runs split into one-word sentences (`split_sentences`). Clip kept out of git.

## Next step
1. Phase 0 in `docs/TASKLIST.md`: fix the mypy error in `tests/test_frame.py:103`, then `mypy src tests` in the commit check; move the new features into SPEC once D1 is answered.
2. Phase 1: true peak after AAC (+0.9 dBTP on the hackathon clip, see MEMO): measure the encoded file, correct the audio only, remux.
3. Then Phase 2 (tuning harness), with the baseline on the hackathon clip.

## Open questions
- User decisions D1–D5 in `docs/TASKLIST.md`.
- PRs #1–#3 merged; the planning docs (`docs/TASKLIST.md`, `docs/features/`) are on `claude/peaceful-curie-h2vp8g`, not yet in a PR. Default branch still `claude/optimistic-bell-wuzs0p` (user to rename to `main`).
- A 10–15 s face close-up from the user, for a real framing test.
