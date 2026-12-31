# Remotion compositor (Phase 3)

Status: built (2026-12-31; default `render.compositor: remotion`; real check: market Reel, all hard checks pass, metrics as the ffmpeg path)

## Goal
Replace libass + zoompan for the look of the Reel with a Remotion (React + TypeScript)
compositor: eased camera moves, kinetic captions, animated cue overlays and smooth
transitions. ffmpeg keeps everything it is good at: trim, tone map, stabilise, LUT grade,
the audio chain and two-pass loudnorm, and the final encode.

## Split of work
| Step | Who | Output |
| :--- | :--- | :--- |
| Plates: one per piece (trim/select, vid.stab, slow motion and speed ramp, crop to the area the camera visits, scale, HDR tone map or bt709 limited, LUT/eq, sharpen, grain) | ffmpeg (`media.render_plate`) | `jobs/<id>/compositor/plate_<n>.mp4` (no audio) |
| B-roll plates: filled to 9:16, graded like the Reel | ffmpeg (`media.render_broll_plate`) | `compositor/broll_<n>.mp4` / `.jpg` |
| Props: every time in output frames, every position in canvas pixels (1080x1920) | `render.compositor_props` | `compositor/props.json` (schema: `CompositorProps` in contracts.py) |
| Composition: camera, transitions, captions, cues, title, progress bar, vignette | Remotion (`compositor/src`) | `compositor/video.mp4` (h264, CRF 10, bt709) |
| Final encode + mastered audio (two-pass loudnorm, -14 LUFS / -1 dBTP speech) | ffmpeg (`media.finish_reel`) | the Reel |

`render.compositor: ffmpeg | remotion` in style.yaml picks the path (default `remotion`). `remotion` falls back
to the ffmpeg path with a warning when Node, `compositor/node_modules` or the Remotion
render fails, so a Reel is always made. The fast tests pin the ffmpeg path (`render.chosen_compositor`, tests/conftest.py); tests
marked `remotion` render with Node (skipped without node_modules) and `compositor` ones use
the style's choice with Node faked.

## Camera
Python samples the zoom-1 crop box per output frame (the face path, as `crop_commands`
does) in plate pixels. Remotion scales the plate so the box fills the canvas and moves it.
Zoom punches (`zoom_punch` cues) and Ken Burns drifts are sent as moves: start/end frame,
scale, ramp frames, anchor. Remotion eases them with cubic-bezier curves
(`camera.punch_ease`, `camera.drift_ease` in style.yaml) instead of zoompan's linear ramps.
Punches add up, and a drift multiplies the result, as in `zoom_expression`.

## Transitions
Pieces overlap by the transition's frames (the timeline already counts them). The incoming
piece animates over the overlap:
- `crossfade`: opacity.
- `dip`: the outgoing piece goes to black in the first half; the incoming one rises from black.
- `zoom`: scale-fade (1.15 down to 1 with opacity).
- `whip`: whip-pan (both pieces slide with a horizontal blur).
- `blur`: directional blur (blur plus a small slide, fading in).

## Captions (kinetic)
`layout_captions` still wraps and sizes the lines (the same font, measured with PIL), so the
text fits the safe zone. Font sizes are scaled by `unitsPerEm / (winAscent + winDescent)`
(`render.libass_scale`, 0.64 for Montserrat Bold): libass sizes text by the font's Windows
metrics, a browser by the em, and the style's sizes were tuned on libass. Remotion draws each caption bottom-centred at the safe zone's
bottom. The spoken word is lit in the highlight colour, and a spring scales it
(`captions.active_scale`). Each caption enters with a spring rise. Accent words keep the
accent colour. A dark gradient scrim (`compositor.scrim_opacity`, `scrim_height`) sits
behind the captions while they show.

## Overlays from cues
- `keyword_pop`: a big word that springs in, in the accent colour, at `cues.pop_y`.
- `stat_card`: a lower third that slides in from the left, above the captions (bottom third
  of the safe zone).
- Title card: fades and rises in, then fades out (`layout_title`'s lines and box).
- Progress bar: a thin accent bar at the top of the safe zone (`compositor.progress_bar`).
- `broll_cut`: the b-roll plate over the talk, with fades.
- `speed_ramp`: baked into the scene's plate. The slowness eases from 1 to k over the
  ramp, and k is chosen so the piece keeps its planned length.

Framer Motion supplies only pure easing helpers (`cubicBezier`). Its time-based animations
do not render frame-exactly, so every animation is a function of the frame
(`useCurrentFrame`, `spring`, `interpolate`).

## Contract
`CompositorProps` (pydantic, contracts.py) is mirrored by `compositor/src/props.ts`.
`compositor/props.schema.json` is generated from it, and a test checks that the file is
current.

## Tests
- Python (fast): props from a plan (frames, transitions, caption word frames, cue overlays,
  camera track inside the plate), plates (length, size, ramp keeps length), finish_reel
  (bt709 tags, loudness), fallback when Remotion is missing.
- Remotion (`-m remotion`): `tsc --noEmit`; a 2 s render at 270x480 of a generated plate
  with captions and a pop, checked for length, size and a lit caption pixel.
- Real check: the market Reel with `--override render.compositor=remotion`, eval against
  phase2, contact sheet.
