# Visual intelligence (Phase 12)

## Goal
The Reel uses what is *seen*, not only what is said: scenery scenes sit on their steadiest
moment, weaker-looking clips give way first when the Reel must be shorter, and the story
model knows what each clip shows.

## What was measured first (Stuttgart clips, 2026-12-15)
- GWDG `gemma-4-31b-it` with 10 stills of one clip in one request (2.8 s): good one-line
  descriptions, but the same score for every still of a clip (6,6,6,...). It can rank
  clips, not moments inside a clip.
- Locally, global camera shift between frames (phase correlation, 10 fps, 192 px) shows the
  hand settling: 0.9 px/frame in a clip's first second against 0.03 later; the end of c1
  wobbles again. Sharpness (Laplacian) is flat inside a clip and not comparable across clips.

So: GWDG judges clips (look score 0–10, description); the laptop measures shake per moment
(per-frame analysis, like face tracking: GWDG first does not cover it).

## Design
- `shots.json` (contract `Shots`): per clip `description`, `look` (0–10 or null), and
  `samples` (t, shake) for clips without speech. Written by the plan stage before scenes are
  chosen; the GWDG answer is cached per clip in `jobs/<id>/llm/shots_<n>.json`
  (`llm.ask_cached`), so reruns ask nothing; `--refresh-llm` asks again.
- `media.gray_frames(path, start, end, fps, size)`: the only new ffmpeg call.
- `shots.py`: `camera_shake(frames)` (jitter of the phase-correlation shift),
  `look_prompt`, `score_clips(...)`, `best_window(stretch, keep, samples, center_weight)`.
- `plan.find_scenes(..., shots)`: a clip without speech keeps its steadiest `keep`-second
  window (mean shake, plus `shots.center_weight` x distance from the middle so ties stay
  central). Scenes next to speech stay against the speech.
- `plan._shrink(..., looks)`: the cut is shared in proportion to `11 - look`, so with equal
  or missing looks it is even, as now. When a scene must be left out, the lowest look goes.
- The story prompt gets one line per clip: "Clip 2 shows: ...". It still picks sentences only.
- Eval: `face_in_frame` (hard, Reels with a tracked face): YuNet run on the *rendered* Reel
  at the middle of each speech piece from a face-framed clip finds a whole face (box inside
  the frame). Checking the face path against the crop would be circular: `crop_at` is
  centred on that path.

## Style (`shots:` in style.yaml)
enabled, vision, stills_per_clip 6, sample_fps 10, analysis_px 192, center_weight 0.05.

## Fallbacks
No key or a GWDG error: no descriptions and no looks (even shrink, last scene dropped as
before), shake still used. `shots.enabled: false`: today's behaviour exactly.
