"""Loads the style guide (config/style.yaml)."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import ValidationError

from reelbox.contracts import StageError, Style

# Works for the repo checkout and editable installs: <repo>/config/style.yaml.
DEFAULT_STYLE_PATH = Path(__file__).resolve().parents[2] / "config" / "style.yaml"


def load_style(path: Path | None = None) -> Style:
    target = path or DEFAULT_STYLE_PATH
    if not target.is_file():
        raise StageError(
            f"Style guide not found at {target}.", "Pass --style <file> or restore it."
        )
    try:
        data = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
        style = Style.model_validate(data)
    except (yaml.YAMLError, ValidationError) as err:
        raise StageError(
            f"The style guide {target.name} has a problem: {err}", "Fix the file."
        ) from err
    style.base_dir = str(target.resolve().parent)
    font = Path(style.base_dir) / style.captions.font_file
    if not font.is_file():
        raise StageError(f"Caption font not found: {font}.", "Fix captions.font_file.")
    model = Path(style.base_dir) / style.framing.face_model
    if not model.is_file():
        raise StageError(f"Face model not found: {model}.", "Fix framing.face_model.")
    return style
