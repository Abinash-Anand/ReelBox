import shutil
from pathlib import Path

import pytest
from pydantic import ValidationError

from reelbox.config import available_moods, load_style
from reelbox.contracts import (
    CaptionChunk,
    EditPlan,
    Job,
    JobStatus,
    MediaInfo,
    Segment,
    StageError,
    StoryPick,
    Transcript,
    Word,
)

HASH = "a" * 64


def test_job_round_trips_through_json() -> None:
    job = Job(
        id="aaaaaaaaaaaa-v1",
        source_path="/clips/talk.mp4",
        source_name="talk",
        source_hash=HASH,
        version=1,
        media=MediaInfo(
            duration_s=12.5, width=1920, height=1080, fps=30.0, video_codec="h264", has_audio=True
        ),
    )
    again = Job.model_validate_json(job.model_dump_json())
    assert again == job
    assert again.status is JobStatus.WAITING


def test_job_rejects_short_hash_and_version_zero() -> None:
    with pytest.raises(ValidationError):
        Job(id="x", source_path="p", source_name="n", source_hash="abc", version=1)
    with pytest.raises(ValidationError):
        Job(id="x", source_path="p", source_name="n", source_hash=HASH, version=0)


def test_stage_error_carries_message_and_hint() -> None:
    err = StageError("No audio track.", "Record with the microphone on.")
    assert err.message == "No audio track."
    assert "microphone" in str(err)


def _word(text: str, start: float, end: float) -> dict[str, object]:
    return {"text": text, "start": start, "end": end, "probability": 0.9}


def _transcript(*words: dict[str, object]) -> Transcript:
    return Transcript(
        language="en", language_probability=0.9, duration_s=2, backend="fake", model="m",
        words=[Word.model_validate(w) for w in words],
    )


def test_transcript_keeps_words_in_order() -> None:
    assert _transcript(_word("Hi", 0, 0.3), _word("there.", 0.3, 0.7)).text == "Hi there."
    with pytest.raises(ValidationError):
        _transcript(_word("b", 1, 1.2), _word("a", 0, 0.2))


def test_word_must_not_end_before_it_starts() -> None:
    with pytest.raises(ValidationError):
        Word.model_validate(_word("x", 1.0, 0.5))


def test_style_file_loads() -> None:
    style = load_style(Path("config/style.yaml"))
    assert style.transcription.languages == ["en", "de"]


def test_style_has_m3_sections_and_font() -> None:
    style = load_style(Path("config/style.yaml"))
    default = style.render.resolutions[style.render.resolution]
    assert (default.width, default.height) == (1080, 1920)
    assert (Path(style.base_dir) / style.captions.font_file).is_file()
    assert "äh" in style.pacing.fillers["de"]


def test_missing_font_is_reported(tmp_path: Path) -> None:
    text = Path("config/style.yaml").read_text().replace("fonts/Montserrat-Bold.ttf", "nope.ttf")
    (tmp_path / "style.yaml").write_text(text)
    with pytest.raises(StageError, match="Caption font not found"):
        load_style(tmp_path / "style.yaml")


def test_segments_and_plan_duration() -> None:
    plan = EditPlan(
        segments=[Segment(start=0, end=1.5), Segment(start=3, end=4)],
        captions=[CaptionChunk(start=0, end=1, lines=["Hi"], word_indices=[0])],
    )
    assert plan.duration == pytest.approx(2.5)
    with pytest.raises(ValidationError):
        Segment(start=2, end=2)


def test_style_has_llm_section_without_a_key() -> None:
    llm = load_style().llm
    assert llm.base_url.startswith("https://")
    assert llm.api_key_env == "GWDG_API_KEY"
    assert not hasattr(llm, "api_key")  # only the variable's name lives in the style file


def test_story_pick_needs_a_hook() -> None:
    pick = StoryPick.model_validate({"hook": [3], "keep": [0, 1], "reason": "strong claim"})
    assert pick.hook == [3]
    with pytest.raises(ValidationError):
        StoryPick.model_validate({"hook": [], "keep": [0]})


def test_moods_override_only_what_they_list() -> None:
    base, crisp, calm = load_style(), load_style(mood="crisp"), load_style(mood="calm")
    assert available_moods() == ["calm", "crisp", "playful", "serene"]
    assert (base.mood, crisp.mood, calm.mood) == (None, "crisp", "calm")
    assert crisp.pacing.max_length_s == 45 and base.pacing.max_length_s == 60
    assert crisp.pacing.max_pause_ms < base.pacing.max_pause_ms < calm.pacing.max_pause_ms
    assert crisp.motion.zoom_every_s < base.motion.zoom_every_s < calm.motion.zoom_every_s
    assert crisp.captions.min_duration_s >= 0.7 and calm.captions.min_duration_s >= 0.7
    assert crisp.safe_zone == base.safe_zone  # not in the preset: unchanged
    assert crisp.pacing.fillers == base.pacing.fillers


def test_unknown_mood_lists_the_ones_there_are() -> None:
    with pytest.raises(StageError) as err:
        load_style(mood="loud")
    assert "loud" in err.value.message and "calm, crisp, playful, serene" in err.value.hint


def test_misspelled_mood_setting_is_reported(tmp_path: Path) -> None:
    config = tmp_path / "config"
    shutil.copytree("config", config)
    (config / "presets" / "crisp.yaml").write_text("pacing:\n  max_pase_ms: 100\n")
    with pytest.raises(StageError, match="pacing.max_pase_ms"):
        load_style(config / "style.yaml", mood="crisp")
    (config / "presets" / "crisp.yaml").write_text("pacing:\n  max_pause_ms: -5\n")
    with pytest.raises(StageError, match="with mood 'crisp'"):
        load_style(config / "style.yaml", mood="crisp")


def test_every_mood_loads_with_its_motion_transitions_and_graphics() -> None:
    moods = {m: load_style(mood=m) for m in available_moods()}
    assert set(moods) == {"serene", "crisp", "calm", "playful"}
    serene, crisp, calm, playful = (moods[m] for m in ("serene", "crisp", "calm", "playful"))
    assert serene.motion.drift == "all" and serene.motion.zoom_scale_max == 1.0
    assert (serene.motion.drift_scale_min, serene.motion.drift_scale_max) == (1.02, 1.05)
    assert serene.transitions.kind == "crossfade" and serene.transitions.after_hook
    assert (crisp.motion.zoom_scale_min, crisp.motion.zoom_scale_max) == (1.08, 1.14)
    assert crisp.transitions.kind == "cut" and crisp.graphics.callouts
    assert calm.transitions.kind == "crossfade" and calm.motion.zoom_every_s >= 10
    assert playful.transitions.kind == "whip" and playful.graphics.accents_per_min > 0
    assert load_style().transitions.kind == "cut"  # the plain style guide cuts, as before


def test_new_style_numbers_are_all_in_the_style_file() -> None:
    """No theme number falls back to a default in code: style.yaml lists every one."""
    import yaml

    from reelbox.contracts import GraphicsStyle, MotionStyle, TransitionStyle

    raw = yaml.safe_load(Path("config/style.yaml").read_text(encoding="utf-8"))
    for section, model in (("motion", MotionStyle), ("transitions", TransitionStyle),
                           ("graphics", GraphicsStyle)):
        assert set(raw[section]) == set(model.model_fields), section


def test_motion_ranges_must_be_in_order() -> None:
    from reelbox.contracts import MotionStyle

    base = load_style().motion.model_dump()
    with pytest.raises(ValidationError):
        MotionStyle.model_validate({**base, "zoom_scale_min": 1.2, "zoom_scale_max": 1.1})
    with pytest.raises(ValidationError):
        MotionStyle.model_validate({**base, "drift_scale_min": 1.06, "drift_scale_max": 1.03})


def test_older_full_style_copy_takes_a_mood_with_newer_settings(tmp_path: Path) -> None:
    import shutil

    shutil.copytree(Path("config/presets"), tmp_path / "presets")
    shutil.copytree(Path("config/luts"), tmp_path / "luts")
    shutil.copytree(Path("config/fonts"), tmp_path / "fonts")
    shutil.copytree(Path("config/models"), tmp_path / "models")
    text = Path("config/style.yaml").read_text(encoding="utf-8")
    old = "\n".join(line for line in text.splitlines()
                    if not line.lstrip().startswith(("lut:", "lut_strength:", "grain:")))
    (tmp_path / "style.yaml").write_text(old, encoding="utf-8")
    style = load_style(tmp_path / "style.yaml", mood="calm")
    assert style.grade.lut == str(tmp_path / "luts" / "calm.cube") and style.grade.grain == 4


def test_overrides_parse_as_yaml_and_merge_over_the_mood() -> None:
    from reelbox.config import merge_patch, parse_override

    assert parse_override("pacing.scene_max_s=14") == {"pacing": {"scene_max_s": 14}}
    assert parse_override("captions.uppercase=false") == {"captions": {"uppercase": False}}
    assert parse_override("grade.lut=luts/x.cube") == {"grade": {"lut": "luts/x.cube"}}
    patch = merge_patch(parse_override("pacing.scene_max_s=14"),
                        parse_override("pacing.scene_min_s=3"))
    assert patch == {"pacing": {"scene_max_s": 14, "scene_min_s": 3}}
    style = load_style(mood="calm", patch={**patch, "grade": {"grain": 0}})
    calm = load_style(mood="calm")
    assert (style.pacing.scene_max_s, style.pacing.scene_min_s) == (14, 3)
    assert style.grade.grain == 0 and style.grade.temperature == calm.grade.temperature
    for bad in ("nokey", "=3", "a..b=1"):
        with pytest.raises(StageError):
            parse_override(bad)
    with pytest.raises(StageError, match="override sets .pacing.nope."):
        load_style(patch={"pacing": {"nope": 1}})
    with pytest.raises(StageError, match="the job's overrides has a problem"):
        load_style(patch={"pacing": {"scene_max_s": "long"}})
