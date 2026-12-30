"""Runs the Remotion compositor (the compositor/ folder, React + TypeScript) on a props file.

Only the render stage calls this. ffmpeg work stays in media.py; this module only starts
Node and checks that it can."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "compositor"
ENTRY = "src/index.ts"
COMPOSITION = "Reel"
ERROR_TAIL = 600  # characters of Remotion's output kept in an error


class CompositorError(Exception):
    """Remotion is missing or its render failed (the render stage falls back to ffmpeg)."""


def missing(root: Path = ROOT) -> str | None:
    """Why the compositor can't run here, or None when it can."""
    if shutil.which("npx") is None:
        return "Node.js (npx) isn't installed"
    if not (root / "package.json").is_file():
        return f"{root} has no package.json"
    if not (root / "node_modules").is_dir():
        return f"its packages aren't installed (run npm install in {root})"
    return None


def render_video(
    *,
    props: Path,
    public_dir: Path,
    target: Path,
    scale: float,
    crf: int,
    concurrency: int | None,
    timeout_s: int,
    root: Path = ROOT,
) -> Path:
    """Render the Reel composition to `target` (H.264, bt709, no audio)."""
    reason = missing(root)
    if reason:
        raise CompositorError(reason)
    npx = shutil.which("npx")
    assert npx is not None
    cmd = [npx, "--no-install", "remotion", "render", ENTRY, COMPOSITION,
           str(target.resolve()), f"--props={props.resolve()}",
           f"--public-dir={public_dir.resolve()}", "--codec=h264", f"--crf={crf}",
           "--color-space=bt709", "--pixel-format=yuv420p", f"--scale={scale:g}",
           "--muted", "--overwrite", "--log=error"]
    if concurrency:
        cmd.append(f"--concurrency={concurrency}")
    try:
        done = subprocess.run(cmd, cwd=root, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout_s,
                              check=False)
    except subprocess.TimeoutExpired as err:
        raise CompositorError(f"the Remotion render took over {timeout_s} s") from err
    except OSError as err:
        raise CompositorError(f"Node couldn't start ({err})") from err
    if done.returncode != 0 or not target.is_file():
        text = (done.stderr or "") + (done.stdout or "")
        raise CompositorError(f"the Remotion render failed: {text.strip()[-ERROR_TAIL:]}")
    return target
