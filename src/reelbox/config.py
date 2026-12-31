"""Loads the style guide (config/style.yaml) and merges a mood from config/presets/."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ValidationError

from reelbox.contracts import ClipSet, Job, StageError, Style

# Works for the repo checkout and editable installs: <repo>/config/style.yaml.
DEFAULT_STYLE_PATH = Path(__file__).resolve().parents[2] / "config" / "style.yaml"


PRESETS_DIR = "presets"  # next to the style guide


def available_moods(style_path: Path | None = None) -> list[str]:
    folder = (style_path or DEFAULT_STYLE_PATH).resolve().parent / PRESETS_DIR
    return sorted(p.stem for p in folder.glob("*.yaml")) if folder.is_dir() else []


def _merge(base: dict[str, Any], over: dict[str, Any], who: str, fix: str,
           model: type[BaseModel] | None = Style, where: str = "") -> None:
    """Put `over`'s values into `base`. A key the style guide's schema doesn't have is an
    error (a typo); one the file leaves out is added, so an older full copy of style.yaml
    still takes a mood that sets a newer setting."""
    for key, value in over.items():
        name = f"{where}{key}"
        field = model.model_fields.get(key) if model is not None else None
        if model is not None and field is None:
            raise StageError(f"{who} sets '{name}', which the style guide doesn't have.", fix)
        inner = field.annotation if field is not None else None
        nested = inner if isinstance(inner, type) and issubclass(inner, BaseModel) else None
        if isinstance(value, dict) and (nested is not None or isinstance(base.get(key), dict)):
            if not isinstance(base.get(key), dict):
                base[key] = {}
            _merge(base[key], value, who, fix, nested, f"{name}.")
        else:
            base[key] = value


def merge_patch(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    """A new nested dict: `over`'s values on top of `base`'s."""
    out = copy.deepcopy(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge_patch(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def parse_override(text: str) -> dict[str, Any]:
    """`pacing.scene_max_s=14` -> {"pacing": {"scene_max_s": 14}} (the value read as YAML)."""
    key, sep, raw = text.partition("=")
    parts = [part.strip() for part in key.split(".")]
    if not sep or not all(parts):
        raise StageError(f"--override {text!r} isn't key=value.",
                         "Write it like: --override pacing.scene_max_s=14")
    try:
        value = yaml.safe_load(raw) if raw.strip() else ""
    except yaml.YAMLError as err:
        raise StageError(f"--override {text!r} has a value YAML can't read: {err}",
                         "Quote text values.") from err
    patch: dict[str, Any] = {parts[-1]: value}
    for part in reversed(parts[:-1]):
        patch = {part: patch}
    return patch


def read_patch(path: Path) -> dict[str, Any]:
    """A partial style file for --job-config."""
    if not path.is_file():
        raise StageError(f"Job config not found: {path}.", "Check the --job-config path.")
    return _read_yaml(path)


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as err:
        raise StageError(f"{path.name} is not valid YAML: {err}", "Fix the file.") from err
    if not isinstance(data, dict):
        raise StageError(f"{path.name} should hold settings (key: value).", "Fix the file.")
    return data


def load_style(path: Path | None = None, mood: str | None = None,
               patch: dict[str, Any] | None = None) -> Style:
    """The style guide, with a mood from presets/ and then a job's patch on top."""
    target = path or DEFAULT_STYLE_PATH
    if not target.is_file():
        raise StageError(
            f"Style guide not found at {target}.", "Pass --style <file> or restore it."
        )
    data = _read_yaml(target)
    if mood:
        preset = target.resolve().parent / PRESETS_DIR / f"{mood}.yaml"
        if not preset.is_file():
            moods = ", ".join(available_moods(target)) or "none"
            raise StageError(f"There is no mood called '{mood}'.", f"Moods you have: {moods}.")
        _merge(data, _read_yaml(preset), f"Mood '{mood}'",
               f"Fix the spelling in {PRESETS_DIR}/{mood}.yaml.")
    if patch:
        _merge(data, copy.deepcopy(patch), "A style override",
               "Fix the --override or --job-config key.")
    try:
        style = Style.model_validate({**data, "mood": mood or None})
    except ValidationError as err:
        source = f"{target.name} with mood '{mood}'" if mood else target.name
        source += " and the job's overrides" if patch else ""
        raise StageError(
            f"The style guide {source} has a problem: {err}", "Fix the file."
        ) from err
    style.base_dir = str(target.resolve().parent)
    if style.grade.lut:  # relative to the style file; a missing file is a render warning
        style.grade.lut = str(Path(style.base_dir) / style.grade.lut)
    font = Path(style.base_dir) / style.captions.font_file
    if not font.is_file():
        raise StageError(f"Caption font not found: {font}.", "Fix captions.font_file.")
    model = Path(style.base_dir) / style.framing.face_model
    if not model.is_file():
        raise StageError(f"Face model not found: {model}.", "Fix framing.face_model.")
    return style


def load_clip_set(path: Path) -> ClipSet:
    if not path.is_file():
        raise StageError(f"Tuning set not found: {path}.", "See tuning/clips.example.yaml.")
    try:
        return ClipSet.model_validate(_read_yaml(path))
    except ValidationError as err:
        raise StageError(
            f"The tuning set {path.name} has a problem: {err}", "Fix the file."
        ) from err


def job_style(style: Style, job: Job) -> Style:
    """The style for one job: its --length replaces the style's length limit."""
    if job.length_s is None:
        return style
    pacing = style.pacing.model_copy(update={"max_length_s": job.length_s})
    return style.model_copy(update={"pacing": pacing})
