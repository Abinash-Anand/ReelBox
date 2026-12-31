from pathlib import Path

import pytest

from reelbox import media
from reelbox.contracts import StageError


def test_probe_reads_video_and_audio(clips: dict[str, Path]) -> None:
    info = media.probe(clips["ok"])
    assert (info.width, info.height) == (320, 180)
    assert info.fps == pytest.approx(30.0)
    assert info.duration_s == pytest.approx(6.0, abs=0.2)
    assert info.has_audio and info.audio_codec == "aac"


def test_probe_reports_missing_audio(clips: dict[str, Path]) -> None:
    assert media.probe(clips["silent"]).has_audio is False


def test_probe_rejects_non_video(clips: dict[str, Path]) -> None:
    with pytest.raises(StageError, match="isn't a video file"):
        media.probe(clips["not_video"])


def test_fps_parses_fractions() -> None:
    assert media._fps("30000/1001") == pytest.approx(29.97, abs=0.01)
    assert media._fps("0/0") == 0.0
    assert media._fps(None) == 0.0


def test_extract_audio_makes_16k_mono_samples(clips: dict[str, Path], tmp_path: Path) -> None:
    wav = media.extract_audio(clips["ok"], tmp_path / "a" / "audio.wav")
    samples, rate = media.load_pcm16(wav)
    assert rate == 16_000
    assert len(samples) / rate == pytest.approx(6.0, abs=0.1)
    assert samples.dtype.name == "float32" and float(abs(samples).max()) <= 1.0


def test_extract_audio_reports_failure(clips: dict[str, Path], tmp_path: Path) -> None:
    with pytest.raises(StageError, match="Couldn't extract audio"):
        media.extract_audio(clips["silent"], tmp_path / "audio.wav")


def test_cut_audio_measures_as_loud_as_the_whole_steady_tone(
    clips: dict[str, Path], tmp_path: Path
) -> None:
    # Short segments of a steady tone are as loud as the whole tone. A zero fade once
    # meant afade's 1 s default, which made the measurement 3 dB too quiet.
    whole = media.measure_loudness(clips["ok"], tmp_path)
    cuts = [media.Cut(clips["ok"], s, e) for s, e in [(0.2, 1.2), (1.5, 2.7), (3.0, 4.4)]]
    for fade in (0.0, 0.012):
        cut = media.measure_cuts(cuts, tmp_path, fade)
        assert cut.integrated == pytest.approx(whole.integrated, abs=0.3)


def test_momentary_loudness_and_frame_grab(clips: dict[str, Path]) -> None:
    timeline = media.momentary_loudness(clips["ok"])
    assert len(timeline) >= 50 and timeline[0][0] == pytest.approx(0.1, abs=0.01)
    assert -30 < timeline[30][1] < -10  # the steady test tone
    full = media.loudness_timeline(clips["ok"])
    assert len(full) == len(timeline) and full[40][2] == pytest.approx(full[40][1], abs=1.0)
    frame = media.grab_frame(clips["ok"], 2.0, 64, 36)
    assert frame.shape == (36, 64, 3)


def test_proxy_still_and_clip_for_the_models(clips: dict[str, Path]) -> None:
    still = media.proxy_still(clips["ok"], 1.0, 128)
    assert still[:2] == b"\xff\xd8"  # JPEG
    clip = media.proxy_clip(clips["ok"], 0.5, 2.0, 120, 4)
    assert b"ftyp" in clip[:64]


def test_voice_filter_builds_only_the_steps_turned_on() -> None:
    from reelbox.contracts import VoiceStyle

    assert media.voice_filter(None) == ""
    assert media.voice_filter(VoiceStyle(enabled=False)) == ""
    full = media.voice_filter(VoiceStyle(enabled=True, deess=0.3, compress_ratio=2.5,
                                         presence_db=2))
    assert full.split(",")[0].startswith("highpass=f=80")
    for step in ("afftdn=nr=12", "deesser=i=0.3", "acompressor=", "equalizer=f=3000"):
        assert step in full
    bare = media.voice_filter(VoiceStyle(enabled=True, highpass_hz=0, denoise_db=0))
    assert bare == ""


def test_grade_filter_builds_only_the_steps_turned_on() -> None:
    from reelbox.contracts import GradeStyle

    assert media.grade_filter(None) == ""
    assert media.grade_filter(GradeStyle(enabled=True)) == ""  # all neutral
    assert media.grade_filter(GradeStyle(enabled=False, contrast=1.2)) == ""
    warm = media.grade_filter(GradeStyle(enabled=True, temperature=5600, vignette=0.5))
    assert warm == "colortemperature=temperature=5600:pl=1,vignette=angle=0.5"
    punchy = media.grade_filter(GradeStyle(enabled=True, contrast=1.1, sharpen=0.6))
    assert punchy.startswith("eq=contrast=1.1:") and punchy.endswith("unsharp=5:5:0.6:5:5:0")


def test_grade_uses_a_lut_when_its_file_exists(tmp_path: Path) -> None:
    from reelbox.contracts import GradeStyle

    cube = tmp_path / "C dir" / "look.cube"
    cube.parent.mkdir()
    cube.write_text("LUT_3D_SIZE 2\n" + "0 0 0\n" * 8, encoding="utf-8")
    base = GradeStyle(enabled=True, contrast=1.1, temperature=5600, vignette=0.5, grain=3)
    full = media.grade_filter(base.model_copy(update={"lut": str(cube)}))
    assert full.startswith(f"lut3d=file={media.filter_path(cube)}:interp=tetrahedral,")
    assert "eq=" not in full and "colortemperature" not in full
    assert full.endswith("vignette=angle=0.5,noise=c0s=3:c0f=t")
    half = media.grade_filter(base.model_copy(update={"lut": str(cube), "lut_strength": 0.6}))
    assert half.startswith("split[gr_a][gr_b];[gr_b]lut3d=") and "all_opacity=0.6" in half
    missing = media.grade_filter(base.model_copy(update={"lut": str(tmp_path / "gone.cube")}))
    assert missing.startswith("eq=contrast=1.1:") and "colortemperature" in missing
    if ":" in str(cube):  # Windows drive letter: the colon is escaped, the path quoted
        assert media.filter_path(cube).startswith("'") and "\\:" in media.filter_path(cube)


def test_voice_cleanup_runs_inside_the_loudness_pass(speech_clip: Path, tmp_path: Path) -> None:
    from reelbox.contracts import VoiceStyle

    cuts = [media.Cut(path=speech_clip, start=0.0, end=3.0)]
    voice = VoiceStyle(enabled=True, deess=0.3, compress_ratio=2.5, presence_db=2)
    stats = media.measure_cuts(cuts, tmp_path, 0.012, voice=voice)
    assert -40 < stats.integrated < 0


def test_encoder_choice_and_nvenc_arguments() -> None:
    from reelbox.config import load_style

    style = load_style()
    assert media.video_encoder("cpu") == "libx264"
    assert media.video_encoder("nvenc") == "h264_nvenc"
    assert media.video_encoder("auto") == ("h264_nvenc" if media.nvenc_works() else "libx264")
    nvenc = media._video_codec_args("h264_nvenc", style.render.preview, style.render)
    assert nvenc[:2] == ["-c:v", "h264_nvenc"] and "-cq" in nvenc and "-crf" not in nvenc
    x264 = media._video_codec_args("libx264", style.render.preview, style.render)
    assert x264[:2] == ["-c:v", "libx264"] and "-crf" in x264


def test_grab_frame_crops_and_grades_like_render(clips: dict[str, Path]) -> None:
    from reelbox.contracts import CropBox, GradeStyle

    full = media.grab_frame(clips["ok"], 1.0, 320, 180).astype(int)
    box = CropBox(x=100, y=40, width=40, height=60)
    part = media.grab_frame(clips["ok"], 1.0, 40, 60, crop=box).astype(int)
    assert abs(part - full[40:100, 100:140]).mean() < 4
    grey = media.grab_frame(clips["ok"], 1.0, 40, 60, crop=box,
                            grade=GradeStyle(enabled=True, saturation=0.0)).astype(int)
    assert abs(grey[..., 0] - grey[..., 2]).mean() < 4 < abs(part[..., 0] - part[..., 2]).mean()
