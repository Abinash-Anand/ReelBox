import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from conftest import FakeTranscriber
from reelbox import cli, evaluate
from reelbox.cli import main
from reelbox.contracts import EditPlan, EvalReport, JobFraming, JobStatus, PostKit, Word
from reelbox.llm import LLMError
from reelbox.store import list_jobs, load_job


@pytest.fixture(autouse=True)
def fake_whisper(monkeypatch: pytest.MonkeyPatch) -> FakeTranscriber:
    fake = FakeTranscriber()
    monkeypatch.setattr(cli, "make_transcriber", lambda style: fake)
    monkeypatch.setattr(cli, "make_face_detector", lambda style: None)
    monkeypatch.setattr(cli, "make_llm", lambda style: None)  # never call a real API
    monkeypatch.setattr(cli, "make_proofreader", lambda style: None)
    monkeypatch.setattr(cli, "make_director", lambda style: None)
    monkeypatch.setattr(cli, "make_vision", lambda style: None)
    monkeypatch.setattr(cli, "make_writer", lambda style: None)
    return fake


def _run(tmp_path: Path, *args: str) -> int:
    return main(["--jobs-dir", str(tmp_path / "jobs"), "--out-dir", str(tmp_path / "out"), *args])


def test_run_finishes_and_saves_job(
    clips: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path, "run", str(clips["ok"])) == 0
    [job] = list_jobs(tmp_path / "jobs")
    assert job.status is JobStatus.DONE
    assert job.media is not None and job.media.has_audio
    assert [s.name for s in job.stages] == cli.STAGE_NAMES == [
        "ingest", "transcribe", "plan", "frame", "render", "post"]
    folder = tmp_path / "jobs" / job.id
    for name in ["transcript.json", "edit_plan.json", "framing.json", "captions.ass"]:
        assert (folder / name).is_file(), name
    assert job.output is not None and job.output.kind == "final"
    assert job.output.path == str((tmp_path / "out" / "talk_v1.mp4").resolve())
    assert (job.output.width, job.output.height) == (1080, 1920)
    out = capsys.readouterr().out
    assert "Done:" in out and "Reel:" in out


def test_second_run_reports_duplicate_and_new_version_makes_v2(
    clips: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _run(tmp_path, "run", str(clips["ok"]))
    assert _run(tmp_path, "run", str(clips["ok"])) == 0
    assert "Already made" in capsys.readouterr().out
    assert len(list_jobs(tmp_path / "jobs")) == 1
    assert _run(tmp_path, "run", "--new-version", str(clips["ok"])) == 0
    assert [j.version for j in list_jobs(tmp_path / "jobs")] == [1, 2]


def test_unusable_clip_needs_attention_then_rerun_works(
    clips: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path, "run", str(clips["short"])) == 1
    [job] = list_jobs(tmp_path / "jobs")
    assert job.status is JobStatus.NEEDS_ATTENTION and "only 2.0 s long" in job.message
    out = capsys.readouterr().out
    assert "Needs attention" in out and f"reelbox rerun {job.id}" in out

    # Running the same file again resumes the unfinished job instead of making a new one.
    assert _run(tmp_path, "run", str(clips["short"])) == 1
    assert "Picking up unfinished job" in capsys.readouterr().out
    assert len(list_jobs(tmp_path / "jobs")) == 1


def test_clip_without_sound_is_kept_as_a_scene(
    clips: dict[str, Path], tmp_path: Path, fake_whisper: FakeTranscriber
) -> None:
    fake_whisper.words = []
    assert _run(tmp_path, "run", str(clips["silent"])) == 0
    [job] = list_jobs(tmp_path / "jobs")
    plan = _plan(tmp_path, job.id)
    assert [s.kind for s in plan.segments] == ["scene"] and plan.captions == []
    assert any("no sound" in w for w in job.warnings)
    assert job.output is not None and job.output.duration_s == pytest.approx(6.0, abs=0.1)


def test_rerun_from_stage_and_unknown_job(
    clips: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _run(tmp_path, "run", str(clips["ok"]))
    [job] = list_jobs(tmp_path / "jobs")
    assert _run(tmp_path, "rerun", job.id, "--from", "transcribe") == 0
    names = [s.name for s in load_job(tmp_path / "jobs", job.id).stages]
    assert names[6:] == ["transcribe", "plan", "frame", "render", "post"]
    assert _run(tmp_path, "rerun", "nope-v1") == 1
    assert "No job called nope-v1" in capsys.readouterr().err


def test_missing_file_fails_without_creating_a_job(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path, "run", str(tmp_path / "missing.mp4")) == 1
    assert "Can't find" in capsys.readouterr().err
    assert list_jobs(tmp_path / "jobs") == []


def test_status_lists_jobs(
    clips: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path, "status") == 0
    assert "No jobs yet" in capsys.readouterr().out
    _run(tmp_path, "run", str(clips["short"]))
    capsys.readouterr()
    assert _run(tmp_path, "status") == 0
    out = capsys.readouterr().out
    assert "needs_attention" in out and "only" in out


def test_no_speech_makes_a_picture_only_reel_without_asking_the_model(
    clips: dict[str, Path], tmp_path: Path, fake_whisper: FakeTranscriber,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_whisper.words = []
    llm = FakeLLM()  # any call fails: nothing may be sent
    monkeypatch.setattr(cli, "make_llm", lambda style: llm)
    assert _run(tmp_path, "run", str(clips["ok"])) == 0
    [job] = list_jobs(tmp_path / "jobs")
    assert job.status is JobStatus.DONE and llm.calls == 0
    assert any("No speech found" in w for w in job.warnings)
    plan = _plan(tmp_path, job.id)
    assert [s.kind for s in plan.segments] == ["scene"] and plan.source == "rules"


def test_language_warning_is_shown_once_after_rerun(
    clips: dict[str, Path], tmp_path: Path, fake_whisper: FakeTranscriber,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_whisper.language = "fr"
    assert _run(tmp_path, "run", str(clips["ok"])) == 0
    [job] = list_jobs(tmp_path / "jobs")
    def lang(warnings: list[str]) -> int:
        return sum("Detected language" in w for w in warnings)

    assert lang(job.warnings) == 1
    _run(tmp_path, "rerun", job.id, "--from", "transcribe")
    assert lang(load_job(tmp_path / "jobs", job.id).warnings) == 1
    assert "Warning: Detected language 'fr'" in capsys.readouterr().out


def test_bad_style_file_is_reported(
    clips: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "style.yaml"
    bad.write_text("transcription: {model: tiny}\n")
    assert main(["--jobs-dir", str(tmp_path / "jobs"), "--style", str(bad),
                 "run", str(clips["ok"])]) == 1
    assert "style guide style.yaml has a problem" in capsys.readouterr().err


def test_preview_then_run_renders_the_final_without_retranscribing(
    clips: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path, "run", "--preview", str(clips["ok"])) == 0
    [job] = list_jobs(tmp_path / "jobs")
    assert job.output is not None and job.output.kind == "preview"
    assert (job.output.width, job.output.height) == (540, 960)
    assert not (tmp_path / "out").exists()
    assert _run(tmp_path, "run", str(clips["ok"])) == 0
    job = load_job(tmp_path / "jobs", job.id)
    assert job.output is not None and job.output.kind == "final"
    assert [s.name for s in job.stages].count("transcribe") == 1
    assert "only a preview existed" in capsys.readouterr().out


def test_rerun_from_render_without_plan_explains_what_to_do(
    clips: dict[str, Path], tmp_path: Path
) -> None:
    _run(tmp_path, "run", str(clips["ok"]))
    [job] = list_jobs(tmp_path / "jobs")
    (tmp_path / "jobs" / job.id / "edit_plan.json").unlink()
    assert _run(tmp_path, "rerun", job.id, "--from", "render") == 1
    job = load_job(tmp_path / "jobs", job.id)
    assert "edit_plan.json is missing" in job.message and "--from plan" in job.message


THREE_SENTENCES = [
    Word(text=t, start=s, end=s + 0.3, probability=0.9)
    for t, s in [("We", 0.3), ("start.", 0.7), ("Then", 1.8), ("more.", 2.2),
                 ("Big", 3.3), ("news!", 3.7)]
]


class FakeLLM:
    def __init__(self, *answers: dict[str, object] | Exception) -> None:
        self.answers = list(answers)
        self.calls = 0
        self.users: list[str] = []

    def chat_json(self, system: str, user: str, model: str | None = None,
                  attachments: object = ()) -> dict[str, object]:
        self.calls += 1
        self.users.append(user)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _plan(tmp_path: Path, job_id: str) -> EditPlan:
    text = (tmp_path / "jobs" / job_id / "edit_plan.json").read_text()
    return EditPlan.model_validate_json(text)


def test_llm_hook_goes_first_and_its_answer_is_reused(
    clips: dict[str, Path], tmp_path: Path, fake_whisper: FakeTranscriber,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_whisper.words = THREE_SENTENCES
    llm = FakeLLM({"hook": [2], "keep": [0], "reason": "news first"},
                  {"hook": [1], "keep": [], "reason": "again"})
    writer = FakeLLM({"caption": "News first.", "hashtags": ["news", "#Reels", "bad tag"]},
                     {"caption": "Again.", "hashtags": []})
    monkeypatch.setattr(cli, "make_llm", lambda style: llm)
    monkeypatch.setattr(cli, "make_writer", lambda style: writer)
    assert _run(tmp_path, "run", str(clips["ok"])) == 0
    [job] = list_jobs(tmp_path / "jobs")
    plan = _plan(tmp_path, job.id)
    assert plan.source == "llm" and plan.hook is not None and plan.hook.start > 3.0
    assert plan.segments[0].start == plan.hook.start
    assert plan.cues is not None and any(c.kind == "zoom_punch" for c in plan.cues)
    ass = (tmp_path / "jobs" / job.id / "captions.ass").read_text(encoding="utf-8")
    pops = [c.text for c in plan.cues if c.kind == "keyword_pop"]
    assert all(p in ass for p in pops)
    assert (tmp_path / "jobs" / job.id / "llm_pick.json").is_file()
    assert job.warnings == []
    kit = PostKit.model_validate_json((tmp_path / "jobs" / job.id / "post.json").read_text())
    assert kit.source == "llm" and kit.hashtags == ["#news", "#Reels"]
    assert Path(kit.text_path).read_text().startswith("News first.")
    assert Path(kit.cover_path).is_file()

    assert _run(tmp_path, "rerun", job.id, "--from", "plan") == 0
    assert llm.calls == 1 and writer.calls == 1  # cached answers reused
    assert _run(tmp_path, "rerun", job.id, "--from", "plan", "--refresh-llm") == 0
    assert llm.calls == 2
    assert _plan(tmp_path, job.id).hook.start < 3.0  # type: ignore[union-attr]


def test_brief_goes_to_the_model_and_a_new_brief_asks_again(
    clips: dict[str, Path], tmp_path: Path, fake_whisper: FakeTranscriber,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_whisper.words = THREE_SENTENCES
    llm = FakeLLM({"hook": [2], "keep": [0], "reason": "a"},
                  {"hook": [1], "keep": [], "reason": "b"})
    monkeypatch.setattr(cli, "make_llm", lambda style: llm)
    assert _run(tmp_path, "run", str(clips["ok"]), "--brief", "  the  demo, inspiring ") == 0
    [job] = list_jobs(tmp_path / "jobs")
    assert job.brief == "the demo, inspiring"
    assert "Creator's brief: the demo, inspiring" in llm.users[0]
    assert _run(tmp_path, "rerun", job.id, "--from", "plan") == 0
    assert llm.calls == 1  # same brief: the saved answer is reused
    assert _run(tmp_path, "rerun", job.id, "--from", "plan", "--brief", "calm") == 0
    assert llm.calls == 2 and "Creator's brief: calm" in llm.users[1]
    assert load_job(tmp_path / "jobs", job.id).brief == "calm"


def test_length_limits_the_reel_and_is_kept_on_rerun(
    clips: dict[str, Path], tmp_path: Path, fake_whisper: FakeTranscriber,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_whisper.words = [  # 8 short sentences inside the 6 s clip
        Word(text=t, start=0.2 + 0.7 * i + 0.3 * k, end=0.45 + 0.7 * i + 0.3 * k, probability=0.9)
        for i in range(8) for k, t in enumerate(("Point", "made."))
    ]
    assert _run(tmp_path, "run", str(clips["ok"])) == 0
    [job] = list_jobs(tmp_path / "jobs")
    full = sum(s.duration for s in _plan(tmp_path, job.id).segments)
    assert _run(tmp_path, "rerun", job.id, "--from", "plan", "--length", "5") == 0
    short = sum(s.duration for s in _plan(tmp_path, job.id).segments)
    assert short <= 5.0 + 1e-6 < full
    assert load_job(tmp_path / "jobs", job.id).length_s == 5
    assert _run(tmp_path, "rerun", job.id, "--from", "render") == 0  # kept
    assert sum(s.duration for s in _plan(tmp_path, job.id).segments) == short
    assert _run(tmp_path, "rerun", job.id, "--from", "frame", "--length", "6") == 0
    assert "--from plan" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        _run(tmp_path, "run", str(clips["ok"]), "--length", "2")


def test_llm_failure_falls_back_to_rules_with_a_warning(
    clips: dict[str, Path], tmp_path: Path, fake_whisper: FakeTranscriber,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    fake_whisper.words = THREE_SENTENCES
    llm = FakeLLM(LLMError("The model API did not answer after 4 tries (HTTP 503)."))
    monkeypatch.setattr(cli, "make_llm", lambda style: llm)
    assert _run(tmp_path, "run", str(clips["ok"])) == 0
    [job] = list_jobs(tmp_path / "jobs")
    assert job.status is JobStatus.DONE
    assert _plan(tmp_path, job.id).source == "rules"
    assert any("HTTP 503" in w and "without a hook" in w for w in job.warnings)
    assert not (tmp_path / "jobs" / job.id / "llm_pick.json").exists()
    assert "without a hook" in capsys.readouterr().out


def test_bad_pick_and_missing_key_fall_back(
    clips: dict[str, Path], tmp_path: Path, fake_whisper: FakeTranscriber,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_whisper.words = THREE_SENTENCES
    monkeypatch.setattr(cli, "make_llm", lambda style: FakeLLM({"hook": [7]}))
    assert _run(tmp_path, "run", str(clips["ok"])) == 0
    [job] = list_jobs(tmp_path / "jobs")
    assert any("sentence 7" in w for w in job.warnings)
    monkeypatch.setattr(cli, "make_llm", lambda style: None)
    assert _run(tmp_path, "rerun", job.id, "--from", "plan") == 0
    job = load_job(tmp_path / "jobs", job.id)
    assert any("GWDG_API_KEY is not set" in w for w in job.warnings)


PAUSED = [Word(text="Hello", start=0.5, end=0.9, probability=0.9),
          Word(text="world", start=1.9, end=2.3, probability=0.9)]


def test_mood_is_used_kept_on_rerun_and_switchable(
    clips: dict[str, Path], tmp_path: Path, fake_whisper: FakeTranscriber,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_whisper.words = PAUSED
    assert _run(tmp_path, "--mood", "crisp", "run", str(clips["ok"])) == 0
    [job] = list_jobs(tmp_path / "jobs")
    assert job.mood == "crisp"
    crisp = _plan(tmp_path, job.id).duration

    assert _run(tmp_path, "rerun", job.id, "--from", "plan") == 0  # keeps crisp
    assert load_job(tmp_path / "jobs", job.id).mood == "crisp"
    assert _plan(tmp_path, job.id).duration == pytest.approx(crisp)

    assert _run(tmp_path, "--mood", "calm", "rerun", job.id, "--from", "plan") == 0
    assert load_job(tmp_path / "jobs", job.id).mood == "calm"
    assert _plan(tmp_path, job.id).duration > crisp + 0.3  # longer pause kept
    _run(tmp_path, "status")
    out = capsys.readouterr().out
    assert "Switching" in out and "[calm]" in out

    assert _run(tmp_path, "--mood", "crisp", "run", str(clips["ok"])) == 0
    assert "--mood crisp run --new-version" in capsys.readouterr().out


def test_style_overrides_are_kept_by_the_job_and_added_to_on_rerun(
    clips: dict[str, Path], tmp_path: Path, fake_whisper: FakeTranscriber,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_whisper.words = PAUSED
    patch = tmp_path / "patch.yaml"
    patch.write_text("pacing:\n  max_pause_ms: 200\ngraphics:\n  title_font_size: 80\n")
    assert _run(tmp_path, "--job-config", str(patch), "--override", "pacing.max_pause_ms=150",
                "run", str(clips["ok"])) == 0
    [job] = list_jobs(tmp_path / "jobs")
    assert job.style_patch == {"pacing": {"max_pause_ms": 150},
                               "graphics": {"title_font_size": 80}}
    tight = _plan(tmp_path, job.id).duration
    assert _run(tmp_path, "--override", "pacing.max_pause_ms=2000",
                "rerun", job.id, "--from", "plan") == 0
    kept = load_job(tmp_path / "jobs", job.id).style_patch
    assert kept == {"pacing": {"max_pause_ms": 2000}, "graphics": {"title_font_size": 80}}
    assert _plan(tmp_path, job.id).duration > tight + 0.3  # the long pause is kept now
    assert "Style overrides for" in capsys.readouterr().out


def test_bad_override_stops_before_any_job(
    clips: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path, "--override", "pacing.max_pase_ms=1", "run", str(clips["ok"])) == 1
    assert "pacing.max_pase_ms" in capsys.readouterr().err
    assert _run(tmp_path, "--override", "pacing.max_pause_ms=-5", "run", str(clips["ok"])) == 1
    assert _run(tmp_path, "--override", "nonsense", "run", str(clips["ok"])) == 1
    assert list_jobs(tmp_path / "jobs") == []


def test_unknown_mood_stops_before_any_job(
    clips: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path, "--mood", "loud", "run", str(clips["ok"])) == 1
    err = capsys.readouterr().err
    assert "no mood called 'loud'" in err and "calm, crisp" in err
    assert list_jobs(tmp_path / "jobs") == []


class FakeTime:
    """Clock and sleep for `watch`: sleeping moves the clock; `on_sleep` acts between polls."""

    def __init__(self, on_sleep: list[Callable[[], None] | None] | None = None) -> None:
        self.now = 0.0
        self.sleeps = 0
        self.on_sleep = on_sleep or []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps += 1
        if self.sleeps > 50:
            raise AssertionError("watch never stopped")
        self.now += seconds
        if self.on_sleep:
            action = self.on_sleep.pop(0)
            if action is not None:
                action()


@pytest.fixture
def fake_time(monkeypatch: pytest.MonkeyPatch) -> FakeTime:
    fake = FakeTime()
    monkeypatch.setattr(cli, "_clock", fake.clock)
    monkeypatch.setattr(cli, "_sleep", fake.sleep)
    return fake


def test_watch_once_makes_reels_and_reports_failures(
    clips: dict[str, Path], tmp_path: Path, fake_time: FakeTime,
    capsys: pytest.CaptureFixture[str],
) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    for name in ["ok", "short", "not_video"]:
        shutil.copy(clips[name], inbox / clips[name].name)
    (inbox / "readme.txt").write_text("not a recording")
    assert _run(tmp_path, "watch", str(inbox), "--once") == 1
    jobs = {j.source_name: j for j in list_jobs(tmp_path / "jobs")}
    assert set(jobs) == {"talk", "short", "notes"}
    assert jobs["talk"].status is JobStatus.DONE
    assert (tmp_path / "out" / "talk_v1.mp4").is_file()
    assert jobs["short"].status is JobStatus.NEEDS_ATTENTION
    assert jobs["notes"].status is JobStatus.NEEDS_ATTENTION
    out = capsys.readouterr().out
    assert "Finished: 1 ok, 2 need attention." in out
    assert fake_time.now >= 5  # waited for the files to settle (watch.settle_s)
    # The finished recording moved to done/ and its job followed; failed ones stayed.
    assert sorted(p.name for p in inbox.iterdir()) == [
        "done", "notes.mp4", "readme.txt", "short.mp4"]
    assert jobs["talk"].source_path == str((inbox / "done" / "talk.mp4").resolve())
    assert "Moved to done/talk.mp4" in out

    # A second session skips what is made; a re-dropped copy also goes to done/.
    (inbox / "short.mp4").unlink()
    (inbox / "notes.mp4").unlink()
    shutil.copy(clips["ok"], inbox / "talk.mp4")
    assert _run(tmp_path, "watch", str(inbox), "--once") == 0
    out = capsys.readouterr().out
    assert "Already made: talk" in out and "--new-version" not in out
    assert len(list_jobs(tmp_path / "jobs")) == 3
    assert sorted(p.name for p in (inbox / "done").iterdir()) == ["talk-2.mp4", "talk.mp4"]
    # The job keeps pointing at the first copy, so a rerun still finds it.
    assert _run(tmp_path, "rerun", jobs["talk"].id, "--from", "render", "--preview") == 0


def test_watch_picks_up_a_new_recording_and_stops_on_ctrl_c(
    clips: dict[str, Path], tmp_path: Path, fake_time: FakeTime,
    capsys: pytest.CaptureFixture[str],
) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()

    def drop() -> None:
        shutil.copy(clips["ok"], inbox / "talk.mp4")

    def stop() -> None:
        raise KeyboardInterrupt

    fake_time.on_sleep = [drop, None, None, None, None, stop]
    assert _run(tmp_path, "--mood", "calm", "watch", str(inbox)) == 0
    [job] = list_jobs(tmp_path / "jobs")
    assert job.status is JobStatus.DONE and job.mood == "calm"
    out = capsys.readouterr().out
    assert "Watching" in out and out.count("New job") == 1 and "Stopped watching." in out


def test_watch_can_leave_recordings_in_place(
    clips: dict[str, Path], tmp_path: Path, fake_time: FakeTime
) -> None:
    style = tmp_path / "style.yaml"
    text = (Path(cli.__file__).parents[2] / "config" / "style.yaml").read_text()
    style.write_text(text.replace("done_folder: done", 'done_folder: ""'))
    (tmp_path / "fonts").symlink_to(Path(cli.__file__).parents[2] / "config" / "fonts")
    (tmp_path / "models").symlink_to(Path(cli.__file__).parents[2] / "config" / "models")
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    shutil.copy(clips["ok"], inbox / "talk.mp4")
    assert _run(tmp_path, "--style", str(style), "watch", str(inbox), "--once", "--preview") == 0
    assert [p.name for p in inbox.iterdir()] == ["talk.mp4"]


def test_watch_needs_a_folder(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _run(tmp_path, "watch", str(tmp_path / "missing")) == 1
    assert "isn't a folder" in capsys.readouterr().err


def test_eval_against_marks_better_and_worse(
    clips: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _run(tmp_path, "run", str(clips["ok"])) == 0
    [job] = list_jobs(tmp_path / "jobs")
    assert _run(tmp_path, "eval", job.id, "--label", "base") == 0
    assert (tmp_path / "jobs" / job.id / "evals" / "base.json").is_file()
    assert (tmp_path / "jobs" / job.id / "evals" / "base.png").is_file()
    base = EvalReport.model_validate_json(
        (tmp_path / "jobs" / job.id / "evals" / "base.json").read_text())
    worse = dict(base.metrics, longest_pause_ms=base.metrics["longest_pause_ms"] + 200,
                 true_peak_db=base.metrics["true_peak_db"] - 1)
    changed = base.model_copy(update={"metrics": worse, "label": "next"})
    monkeypatch.setattr(evaluate, "evaluate", lambda *a: changed)
    capsys.readouterr()
    assert _run(tmp_path, "eval", job.id, "--label", "next", "--against", "base",
                "--no-sheet") == 0
    lines = {line.split()[0]: line for line in capsys.readouterr().out.splitlines()[1:]
             if line.strip() and not line.startswith("  Saved")}
    assert lines["longest_pause_ms"].endswith("WORSE")
    assert lines["true_peak_db"].endswith("better")
    assert lines["length_s"].endswith("same")


def test_eval_explains_unfinished_jobs_and_bad_arguments(
    clips: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path, "eval") == 2
    assert _run(tmp_path, "eval", "nope") == 1
    assert "No job called nope" in capsys.readouterr().err
    _run(tmp_path, "run", str(clips["short"]))
    [job] = list_jobs(tmp_path / "jobs")
    assert _run(tmp_path, "eval", job.id) == 1
    assert "--from" in capsys.readouterr().err


def _answers(monkeypatch: pytest.MonkeyPatch, *replies: str) -> list[str]:
    """Pretend someone is at a terminal and types these replies, in order."""
    asked: list[str] = []
    queue = list(replies)

    def fake_input(prompt: str) -> str:
        asked.append(prompt)
        if not queue:
            raise AssertionError("asked more questions than expected")
        reply = queue.pop(0)
        if reply == "^C":
            raise KeyboardInterrupt
        return reply

    monkeypatch.setattr(cli, "_is_terminal", lambda: True)
    monkeypatch.setattr("builtins.input", fake_input)
    return asked


def test_terminal_run_asks_for_the_format_once(
    clips: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    asked = _answers(monkeypatch, "x", "", "3")  # bad answer, then default size, then source fps
    assert _run(tmp_path, "run", str(clips["ok"])) == 0
    assert len(asked) == 3
    assert "Please type a number" in capsys.readouterr().out
    [job] = list_jobs(tmp_path / "jobs")
    assert job.output_format is not None
    assert (job.output_format.resolution, job.output_format.fps) == ("1080p", 30)
    assert _run(tmp_path, "rerun", job.id, "--from", "render") == 0  # rerun never asks
    assert len(asked) == 3


def test_ctrl_c_at_the_question_cancels_before_any_work(
    clips: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answers(monkeypatch, "^C")
    assert _run(tmp_path, "run", str(clips["ok"])) == 130
    assert list_jobs(tmp_path / "jobs") == []  # nothing saved, nothing to clean up


def test_flags_watch_and_pipes_never_ask(
    clips: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    fake_time: "FakeTime",
) -> None:
    asked = _answers(monkeypatch)  # any question fails the test
    assert _run(tmp_path, "run", str(clips["ok"]), "--resolution", "1080p", "--fps", "30") == 0
    assert _run(tmp_path, "run", "--preview", str(clips["other"])) == 0
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    shutil.copy(clips["ok"], inbox / "again.mp4")
    assert _run(tmp_path, "watch", str(inbox), "--once") == 0
    monkeypatch.setattr(cli, "_is_terminal", lambda: False)
    shutil.copy(clips["ok"], tmp_path / "third.mp4")
    assert _run(tmp_path, "run", "--new-version", str(tmp_path / "third.mp4")) == 0
    assert asked == []


def test_rerun_keeps_the_format_unless_a_flag_changes_it(
    clips: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path, "run", str(clips["ok"]), "--fps", "60") == 0
    [job] = list_jobs(tmp_path / "jobs")
    assert job.output is not None and job.output.fps == pytest.approx(60)
    assert any("repeats frames" in w for w in job.warnings)
    assert _run(tmp_path, "rerun", job.id, "--from", "render") == 0
    job = load_job(tmp_path / "jobs", job.id)
    assert job.output is not None and job.output.fps == pytest.approx(60)
    assert _run(tmp_path, "rerun", job.id, "--from", "render", "--fps", "30") == 0
    job = load_job(tmp_path / "jobs", job.id)
    assert job.output is not None and job.output.fps == pytest.approx(30)
    assert job.output_format is not None and job.output_format.fps == 30
    assert not any("repeats frames" in w for w in job.warnings)
    assert _run(tmp_path, "rerun", job.id, "--resolution", "8k") == 1
    assert "no output size called '8k'" in capsys.readouterr().err


def test_three_clips_make_one_reel_of_the_planned_length(
    clips: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path, "run", str(clips["ok"]), str(clips["other"]), str(clips["silent"])) == 0
    [job] = list_jobs(tmp_path / "jobs")
    assert job.source_name == "talk+2" and [c.name for c in job.sources] == [
        "talk", "other", "silent"]
    plan = _plan(tmp_path, job.id)
    kinds = [s.kind for s in plan.segments]
    assert kinds[0] == "speech" and kinds[-2:] == ["scene", "scene"]  # "Hello" is in clip 1
    assert job.output is not None
    planned = sum(s.duration for s in plan.segments)
    assert job.output.duration_s == pytest.approx(planned, abs=0.1)
    assert "Already made" not in capsys.readouterr().out
    assert _run(tmp_path, "run", str(clips["ok"]), str(clips["other"]), str(clips["silent"])) == 0
    assert "Already made: talk+2" in capsys.readouterr().out
    assert _run(tmp_path, "rerun", job.id, "--from", "frame") == 0


def test_story_arc_orders_the_clips_and_is_cached(
    clips: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm = FakeLLM({"hook": [2], "build": [0], "payoff": [1], "reason": "trees first"},
                  {"pops": [], "cards": []},  # on-screen words: none
                  {"hook": [5], "build": [], "payoff": []}, {"pops": [], "cards": []})
    monkeypatch.setattr(cli, "make_director", lambda style: llm)
    videos = [str(clips["ok"]), str(clips["other"]), str(clips["silent"])]
    assert _run(tmp_path, "run", *videos, "--brief", "start with the trees") == 0
    [job] = list_jobs(tmp_path / "jobs")
    assert llm.calls == 2 and "Creator's brief: start with the trees" in llm.users[0]
    assert "[2] clip 3" in llm.users[0]
    plan = _plan(tmp_path, job.id)
    assert plan.segments[0].kind == "scene" and plan.segments[0].beat == "hook"
    assert plan.segments[0].start >= 12.0 - 1e-6  # from the silent third clip
    assert plan.segments[-1].beat == "payoff"
    assert job.status is JobStatus.DONE and not any("story" in w for w in job.warnings)
    assert _run(tmp_path, "rerun", job.id, "--from", "plan") == 0
    assert llm.calls == 2  # cached
    assert _run(tmp_path, "rerun", job.id, "--from", "plan", "--refresh-llm") == 0
    job = load_job(tmp_path / "jobs", job.id)
    assert any("story order didn't fit" in w for w in job.warnings)
    assert [s.beat for s in _plan(tmp_path, job.id).segments][0] == "hook"


def test_watch_makes_one_reel_from_a_subfolder_and_moves_it_to_done(
    clips: dict[str, Path], tmp_path: Path, fake_time: "FakeTime",
) -> None:
    inbox = tmp_path / "inbox"
    walk = inbox / "winter-walk"
    walk.mkdir(parents=True)
    shutil.copy(clips["ok"], walk / "1-start.mp4")
    shutil.copy(clips["silent"], walk / "2-trees.mp4")
    assert _run(tmp_path, "watch", str(inbox), "--once") == 0
    [job] = list_jobs(tmp_path / "jobs")
    assert job.source_name == "winter-walk" and len(job.sources) == 2
    assert (tmp_path / "out" / "winter-walk_v1.mp4").is_file()
    assert sorted(p.name for p in inbox.iterdir()) == ["done"]
    assert [c.path for c in job.sources] == [
        str((inbox / "done" / "winter-walk" / name).resolve())
        for name in ["1-start.mp4", "2-trees.mp4"]]
    assert _run(tmp_path, "rerun", job.id, "--from", "render") == 0  # clips still found


def test_serene_reel_has_crossfades_drift_and_a_title_and_passes_eval(
    clips: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path, "--mood", "serene", "run", str(clips["ok"]), str(clips["other"]),
                str(clips["silent"]), "--title", "  A  winter walk ") == 0
    [job] = list_jobs(tmp_path / "jobs")
    assert job.mood == "serene" and job.title == "A winter walk"
    plan = _plan(tmp_path, job.id)
    assert plan.transitions and all(t.kind == "crossfade" for t in plan.transitions)
    assert job.output is not None
    planned = sum(s.duration for s in plan.segments)
    assert job.output.duration_s < planned - 0.3  # the crossfades overlap
    framing = JobFraming.model_validate_json(
        (tmp_path / "jobs" / job.id / "framing.json").read_text(encoding="utf-8"))
    assert all(c.drifts for c in framing.clips if c.method == "center")
    ass = (tmp_path / "jobs" / job.id / "captions.ass").read_text(encoding="utf-8")
    assert "A winter walk" in ass and "\\fad(" in ass
    capsys.readouterr()
    assert _run(tmp_path, "eval", job.id, "--label", "serene", "--no-sheet") == 0
    report = EvalReport.model_validate_json(
        (tmp_path / "jobs" / job.id / "evals" / "serene.json").read_text())
    assert all(report.hard.values()), report.hard
    assert report.hard["length_matches_plan"] and report.hard["graphics_in_safe_zone"]
    # a rerun can drop the title
    assert _run(tmp_path, "rerun", job.id, "--from", "render", "--title", "") == 0
    assert load_job(tmp_path / "jobs", job.id).title is None


def test_verdict_is_saved_and_tallied(
    clips: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path, "run", str(clips["ok"])) == 0
    [job] = list_jobs(tmp_path / "jobs")
    kit = PostKit.model_validate_json((tmp_path / "jobs" / job.id / "post.json").read_text())
    assert kit.source == "rules" and Path(kit.cover_path).is_file()
    assert _run(tmp_path, "verdict", job.id, "mine", "--note", "  captions  too late ") == 0
    assert _run(tmp_path, "verdict", job.id, "reelbox") == 0
    said = cli.load_verdicts(tmp_path / "jobs", job.id).verdicts
    assert [v.winner for v in said] == ["mine", "reelbox"]
    assert said[0].note == "captions too late" and said[0].style_digest
    assert "ReelBox 1, yours 1, tie 0" in capsys.readouterr().out
    assert _run(tmp_path, "verdict", "nope-v1", "tie") == 1
    with pytest.raises(SystemExit):
        _run(tmp_path, "verdict", job.id, "maybe")


def test_preview_gets_no_post_kit(clips: dict[str, Path], tmp_path: Path) -> None:
    assert _run(tmp_path, "run", str(clips["ok"]), "--preview") == 0
    [job] = list_jobs(tmp_path / "jobs")
    assert not (tmp_path / "jobs" / job.id / "post.json").exists()
