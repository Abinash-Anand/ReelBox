# Spec: ReelBox

## Goal
ReelBox is a personal short-video studio. It turns one raw talking-head recording (English or German) into a finished 1080×1920 vertical Reel: hook first, dead air trimmed, voice levelled, subject framed inside Instagram's safe zones, word-synced captions. It runs as a CLI on the user's laptop, and every step can be inspected and re-run on its own.

## Inputs and outputs
- In: a video file (`reelbox run <file>`), the style guide `config/style.yaml`, an optional mood (`--mood crisp|calm`), optional flags (`--preview`, `--new-version`, `--from <stage>`, `--refresh-llm`).
- Out: `out/<name>_v<n>.mp4` (H.264 + AAC, 1080×1920, 30 fps) and `jobs/<job-id>/` holding `job.json` (status and messages) and one JSON file per stage.

## In scope (first version = milestones 1–5)
- M1 Skeleton: CLI, job folders, statuses (`waiting`, `running`, `done`, `needs_attention`), duplicate detection by content hash, input probe.
- M2 Transcription: words with start and end times, language detected per video (EN or DE).
- M3 First complete Reel: trim silence and filler words while keeping natural pauses, caption chunks, centre crop to 9:16, loudness levelling, burned-in captions, fast preview render.
- M4 Framing: face-aware crop, captions and focal areas inside safe zones, subtle zooms at story beats.
- M5 Hook and story: an LLM chooses the hook line and the strongest segment; rule-based fallback when the LLM fails.
- Style guide (fonts, colours, margins, zoom frequency, pacing) in one YAML file, with two moods: `crisp` and `calm`.

## In scope (milestone 6, started 2026-12-15 at the user's request)
- M6a Watch folder: `reelbox watch <folder>` makes a Reel from each new recording dropped into the folder, with the same flags and results as `reelbox run`.

## Out of scope (ask before adding)
- Tuning harness, more presets (rest of milestone 6).
- GUI or web UI, cloud hosting, uploading to Instagram, multi-camera, b-roll, music, sound effects.

## Acceptance criteria
1. `reelbox run clip.mp4` writes a 1080×1920 H.264/AAC file to `out/`, and the job ends `done`.
2. Running the same file again reports the existing job and renders nothing; `--new-version` makes `_v2`.
3. `transcript.json` gives every word a start and end time; the EN and DE fixture clips are transcribed in their own language.
4. Every cut falls in a gap between words, never inside one. Pauses longer than `pacing.max_pause_ms` are shortened to it; shorter pauses stay.
5. Output loudness is −14 LUFS ±1 integrated, true peak ≤ −1 dBTP.
6. Each caption is at most 2 lines of at most `captions.max_chars` characters, stays on screen at least 0.7 s, and its box lies inside the safe zone from the style guide.
7. On the face fixture, the face centre stays inside the crop and outside the bottom/right UI zones in ≥ 95% of sampled frames.
8. The first seconds of the output are the hook span named in `edit_plan.json`; if the LLM call fails, the fallback plan is used and the job ends `done` with a warning.
9. `reelbox rerun <job> --from render` repeats only that stage and later ones; `--preview` renders 540×960 in under a quarter of the full render time.
10. A missing file, no audio track, a clip under 5 s or no speech ends the job `needs_attention` with a plain-language message and the next thing to check.
11. `reelbox watch <folder>` takes a video only after its size and modification time have stayed the same for `watch.settle_s`; files still being copied, hidden files and non-videos are left alone.
12. In one watch session each file is handled once; it is handled again only if it changes. Recordings already made are skipped with one line; a failed one ends `needs_attention` and the watcher goes on with the next file. A recording whose Reel is made (or was already made) moves to `<folder>/<watch.done_folder>/` without overwriting anything, and its job points to the new path; failed recordings stay in the folder.
13. `reelbox watch <folder> --once` handles what is in the folder, then exits (code 1 if any job needs attention); without `--once`, Ctrl+C stops it cleanly.

## Decisions
| Decision | Why | Date |
| :--- | :--- | :--- |
| Python 3.12+ CLI with ffmpeg, on the laptop | Private, no hosting; ffmpeg does all cutting and rendering | 2026-12-15 |
| Pipeline of stages, each writing JSON validated by pydantic | Re-run or fix one stage without rebuilding the rest | 2026-12-15 |
| LLM steps use GWDG Academic Cloud / SAIA (OpenAI-compatible API) | User's academic access instead of a paid API or a heavy local model | 2026-12-15 |
| Only transcript text goes to the LLM, never video | Fewer tokens, privacy, lower rate-limit use | 2026-12-15 |
| Style guide and moods in YAML | Changing the look never touches code | 2026-12-15 |
| Transcription: local faster-whisper, audio passed as 16 kHz numpy samples | Word timestamps and EN/DE detection verified on test speech; GWDG Whisper can be added later as a second backend | 2026-12-15 |
| Default max Reel length 60 s (`crisp` 45 s), in `config/style.yaml` | User accepted defaults; change any time | 2026-12-15 |
| Moods are partial YAML files in `config/presets/` merged over `style.yaml`; a setting the style guide lacks is an error; a job remembers its mood for reruns | One place for defaults, moods list only what differs, typos can't pass silently | 2026-12-15 |
| Caption font: Montserrat Bold (SIL Open Font License), bundled in `config/fonts/` | Open licence, readable on phones; swap in the style guide | 2026-12-15 |
| Assume a CPU-only laptop: Whisper `small` int8 by default, model set in the style guide | Works everywhere; a GPU only makes it faster | 2026-12-15 |
| Face detection: OpenCV YuNet (MIT, 230 KB), model committed in `config/models/` | Accurate, small, no runtime download; Haar cascades are no longer bundled with OpenCV | 2026-12-15 |
| Watch folder polls (every `watch.poll_interval_s`) instead of OS file events; top level of the folder only | No new dependency, works the same on macOS, Linux and Windows | 2026-12-15 |
| Finished recordings move to a `done/` subfolder (user's request); failed ones stay | The folder shows at a glance what is still to do; `watch.done_folder: ""` turns it off | 2026-12-15 |
| The LLM picks sentence numbers only (hook, then kept sentences in source order); the answer is cached per prompt and model | It can't rewrite or invent speech, and cuts stay between words | 2026-12-15 |
| Speech test clips generated with espeak-ng (EN and DE) | No real recordings in the repo; real-voice checks happen on the laptop | 2026-12-15 |
| Hook picker model: `deepseek-v4.1-flash-1017` on GWDG SAIA | Best of 4 tried on 4 EN/DE clips: valid JSON every time, strongest hooks, 4–19 s per answer; both Qwen models took 1–3 min or timed out | 2026-12-15 |

## Open questions
- A 10–15 s clip of the user talking, for the M4 face-framing test.
