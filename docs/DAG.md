# Pipeline flow and symbols: ReelBox

All paths are planned until their milestone is built. Each stage reads the previous stage's JSON and writes its own into `jobs/<job-id>/`.

## Flow
```text
reelbox watch <folder>: watch.FolderWatcher hands out each settled video -> cli.make_reel (same path as `run`) -> watch.move_to_done (job.source_path follows)   (M6a, built)
   |
[raw video]  + config/style.yaml + optional mood config/presets/<mood>.yaml   (config.load_style merges them; Job.mood)
   |
   v  src/reelbox/stages/ingest.py :: create_job(), check_input()   (M1, built)
[jobs/<id>/job.json]          schema: Job  (written only by cli.run_pipeline via store.save_job)
   |
   v  src/reelbox/stages/transcribe.py :: transcribe()      (M2, built; Silero voice detection)
   |     src/reelbox/proofread.py :: proofread(): GWDG Whisper second opinion + word list -> one-for-one word fixes
[jobs/<id>/audio.wav, transcript.json, llm/second_opinion.json, llm/proofread.json]   schema: Transcript, CachedAnswer
   |
   |     src/reelbox/shots.py :: measure_shots(): camera shake per speechless clip (media.gray_frames)
   |       + GWDG vision look 0-10 and description per clip (6 stills) -> find_scenes / with_scenes / story_prompt
[jobs/<id>/shots.json, llm/shots_<n>.json]   schema: Shots, CachedAnswer
   |     src/reelbox/broll.py :: plan_broll() (--broll): GWDG describes each file, the story model matches
   |       sentences (and the word) -> EditPlan.broll; render overlays them (media.Overlay) before grade and captions
[llm/broll_<n>.json, llm/broll_match.json]   schema: CachedAnswer
   v  src/reelbox/stages/plan.py :: plan_edit() (rules), plan_story() (LLM pick)   (M3, M5 built)
   |     cli._story_plan: numbered sentences -> llm.LLMClient (GWDG) -> StoryPick; any failure -> rules + warning
   |     plan.highlight_windows: up to pacing.scene_windows scenes per speechless clip
   |     cli._story_arc: plan_blocks -> arc_prompt -> GWDG (llm/arc.json) -> read_arc | source_arc -> arrange (Segment.beat)
   |     cli._cue_picks + cues.plan_cues: zoom_punch, keyword_pop, stat_card, broll_cut, speed_ramp (llm/cues.json)
[jobs/<id>/llm_pick.json]     schema: CachedPick  (reused while model + prompt are unchanged; --refresh-llm asks again)
[jobs/<id>/edit_plan.json]    schema: EditPlan  (segments in output order: hook first; caption chunks; source rules|llm; beats; cues)
   |
   v  src/reelbox/stages/frame.py :: plan_framing()         (M4, built: face path, lift, zooms; reads edit_plan.json)
   |     two people in two_face_ratio of samples -> group_framing() (method "group": middle of both faces)
   |     stabilize_clips(): used centre-crop clips above stabilize.shake_threshold -> media.stab_detect
[jobs/<id>/framing.json]      schema: JobFraming (per clip: path, zooms, shake, stabilize)
[jobs/<id>/stab/clip_<k>_s<shakiness>a<accuracy>.trf]  vid.stab camera motion (kept; rerun --from frame reuses it)
   |
   v  src/reelbox/stages/render.py :: render()              (M3, M5 built; writes captions.ass; one input per in-order run)
   |     per piece: vidstabtransform -> fps/select -> crop -> zoompan -> scale (+ HDR tone map | bt709 limited)
   |     whole Reel: b-roll overlays -> grade (LUT | eq, sharpen, vignette, grain) -> captions -> setparams bt709
   |   render.compositor: remotion (SPEC 38; any failure -> the ffmpeg path above + warning):
   |     per piece: media.render_plate (vid.stab, select/slow-mo/speed ramp, crop to camera area, tone map, grade) -> compositor/plate_<n>.mp4
   |     render.compositor_props -> compositor/props.json (CompositorProps) -> compositor.render_video (npx remotion render, compositor/src)
   |     -> compositor/video.mp4 -> media.finish_reel (final encode + two-pass loudnorm audio)
[out/<name>_v<n>.mp4 | jobs/<id>/preview.mp4]
   |
   v  src/reelbox/stages/post.py :: make_post()            (Phase 15; final Reels only; GWDG vision picks the cover, GWDG writes the text)
[out/<name>_v<n>_cover.jpg, out/<name>_v<n>_post.txt]
[jobs/<id>/post.json]         schema: PostKit  (llm/cover.json, llm/post.json cached; --refresh-llm asks again)
```

## Symbols
| Symbol | File | Test |
| :--- | :--- | :--- |
| `Job`, `MediaInfo`, `StageRecord`, `StageError`, `Word`, `Transcript`, `Style` (+ `PacingStyle`, `CaptionStyle`, `SafeZone`, `RenderStyle`), `Segment`, `CaptionChunk`, `EditPlan`, `LLMStyle`, `WatchStyle`, `StoryPick`, `CachedPick`, `CropBox`, `Framing`, `Output` | `src/reelbox/contracts.py` | `tests/test_contracts.py` |
| `to_output`, `to_source`, `output_duration` (source <-> output time) | `src/reelbox/timeline.py` | `tests/test_timeline.py`, `tests/test_geometry.py` |
| `crop_at`, `face_at`, `zoom_at` (crop box at a source time) | `src/reelbox/geometry.py` | `tests/test_geometry.py` |
| `load_style`, `available_moods` (reads `config/style.yaml`, merges a mood from `config/presets/`, checked against the `Style` schema; resolves `grade.lut`); `tools/bake_lut.py` bakes moods into `config/luts/` | `src/reelbox/config.py` | `tests/test_contracts.py` |
| `create_job`, `check_input`, `hdr_warnings`, `IngestResult` | `src/reelbox/stages/ingest.py` | `tests/test_ingest.py` |
| `probe` (colour tags, `MediaInfo.hdr`), `extract_audio`, `load_pcm16`, `sample_frames`, `render_reel`, `measure_loudness`, `tonemap_filter`, `grade_filter`, `bake_grade_lut`, `stab_detect`, `stabilize_filter`, `render_plate`, `ramp_for`, `render_broll_plate`, `finish_reel` (only ffmpeg/ffprobe caller) | `src/reelbox/media.py` | `tests/test_media.py` |
| `save_job`, `load_job`, `list_jobs`, `jobs_for_hash`, `save_artifact`, `load_artifact` | `src/reelbox/store.py` | via `tests/test_ingest.py`, `tests/test_cli.py` |
| `transcribe`, `Transcriber`, `FasterWhisperBackend`, `clean_words`, `merge_echoes` | `src/reelbox/stages/transcribe.py` | `tests/test_transcribe.py` (`-m slow`: real Whisper) |
| `plan_edit`, `plan_story`, `split_sentences`, `story_prompt`, `highlight_windows`, `plan_blocks`, `arc_prompt`, `read_arc`, `source_arc`, `arrange`, `PickError`, `build_segments`, `build_captions`, `find_fillers`, `wrap` | `src/reelbox/stages/plan.py` | `tests/test_plan.py` |
| `measure_shots`, `camera_shake`, `best_start`, `looks_by_clip`, `clip_notes` | `src/reelbox/shots.py` | `tests/test_shots.py` |
| `plan_broll`, `broll_files`, `describe`, `read_matches`, `place`, `kept_sentences` | `src/reelbox/broll.py` | `tests/test_broll.py` |
| `plan_framing`, `group_framing`, `stabilize_clips`, `used_shake`, `FaceDetector`, `YuNetDetector`, `smooth_path`, `lift_scale`, `center_crop` | `src/reelbox/stages/frame.py` | `tests/test_frame.py` (`-m slow`: real YuNet) |
| `render`, `layout_captions`, `write_ass`, `cue_events`, `snap_segments`, `crop_commands`, `zoom_expression`, `steady_filter`, `plate_layout`, `camera_moves`, `caption_props`, `compositor_props` | `src/reelbox/stages/render.py` | `tests/test_render.py`, `tests/test_compositor.py` |
| `render_video`, `missing`, `CompositorError` (starts Node; Remotion project in `compositor/`) | `src/reelbox/compositor.py` | `tests/test_compositor.py` (`-m remotion`) |
| `LLMClient`, `LLMError`, `extract_json` (GWDG, OpenAI-compatible; stdlib HTTP) | `src/reelbox/llm.py` | `tests/test_llm.py` |
| `plan_cues`, `plan_zooms`, `zooms_of`, `rule_pops`, `rule_cards`, `cue_prompt`, `read_cue_answer`, `kept_words` | `src/reelbox/cues.py` | `tests/test_cues.py` |
| `make_post`, `cover_times`, `cover_frames`, `pick_cover`, `write_text`, `clean_hashtags` | `src/reelbox/stages/post.py` | `tests/test_post.py` |
| `run_pipeline`, `STAGES`, `StageContext`, `make_transcriber`, `make_face_detector`, `make_llm`, `make_director`, `make_vision`, `make_writer`, `cmd_verdict`, `_story_plan`, `main` | `src/reelbox/cli.py` | `tests/test_cli.py` (fake Whisper) |

## Isolation rules
- Stages import contracts from `src/reelbox/contracts.py`, never from each other.
- If an intermediate JSON validates against its schema, debug the next stage without opening earlier stages.
- Each stage's test uses clips generated by `tests/conftest.py` (or `tests/fixtures/`) and mocks the LLM and Whisper, so it runs without upstream stages or network.
- Only `cli.py` updates `job.json` status; stages return results or raise `StageError` with a plain-language message.
| `FolderWatcher`, `move_to_done` (which videos in a folder are ready: unchanged for `watch.settle_s`, handed out once) | `src/reelbox/watch.py` | `tests/test_watch.py`, `tests/test_cli.py` |
