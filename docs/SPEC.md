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

## In scope (milestone 6, started 2026-12-15 at the user's request; plan in `docs/TASKLIST.md`)
- M6a Watch folder: `reelbox watch <folder>` makes a Reel from each new recording dropped into the folder, with the same flags and results as `reelbox run`.
- M6b Tuning harness: `reelbox eval` scores a finished job and compares before/after (`docs/features/tuning-harness.md`).
- M6c Output format: 1080p, 2K or 4K at 30, 60 or the source's fps (`docs/features/output-format.md`).
- M6d Multi-clip and general video: several clips into one Reel; speechless scenery kept as scenes; no-face framing fallbacks (`docs/features/multi-clip.md`).
- M6e Themes: moods `serene`, `crisp`, `calm`, `playful` drive pacing, motion, transitions and subtle graphics (`docs/features/themes.md`).

## In scope (upgrade Phase 1, started 2026-12-30 at the user's request)
- Visual quality and pre-processing (`docs/features/visual-quality.md`): delivery in bt709 limited range, HDR (PQ/HLG) to SDR tone mapping, `.cube` LUT grades per mood with subtle film grain, two-pass stabilisation of shaky centre-crop clips, framing that keeps two people in shot.

## In scope (upgrade Phase 2, started 2026-12-30 at the user's request)
- Visual Edit Director (`docs/features/edit-director.md`): per-job style overrides, several highlight windows per speechless clip, hook -> build -> payoff order for the brief, structured motion-graphic cues (zoom punches, keyword pops, stat cards, b-roll cuts, speed ramps).

## In scope (upgrade Phase 3, started 2026-12-30 at the user's request)
- Remotion compositor (`docs/features/compositor.md`): ffmpeg prepares clips and masters the audio; a Remotion project in `compositor/` draws camera moves, kinetic captions, cue overlays and transitions.

## Out of scope (ask before adding)
- GUI or web UI, cloud hosting, uploading to Instagram, multi-camera sync, music, sound effects. (Colour grading and b-roll moved in with the polishing phases in `docs/TASKLIST.md`.)

## Acceptance criteria
1. `reelbox run clip.mp4` writes a 9:16 H.264/AAC file to `out/` (1080×1920 by default; see 15), and the job ends `done`.
2. Running the same file again reports the existing job and renders nothing; `--new-version` makes `_v2`.
3. `transcript.json` gives every word a start and end time; the EN and DE fixture clips are transcribed in their own language.
4. Every cut falls in a gap between words, never inside one. Pauses longer than `pacing.max_pause_ms` are shortened to it; shorter pauses stay.
5. Output loudness is −14 LUFS ±1 integrated (a Reel with no speech: `render.ambient_lufs` ±1), true peak ≤ −1 dBTP.
6. Each caption is at most 2 lines of at most `captions.max_chars` characters, stays on screen at least 0.7 s, and its box lies inside the safe zone from the style guide.
7. On the face fixture, the face centre stays inside the crop and outside the bottom/right UI zones in ≥ 95% of sampled frames.
8. The first seconds of the output are the hook span named in `edit_plan.json`; if the LLM call fails, the fallback plan is used and the job ends `done` with a warning.
9. `reelbox rerun <job> --from render` repeats only that stage and later ones; `--preview` renders 540×960 in under a quarter of the full render time.
10. A missing file, a non-video or a recording (or set of clips) under 5 s ends the job `needs_attention` with a plain-language message and the next thing to check. No audio track or no speech is not an error since M6c: the Reel is made from the picture (see 18), with a plain warning.
11. `reelbox watch <folder>` takes a video only after its size and modification time have stayed the same for `watch.settle_s`; files still being copied, hidden files and non-videos are left alone.
12. In one watch session each file is handled once; it is handled again only if it changes. Recordings already made are skipped with one line; a failed one ends `needs_attention` and the watcher goes on with the next file. A recording whose Reel is made (or was already made) moves to `<folder>/<watch.done_folder>/` without overwriting anything, and its job points to the new path; failed recordings stay in the folder.
13. `reelbox watch <folder> --once` handles what is in the folder, then exits (code 1 if any job needs attention); without `--once`, Ctrl+C stops it cleanly.
14. `reelbox eval <job>` reports the hard checks of items 1, 4, 5, 6 and 8 as pass/fail plus soft metrics; evaluating the same job twice gives identical numbers; `--against <label>` marks each metric better, worse or same.
15. `--resolution 1080p|2k|4k` gives 1080×1920, 1440×2560 or 2160×3840; `--fps 30|60|source` gives that rate (source capped at 60). Captions and safe zones sit at the same relative place at every size; audio and video lengths match within one frame.
16. `reelbox run` in a terminal without format flags asks once for resolution and fps; `watch`, `rerun` and runs without a terminal never ask. A job keeps its format for reruns.
17. `reelbox run a.mp4 b.mp4 c.mp4` makes one Reel from the clips in order; clips may differ in size, fps and rotation. A subfolder dropped into a watch folder becomes one multi-clip Reel.
18. Speechless stretches are kept as scenes within the mood's `scene_min_s`–`scene_max_s`, never trimmed as silence; a video with no speech at all makes a Reel from rules alone (replaces "no speech" in item 10 for multi-clip and scenery moods).
19. With no usable face (none, or smaller than `framing.min_face_px`) the frame holds steady or drifts slowly; it never jumps between faces.
20. Each mood's motion stays in its bounds (serene drift 1.02–1.05×, crisp emphasis zooms 1.08–1.14×), transitions shorten the Reel by their overlap with captions still in sync, and every graphic stays inside the safe zone.
21. Moods `serene`, `crisp`, `calm`, `playful` (`--mood`); `--title "..."` adds a title card (the job keeps it; `rerun --title ""` removes it). Only one caption is on screen at a time, and no caption stays up across a jump (another clip, a scene, the hook's end). Playful accents: at most `graphics.accents_per_min` in any minute, spaced evenly.
22. `--length <s>` (5–180) on run/rerun/watch sets the Reel's length limit as seen (transition overlaps counted); `--brief "..."` goes to the story model with the transcript. A job keeps both; `rerun --length 0` / `--brief ""` clear them.
23. A mood's `grade:` colours the picture but never the captions or graphics; transitions `zoom`, `whip` and `blur` keep audio and captions in sync like crossfades; with speech, pieces of one Reel are brought within `render.level_match_max_db` of their median level.
24. With `shots.enabled`, a speechless clip keeps its steadiest stretch (measured camera shake), GWDG's per-clip look score decides which scenes shorten or drop first, and its clip descriptions reach the story model; with no API key or a GWDG error the Reel is still made (equal weights, one warning). `reelbox eval` checks `face_in_frame` on Reels framed on a face.
25. With `motion.scene_speed` below 1 (serene 0.5), a speechless clip with the frames for it (60 fps in a 30 fps Reel) plays in slow motion with no repeated frames, its sound slowed with it; captions, cuts and length limits count the slowed length. Scenes in a Reel without speech are never shortened below `scene_min_s`; the weakest is left out instead.
26. `--broll <folder>` (run/rerun, kept by the job) shows the folder's clips and photos over the talk where GWDG matches them to a sentence: inside one speech piece, from the word they illustrate, `broll.min_s`–`broll.max_s` long, never over the Reel's first sentence; the voice and captions carry on. No match, no key or a GWDG error: the Reel is made without b-roll.
27. `render.encoder: auto` uses NVIDIA NVENC when a test encode works and `transcription.device: auto` uses CUDA when there is a GPU; either failing falls back to the CPU with a warning, and the Reel is still made.
28. A final Reel gets `<reel>_cover.jpg` (full size, no captions on a shot frame) and `<reel>_post.txt` (caption in the Reel's language, at most `post.max_caption_chars`, then at most `post.max_hashtags` valid hashtags) next to it; previews get none. No key or a GWDG error: the title card or best clip's frame, and the title or first sentence, with a warning. `reelbox verdict` saves the user's verdict against their own edit.
29. Every Reel is delivered as bt709 limited range (`yuv420p`, tagged `tv`/bt709), whatever the source's range: full-range phone video (`yuvj420p`) is converted, not passed through.
30. An HDR clip (transfer `smpte2084` or `arib-std-b67`) is tone mapped to bt709 SDR (`color.tonemap`) before the grade, in the Reel and in the stills sent to GWDG and the cover; `ingest` warns that it is HDR.
31. A mood with `grade.lut` grades through that `.cube` file (`lut3d`, mixed by `grade.lut_strength`) instead of `eq`/`colortemperature`; a missing file warns and falls back to `eq`. `grade.grain` adds temporal grain after the grade and before captions and graphics.
32. With `stabilize.enabled`, a used centre-crop clip whose kept stretch shakes more than `stabilize.shake_threshold` is stabilised with two-pass vid.stab (detection cached in the job folder); face-tracked clips are never stabilised.
33. When two people (the second face at least `framing.second_face_min_share` of the biggest face's area, the gap between them steady for `framing.group_min_run_s`: passers-by don't count) are in at least `framing.two_face_ratio` of a clip's sampled frames, the crop follows both (`method: group`) and keeps both faces inside it whenever they fit the 9:16 width; otherwise it centres between them with a warning.
34. `--override key=value` and `--job-config patch.yaml` change the style for one job (after the mood, checked against the schema: an unknown key or bad value stops before any job starts); the job keeps them and a rerun adds new ones on top.
35. A speechless clip long enough for it gives up to `pacing.scene_windows` scenes, at least `pacing.scene_window_gap_s` apart, steadiest first, played in source order; the length limit shortens and drops them like other scenes.
36. With the LLM on and three blocks or more, the plan's blocks (hook, speech runs, scenes) follow GWDG's hook -> build -> payoff order for the brief, and every segment carries its beat; a bad answer or no LLM keeps the source order with a warning only for the bad answer.
37. `EditPlan.cues` holds zoom punches (which the frame stage uses), keyword pops, stat cards, b-roll cuts and speed ramps, anchored to words or scene starts; keyword pops and stat cards are drawn inside the safe zone.
38. With `render.compositor: remotion`, ffmpeg makes one graded plate per piece (trim, vid.stab, tone map, LUT, grain, slow motion and speed ramp), Remotion (`compositor/`) composes the eased camera, kinetic captions with a scrim inside the safe zone, cue overlays (keyword pops, stat-card lower thirds, title card, progress bar, b-roll) and transitions (scale-fade, whip-pan, directional blur, crossfade, dip), and ffmpeg encodes the final with the two-pass mastered audio (-14 LUFS / -1 dBTP speech); the Reel passes every hard check of the ffmpeg path.
39. If Node, `compositor/node_modules` or the Remotion render fails, the ffmpeg path makes the Reel and the job warns.

## Decisions
| Decision | Why | Date |
| :--- | :--- | :--- |
| Python 3.12+ CLI with ffmpeg, on the laptop | Private, no hosting; ffmpeg does all cutting and rendering | 2026-12-15 |
| Pipeline of stages, each writing JSON validated by pydantic | Re-run or fix one stage without rebuilding the rest | 2026-12-15 |
| LLM steps use GWDG Academic Cloud / SAIA (OpenAI-compatible API) | User's academic access instead of a paid API or a heavy local model | 2026-12-15 |
| ~~Only transcript text goes to the LLM, never video~~ Replaced: GWDG first. Video, frames, audio and text may go to GWDG; the laptop does only what GWDG can't (cutting and rendering, per-frame face tracking, anything GWDG has no model for) | User decision: GWDG is an EU university service under GDPR and they trust it; its vision, video and audio models make ReelBox stronger than small local models on a 4 GB GPU | 2026-12-15 |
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
| Phase order: housekeeping, peak fix, harness, output format, multi-clip, themes, then tuning loops (D1) | Each depends on the one before: tuning needs the harness, graphics need the output sizes | 2026-12-15 |
| Default output 1080p at the source's fps, capped at 60 (D2) | Phone recordings are mostly 1080p; upscaling adds size, not detail | 2026-12-15 |
| Title-card text comes from `--title` (D3) | Scenery has no speech to suggest a title, and the model never sees video | 2026-12-15 |
| A subfolder dropped into a watch folder = one multi-clip Reel (D4) | Groups clips without any extra file; single files work as before | 2026-12-15 |
| Until the user's Stuttgart clips arrive (D5), multi-clip is tuned on the hackathon talk split into parts plus generated speechless scenery clips | Real speech and framing from the user's own footage; scenery behaviour checked on stand-ins | 2026-12-15 |
| Tuned settings after Phase 6 (tune: hackathon 0–30 s, held-out: 30–60 s, crisp; regression: full talk playful, multi-clip serene/calm): `transcription.model: medium`, `trim_floor_margin_db: 6`, `trim_below_db: 25`, `framing.min_face_share: 0.06`; plan borrows words for captions under 0.7 s | Medium fixes mis-heard words ("sleep awkward" -> "sleep walker", "open to study" -> "open to suggestions") at the same speed here; trimming silent word edges gives the cutter back the pauses medium folds into words; a 4%-high stage face is zoomed 1.3× and followed. All four real Reels pass every hard check (MEMO tuning log) | 2026-12-15 |
| Voice detection before Whisper (`transcription.vad`); a Reel with no speech keeps its sound at `render.ambient_lufs` (-30) instead of -14 | On the user's Stuttgart walk Whisper turned wind into words ("Thanks for watching!"); levelled to -14 LUFS the wind would drown an Instagram song | 2026-12-15 |
| Word timing stays with local Whisper; GWDG `whisper-large-v3` is a text second opinion; stills go to `gemma-4-31b-it`, short clips to `glm-5.3-flash` | GWDG transcription has no word times (cuts must fall between words); vision tried on Stuttgart shots: gemma 2 s, deepseek 5 s, qwen3.6 4.5 s for a still; glm-5.3-flash 3.8 s, qwen3.8-27b 7.3 s for a 3 s clip, all with sensible descriptions | 2026-12-15 |
| Music is parked: the finished Reel is production-ready apart from the song, which the user adds in Instagram | Instagram's own music is licensed and the user picks it per post, so the only step left after ReelBox is choosing a song | 2026-12-15 |

## Open questions
- A 10–15 s clip of the user talking, for the M4 face-framing test.
