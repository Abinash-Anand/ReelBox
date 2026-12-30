# Feature: Visual quality and pre-processing (upgrade Phase 1)

Status: built (2026-12-30); checked on the market Reel (job 0554b69be3d0-v1)
Spec link: `docs/SPEC.md`, acceptance items 29–33

## Goal
Reels look right on Instagram whatever the phone recorded: correct range and colour tags, HDR tamed, a real colour grade (LUT) with subtle grain, shaky scenery steadied, and two people kept in shot.

## Behavior
- Range: every piece is converted to bt709 limited range after scaling; the encoder tags the file. Found 2026-12-30: full-range Pixel clips (`yuvj420p`, `pc`) came out full range (luma 0–253).
- HDR: `MediaInfo.hdr` (`none`, `pq`, `hlg`) from the stream's transfer. HDR pieces are tone mapped after crop and scale (float maths at output size, not 4K): `zscale` linear → `tonemap` (`color.tonemap`, mobius by default: hable was ~20% darker on a PQ test) → bt709 limited. The same prefix is used for stills (GWDG, cover).
- Grade: `grade.lut` (relative to the style folder) replaces `eq`/`colortemperature`; `lut_strength` < 1 mixes it with the ungraded picture. Missing file: warning, `eq` instead. `grade.grain` adds temporal luma `noise` at the end of the grade (b-roll gets it too, so the texture matches), before captions. Starter LUTs (17³, `config/luts/`) are baked from each mood's current grade (`tools/bake_lut.py`), so moods look the same until a LUT is swapped: measured 0.4–1.4 codes mean difference from the eq grade. Grain below 4 is wiped out by x264 at CRF 18 (0.1 codes frame to frame at 3, 1.2 at 4), so serene and calm use 4; it costs bitrate (a flat picture went from almost nothing to ~20 Mbit/s).
- Stabilise: the frame stage measures shake for used centre-crop clips; above `stabilize.shake_threshold` it runs `vidstabdetect` on the whole upright clip (cached `jobs/<id>/stab/clip_<k>.trf`) and render applies `vidstabtransform` first in that piece's chain (before `fps`/`select`, which renumber frames). Face-tracked clips are never stabilised: steadying a selfie makes the face swim. Threshold 0.3 (mean `ShotSample.shake` over the used part), calibrated on real jobs: steady winter scenery 0.02–0.11, a handheld market walk 0.95, walking selfies 3–8. Cover frames taken from the clip are not steadied (vid.stab needs the frames from the clip's start), so they can be framed slightly wider than the Reel (`optzoom`).
- Two people: every qualifying face per sample is kept; a second face counts when its area is at least `second_face_min_share` of the biggest. Size alone did not keep crowds out: on the market friend clip passers-by as big as her made 29 of 81 samples pairs, group mode dropped her 1.3 zoom. So a pair only counts inside a run of at least `group_min_run_s` in which the gap between the faces changes by less than `group_max_change` face widths per sample (a crowd's second face jumps every sample; 0 of 29 kept). In `two_face_ratio` of samples or more, the crop follows the centre of the two biggest faces' union box, base zoom 1.0, punch-ins capped so the union plus `group_margin` stays inside. Too wide for 9:16: centred between them, with a warning.

## Contract changes (`src/reelbox/contracts.py`)
- `MediaInfo`: `pix_fmt`, `color_range`, `color_space`, `color_transfer`, `color_primaries`, `bit_depth`, `hdr`.
- `ColorStyle` (new, `color:`): `tonemap`, `npl`, `desat`.
- `GradeStyle`: `lut`, `lut_strength`, `grain`.
- `StabilizeStyle` (new, `stabilize:`): `enabled`, `shake_threshold`, `shakiness`, `accuracy`, `smoothing`, `optzoom`.
- `FramingStyle`: `two_face_ratio`, `second_face_min_share`, `group_margin`. `Framing.method`: `group`; `Framing.stabilize`: `.trf` path or none.

## Work per layer
| Layer | Files | Responsibility |
| :--- | :--- | :--- |
| Contract | `contracts.py`, `config/style.yaml`, `config/presets/*.yaml` | fields and settings above |
| Media | `media.py` | probe colour fields, range/tone-map/LUT/grain/stabilise filters, `stab_detect` |
| Stages | `ingest.py`, `frame.py`, `render.py` | HDR warning, group framing and stabilise decision, pieces carry them |
| Eval | `evaluate.py` | `output_color` check |

## Edge cases
- Untagged range or transfer: treated as limited-range SDR (today's behaviour).
- HLG and PQ both use `tonemap` (hable); 8-bit SDR pieces skip it.
- A LUT path that doesn't exist, or a `.cube` ffmpeg can't read: the grade falls back to `eq` (the first with a warning, the second fails the render clearly).
- vid.stab detection fails: warning, clip rendered unstabilised.

## Acceptance checks (each one is a test)
1. Full-range clip -> output tagged `tv`/bt709, YMIN ≥ 16 -> `tests/test_media.py`
2. PQ fixture -> SDR output, normal mean luma; probe reports `hdr` -> `tests/test_media.py`, `tests/test_ingest.py`
3. LUT, LUT strength, missing LUT, grain filter strings; identity LUT render matches no grade -> `tests/test_media.py`, `tests/test_render.py`
4. Jittered clip gets a `.trf` and less shake after the transform; steady or face clip untouched -> `tests/test_frame.py`, `tests/test_media.py`
5. Two drifting faces stay inside the crop; one face unchanged; big face + small background faces stays single -> `tests/test_frame.py`

## Out of scope
- A "fit" layout (scaled-down picture over a blurred copy) when two people are too far apart for 9:16.
- Phase 2 (visual edit director) and Phase 3 (Remotion compositor).
