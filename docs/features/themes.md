# Feature: themes (moods with motion, transitions and graphics)

Status: built (2026-12-15); approved by delegation the same day
Spec link: `docs/SPEC.md`, new acceptance items; `docs/TASKLIST.md` Phase 5

## Goal
A mood sets the whole feel of a Reel, not just pacing: motion, transitions and subtle
graphics, from four moods: `serene`, `crisp`, `calm`, `playful`.

## Behavior
| Mood | Pacing | Motion | Transitions | Graphics |
| :--- | :--- | :--- | :--- | :--- |
| `serene` (scenery, walks) | unhurried, long scene holds | slow drift or push-in 1.02–1.05× | soft crossfades | small, clean location/vibe title |
| `crisp` (explainers, talks) | tight cuts | emphasis micro-zooms 1.08–1.14× | hard cuts | callout marker on key points, sharp captions |
| `calm` (stories) | steady | few, gentle zooms | cuts or short fades | understated captions |
| `playful` (casual) | snappy | lively but capped zooms | quick cuts or dips | caption accents (word highlight, small pop), capped per minute |

- `--mood <name>` as today; the job remembers it. Every number comes from the mood file.
- Title text: from `--title` or the model, per D3. No text given: no title card.

## Contract changes
- New sections in `Style`, all overridable per mood in `config/presets/<mood>.yaml`:
  - `MotionStyle`: drift on/off, `drift_scale_min/max`, `drift_speed`, micro-zoom range,
    max zooms per minute.
  - `TransitionStyle`: `kind` (cut, crossfade, dip), `duration_ms`, where (clip boundaries,
    story jumps such as after the hook).
  - `GraphicsStyle`: title card (position, size, in/hold/out ms), callout marker,
    caption accent (highlight colour, pop scale, max per minute).
- `EditPlan` gains `transitions` (where and which); `Framing` gains `drifts`.

## Work per layer
| Layer | Files | Responsibility in this feature |
| :--- | :--- | :--- |
| Contract | `contracts.py`, `config/style.yaml`, `config/presets/*.yaml` | new styles, two new moods |
| Time | `timeline.py` | overlapping transitions shorten the Reel; mapping accounts for it |
| Plan | `stages/plan.py` | where transitions and emphasis go |
| Frame | `stages/frame.py` | drift and micro-zoom paths within the mood's bounds |
| Render | `stages/render.py`, `media.py` | crossfades (xfade/acrossfade); graphics as animated ASS on the caption canvas |

## Edge cases
- A transition longer than either neighbouring piece: shortened, or a cut.
- Motion never pushes the face or captions into the safe zones.
- Accents over their per-minute cap are dropped, earliest kept.

## Acceptance checks (each one is a test)
1. Each mood loads, and every new number is read from the style, none hardcoded -> `tests/test_contracts.py`
2. A crossfade shortens the Reel by its length, captions stay in sync -> `tests/test_timeline.py`
3. Serene drift stays within 1.02–1.05×; crisp micro-zooms within 1.08–1.14× -> `tests/test_frame.py`
4. Title card and markers stay inside the safe zone at every resolution -> `tests/test_render.py`
5. Playful accents never exceed their cap per minute -> `tests/test_plan.py`

## As built
- "Max zooms per minute" is `motion.zoom_every_s` (one punch-in per N seconds), as before.
- Key points (`EditPlan.emphasis`): the hook's first caption, questions, exclamations, numbers.
  They get `zoom_scale_max` and, with `graphics.callouts`, the callout bar.
- Drift is continuous within a piece and turns at the range ends; pieces alternate push-in and
  pull-out. `drift: scenery` moves scenes and no-face clips only; `all` moves everything.
- Accents: the first word with a digit, else the longest word of `accent_min_letters`+; kept
  at least 60 / `accents_per_min` s apart. A caption too wide to pop keeps its highlight only.
- ffmpeg `fadeblack` is not fully black at the middle of a dip (about a third of full level).

## Out of scope
- Music, sound effects, stickers or images; user-drawn graphics; colour grading.
