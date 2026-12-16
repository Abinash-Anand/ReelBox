# Task list: polishing the Reels factory

The single plan for the polishing phase (after v1 and the watch folder). Phases run in order:
each one depends on the ones before it. Big features have a design doc in `docs/features/`;
small fixes don't.

- Status: `[ ]` todo · `[~]` in progress (only one at a time) · `[x]` done and committed with passing tests.
- Where things go: scope and acceptance checks in `docs/SPEC.md`; the current task in `.claude/docs/HANDOFF.md`; findings and every tuning iteration (kept or reverted) in `.claude/docs/MEMO.md`. This file holds only the plan and its ticks.

## Decisions (user delegated them on 2026-12-15; recorded in SPEC)
- [x] D1. Phase order as below.
- [x] D2. Default output: 1080p at the source's fps, capped at 60.
- [x] D3. Title-card text from `--title`.
- [x] D4. A subfolder dropped into a watch folder = one multi-clip Reel.
- [x] D5. User's "Stuttgart in winter" clips: 6 clips uploaded 2026-12-15 (kept in scratch, not in git).

## Phase 0: Housekeeping
- [x] Fix the mypy error in `tests/test_frame.py:103` (`list` passed where `Sequence` is wanted). Done when: `mypy src tests` is clean.
- [x] Make the pre-commit check `ruff check src tests && mypy src tests` (CLAUDE.md command table).
- [x] SPEC: move themes, multi-clip assembly, output formats and the tuning harness into scope, with acceptance checks taken from the feature docs.
- [x] PR [#3](https://github.com/Abinash-Anand/ReelBox/pull/3) merged (user).
- [ ] Default branch renamed to `main` (user, GitHub settings).

## Phase 1: Audio peak fix (SPEC check 5)
- [x] True peak ≤ −1 dBTP after AAC encoding. The render stage measures the encoded file (`settle_loudness`); while either loudness check misses it walks `render.peak_retries` in `style.yaml`, re-encoding only the audio (`media.replace_audio`, video copied), then warns. Hackathon clip: +0.91 → −1.47 dBTP at −14.0 LUFS; `tests/test_render.py` now checks the plain −1 dBTP limit.

## Phase 2: Tuning harness → `docs/features/tuning-harness.md`
- [x] Contract `EvalReport`; `evaluate.py` computes the metrics from a job's files and its Reel.
- [x] `reelbox eval <job> [--label name] [--against name]`, contact sheet, before/after table.
- [x] Clip set file (tune / held-out split) and `reelbox eval --set <file>`.
- [x] Baseline report for the hackathon clip logged in MEMO (hard 8/8; biggest soft issue: 14.7 dB loudness jump at one cut).

## Phase 3: Output format → `docs/features/output-format.md`
- [x] Contract: `OutputFormat` on `Job`; `render.resolution` and `render.fps` (incl. `source`) in `style.yaml`.
- [x] `--resolution` / `--fps` flags; one upfront question in `reelbox run` on a terminal only.
- [x] Render at 1080p, 2K, 4K and 30/60 fps; upscale and fake-60 warnings. "source" snaps a phone's variable rate (59.87) to the nominal one (59.94 = 60000/1001).
- [x] Checks: sizes, fps, A/V sync at 60, captions and safe zones at the same relative place (`av_sync` is also a hard check in `reelbox eval`). Hackathon clip at 4K/source and 1080p/source: 9/9 hard checks.

## Phase 4: Multi-clip and general video → `docs/features/multi-clip.md`
- [x] Contract: `SourceClip` list on `Job` (old jobs migrate on load), a joined source timeline; `Segment.kind` (`speech` / `scene`); `JobFraming` (one `Framing` per clip; old files load as one clip).
- [x] Ingest and transcribe several clips (one Whisper pass over the joined audio, silence for clips without sound); `timeline.py` maps joined time to (clip, local time).
- [x] Plan keeps speechless stretches as scenes (`pacing.scenes`: `speechless_clips` default, `clip_edges` for scenery moods; `scene_min_s`–`scene_max_s`), never silence-trimmed; speech budget leaves scenes their minimum; scenes shrink evenly over the limit; captions end before a scene.
- [x] Frame per clip; faces under `framing.min_face_px` ignored (steady centre; drift comes with Phase 5); clips not in the plan skip face search.
- [x] Render joins clips of different sizes, fps and rotations (one crop/zoom chain per piece, scaled before the join); silent clips get silence. Real check: hackathon parts 1 and 3 + generated scenery -> 26.4 s Reel, 9/9 hard checks.

## Phase 5: Themes → `docs/features/themes.md`
- [x] Contract: `MotionStyle` (`motion:`: punch-ins `zoom_scale_min/max`, drift `off|scenery|all`), `TransitionStyle` (`transitions:` cut/crossfade/dip at clip changes and after a moved hook), `GraphicsStyle` (`graphics:` title card, callouts, accents); `EditPlan.transitions/emphasis/accents`, `Framing.drifts`, `Job.title`.
- [x] Moods `serene` and `playful` added; `crisp` (1.08–1.14× key-point zooms, callouts) and `calm` (short crossfades, thinner outline) extended.
- [x] Transitions (xfade / acrossfade) with `timeline.overlaps` (rounded to frames, at most half the shorter piece); captions, eval and contact sheet use the same mapping.
- [x] Graphics via the caption file (title card `--title`, callout bar, accent word with a pop, spaced ≥ 60/cap s), scaled with the frame.
- [x] Found on real clips and fixed: a caption built before scenes were inserted stayed up over the scenery (split at jumps); two captions during a crossfade (one at a time). New eval checks: `captions_one_at_a_time`, `captions_within_a_shot`, `graphics_in_safe_zone`, `accents_capped`, `length_matches_plan`. Real checks: multi-clip `serene` 13/13, hackathon `crisp` and `playful` all pass.

## Phase 6: Hill-climbing loops
Protocol per iteration: run → read the eval and contact sheet → name one issue and the stage or
setting behind it → change one thing → rerun from the earliest affected stage (`--from plan` or
`--from frame`, model answers stay cached) → keep only if hard checks hold and the target metric
or the frames improve on both the tuning and held-out clips; otherwise revert. One MEMO row each.
- [x] Hackathon talk, `crisp`: tuned on the first half, held out the second (`<scratchpad>/tune/clips.yaml`). Six iterations (MEMO tuning log): short end captions, loudness metric fixed (it measured speech, not edits), small-face base zoom, Whisper medium with silent word edges trimmed, lone captions take neighbouring words. Both halves 13/13.
- [x] Stuttgart winter batch, `serene`: the user's 6 clips (MEMO it7 and the Stuttgart row): voice detection, soft background sound for speechless Reels, a bigger serene title with balanced lines. 12/12, 28.2 s.
- [x] `calm` and `playful` on stand-ins (multi-clip calm 12/12; full talk playful 13/13, 14.6 cuts/min, accents spaced). To repeat on the user's own clips when they come.
- [x] Results and final settings recorded in MEMO and SPEC.

## Phase 7+: production-ready Reels, GWDG first (planned 2026-12-15)
Goal: a Reel the user posts after only adding a song in Instagram. AI work goes to GWDG (text, images,
video, audio models); the laptop (RTX 3050 Ti 4 GB, 16 GB RAM) does only what GWDG can't.

## Phase 7: First real Reel and the user's controls
- [~] Make a Reel from the user's clips with today's version (done: Stuttgart, 6 clips, serene); the user compares it with their CapCut edit; gaps go in MEMO.
- [x] `--length <s>`: target length on run/rerun/watch (counts transition overlaps; the model sees played sentence lengths and is asked to fill 80–100%).
- [x] `--brief "..."`: focus and vibe in the user's words, sent to the story model (a new brief asks again; the same one reuses the saved answer).

## Phase 8: GWDG as the AI backend
- [x] GWDG transcription: only `whisper-large-v3` works (other names give garbage) and it returns no word times (one segment per ~10 s), so local Whisper stays for timing; GWDG's text is a second opinion for caption proofreading (Phase 10).
- [x] Media client: `media.proxy_still/proxy_clip`, `llm.Attachment`, `llm.ask_cached` (answers in `jobs/<id>/llm/<name>.json`); `llm.vision_model` gemma-4-31b-it, `llm.video_model` glm-5.3-flash.

## Phase 9: Clean voice
- [x] Voice cleanup (`voice:`: high-pass 80 Hz, afftdn 12 dB, de-esser, 2.5:1 compressor, +2 dB presence) for Reels with speech; eval `voice_snr_db`. Tune 21.7 -> 22.9, held-out 33.1 -> 36.5, full talk 29.7 -> 31.8 dB; levels unchanged (−14 LUFS, song added in Instagram on top). Echo removal: no ffmpeg filter does it well; left.

## Phase 10: Captions at CapCut level
- [x] The spoken word lights up (`captions.highlight`, crisp yellow, playful green; one ASS event per word from `CaptionChunk.word_starts`); playful accents still pop key words.
- [x] Proofreading (`proofread.py`, `config/words.txt`): GWDG fixes misheard words one for one; a fix needs the word list, or GWDG Whisper hearing the same word and looking alike. Talk: "steps down" -> "count", "sedation" -> "suggestions"; a rewrite ("Yeah" -> "suggestions") refused.
- [ ] Optional emoji on key words: parked. libass draws no colour emoji; it needs PNG overlays (with Phase 13's overlay work).

## Phase 11: Look
- [x] Colour grade per mood (`grade:`: eq contrast/saturation/gamma, colortemperature, unsharp, vignette; before captions). Serene warm 5800 K + vignette 0.45; crisp contrast + sharpen; calm soft and warm; playful saturated.
- [x] Transitions `zoom`, `whip`, `blur` (xfade zoomin, smoothleft, hblur) besides crossfade and dip; playful now whips. Zoom needs ≥ 0.3 s: at 0.12 s it jumps. Sound effects: parked with music (not confirmed).
- [x] Level matching (`render.level_match_max_db` 6): speech pieces ≥ 1.5 s are moved toward their median level. Full talk jump step 2.6 -> 1.8 dB; talkA unchanged (its pieces already within 0.5 dB, the step is within a piece).

## Phase 12: Visual intelligence (GWDG vision and video models)
- [x] Shot scoring (`shots.py`, `shots:`, design in `docs/features/visual-intelligence.md`): GWDG gemma rates each clip 0–10 (it gives every still of one clip the same score, so it ranks clips, not moments); local phase-correlation shake picks the steadiest window of a speechless clip; weaker clips shorten first and are left out first. Stuttgart: sunset (7) 6.6 -> 7.0 s, path (4) 3.5 -> 3.0 s, wobbly first second skipped. Sharpness dropped: flat inside a clip, not comparable across clips.
- [x] Clip descriptions go to the story model ("What the clips show"); it still picks sentences only.
- [x] Eval `face_in_frame` (hard): YuNet on the rendered Reel at ¼, ½, ¾ of each face-framed speech piece, full and half width; 80% of pieces must show a whole face. Talk, multi, tune, held-out: 1.0.

## Phase 13: B-roll and effects
- [x] B-roll (`--broll <folder>`, `broll.py`, design in `docs/features/b-roll.md`): GWDG describes each clip/photo, the story model matches sentences and names the word; shots start at that word inside its speech, fade in and out, voice and captions carry on. Talk with 4 files: the floor plan on "different zones here", the watch app on "smartwatch … alerts you", both Stuttgart clips rightly unused; 15/15.
- [ ] Text behind the subject (person cut-out): parked, to confirm with the user. Needs a person-segmentation model on the laptop (GWDG has none), a new dependency and per-frame work; a title over scenery has no person to go behind.
- [x] Slow motion on scenery (`motion.scene_speed`, serene 0.5): `Segment.speed`, timeline counts played length, render takes frames at rate/speed (real frames only: needs a 60 fps clip in a 30 fps Reel) and `atempo` on the sound. Stuttgart c3 (60 fps bridge) 2.1 s -> 4.2 s slowed; scenes no longer squeezed under 3 s. Speed ramps (gradual change) not built: constant speed per scene keeps the time mapping linear.

## Phase 14: The laptop
- [x] GPU options with CPU fallback: `render.encoder: auto` (one test encode decides NVENC, a failed NVENC render is redone with libx264 and warned), `transcription.device: auto` + `gpu_compute_type: float16` (a CUDA failure, e.g. missing cuDNN, reruns Whisper on the CPU and warns). Tested here on the fallback paths only (no GPU in the container).
- [ ] Measure on the RTX 3050 Ti (needs the laptop): Whisper medium and the render of the full talk, CPU vs GPU. Here (4 CPUs): Whisper medium about 12 s per 30 s of audio; the 30 s talk Reel renders in about 1 min. For Whisper on the GPU, faster-whisper needs CUDA 12 cuBLAS and cuDNN 9 (its README: `pip install nvidia-cublas-cu12 nvidia-cudnn-cu12`).

## Phase 15: Ready to post, and the user's taste
- [x] Cover frame, post text and hashtags: stage `post` writes `<reel>_cover.jpg` (GWDG vision picks among the title card and shot middles; shot frames come from the clip with the Reel's crop and grade but no captions) and `<reel>_post.txt` (GWDG writes the caption in the creator's voice + up to 8 hashtags; no key: the title or first sentence). Design: `docs/features/post-kit.md`.
- [x] Comparison loop: `reelbox verdict <job> reelbox|mine|tie [--note ..]` saves to `jobs/<id>/evals/verdicts.json` with the style digest; `eval` shows the latest verdict and `eval --set` a tally. Turning notes into checks waits for the user's first verdicts.

## Parked
- Music (pick, duck under the voice, cut on the beat): the user adds the song in Instagram (SPEC decision, 2026-12-15).
