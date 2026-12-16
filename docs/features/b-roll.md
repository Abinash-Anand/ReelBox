# B-roll (Phase 13)

## Goal
`reelbox run talk.mp4 --broll <folder>`: clips and photos from the folder are shown over the
talk where they match what is being said; the voice and captions carry on underneath.

## Design
- `--broll <folder>` on run/rerun (`Job.broll_dir`, kept for reruns; `--broll ""` clears it).
  Videos and photos (jpg/png) in the folder, top level only, sorted by name.
- Plan stage: each b-roll file gets a GWDG description (`shots.describe_broll`, cached as
  `llm/broll_<n>.json`; stills for videos, the photo itself for photos). The story's
  sentences (as kept in the plan) and the descriptions go to the story model once more:
  `{"broll": [{"sentence": n, "clip": m}]}`. Only clear matches; never the Reel's first
  sentence (the face comes first); each file at most once. Cached as `llm/broll_match.json`.
- `EditPlan.broll: list[BrollShot]`: `path`, `start`/`end` in joined source time inside one
  speech segment (from the sentence's first word + `broll.lead_s`, `broll.min_s`–`broll.max_s`
  long, never past its segment), `clip_start` (seconds into the file; photos 0).
  At most `broll.per_min` per minute of Reel.
- Render: each shot is an extra input (photos looped), scaled to fill 9:16 and cropped,
  timed with `timeline.to_output`, overlaid on the joined picture before grade and captions
  (`overlay=enable=between(t,a,b)`). Audio unchanged.
- Eval: `face_in_frame` skips moments under b-roll; `broll_in_speech` (hard): every shot
  lies inside one speech segment; metric `broll_per_min`.

## Fallbacks
No key, no folder, no match, or a GWDG error: no b-roll and one warning (not for "no match").

## Not in this phase
Ken Burns on photos beyond the mood's drift; b-roll over scenery; matching by sound.
