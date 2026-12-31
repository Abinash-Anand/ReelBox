# Feature: Visual Edit Director (upgrade Phase 2)

Status: built (2026-12-31; real check: market Reel, all hard checks pass, metrics as pass 8)
Spec link: `docs/SPEC.md`, acceptance items 34–37

## Goal
The plan stage directs the edit instead of only filtering sentences: per-job style tweaks without copying `style.yaml`, more than one highlight from a long speechless clip, an order that follows hook -> build -> payoff for the `--brief`, and structured motion-graphic cues the renderer (ffmpeg now, the Remotion compositor in Phase 3) draws.

## Behavior
- Overrides: `--override key=value` (repeatable, dotted keys, YAML values) and `--job-config patch.yaml` (a partial style file) on `run`, `rerun` and `eval`. Applied after the mood, checked against the `Style` schema like moods. The job keeps its patch (`job.style_patch`); a rerun adds new flags on top. `style-xmas-pass3.yaml` style copies become a few lines of patch.
- Highlight windows: a speechless clip gives up to `pacing.scene_windows` scenes (default 2), each `scene_min_s`–`scene_max_s` long, at least `pacing.scene_window_gap_s` apart, chosen steadiest first (shots.json shake) and played in source order. A clip too short for two keeps one. The length limit shortens and drops them like other scenes (weakest look first, then the later window). Two windows of one clip meet in a plain cut (they play forward in one piece).
- Story arc: the plan is cut into blocks (the hook, each run of one clip's speech, each scene). With the LLM on and three blocks or more, GWDG's story model labels them hook, build and payoff for the brief (`llm/arc.json`, cached); blocks it leaves out keep their place in build, in source order. Without the LLM (or on a bad answer: warning): the source order, first block hook, last block payoff. Each segment carries its `beat`. A speech hook moved out of first place stops being `plan.hook`.
- Cues (`EditPlan.cues`, joined source seconds, anchored to a word where there is one):
  - `zoom_punch`: the punch-ins at new sentences (moved from the frame stage, which now reads them from the plan; plans without cues still get the old zooms).
  - `keyword_pop`: one strong word of a key-point caption (number, or the longest non-filler word), shown big above the captions for `cues.pop_s`; at most `cues.pops_per_min`.
  - `stat_card`: a spoken number with its unit ("30 seconds", "3 years", "50%"), shown as a card in the top safe zone for `cues.card_s`; at most `cues.cards_max`.
  - `broll_cut`: one per b-roll shot (what render already overlays), so the compositor knows them.
  - `speed_ramp`: a slow-motion scene ramps from normal speed into its slow speed over `cues.ramp_s` (ffmpeg: the scene plays slowed as before; the compositor ramps).
  - With the LLM on, GWDG may pick the pop words and cards (`llm/cues.json`); answers are validated (kept words only, length limits) and the rules fill in when it fails.
- Render (ffmpeg/libass until Phase 3): keyword pops and stat cards are ASS events in the top safe zone with a pop-in; zoom punches drive the crop as before.

## Contract changes (`src/reelbox/contracts.py`)
- `Job.style_patch: dict`; `Segment.beat: "hook" | "build" | "payoff" | None`.
- `Cue` (`kind`, `at`, `end`, `word`, `text`, `scale`, `speed`); `EditPlan.cues`.
- `PacingStyle.scene_windows`, `scene_window_gap_s`, `arc` (`llm` | `source`); `CueStyle` (`enabled`, `pops_per_min`, `pop_s`, `cards_max`, `card_s`, `ramp_s`, `llm`).

## Work per layer
- `config.py`: `load_style(path, mood, patch)`, `parse_overrides`, `read_patch`.
- `cli.py`: flags, job patch kept; plan stage calls arc and cues.
- `stages/plan.py`: windows in `find_scenes`, `blocks`, `arrange`, arc prompt; transitions at scene jumps.
- `cues.py` (new, shared by plan and frame): `plan_zooms` (moved), `plan_cues`, cue LLM prompt.
- `stages/frame.py`: zooms from cues. `stages/render.py`: pops and cards in `captions.ass`.

## Edge cases
- Override of an unknown key, or a value of the wrong type: plain error before any job starts.
- Arc answer naming a block twice, an unknown id, or no hook: warning, source order.
- A number word inside a caption that was left out: no card. Two cards closer than `card_s`: the later is dropped.
- Speech hook moved by the arc: the eval's `hook_first` check is skipped (no `plan.hook`).

## Acceptance checks
1. Overrides and patch files, schema errors, kept on rerun -> `tests/test_contracts.py`, `tests/test_cli.py`
2. Two windows from a long speechless clip, one from a short one, budget drops the later -> `tests/test_plan.py`
3. Arc reorders blocks from a fake LLM answer; bad answers fall back -> `tests/test_plan.py`
4. Cue rules (pops, cards, ramps, b-roll, zooms) and render of pops/cards in the ASS file -> `tests/test_cues.py`, `tests/test_render.py`

## Out of scope
- Cue animation beyond libass's (Phase 3 Remotion compositor).
