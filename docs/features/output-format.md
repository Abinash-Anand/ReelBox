# Feature: output format (resolution and frame rate)

Status: built (2026-12-15)
Spec link: `docs/SPEC.md`, acceptance item 1 (extended); `docs/TASKLIST.md` Phase 3

## Goal
Choose each Reel's resolution (1080p 1080×1920, 2K 1440×2560, 4K 2160×3840) and frame rate
(30, 60 or the source's), asked once up front in an interactive run, never in `watch`.

## Behavior
- `reelbox run clip.mp4` in a terminal with no format flags asks two questions, each with
  the style guide's default pre-selected (Enter accepts it). Then the run continues.
- `--resolution 1080p|2k|4k` and `--fps 30|60|source` skip the questions. `watch`, `rerun`
  and runs without a terminal never ask; they use the flags, else `style.yaml`.
- The chosen format is kept on the job, so `rerun` renders the same format; `rerun` flags
  can change it (like `--mood`).
- Warnings: output larger than the cropped source, only when a smaller size in the table
  would look the same (so 720p webcams at the default 1080p don't warn every time);
  60 fps from a 30 fps source ("repeats frames").
- `--preview` stays 540×960 and uses at most 30 fps, so it stays fast.

## Contract changes
- New `OutputFormat` (`width`, `height`, `fps`) on `Job` as `output_format`.
- `RenderStyle`: `resolution` ("1080p", "2k", "4k"), `fps` (30, 60 or "source"),
  `max_fps` (60), sizes per resolution and a CRF per resolution in `style.yaml`.
- `Output` already carries width and height; add `fps`.

## Work per layer
| Layer | Files | Responsibility in this feature |
| :--- | :--- | :--- |
| Contract | `contracts.py`, `config/style.yaml` | `OutputFormat`, resolution table, fps rules |
| CLI | `cli.py` | flags, the upfront question (terminal only), keep format on the job |
| Render | `stages/render.py` | snap cuts to the chosen fps; pass size and fps on |
| Media | `media.py` | encode at the size and fps; still the only ffmpeg caller |

Captions, safe zones and graphics are laid out on the fixed 1080×1920 caption canvas
(`PlayRes`, `ScaledBorderAndShadow: yes`), so libass scales them with the frame. Crops and
zooms are in source pixels, so they don't change.

## Edge cases
- Source fps 59.94 with "source": output 59.94 (60000/1001), not rounded. Phones average a
  variable rate (59.87): snapped to the nearest `render.standard_fps` within 1%. Sources
  above `max_fps`: capped.
- Upright vertical source (like the hackathon clip): the crop is the whole frame.
- Old jobs without `output_format`: use the style's default.
- Non-numeric answer to the question: ask again; Ctrl+C cancels before any work.

## Acceptance checks (each one is a test)
1. Each resolution gives its exact size; each fps choice its rate -> `tests/test_render.py`
2. Audio and video lengths match within one frame at 60 fps -> `tests/test_render.py`
3. A caption sits at the same relative place at 1080p and 4K -> `tests/test_render.py`
4. `watch` and non-terminal runs never prompt; a terminal run prompts once -> `tests/test_cli.py`
5. `rerun` keeps the job's format unless a flag changes it -> `tests/test_cli.py`

## Out of scope
- Other aspect ratios (only 9:16); HEVC/AV1 output; HDR.
