"""Bake each mood's grade (contrast, saturation, brightness, gamma, warmth) into a .cube LUT.

    python tools/bake_lut.py [--size 17] [mood ...]

Writes config/luts/<mood>.cube. A mood's preset points grade.lut at its file and keeps the
eq numbers as the fallback, so after a bake the mood looks the same; swap the .cube for a
graded LUT (from Resolve, a LUT pack) to change the look. Rerun after changing those numbers.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from reelbox import media
from reelbox.config import DEFAULT_STYLE_PATH, available_moods, load_style


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("moods", nargs="*", help="moods to bake (default: all)")
    parser.add_argument("--size", type=int, default=17, help="lattice points per axis")
    args = parser.parse_args()
    folder = DEFAULT_STYLE_PATH.parent / "luts"
    folder.mkdir(exist_ok=True)
    for mood in args.moods or available_moods(DEFAULT_STYLE_PATH):
        grade = load_style(mood=mood).grade
        target = folder / f"{mood}.cube"
        media.bake_grade_lut(grade, target, args.size)
        steps = ", ".join(media.tone_steps(grade)) or "no change"
        print(f"{target.relative_to(Path.cwd()) if target.is_relative_to(Path.cwd()) else target}"
              f": {steps}")


if __name__ == "__main__":
    main()
