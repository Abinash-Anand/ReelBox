"""The Remotion compositor path (SPEC 38, 39): props, plates, the final encode, fallback.

Tests marked `remotion` start Node and a headless browser (about a minute); they are
skipped when compositor/node_modules is missing. Run them with: pytest -m remotion"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import FakeTranscriber
from reelbox import cli, compositor, media
from reelbox.cli import main
from reelbox.config import load_style
from reelbox.contracts import (
    CompositorProps,
    Framing,
    Segment,
    Word,
    Zoom,
)
from reelbox.stages import render
from reelbox.store import list_jobs

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "compositor" / "props.schema.json"
TS_PROPS = ROOT / "compositor" / "src" / "props.ts"
STYLE = load_style()
WORDS = [Word(text=t, start=s, end=s + 0.35, probability=0.9)
         for t, s in [("We", 0.3), ("saved", 0.7), ("thirty", 1.2), ("minutes", 1.6),
                      ("today.", 2.0), ("Really", 3.1), ("incredible", 3.5), ("stuff!", 4.1)]]
needs_node = pytest.mark.skipif(compositor.missing() is not None,
                                reason=f"compositor not installed: {compositor.missing()}")


def test_props_schema_file_is_current() -> None:
    """compositor/props.schema.json is generated from CompositorProps (contract first)."""
    schema = json.dumps(CompositorProps.model_json_schema(), indent=1, sort_keys=True) + "\n"
    if not SCHEMA.is_file() or SCHEMA.read_text(encoding="utf-8") != schema:
        SCHEMA.write_text(schema, encoding="utf-8")
        pytest.fail("props.schema.json was out of date and has been rewritten: commit it")


def test_props_ts_has_every_field_of_the_contract() -> None:
    ts = TS_PROPS.read_text(encoding="utf-8")
    for name in CompositorProps.model_fields:
        assert f"  {name}:" in ts, f"compositor/src/props.ts lacks {name}"


def test_speed_ramp_keeps_the_planned_length() -> None:
    ramp = media.ramp_for(4.0, 0.5, 0.6)
    assert ramp is not None and ramp.slowness > 2.0
    assert media.ramp_seconds(ramp, 4.0) == pytest.approx(8.0)  # planned: 4 / 0.5
    assert media.ramp_seconds(ramp, 0.0) == 0.0
    assert media.ramp_for(4.0, 1.0, 0.6) is None and media.ramp_for(4.0, 0.5, 0.0) is None


def _framing(zooms: list[Zoom] | None = None) -> Framing:
    from reelbox.contracts import CropBox, FacePoint

    return Framing(source_width=1920, source_height=1080,
                   crop=CropBox(x=656, y=0, width=608, height=1080), method="face",
                   path=[FacePoint(t=0.0, x=800, y=500), FacePoint(t=4.0, x=1100, y=520)],
                   face_target_y=0.4, zooms=zooms or [])


def test_plate_covers_the_camera_path_with_room_for_the_zoom() -> None:
    segs = [Segment(start=0.0, end=4.0)]
    lay = render.plate_layout(_framing([Zoom(start=1.0, end=2.0, scale=1.2, ramp_s=0.2)]),
                              segs, 30.0, (1080, 1920))
    x, y, w, h = lay.area
    assert w > 608 and h == 1080  # wider than one box: the face moves across
    assert len(lay.track) == 120  # one box position per output frame
    assert lay.box == (1080, 1920)  # zoom 1 maps plate pixels 1:1 to the output
    assert lay.size[1] >= 1920 and lay.size[0] > 1080
    assert all(tx == int(tx) and 0 <= tx <= lay.size[0] - 1080 for tx, _ in lay.track)
    [move] = lay.moves
    assert (move.kind, move.start, move.end, move.ramp) == ("punch", 30, 60, 6)
    still = render.plate_layout(_framing(), segs, 30.0, (1080, 1920))
    assert still.moves == []
    from reelbox.contracts import Drift

    drifting = _framing().model_copy(update={"path": [], "drifts": [
        Drift(start=0.0, end=4.0, scale_from=1.0, scale_to=1.1)]})
    ken = render.plate_layout(drifting, segs, 30.0, (1080, 1920))
    assert ken.box == pytest.approx((1188, 2112))  # room for the whole drift


def test_caption_props_light_each_word_when_it_is_spoken() -> None:
    lay = render.CaptionLayout(start=1.0, end=2.0, lines=["Big news", "today"], font_size=80,
                               box=render.Box(0, 0, 1, 1), chunk=0)
    from reelbox.contracts import Accent

    [cap] = render.caption_props([lay], {0: [1.0, 1.4, 1.8]}, [Accent(chunk=0, line=0, word=1)],
                                 30.0)
    assert (cap.start, cap.end) == (30, 60)
    assert [[w.start for w in line] for line in cap.lines] == [[30, 42], [54]]
    assert [w.accent for w in cap.lines[0]] == [False, True]


@pytest.mark.compositor
def test_missing_node_falls_back_to_ffmpeg_with_a_warning(
    clips: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fakes(monkeypatch)
    monkeypatch.setattr(compositor, "missing", lambda root=compositor.ROOT: "no Node here")
    assert _run(tmp_path, "--override", "render.compositor=remotion",
                "run", str(clips["ok"])) == 0
    [job] = list_jobs(tmp_path / "jobs")
    assert any("Remotion compositor couldn't draw" in w and "no Node here" in w
               for w in job.warnings)
    assert job.output is not None and Path(job.output.path).is_file()


def _fakes(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeTranscriber(words=WORDS)
    monkeypatch.setattr(cli, "make_transcriber", lambda style: fake)
    for name in ("make_face_detector", "make_llm", "make_proofreader", "make_director",
                 "make_vision", "make_writer"):
        monkeypatch.setattr(cli, name, lambda style: None)


def _run(tmp_path: Path, *args: str) -> int:
    return main(["--jobs-dir", str(tmp_path / "jobs"), "--out-dir", str(tmp_path / "out"),
                 *args])


@pytest.mark.remotion
@needs_node
def test_remotion_draws_the_reel_with_mastered_audio(
    clips: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fakes(monkeypatch)
    assert _run(tmp_path, "--override", "render.compositor=remotion", "run", str(clips["ok"]),
                str(clips["silent"]), "--title", "Remotion", "--resolution", "1080p",
                "--fps", "30") == 0
    [job] = list_jobs(tmp_path / "jobs")
    assert not any("Remotion" in w for w in job.warnings), job.warnings
    work = tmp_path / "jobs" / job.id / render.COMPOSE_DIR
    props = CompositorProps.model_validate_json((work / render.PROPS_FILE).read_text())
    assert len(props.plates) == 2 and props.captions and props.title is not None
    assert job.output is not None
    info = media.probe(Path(job.output.path))
    assert (info.width, info.height) == (1080, 1920)
    assert info.duration_s == pytest.approx(props.frames / props.fps, abs=0.1)
    assert (info.color_range, info.color_space) == ("tv", "bt709")
    stats = media.measure_loudness(Path(job.output.path), tmp_path)
    assert stats.integrated == pytest.approx(STYLE.render.loudness_lufs, abs=1.5)
    assert stats.true_peak <= STYLE.render.true_peak_db + 0.3
    # a caption is drawn: white text with a dark outline in the caption band while it shows
    cap = props.captions[0]
    t = (cap.start + cap.end) / 2 / props.fps
    frame = media.grab_frame(Path(job.output.path), t, 540, 960)
    band = frame[int(props.safe_bottom / 2) - 120:int(props.safe_bottom / 2), :, :].astype(int)
    white = (band.min(axis=2) > 225).sum()
    dark = (band.max(axis=2) < 30).sum()
    assert white > 300 and dark > 300, (white, dark)


@pytest.mark.remotion
@needs_node
def test_typescript_compiles() -> None:
    import shutil
    import subprocess

    npx = shutil.which("npx")
    assert npx is not None
    done = subprocess.run([npx, "--no-install", "tsc", "--noEmit"], cwd=compositor.ROOT,
                          capture_output=True, text=True, timeout=300, check=False)
    assert done.returncode == 0, done.stdout[-2000:]


def test_font_sizes_match_libass() -> None:
    """libass sizes text by winAscent + winDescent (Montserrat: 1.562 em), a browser by the
    em: the compositor scales sizes so text matches the ffmpeg path."""
    k = render.libass_scale(render.font_path(STYLE))
    assert k == pytest.approx(1000 / 1562, abs=1e-3)
    assert render.libass_scale(Path("no-such-font.ttf")) == 1.0


@pytest.mark.remotion
@needs_node
def test_remotion_preview_is_small_and_quick(
    clips: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fakes(monkeypatch)
    assert _run(tmp_path, "run", "--preview", str(clips["ok"])) == 0  # style.yaml: remotion
    [job] = list_jobs(tmp_path / "jobs")
    assert not any("Remotion" in w for w in job.warnings), job.warnings
    assert job.output is not None and job.output.kind == "preview"
    assert (job.output.width, job.output.height) == (STYLE.render.preview.width,
                                                     STYLE.render.preview.height)
