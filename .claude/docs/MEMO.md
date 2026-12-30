# Commands, verified quirks and tuning log

Add an entry only after it has been run and seen to work. Format: `[area] symptom -> cause -> fix`. Compact this file when it passes 80 lines.

## Capped commands
- Test one file: `pytest -q --tb=short <file>`
- Test all: `pytest -q --tb=short 2>&1 | tail -20`
- ffmpeg: add `-hide_banner -loglevel error`; for long runs append `2>&1 | tail -20`
- Work in progress: `git status --short`

## Verified quirks and fixes
- [whisper] `transcribe(path)` fails with `open() got an unexpected keyword argument 'metadata_errors'` -> newest PyAV broke faster-whisper's file decoding -> decode with ffmpeg to 16 kHz mono s16 wav and pass a float32 numpy array.
- [network] Whisper model download fails with 403 on `us.aws.cdn.hf.co` -> Hugging Face redirects model files to that CDN -> host is allowed in the `reelbox` cloud environment (with huggingface.co and the xethub hosts).
- [fixtures] Speech test clips: `espeak-ng -v en|de -s 150 -w out.wav "text"` (installed by the environment's setup script).

- [render] `ass=` filter breaks on paths with `:` or quotes -> ffmpeg filter escaping -> `render_reel` runs ffmpeg with cwd = job folder and relative `captions.ass` / `fonts/`; graph goes in a file (`-filter_complex_script`, `-/filter_complex` on ffmpeg >= 7).
- [render] audio/video drift across many cuts -> `select` frame counts round per segment -> `snap_segments` puts cuts on the frame grid; video uses `select`+`setpts=N/(fps*TB)` (no memory build-up), audio `asplit`+`atrim`+`concat`.
- [render] Preview/final time ratio is 0.38 on tiny synthetic clips (decode dominates) but 0.18 on 60 s grainy 1080p; this container needed ~220 s for that final (`preset: medium`).

- [render] ffmpeg 6.1 hangs forever when `sendcmd` changes a crop's `w`/`h` mid-stream -> filter renegotiation -> crop keeps one size (only x/y commands); zooms use `zoompan` with a `z=` expression of output time `it`, anchored at the face target point.
- [render] commas inside a filter-graph expression must be written `\,` (Python source `\\,`).
- [tests] ffmpeg overlay of a still photo with `shortest=1` gives a 1-frame video -> add `-loop 1` before the photo input.
- [frame] YuNet misses faces under ~25 px at detection width 640 (e.g. OpenCV's messi5.jpg) -> fine for talking heads; slow test uses lena.jpg (fetched at test time, not committed).
- [commit] a commit went in with mypy errors because the command chain didn't gate on mypy -> always `ruff ... && mypy src && pytest ... && git commit`.
- [render] hook-first plan played in source order -> `select` keeps frames in source order -> one `-t ... -i source` per in-order run, joined with `concat`; audio `asplit`+`atrim`+`concat` already handles any order.
- [timeline] last caption before a moved hook vanished -> `snap_segments` put its end inside the hook segment, so it mapped before its start -> `to_output(..., not_before=start)` maps a time just past a segment to that segment's end.
- [env] Whisper download got HTTP 429 from huggingface.co -> anonymous rate limit -> `HF_HUB_OFFLINE=1` uses the cached model (only `tiny` is cached in this container).
- [llm] SAIA `qwen3.5-397b-a17b` / `qwen3.8-27b` took 35–180 s per hook pick and timed out (90 s, 2 tries) on a 25-sentence prompt -> big models slow or loaded on SAIA -> `llm.plan_model: deepseek-v4.1-flash-1017` (4–19 s, bare JSON). `gemma-4-31b-it` is fastest (1.5–8 s) but adds text around the JSON (extract_json copes) and chose weaker hooks.
- [transcribe] Reel said "No text." for "No textbook." -> Whisper `small` ended `textbook.` early and added a touching low-confidence echo `book.` (p 0.24) holding the real audio; the LLM left the echo out -> `transcribe.merge_echoes` joins a word that repeats the previous word's end (touching, p <= 0.5; `transcription.echo_*` in style.yaml).
- [watch] `kill -INT` didn't stop a `reelbox watch` started with `&` from a script -> non-interactive shells start background jobs with SIGINT ignored (SigIgn in /proc/<pid>/status) -> test Ctrl+C in the foreground: `timeout -s INT 6 reelbox watch <dir>` (exit 124 is timeout's own code).
- [plan] model got 18 one-word "sentences" from a stage talk -> Whisper gave 50 words with no punctuation and zero gaps; `split_sentences` cut long runs at the first of equal pauses -> cut at the longest pause, ties nearest the middle, no piece under LONG_SENTENCE_WORDS // 4.
- [render] real stage clip (−37 LUFS, TP −18.8) came out at −14 LUFS but +0.9 dBTP -> loudnorm (~23 dB gain) holds −1.0 in WAV; native AAC adds +1.2–3 dB on densely limited peaks, erratically by target and bitrate (lower TP targets, alimiter, compressor first: none reliable alone) -> fixed by checking the encoded file and walking `render.peak_retries` (audio-only re-encode, video copied: `media.replace_audio`); hackathon clip now −14.0 LUFS / −1.47 dBTP after one step (−1.5 dB at 320k).
- [render] fixture Reel (3 short segments of a steady tone) came out −10.9 LUFS, retries couldn't fix it -> `measure_loudness` cut the audio with fade 0, and afade reads d=0 as unset = 44100-sample (1 s) fades, so the measuring pass was ~3 dB too quiet on short segments -> measure with the render's own fades; `_audio_chain` leaves afade out below 0.1 ms.
- [render] `--fps source` on the phone hackathon clip gave 59.871 fps -> ffprobe avg_frame_rate of a variable-rate phone recording is the average (nb_frames/duration), not the nominal 59.94 -> snap to `render.standard_fps` within 1% (60000/1001 via `media.frame_rate`).
- [render] 4K render of the 42 s hackathon Reel takes ~3 min 15 s on this CPU (1080p ~50 s); the 4K tests use preset ultrafast.
- [render] silent clip Reel failed ("aac Qavg: nan") -> two-pass loudnorm fed the stats of digital silence (-70 LUFS gate, -inf peak) outputs NaN -> skip levelling when every cut is silent or the measured I is at the absolute gate (`media.is_silent`); the loudness check is skipped with a warning.
- [plan] multi-clip: a 0.4 s "speech" flash of the next clip -> Whisper's last word of a clip cut mid-word ran past the clip end, so the split-off padding overlapped a word -> a word belongs to the piece holding its midpoint (`plan._has_word`).
- [render] multi-clip refactor (pieces per clip, cut audio per clip with 48 kHz resample) re-rendered the hackathon Reel with every metric the same except TP -1.47 -> -1.43 (still under -1).
- [frame] `plan_drifts` hung and was OOM-killed -> float rounding left a ~1e-16 s step to the drift's turning point, so the loop never advanced -> a step under 1e-6 s counts as a whole leg.
- [plan] serene multi-clip: "are different zones here so" stayed up over 12 s of scenery -> captions are built before `with_scenes` inserts scenes, and the last word's end spilled past its clip, so the end clamp found no segment -> `_split_at_jumps` splits captions at jumps; clamp by the word's midpoint. Eval check `captions_within_a_shot`.
- [render] two captions on screen in a crossfade -> the two sides overlap in output time -> the outgoing caption ends where the next starts (`layout_captions`); eval check `captions_one_at_a_time`.
- [render] accent pop could reach the screen edge -> ASS `\fscx` scales the outline too -> fit (text + 2·outline)·pop in the safe width; a caption that can't keeps the highlight without the pop.
- [test] callout bar looked cyan in a saved frame -> `media.grab_frame` returns RGB (cv2 wants BGR); libass draws `&H0000D4FF&` as yellow correctly.
- [render] xfade needs one time base on both inputs -> each piece chain ends in `fps=<rate>` when the Reel has transitions (plain cuts keep the old graph).
- [eval] `cut_jump_db` (momentary 400 ms before vs after each cut) read 14–17 dB on clean edits -> it measured a word's decay + pause against the next word's onset, i.e. speech itself -> replaced by `jump_level_step_db`: short-term (3 s) loudness before vs after, only at speech-to-speech jumps (moved hook, clip change); across a removed pause the step is the speaker's own.
- [plan] talkB: last caption "to study." shown 0.55 s -> the clip ends right after it, so it can't grow forward and didn't fit merged -> `plan._borrow` moves the previous caption's last words into it while both stay >= min_duration_s.
- [transcribe] Whisper medium hears better than small but kept 3 of small's 9 pauses (> 0.25 s) on talkB; playful full talk fell to 4.5 cuts/min -> medium's word timestamps run on into the following silence -> `transcribe.tighten_words` trims word edges within `trim_floor_margin_db` of the room's noise floor (10th-percentile 10 ms frame), never closer than `trim_below_db` to the speech level (95th). A fixed "35 dB under speech" was too timid in a reverberant room (floor at -33).
- [plan] lone "And" caption (0.6 s) before a newly cut pause -> starts a sentence, so it can't take the previous caption's words -> `_borrow` also takes the next caption's first words.
- [env] faster-whisper `transcribe(path)` fails with this PyAV (`metadata_errors` kwarg) -> pass samples from `media.load_pcm16` (the stage already does).
- [transcribe] real wind and steps on the user's Stuttgart walk became words ("Волк", "Thanks for watching!", language 'nn'), so captions showed them and scenes were cut around them; generated noise (brown/pink/white, tiny) does NOT reproduce it -> Whisper fills non-speech -> `transcription.vad: true` (Silero VAD bundled with faster-whisper; no speech found, Reel made from picture). Hackathon talks keep all words; talkB gains a real mumble (-36 dB) in a 1.2 s 'gap'.
- [proofread] Christmas market crowd passed VAD and became a full sentence ("I don't want to live their lives but I stand here for them.", word p 0.08-0.97, mean 0.51) -> captions and post text showed it, and the clip counted as speech so only those 6.4 s were kept; GWDG's second opinion heard "Hi. Hi. Nice!" -> `proofread.drop_unheard`: a sentence with mean p < `unheard_max_probability` (0.6) and < `unheard_max_share` (0.25) of its words in the second opinion is left out (`Transcript.unheard`). Pass 2: no captions, friend's snow moment kept instead, post text clean; all-noise Reel levels to ambient -30 LUFS by design.
- [render] a speechless Reel was levelled to -14 LUFS, so the wind was as loud as a voice and would fight an Instagram song -> `render.ambient_lufs: -30` for Reels with no captions (`render.audio_style`; eval uses the same target).
- [render] serene title at 54 px was lost in bright clouds and broke as "Winter evenings in / Stuttgart" -> serene title 84 px with a soft halo (`title_outline_px` 5, `title_blur` 4); `_wrap_title` balances two lines.
- [plan] `--length 20` on Stuttgart gave 16.6 s -> 5 crossfades of 0.7 s overlap the pieces -> `_stage_plan` grows the scene budget until the length as seen is reached (speech is picked once, so the model isn't asked again).
- [plan] talk `--length 30` gave 21–23 s and dropped a sentence -> the model saw sentence lengths with uncut pauses -> the prompt gives played lengths and asks for 80–100% of the limit; on overshoot the sentence whose removal leaves the Reel fullest goes (26 s).
- [plan] a 0.62 s caption ("in deep sleep") before the dip after the hook -> the dip's overlap shortened it -> `plan_transitions` shortens a transition to leave the last caption `min_duration_s`, or makes it a cut.
- [gwdg] `/v1/audio/transcriptions`: `whisper-large-v3` is the only working model name (others return Hindi-looking garbage, no error); `verbose_json` + `timestamp_granularities[]=word` gives segments only, no words.
- [gwdg] media in chat: OpenAI parts `image_url` (data:image/jpeg;base64) and `video_url` (data:video/mp4;base64) both work; models wrap JSON in ``` fences (extract_json copes). The MP4 must be fragmented when written to a pipe (`-movflags frag_keyframe+empty_moov`).
- [proofread] a similarity guard alone let "used" -> "abused" through (ratio 0.8, meaning changed) -> off the word list a fix needs GWDG Whisper to have heard the new word too.
- [plan] the Reel's last caption ("or not.") showed 0.63 s: the piece ended -> `plan.hold_short_captions` extends the piece into the free pause after it, up to `min_duration_s`.
- [tests] proofreading ate FakeLLM's queued story answers -> separate `cli.make_proofreader` factory, patched to None in the CLI/eval tests.
- [vision] GWDG gemma gave every still of one clip the same score (6,6,6...) -> it can rank clips, not moments -> one look per clip; moments chosen by local camera shake.
- [eval] face_in_frame failed on a visible stage face (score 0.64-0.77, just under 0.7) and flipped with frame size -> YuNet is scale-sensitive on small faces -> check ¼/½/¾ of each piece at full and half width.
- [grade] serene at 5600 K + vignette 0.55 turned blue sky grey -> too warm -> 5800 K, vignette 0.45.
- [tests] grab_frame seeks to 1/30 s steps landed on the same frame twice and looked like repeats -> seeking is not frame-exact -> count repeats with ffmpeg framemd5 instead.
- [broll] a match on a sentence's last word ("zones here.") was dropped: from the word to the piece's end was < min_s -> start earlier (never before the sentence) to keep min_s; 3.4 - 2.2 < 1.2 in floats, so lengths compare with 1e-6 slack.
- [post] the talk's cover showed a half caption ("and so") -> captions cover 98% of a talk (one 0.34 s gap in 29 s), so no caption-free Reel frame exists -> shot covers come from the clip via media.grab_frame(crop=, grade=).
- [transitions] xfade zoomin at 0.12 s (shortened to keep captions readable) jumps instead of zooming -> playful uses whip (smoothleft); zoom needs >= 0.3 s.

## Tuning log
| Date | Parameter | From -> to | Score (train / held-out) | Kept? |
| :--- | :--- | :--- | :--- | :--- |
| 2026-12-15 | `llm.plan_model` | qwen3.5-397b-a17b -> deepseek-v4.1-flash-1017 | 4 espeak clips (EN, DE, hard EN 74 s, hard DE 56 s), 2–3 runs each: deepseek 10/10 valid, picks the result sentence as hook (B2 exam, 3000 EUR); qwen3.5 50–170 s and both hard-EN runs timed out, qwen3.8 3/10 timed out | Yes |
| 2026-12-15 | baseline (harness, hackathon clip, default style) | — | hard 8/8; loudness err 0.17 LU, TP −1.47, cut jump max 14.7 / mean 7.5 dB, longest pause 393 ms, 11.4 cuts/min, 4.3 zooms/min, 42.2 s (70% of limit), words kept 68% | baseline |
| 2026-12-15 | Phase 5 baselines (themes) | — | multi-clip stand-in `serene` + title: 13/13 hard, 37.7 s, 3 crossfades, cut jump max 6.3 dB; hackathon `crisp`: all pass, cut jump max 16.9 / mean 8.2 dB, 13 cuts/min, 41.3 s; hackathon `playful`: all pass, 32.2 s, 4 accents (spaced), 16.8 cuts/min | baseline |
| 2026-12-15 | Phase 6 set: tune talkA (hackathon 0–30 s), held-out talkB (30–60 s), crisp | base | hard 13/13 / 12/13 (talkB caption 0.55 s) | baseline |
| 2026-12-15 | it1: short last caption borrows words (`plan._borrow`) | — | hard 13/13 / 13/13; nothing else changed | Yes |
| 2026-12-15 | it2: loudness metric fixed (see quirk line) | cut jump 1.0 / 14.2 dB max -> jump level step 2.1 / 3.4 dB | the 14–17 dB "jumps" were speech envelope; real level steps at jumps are 2–3.4 dB (multi serene 0.4) | metric |
| 2026-12-15 | it3: `framing.min_face_share` | 0 -> 0.06 (base zoom ≤ `max_scale` 1.3) | stage talk face was 4.2% of the height; now 1.3× and followed: hard 13/13 / 13/13, crop speed p95 0 -> 0.31 / 0, reversals 0 -> 0.15 / 0.04 per s; frames clearly better; multi + full talk still 13/13 | Yes |
| 2026-12-15 | it4: `transcription.model` | small -> medium | text clearly better on held-out (sleep walker, smartwatch, open to suggestions); same speed (12 s per 30 s of audio, 4 CPUs); hard 13/13 / 13/13, but held-out cuts/min 18.8 -> 8.5 (pauses folded into words) | Yes, with it5–6 |
| 2026-12-15 | it5: `tighten_words`, 35 dB under speech | off -> on | held-out cuts/min 8.5 -> 12.8; full playful talk still 4.5 cuts/min, 8 silences > 0.25 s | replaced by it6 |
| 2026-12-15 | it6: noise-floor trimming (`trim_floor_margin_db` 6, `trim_below_db` 25) + caption lends forward | — | hard 13/13 / 13/13; cuts/min 7.3 / 15.0, words kept 88% / 100%, longest pause 253 / 280 ms; regression: playful talk 4.5 -> 14.6 cuts/min, silences > 0.3 s 8 -> 2, 13/13; multi serene 13/13 | Yes |
| 2026-12-15 | it7: `transcription.vad` | off -> on | Stuttgart walk (6 clips, no speech): invented words gone, 24.0 -> 28.2 s, sunset scene kept 8 s instead of 2 + 2; tune/held-out 13/13 / 13/13, cuts/min 19.0 / 8.1 (talkB: the 1.2 s 'pause' was speech), words kept 100% / 100% | Yes |
| 2026-12-15 | Stuttgart `serene` (user's clips, title "Winter evenings in Stuttgart") | ambient -30 LUFS, title 84 px + halo, balanced title lines | 12/12 hard, 28.2 s, 6 scenes, 5 crossfades 0.7 s, loudness -30 ±0.02 | Yes |
| 2026-12-15 | p9: `voice` cleanup | off -> on (nr 12) | voice SNR tune 21.7 -> 22.9, held-out 33.1 -> 36.5 dB, full talk 29.7 -> 31.8 (jump step 2.4 -> 2.3); all hard checks pass | Yes |
| 2026-12-15 | p9b: `voice.denoise_db` | 12 -> 20 | SNR 22.9 / 36.5 -> 22.9 / 36.6: the hall's floor is echo and audience, not hiss | reverted (more artefact risk for nothing) |
| 2026-12-15 | p11: level matching (`render.level_match_max_db` 6) | off -> on | full talk jump step 2.6 -> 1.8 dB, loudness error 0.11 -> 0.2, SNR 30.3 -> 29.9; talkA unchanged (pieces within 0.5 dB) | Yes |
| 2026-12-15 | p11: grade per mood | none -> serene 5800 K, vignette 0.45 (5600 / 0.55 turned blue sky grey); crisp contrast 1.08 + sharpen 0.6 | Stuttgart 12/12, tune/held-out 13/13 / 13/13, SNR 23.2 / 36.6; frames: no halos | Yes |
| 2026-12-15 | p11: playful transition | dip -> whip (zoom tried: 0.12 s zoomin jumps) | full talk 13/13, 29.8 s | Yes |
| 2026-12-15 | p12: shots (shake window + GWDG look weights + clip notes) | off -> on | Stuttgart 12/12, sunset 6.6 -> 7.0 s, path 3.5 -> 3.0 s; talk 14/14 (28.9 s); tune/held-out 14/14 / 14/14; held-out 29.8 -> 25.2 s: the story model now drops the trailing fragment "they are open to Yeah." (better) | Yes |
| 2026-12-15 | p13: serene `scene_speed` 0.5 + scenery-only floor at `scene_min_s` | off -> on | Stuttgart 20.0 s, 12/12; c3 slowed 4.2 s; shortest scene 1.2 -> 3.0 s, all 6 clips kept | Yes |
| 2026-12-16 | p13: b-roll on the full talk (2 screen close-ups + 2 unrelated Stuttgart clips) | — | matches: floor plan on "zones", watch app on "smartwatch"; Stuttgart clips unused; 15/15, broll 4.2/min, face_in_frame 1.0 | Yes |
| 2026-12-16 | p15: post kit (cover + text) | — | Stuttgart: title card over the sunset, text in the creator's voice; talk: clean speaker + app frame at 27.3 s, first-person hook; "This Reel explains ..." removed by the prompt | Yes |
