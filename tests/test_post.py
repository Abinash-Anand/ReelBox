from collections.abc import Sequence
from pathlib import Path

from PIL import Image

from reelbox.config import load_style
from reelbox.contracts import EditPlan, PostKit, Segment, Transcript, Word
from reelbox.llm import Attachment, LLMError
from reelbox.stages.post import clean_hashtags, cover_times, make_post, write_text

STYLE = load_style()
BOUNDS = [(0.0, 10.0)]


class Fake:
    """Answers chat_json from a queue and keeps what it was sent."""

    def __init__(self, *answers: dict[str, object] | Exception) -> None:
        self.answers = list(answers)
        self.users: list[str] = []
        self.images = 0

    def chat_json(self, system: str, user: str, model: str | None = None,
                  attachments: Sequence[Attachment] = ()) -> dict[str, object]:
        self.users.append(user)
        self.images += len(attachments)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _talk() -> tuple[Transcript, EditPlan]:
    spec = [("Snow", 0.2, 0.5), ("fell.", 0.6, 1.0), ("Then", 3.6, 3.8), ("home.", 3.9, 4.3)]
    words = [Word(text=t, start=s, end=e, probability=0.9) for t, s, e in spec]
    t = Transcript(language="en", language_probability=0.9, backend="fake", model="m",
                   duration_s=10.0, words=words)
    return t, EditPlan(segments=[Segment(start=0.0, end=1.2), Segment(start=3.4, end=4.6)],
                         captions=[])


def test_hashtags_are_cleaned_capped_and_unique() -> None:
    tags = ["winter", "#Stuttgart", "#stuttgart", "two words", "#ok_1", 5, "#", "#a-b"]
    assert clean_hashtags(tags, 8) == ["#winter", "#Stuttgart", "#ok_1"]
    assert clean_hashtags(tags, 2) == ["#winter", "#Stuttgart"]
    assert clean_hashtags("not a list", 8) == []


def test_cover_times_start_with_the_title_hold_and_stay_in_the_reel() -> None:
    _, plan = _talk()
    plain = cover_times(plan, BOUNDS, 30.0, None, STYLE)
    assert len(plain) == 2 and all(0 < t < plan.duration for t in plain)
    titled = cover_times(plan, BOUNDS, 30.0, "Winter", STYLE)
    gfx = STYLE.graphics
    assert titled[0] == (gfx.title_in_ms + gfx.title_hold_ms / 2) / 1000
    assert titled[1:] == plain


def test_cover_candidates_are_capped() -> None:
    plan = EditPlan(segments=[Segment(start=k, end=k + 0.8) for k in range(10)], captions=[])
    small = STYLE.model_copy(deep=True)
    small.post.cover_candidates = 3
    times = cover_times(plan, BOUNDS, 30.0, None, small)
    assert len(times) == 3 and times == sorted(times)


def test_post_text_without_a_key_is_the_title_or_first_sentence(tmp_path: Path) -> None:
    t, plan = _talk()
    caption, tags, source, warnings = write_text(tmp_path, t, plan, None, None, None,
                                                 STYLE, None, False)
    assert (caption, tags, source) == ("Snow fell.", [], "rules")
    assert "GWDG_API_KEY is not set" in warnings[0]
    titled = write_text(tmp_path, t, plan, None, "Winter", None, STYLE, None, False)
    assert titled[0] == "Winter"


def test_post_text_from_the_model_is_trimmed_and_cached(tmp_path: Path) -> None:
    t, plan = _talk()
    long = "Snow fell on the river " * 40
    fake = Fake({"caption": long, "hashtags": ["snow", "#Winter"]})
    caption, tags, source, warnings = write_text(tmp_path, t, plan, None, None, "cosy",
                                                 STYLE, fake, False)
    assert source == "llm" and warnings == [] and tags == ["#snow", "#Winter"]
    assert len(caption) <= STYLE.post.max_caption_chars and not caption.endswith(" ")
    assert "Snow fell." in fake.users[0] and "cosy" in fake.users[0]
    again = write_text(tmp_path, t, plan, None, None, "cosy", STYLE, Fake(), False)
    assert again[0] == caption  # cached: the empty Fake was not asked


def test_post_text_falls_back_when_the_model_fails(tmp_path: Path) -> None:
    t, plan = _talk()
    caption, tags, source, warnings = write_text(
        tmp_path, t, plan, None, None, None, STYLE, Fake(LLMError("down.")), False)
    assert (caption, tags, source) == ("Snow fell.", [], "rules")
    assert "failed: down." in warnings[0]
    empty = write_text(tmp_path, t, plan, None, None, None, STYLE,
                       Fake({"caption": " "}), True)
    assert empty[2] == "rules" and "empty" in empty[3][0]


def test_make_post_writes_the_cover_and_text_next_to_the_reel(
    clips: dict[str, Path], tmp_path: Path
) -> None:
    t, plan = _talk()
    reel = tmp_path / "out" / "talk_v1.mp4"
    reel.parent.mkdir()
    reel.write_bytes(clips["ok"].read_bytes())
    vision = Fake({"best": 1})
    writer = Fake({"caption": "Snow fell. \nThen home.", "hashtags": ["snow"]})
    result = make_post(tmp_path, reel, plan, t, None, BOUNDS, 30.0, STYLE, None, None,
                       vision, writer)
    kit = result.kit
    assert result.warnings == [] and vision.images == 2
    assert kit.cover_time_s == cover_times(plan, BOUNDS, 30.0, None, STYLE)[1]
    with Image.open(kit.cover_path) as cover:
        assert cover.format == "JPEG"
    assert Path(kit.text_path).read_text() == "Snow fell.\nThen home.\n\n#snow\n"
    saved = PostKit.model_validate_json((tmp_path / "post.json").read_text())
    assert saved == kit


def test_a_bad_cover_answer_keeps_the_fallback(clips: dict[str, Path], tmp_path: Path) -> None:
    t, plan = _talk()
    reel = tmp_path / "talk_v1.mp4"
    reel.write_bytes(clips["ok"].read_bytes())
    answers: list[dict[str, object] | Exception] = [{"best": 7}, {"best": True},
                                                    LLMError("busy.")]
    for answer in answers:
        result = make_post(tmp_path, reel, plan, t, None, BOUNDS, 30.0, STYLE, None, None,
                           Fake(answer), None, refresh=True)
        assert result.kit.cover_time_s == cover_times(plan, BOUNDS, 30.0, None, STYLE)[0]
