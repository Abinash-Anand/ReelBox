# Feature: multi-clip assembly and general video

Status: built (2026-12-15)
Spec link: `docs/SPEC.md`, new acceptance items; `docs/TASKLIST.md` Phase 4

## Goal
Make one Reel from several clips, including scenery with little or no speech (e.g. a winter
walk), without chopping quiet visual moments and without needing a face.

## Behavior
- `reelbox run a.mp4 b.mp4 c.mp4` joins the clips in the order given. One clip works as today.
- Speech parts are planned as now (pauses, fillers, hook). Speechless stretches become
  scenes: kept between the mood's `scene_min_s` and `scene_max_s`, cut only at their ends,
  never by silence rules.
- Clips with no speech at all: rule plan only (nothing is sent to the model), no hook.
- Which stretches become scenes is `pacing.scenes`: `speechless_clips` (default; talking-head
  jobs are unchanged) or `clip_edges` (also scenery before/after the speech in each clip).
- Each clip is framed on its own: face tracking where a face is clear; otherwise a steady
  centre crop or the mood's slow drift. No hunting for small or distant faces.
- Clip boundaries are where transitions go (see `themes.md`).
- Duplicate check uses all clips in order: the same set again is "Already made".

## Contract changes
- `Job.sources: list[SourceClip]` (path, hash, media info); the job hash is the hash of the
  clip hashes in order. A one-clip job keeps working (one-item list; old jobs migrate on load).
- Joined source timeline: clip k starts at the sum of the earlier clips' lengths. All
  stage times stay "source seconds", now on this joined timeline.
- `Segment.kind`: `speech` or `scene`. `Framing` becomes per clip (`clips: list[ClipFraming]`).
- Style: `pacing.scene_min_s`, `scene_max_s`; `framing.min_face_px` (smaller faces = no face).

## Work per layer
| Layer | Files | Responsibility in this feature |
| :--- | :--- | :--- |
| Contract | `contracts.py`, `config/style.yaml` | the types above, migration of old jobs |
| Time | `timeline.py` | joined time <-> (clip, local time); still the only mapper |
| Stages | `ingest`, `transcribe`, `plan`, `frame`, `render` | per-clip probe and transcript; scenes; per-clip crop; join |
| Media | `media.py` | normalise each clip (rotation, fps, size) inside one ffmpeg run |
| CLI | `cli.py` | several inputs; watch subfolders (if D4 says yes) |

## Edge cases
- Clips of different sizes, fps, rotation or no audio (silence is put in its place).
- A clip shorter than `scene_min_s`: kept whole. All clips speechless and over the length
  limit: scenes shortened evenly to fit.
- A face in some clips only: face framing there, fallback in the others.

## Acceptance checks (each one is a test)
1. Three clips give one Reel whose length is the sum of the planned pieces -> `tests/test_cli.py`
2. A speechless clip is kept as one scene within the mood's limits -> `tests/test_plan.py`
3. No speech anywhere: no model call, Reel still made -> `tests/test_cli.py`
4. Mixed sizes and rotations render without stretching -> `tests/test_render.py`
5. Joined-time mapping round-trips for every clip boundary -> `tests/test_timeline.py`
6. A face under `min_face_px` gives the steady fallback, no jitter -> `tests/test_frame.py`

## Out of scope
- Picking the "best" scenery shots by image analysis; music; multi-camera sync; b-roll overlays.
