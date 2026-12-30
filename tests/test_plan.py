from pathlib import Path

import pytest

from reelbox.config import load_style
from reelbox.contracts import EditPlan, Segment, StageError, StoryPick, Transcript, Word
from reelbox.stages.plan import (
    PickError,
    PlanResult,
    ends_sentence,
    find_fillers,
    find_scenes,
    plan_edit,
    plan_story,
    speech_pacing,
    split_sentences,
    story_prompt,
    with_scenes,
    wrap,
)
from reelbox.timeline import output_duration, to_output

STYLE = load_style(Path("config/style.yaml"))
PACING, CAPTIONS = STYLE.pacing, STYLE.captions
ONE = PACING.model_copy(update={"scene_windows": 1})  # one scene per clip


def make(
    spec: list[tuple[str, float, float]], language: str = "en", duration: float = 0
) -> Transcript:
    words = [Word(text=t, start=s, end=e, probability=0.9) for t, s, e in spec]
    return Transcript(
        language=language, language_probability=0.9, backend="fake", model="m",
        duration_s=duration or (spec[-1][2] + 1.0), words=words,
    )


def assert_cuts_between_words(t: Transcript, plan) -> None:  # type: ignore[no-untyped-def]
    for a, b in zip(plan.segments, plan.segments[1:], strict=False):
        assert a.end <= b.start
        for w in t.words:  # no cut point lies strictly inside any word
            assert not (w.start < a.end < w.end), (w, a.end)
            assert not (w.start < b.start < w.end), (w, b.start)


def test_long_pause_is_shortened_and_short_pause_kept() -> None:
    t = make([("Hello", 0.5, 0.9), ("there", 1.0, 1.4), ("friend", 4.0, 4.5)])
    plan = plan_edit(t, PACING, CAPTIONS).plan
    assert len(plan.segments) == 2  # one cut, in the 2.6 s gap
    assert_cuts_between_words(t, plan)
    kept_gap = (plan.segments[0].end - 1.4) + (4.0 - plan.segments[1].start)
    assert kept_gap == pytest.approx(PACING.max_pause_ms / 1000)
    # the 0.1 s pause between "Hello" and "there" is untouched
    assert plan.segments[0].start <= 0.5 and plan.segments[0].end >= 1.4


def test_lead_in_and_tail() -> None:
    t = make([("Hi.", 2.0, 2.4)], duration=10)
    [seg] = plan_edit(t, PACING, CAPTIONS).plan.segments
    assert seg.start == pytest.approx(2.0 - PACING.lead_in_ms / 1000)
    assert seg.end == pytest.approx(2.4 + PACING.tail_ms / 1000)


def test_sentence_end_keeps_a_longer_pause() -> None:
    t = make([("Done.", 0.0, 0.4), ("Next", 3.0, 3.3)])
    plan = plan_edit(t, PACING, CAPTIONS).plan
    kept_gap = (plan.segments[0].end - 0.4) + (3.0 - plan.segments[1].start)
    assert kept_gap == pytest.approx(PACING.sentence_pause_ms / 1000)


def test_fillers_are_cut_out_between_words() -> None:
    t = make([("So", 0.0, 0.3), ("um,", 0.35, 0.7), ("this", 0.75, 1.0), ("works.", 1.0, 1.4)])
    result = plan_edit(t, PACING, CAPTIONS)
    assert result.plan.dropped_words == [1]
    assert_cuts_between_words(t, result.plan)
    # the filler's time is not inside any kept segment
    assert all(not (s.start < 0.5 < s.end) for s in result.plan.segments)
    assert [i for c in result.plan.captions for i in c.word_indices] == [0, 2, 3]


def test_german_fillers_and_unknown_language() -> None:
    de = make([("Also", 0, 0.3), ("ähm", 0.4, 0.8), ("los.", 0.9, 1.2)], language="de")
    assert find_fillers(de, PACING) == [1]
    fr = make([("Bon", 0, 0.3), ("äh", 0.4, 0.8)], language="fr")
    assert find_fillers(fr, PACING) == [1]


def test_only_fillers_is_an_error() -> None:
    with pytest.raises(StageError, match="only has filler"):
        plan_edit(make([("um", 0, 0.3), ("uh", 0.5, 0.8)]), PACING, CAPTIONS)


def test_long_recording_is_cut_at_a_sentence_end() -> None:
    spec, t0 = [], 0.0
    for n in range(60):  # 60 sentences of 3 words, ~1.6 s each
        for k, w in enumerate(["one", "two", "three."]):
            spec.append((w if k < 2 else f"end{n}.", t0, t0 + 0.4))
            t0 += 0.5
        t0 += 0.1
    result = plan_edit(make(spec), PACING, CAPTIONS)
    assert output_duration(result.plan.segments) <= PACING.max_length_s
    last_word = result.plan.captions[-1].word_indices[-1]
    assert spec[last_word][0].endswith(".")
    assert result.warnings and "limit" in result.warnings[0]


def test_captions_respect_line_rules_and_min_duration() -> None:
    text = ("Most people spend hours editing every single video they record, "
            "but you really do not have to. Here is why.").split()
    spec = [(w, i * 0.3, i * 0.3 + 0.25) for i, w in enumerate(text)]
    t = make(spec)
    plan = plan_edit(t, PACING, CAPTIONS).plan
    covered = [i for c in plan.captions for i in c.word_indices]
    assert covered == list(range(len(text)))  # every word captioned once, in order
    for c in plan.captions:
        assert len(c.lines) <= CAPTIONS.max_lines
        assert all(len(line) <= CAPTIONS.max_chars or " " not in line for line in c.lines)
        shown = to_output(plan.segments, c.end) - to_output(plan.segments, c.start)
        assert shown >= CAPTIONS.min_duration_s
    # a caption never runs across a sentence end
    for c in plan.captions:
        assert all(not ends_sentence(t.words[i]) for i in c.word_indices[:-1])


def test_wrap_puts_long_words_on_their_own_line() -> None:
    assert wrap(["Geschwindigkeitsbegrenzung", "ist", "da"], 18) == [
        "Geschwindigkeitsbegrenzung", "ist da",
    ]


def test_to_output_maps_through_cuts() -> None:
    t = make([("a", 0.0, 0.5), ("b", 5.0, 5.5)])
    plan = plan_edit(t, PACING, CAPTIONS).plan
    assert to_output(plan.segments, 5.0) == pytest.approx(
        to_output(plan.segments, 0.5) + PACING.max_pause_ms / 1000
    )
    assert to_output(plan.segments, 3.0) == pytest.approx(plan.segments[0].duration)


def test_two_line_captions_are_balanced() -> None:
    assert wrap(["You", "do", "not", "have", "to."], 18) == ["You do not", "have to."]


def test_no_single_word_caption_after_a_long_one() -> None:
    text = "Record, hand it over, and get a clean vertical video back.".split()
    t = make([(w, i * 0.3, i * 0.3 + 0.25) for i, w in enumerate(text)])
    plan = plan_edit(t, PACING, CAPTIONS).plan
    assert all(len(c.word_indices) > 1 for c in plan.captions)


def story() -> Transcript:
    """Four sentences, 1 s apart; the third is the strong one."""
    spec: list[tuple[str, float, float]] = []
    texts = ["So um today we talk.", "It is about sleep.", "Sleep doubles your focus!",
             "Thanks for watching."]
    t = 0.5
    for sentence in texts:
        for word in sentence.split():
            spec.append((word, t, t + 0.3))
            t += 0.4
        t += 1.0
    return make(spec)


def test_sentences_and_prompt_hold_only_text() -> None:
    t = story()
    sentences = split_sentences(t.words)
    assert len(sentences) == 4
    system, user = story_prompt(t, sentences, PACING)
    assert '"hook"' in system and "60 seconds" in system
    assert "[2] (" in user and "Sleep doubles your focus!" in user
    assert "um" not in user.split()  # fillers left out of the prompt


def test_long_unpunctuated_run_is_split_at_its_longest_pause() -> None:
    spec = [(f"w{i}", i * 0.4, i * 0.4 + 0.3) for i in range(60)]
    spec[30] = ("w30", 30 * 0.4 + 2.0, 30 * 0.4 + 2.3)
    spec = spec[:31] + [(w, s + 2.0, e + 2.0) for w, s, e in spec[31:]]
    sentences = split_sentences(make(spec).words)
    assert [len(s) for s in sentences] == [30, 30]


def test_long_run_without_pauses_is_split_near_the_middle() -> None:
    # Seen on a stage recording: Whisper gave 50 words no punctuation and no gaps; the split
    # peeled off one word at a time, so the model saw a list of one-word "sentences".
    spec = [(f"w{i}", i * 0.3, (i + 1) * 0.3) for i in range(50)]
    sentences = split_sentences(make(spec).words)
    assert [len(s) for s in sentences] == [25, 25]


def test_split_never_leaves_a_tiny_piece_even_at_a_pause() -> None:
    spec = [(f"w{i}", i * 0.3, (i + 1) * 0.3) for i in range(50)]
    spec = spec[:2] + [(w, s + 1.0, e + 1.0) for w, s, e in spec[2:]]  # big pause after word 2
    assert min(len(s) for s in split_sentences(make(spec).words)) >= 10


def test_story_puts_hook_first_then_keeps_source_order() -> None:
    t = story()
    result = plan_story(t, PACING, CAPTIONS, StoryPick(hook=[2], keep=[3, 1], reason="x"))
    plan = result.plan
    assert plan.source == "llm" and plan.hook is not None
    hook_words = [w for w in t.words if plan.hook.start <= w.start < plan.hook.end]
    assert [w.text for w in hook_words] == ["Sleep", "doubles", "your", "focus!"]
    assert plan.segments[0].start == plan.hook.start
    assert plan.segments[1].start < plan.hook.start  # sentence 1 plays after the hook
    texts = [" ".join(c.lines) for c in plan.captions]
    assert texts[0].startswith("Sleep") and texts[-1].endswith("watching.")
    assert all("today" not in x for x in texts)  # sentence 0 left out
    for c in plan.captions:  # every caption shows after it starts, in output time
        start = to_output(plan.segments, c.start)
        assert to_output(plan.segments, c.end, not_before=start) > start
    # no source time is played twice
    spans = sorted((s.start, s.end) for s in plan.segments)
    assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:], strict=False))


def test_bad_picks_are_rejected() -> None:
    t = story()
    with pytest.raises(PickError, match="sentence 9"):
        plan_story(t, PACING, CAPTIONS, StoryPick(hook=[9]))
    short = PACING.model_copy(update={"max_length_s": 1.0})
    with pytest.raises(PickError, match="over the 1 s limit"):
        plan_story(t, short, CAPTIONS, StoryPick(hook=[2]))


def test_story_over_the_limit_drops_sentences_to_stay_fullest() -> None:
    t = story()
    limit = PACING.model_copy(update={"max_length_s": 5.0})
    result = plan_story(t, limit, CAPTIONS, StoryPick(hook=[2], keep=[0, 1, 3]))
    played = output_duration(result.plan.segments)
    assert played <= 5.0
    assert result.warnings and "left out 2 of its sentences" in result.warnings[0]
    for keep in ([0], [1], [3]):  # no single kept sentence would have filled it more
        other = plan_story(t, limit, CAPTIONS, StoryPick(hook=[2], keep=keep))
        if not other.warnings:
            assert output_duration(other.plan.segments) <= played + 1e-6


def test_prompt_gives_played_lengths_and_asks_to_fill() -> None:
    t = story()
    sentences = split_sentences(t.words)
    system, user = story_prompt(t, sentences, PACING, "the news")
    assert f"aim for\n{PACING.max_length_s * 0.8:.0f} to {PACING.max_length_s:.0f}" in system
    assert "Creator's brief: the news" in user
    first = sentences[0]
    raw = t.words[first[-1]].end - t.words[first[0]].start
    assert f"[0] ({raw:.1f} s)" not in user or raw < PACING.max_pause_ms / 1000


def test_hook_next_to_a_kept_sentence_shares_no_source_time() -> None:
    t = make([("One", 0.5, 0.8), ("two.", 0.9, 1.2), ("Three", 1.4, 1.7), ("four.", 1.8, 2.1)])
    plan = plan_story(t, PACING, CAPTIONS, StoryPick(hook=[1], keep=[0])).plan
    hook, rest = plan.segments[0], plan.segments[-1]
    assert rest.end <= hook.start
    assert rest.end >= 1.2 and hook.start <= 1.4  # no word clipped


# --- Scenes (multi-clip) ---

# clip 0: talking 0-10 s; clip 1: 20 s of speechless scenery; clip 2: talking again
TALK_BOUNDS = [(0.0, 10.0), (10.0, 30.0), (30.0, 38.0)]


def _two_talks() -> Transcript:
    return make([("Snow", 1.0, 1.4), ("fell.", 1.5, 2.0), ("We", 2.6, 2.8), ("walked.", 2.9, 3.5),
                 ("Back", 33.0, 33.4), ("home.", 33.5, 34.0)], duration=38.0)


def test_speechless_clip_is_one_scene_within_the_limits() -> None:
    t = _two_talks()
    scenes = find_scenes(t, TALK_BOUNDS, ONE)
    assert len(scenes) == 1 and scenes[0].kind == "scene"
    assert scenes[0].duration == pytest.approx(PACING.scene_max_s)
    assert 10.0 < scenes[0].start and scenes[0].end < 30.0  # the middle of the scenery
    result = with_scenes(plan_edit(t, speech_pacing(PACING, scenes), CAPTIONS), scenes,
                         TALK_BOUNDS, t, PACING)
    kinds = [s.kind for s in result.plan.segments]
    runs = [k for i, k in enumerate(kinds) if i == 0 or kinds[i - 1] != k]
    assert runs == ["speech", "scene", "speech"]  # in source order
    assert all(s.start >= b[0] - 1e-6 and s.end <= b[1] + 1e-6 for s in result.plan.segments
               for b in [TALK_BOUNDS[[k for k, (a, e) in enumerate(TALK_BOUNDS)
                                      if a - 1e-6 <= s.start < e][0]]])
    for chunk in result.plan.captions:  # no caption stays up through the scene
        end = to_output(result.plan.segments, chunk.end)
        scene_at = to_output(result.plan.segments, scenes[0].start)
        assert end <= scene_at + 1e-6 or to_output(result.plan.segments, chunk.start) >= scene_at


def test_short_speechless_clip_is_kept_whole_and_edges_only_on_request() -> None:
    t = _two_talks()
    bounds = [(0.0, 10.0), (10.0, 11.5), (11.5, 38.0)]
    scenes = find_scenes(t, bounds, PACING)
    assert [(s.start, s.end) for s in scenes] == [(10.0, 11.5)]
    edges = PACING.model_copy(update={"scenes": "clip_edges"})
    scenes = find_scenes(t, bounds, edges)
    # clip 2 is silent from 11.5 s until "Back" at 33 s: its lead stretch ends at the lead-in
    lead = [s for s in scenes if 11.5 <= s.start and s.end < 33.0]
    assert len(lead) == 1
    assert lead[0].end == pytest.approx(33.0 - PACING.lead_in_ms / 1000)
    assert lead[0].duration == pytest.approx(PACING.scene_max_s)
    tail = [s for s in scenes if s.end <= 10.0]  # clip 0 ends 6.5 s after "walked."
    assert len(tail) == 1 and tail[0].start == pytest.approx(3.5 + PACING.tail_ms / 1000)
    assert len(scenes) == 4  # plus clip 1 whole and the 3.6 s after "home." in clip 2


def test_scenes_shrink_evenly_to_fit_the_length_limit() -> None:
    t = make([], duration=40.0)
    bounds = [(0.0, 10.0), (10.0, 20.0), (20.0, 30.0), (30.0, 40.0)]
    short = PACING.model_copy(update={"max_length_s": 12.0})
    scenes = find_scenes(t, bounds, short)
    assert len(scenes) == 4 and output_duration(scenes) == pytest.approx(24.0)
    result = with_scenes(None, scenes, bounds, t, short)
    durations = [s.duration for s in result.plan.segments]
    assert sum(durations) == pytest.approx(12.0) and max(durations) - min(durations) < 1e-6
    assert result.plan.captions == [] and result.plan.hook is None


def test_a_speechless_clip_keeps_its_steadiest_stretch() -> None:
    from reelbox.contracts import ClipShots, Shots, ShotSample

    t = _two_talks()
    # clip 1 (10-30 s) wobbles until 18 s, then holds still
    samples = [ShotSample(t=10 + i / 10, shake=1.0 if i < 80 else 0.02) for i in range(200)]
    shots = Shots(clips=[ClipShots(clip=1, samples=samples)])
    scenes = find_scenes(t, TALK_BOUNDS, ONE, shots, center_weight=0.05)
    assert len(scenes) == 1 and scenes[0].duration == pytest.approx(PACING.scene_max_s)
    assert scenes[0].start >= 18.0 - 1e-6  # skips the wobble
    plain = find_scenes(t, TALK_BOUNDS, ONE)  # no shake known: the middle, as before
    assert plain[0].start + plain[0].duration / 2 == pytest.approx(20.0)
    steady = Shots(clips=[ClipShots(clip=1, samples=[ShotSample(t=10 + i / 10, shake=0.02)
                                                     for i in range(200)])])
    middle = find_scenes(t, TALK_BOUNDS, ONE, steady, center_weight=0.05)
    assert middle[0].start + middle[0].duration / 2 == pytest.approx(20.0, abs=0.06)


def test_weaker_shots_shorten_first() -> None:
    t = make([], duration=40.0)
    bounds = [(0.0, 10.0), (10.0, 20.0), (20.0, 30.0), (30.0, 40.0)]
    short = PACING.model_copy(update={"max_length_s": 20.0})
    scenes = find_scenes(t, bounds, short)
    result = with_scenes(None, scenes, bounds, t, short, looks={0: 9, 1: 3, 2: 6, 3: 6})
    durations = [s.duration for s in result.plan.segments]
    assert sum(durations) == pytest.approx(20.0)
    assert durations[2] == pytest.approx(durations[3])
    assert durations[0] > durations[2] > durations[1]


def test_the_weakest_scene_is_left_out_first() -> None:
    t = make([("Hi", 0.5, 0.9), ("there.", 1.0, 1.4)], duration=40.0)
    bounds = [(0.0, 10.0), (10.0, 20.0), (20.0, 30.0), (30.0, 40.0)]
    tight = PACING.model_copy(update={"max_length_s": 2 + 2 * PACING.scene_min_s})
    scenes = find_scenes(t, bounds, tight)
    assert len(scenes) == 3
    plain = with_scenes(plan_edit(t, tight, CAPTIONS), scenes, bounds, t, tight)
    rated = with_scenes(plan_edit(t, tight, CAPTIONS), scenes, bounds, t, tight,
                        looks={1: 8, 2: 2, 3: 7})
    def clips_of(r: PlanResult) -> list[int]:
        return sorted({int(s.start // 10) for s in r.plan.segments if s.kind == "scene"})
    assert clips_of(plain) == [1, 2]  # no looks: the last one goes, as before
    assert clips_of(rated) == [1, 3]  # the weakest (clip 2) goes


def test_clip_notes_reach_the_story_prompt() -> None:
    t = make([("Snow", 0.0, 0.4), ("fell.", 0.5, 1.0), ("We", 1.5, 1.7), ("walked.", 1.8, 2.4)])
    _, user = story_prompt(t, split_sentences(t.words), PACING, None,
                           ["Clip 1: a river at sunset."])
    assert "What the clips show" in user and "Clip 1: a river at sunset." in user
    _, bare = story_prompt(t, split_sentences(t.words), PACING)
    assert "What the clips show" not in bare


def test_speech_padding_never_spills_into_the_next_clip() -> None:
    t = make([("Hi", 0.5, 0.9), ("there.", 1.0, 1.4), ("Next", 2.2, 2.6), ("clip.", 2.7, 3.0)],
             duration=6.0)
    bounds = [(0.0, 1.6), (1.6, 6.0)]  # the tail after "there." runs past clip 0's end
    result = with_scenes(plan_edit(t, PACING, CAPTIONS), [], bounds, t, PACING)
    for seg in result.plan.segments:
        assert not (seg.start < 1.6 < seg.end)  # nothing crosses the boundary
    assert all(any(w.start < s.end and w.end > s.start for w in t.words)
               for s in result.plan.segments)


def test_a_word_cut_off_at_a_clip_end_stays_in_its_clip() -> None:
    t = make([("Hi", 0.5, 0.9), ("the-", 1.4, 1.75)], duration=6.0)  # "the-" runs past 1.6
    bounds = [(0.0, 1.6), (1.6, 6.0)]
    result = with_scenes(plan_edit(t, PACING, CAPTIONS), [], bounds, t, PACING)
    assert all(s.end <= 1.6 + 1e-6 for s in result.plan.segments)


def _chatty_plan(n: int, every_s: float) -> EditPlan:
    from reelbox.contracts import CaptionChunk, EditPlan, Segment

    chunks = [CaptionChunk(start=i * every_s, end=i * every_s + every_s * 0.9,
                           lines=[f"Wonderful moment {i}"], word_indices=[i]) for i in range(n)]
    return EditPlan(segments=[Segment(start=0, end=n * every_s)], captions=chunks)


def test_playful_accents_never_exceed_their_cap_per_minute() -> None:
    from reelbox.stages.plan import plan_accents

    playful = load_style(mood="playful").graphics
    cap = playful.accents_per_min
    plan = _chatty_plan(150, 1.0)  # 150 s, a candidate every second
    bounds = [(0.0, 150.0)]
    accents = plan_accents(plan, bounds, playful)
    times = sorted(plan.captions[a.chunk].start for a in accents)
    assert len(times) >= cap  # the cap is used, not starved
    for t in times:  # any 60 s window holds at most `cap`
        assert sum(t <= u < t + 60 for u in times) <= cap
    gap = 60 / cap
    assert times[0] == 0.0  # earliest kept
    assert all(b - a >= gap - 1e-9 for a, b in zip(times, times[1:], strict=False))  # spread
    for a in accents:  # the highlighted word is a long one
        word = plan.captions[a.chunk].lines[a.line].split(" ")[a.word]
        assert len(word) >= playful.accent_min_letters or any(c.isdigit() for c in word)
    off = playful.model_copy(update={"accents_per_min": 0})
    assert plan_accents(plan, bounds, off) == []


def test_transition_is_shortened_or_dropped_to_keep_the_last_caption_readable() -> None:
    from reelbox.contracts import CaptionChunk, EditPlan, Segment
    from reelbox.stages.plan import plan_transitions

    serene = load_style(mood="serene").transitions  # 0.7 s crossfade
    bounds = [(0.0, 30.0), (30.0, 60.0)]

    def plan_with(caption_start: float) -> EditPlan:
        return EditPlan(
            segments=[Segment(start=2, end=8), Segment(start=33, end=39, kind="scene")],
            captions=[CaptionChunk(start=caption_start, end=7.9, lines=["in deep sleep"],
                                   word_indices=[0])],
        )

    [roomy] = plan_transitions(plan_with(5.0), bounds, serene, 0.7)
    assert roomy.duration_s == 0.7
    [short] = plan_transitions(plan_with(7.0), bounds, serene, 0.7)
    assert short.duration_s == 0.3  # 1.0 s shown, 0.7 s must stay
    assert plan_transitions(plan_with(7.25), bounds, serene, 0.7) == []  # no room: a cut


def test_transitions_go_where_the_reel_jumps() -> None:
    from reelbox.contracts import EditPlan, Segment
    from reelbox.stages.plan import plan_emphasis, plan_transitions

    serene = load_style(mood="serene")
    bounds = [(0.0, 30.0), (30.0, 60.0)]
    plan = EditPlan(
        segments=[Segment(start=20, end=24), Segment(start=2, end=8), Segment(start=9, end=15),
                  Segment(start=33, end=39, kind="scene")],
        captions=[], hook=Segment(start=20, end=24),
    )
    where = plan_transitions(plan, bounds, serene.transitions)
    assert [(t.after, t.kind) for t in where] == [(0, "crossfade"), (2, "crossfade")]
    no_hook = serene.transitions.model_copy(update={"after_hook": False})
    assert [t.after for t in plan_transitions(plan, bounds, no_hook)] == [2]
    assert plan_transitions(plan, bounds, load_style(mood="crisp").transitions) == []
    assert plan_emphasis(plan) == []


def test_key_points_are_the_hook_questions_and_numbers() -> None:
    from reelbox.contracts import CaptionChunk, EditPlan, Segment
    from reelbox.stages.plan import plan_emphasis

    lines = ["We built it", "in one weekend.", "Was it hard?", "Not really.", "We used 3 GPUs."]
    chunks = [CaptionChunk(start=10 + i, end=10.9 + i, lines=[t], word_indices=[i])
              for i, t in enumerate(lines)]
    plan = EditPlan(segments=[Segment(start=10, end=15)], captions=chunks,
                    hook=Segment(start=10, end=12))
    assert plan_emphasis(plan) == [0, 2, 4]


def test_a_caption_never_spans_a_scene_put_between_its_words() -> None:
    from reelbox.contracts import CaptionChunk, Segment


    # "Old town" ends clip 1, "so quiet." starts clip 3, after speechless scenery: a plan made
    # before the scenes go in can hold all four words in one caption
    t = make([("Old", 8.0, 8.3), ("town", 8.4, 8.9), ("so", 20.3, 20.5), ("quiet.", 20.6, 21.0)],
             duration=24.0)
    bounds = [(0.0, 9.2), (9.2, 20.0), (20.0, 24.0)]
    scenes = find_scenes(t, bounds, PACING)
    plain = EditPlan(segments=[Segment(start=7.9, end=9.1), Segment(start=20.2, end=21.4)],
                     captions=[CaptionChunk(start=8.0, end=21.0, lines=["Old town", "so quiet."],
                                            word_indices=[0, 1, 2, 3])])
    result = with_scenes(PlanResult(plain), scenes, bounds, t, PACING, CAPTIONS.min_duration_s)
    segs = result.plan.segments
    assert [s.kind for s in segs] == ["speech", "scene", "speech"]
    scene_at, scene_end = to_output(segs, segs[1].start), to_output(segs, segs[1].end)
    for chunk in result.plan.captions:
        start = to_output(segs, chunk.start)
        end = to_output(segs, chunk.end, not_before=start)
        assert end <= scene_at + 1e-6 or start >= scene_end - 1e-6, chunk
        assert chunk.end - chunk.start >= CAPTIONS.min_duration_s - 1e-6
    assert [" ".join(c.lines) for c in result.plan.captions] == ["Old town", "so quiet."]


def test_a_short_last_caption_borrows_words_instead_of_flashing() -> None:
    from reelbox.contracts import Segment
    from reelbox.stages.plan import build_captions

    crisp = load_style(mood="crisp")
    # hackathon talkB: the clip ends right after "to study.", and "in deep sleep, They are
    # open to study." is too long for one caption
    text = "even though he or she is in deep sleep, They are open to study.".split()
    t = make([(w, i * 0.25, i * 0.25 + 0.2) for i, w in enumerate(text)])
    end = t.words[-1].end
    chunks = build_captions(t.words, list(range(len(text))), [Segment(start=0, end=end)],
                            crisp.pacing, crisp.captions)
    shown = [b.start - a.start for a, b in zip(chunks, chunks[1:], strict=False)]
    shown.append(end - chunks[-1].start)
    assert min(shown) >= crisp.captions.min_duration_s - 1e-9, chunks
    assert " ".join(chunks[-1].lines).endswith("to study.")
    assert [i for c in chunks for i in c.word_indices] == list(range(len(text)))


def test_a_lone_word_before_a_cut_takes_the_next_words() -> None:
    from reelbox.contracts import Segment
    from reelbox.stages.plan import build_captions

    crisp = load_style(mood="crisp")
    # talkA: a sentence ends, "And" | cut | a caption too full to take "And" in: "And"
    # starts a sentence and alone fills only 0.6 s before the cut
    spec = [("Sleepwalkers", 0.0, 0.6), ("wander", 0.65, 0.9), ("at", 0.95, 1.05),
            ("night.", 1.1, 1.5),
            ("And", 1.6, 1.8), ("therefore", 3.0, 3.4), ("these", 3.45, 3.7),
            ("sleepwalkers", 3.75, 4.3), ("go", 4.35, 4.5), ("out.", 4.55, 4.9)]
    t = make(spec)
    segments = [Segment(start=0, end=2.0), Segment(start=2.95, end=5.2)]  # the pause is cut
    chunks = build_captions(t.words, list(range(len(spec))), segments, crisp.pacing,
                            crisp.captions)
    for a, b in zip(chunks, chunks[1:], strict=False):
        shown = to_output(segments, b.start) - to_output(segments, a.start)
        assert shown >= crisp.captions.min_duration_s - 1e-9, chunks
    assert [i for c in chunks for i in c.word_indices] == list(range(len(spec)))


def test_last_caption_holds_into_the_pause_after_it() -> None:
    from reelbox.contracts import CaptionChunk, EditPlan, Segment, Transcript, Word
    from reelbox.stages.plan import hold_short_captions

    words = [Word(text=t, start=s, end=s + 0.25, probability=0.9)
             for t, s in [("or", 18.04), ("not.", 18.3), ("And", 18.9)]]
    t = Transcript(language="en", language_probability=1, duration_s=30, backend="x",
                   model="x", words=words)
    cap = CaptionChunk(start=18.04, end=18.6, lines=["or not."], word_indices=[0, 1])
    plan = EditPlan(segments=[Segment(start=10, end=18.6)], captions=[cap])
    held = hold_short_captions(plan, t, [(0.0, 30.0)], 0.7)
    assert held.segments[0].end == pytest.approx(18.74)
    assert held.captions[0].end == pytest.approx(18.74)
    tight = hold_short_captions(plan, t, [(0.0, 18.65)], 0.7)  # the clip ends first
    assert tight.segments[0].end == pytest.approx(18.65)
    early = words[2].model_copy(update={"start": 18.62})
    soon = t.model_copy(update={"words": [*words[:2], early]})
    assert hold_short_captions(plan, soon, [(0.0, 30.0)], 0.7).segments[0].end == 18.62


def test_a_slowed_scene_stays_within_scene_max_as_played() -> None:
    t = _two_talks()
    scenes = find_scenes(t, TALK_BOUNDS, ONE, speeds={1: 0.5})
    assert len(scenes) == 1 and scenes[0].speed == 0.5
    assert scenes[0].played == pytest.approx(PACING.scene_max_s)
    assert scenes[0].duration == pytest.approx(PACING.scene_max_s / 2)
    short = PACING.model_copy(update={"max_length_s": 6.0})
    result = with_scenes(None, scenes, TALK_BOUNDS, make([], duration=38.0), short)
    assert output_duration(result.plan.segments) == pytest.approx(6.0)
    assert result.plan.segments[0].speed == 0.5  # shrinking keeps the slow motion


def test_a_long_speechless_clip_gives_two_highlights_apart_in_source_order() -> None:
    from reelbox.contracts import ClipShots, Shots, ShotSample

    t = _two_talks()  # clip 1 (10-30 s) is speechless
    # steady at 12-17 s and 23-29 s, wobbling around them
    samples = [ShotSample(t=10 + i / 10, shake=0.02 if (20 <= i < 70 or 130 <= i < 190)
                          else 1.0) for i in range(200)]
    shots = Shots(clips=[ClipShots(clip=1, samples=samples)])
    two = PACING.model_copy(update={"scene_windows": 2, "scene_max_s": 5.0})
    scenes = find_scenes(t, TALK_BOUNDS, two, shots)
    assert len(scenes) == 2 and scenes[0].end + two.scene_window_gap_s <= scenes[1].start
    assert scenes[0].start >= 11.9 - 1e-6 and scenes[0].end <= 17.1 + 1e-6  # sample steps
    assert scenes[1].start >= 22.9 - 1e-6 and scenes[1].end <= 29.1 + 1e-6
    plain = find_scenes(t, TALK_BOUNDS, two)  # no shake known: middle, then what's left
    assert len(plain) == 2 and all(s.duration == pytest.approx(5.0) for s in plain)
    short = [(0.0, 10.0), (10.0, 19.0), (19.0, 38.0)]  # 9 s: one full window, no room left
    t2 = make([("Snow", 1.0, 1.4), ("fell.", 1.5, 2.0), ("Back", 33.0, 33.4),
               ("home.", 33.5, 34.0)], duration=38.0)
    assert len(find_scenes(t2, short, two)) == 1


def test_the_length_limit_drops_the_later_window_first() -> None:
    t = make([], duration=40.0)
    bounds = [(0.0, 40.0)]
    three = PACING.model_copy(update={"scene_windows": 3, "scene_max_s": 6.0,
                                      "max_length_s": 13.0, "scene_min_s": 5.0})
    scenes = find_scenes(t, bounds, three)
    assert len(scenes) == 3
    kept = with_scenes(None, scenes, bounds, t, three).plan.segments
    assert len(kept) == 2  # shortened in place, the third (latest) left out
    assert all(w.start >= s.start - 1e-6 and w.end <= s.end + 1e-6
               for w, s in zip(kept, scenes[:2], strict=True))


def _arc_plan() -> tuple[EditPlan, list[tuple[float, float]], Transcript, list[Segment]]:
    """Scene from clip 0, speech in clip 1 (hook "Wow." moved first), scene from clip 2."""
    t = make([("Hi", 10.5, 10.8), ("there.", 10.9, 11.3), ("Wow.", 12.0, 12.4)],
             duration=30.0)
    bounds = [(0.0, 10.0), (10.0, 20.0), (20.0, 30.0)]
    scenes = [Segment(start=2.0, end=8.0, kind="scene"),
              Segment(start=22.0, end=28.0, kind="scene")]
    hook = Segment(start=11.9, end=12.6)
    plan = EditPlan(segments=[hook, Segment(start=2.0, end=7.0, kind="scene"),
                              Segment(start=10.4, end=11.5),
                              Segment(start=22.0, end=28.0, kind="scene")],
                    captions=[], hook=hook)
    return plan, bounds, t, scenes


def test_blocks_have_keys_that_survive_shortened_scenes() -> None:
    from reelbox.stages.plan import plan_blocks

    plan, bounds, t, scenes = _arc_plan()
    blocks = plan_blocks(plan, bounds, t.words, scenes)
    assert [b.key for b in blocks] == ["speech:hook", "scene:0", "speech:1:0", "scene:1"]
    assert blocks[2].text == "Hi there." and blocks[1].seconds == pytest.approx(5.0)


def test_arc_reorders_blocks_and_tags_beats() -> None:
    from reelbox.stages.plan import arrange, plan_blocks, read_arc

    plan, bounds, t, scenes = _arc_plan()
    blocks = plan_blocks(plan, bounds, t.words, scenes)
    arc = read_arc({"hook": [3], "build": [1, 2], "payoff": [0]}, blocks)
    assert arc is not None
    out = arrange(plan, bounds, t.words, scenes, arc)
    assert [(s.start, s.beat) for s in out.segments] == [
        (22.0, "hook"), (2.0, "build"), (10.4, "build"), (11.9, "payoff")]
    assert out.hook is None  # the speech hook no longer plays first
    partial = read_arc({"hook": [0], "payoff": [3]}, blocks)  # 1 and 2 left out: build
    assert partial == [("speech:hook", "hook"), ("scene:0", "build"),
                       ("speech:1:0", "build"), ("scene:1", "payoff")]
    kept = arrange(plan, bounds, t.words, scenes, partial)
    assert kept.hook == plan.hook and kept.segments[0].beat == "hook"


@pytest.mark.parametrize("answer", [
    {"hook": [9], "build": [], "payoff": []},
    {"hook": [0], "build": [0], "payoff": []},
    {"hook": [], "build": [0, 1, 2, 3], "payoff": []},
    {"hook": "0"},
    {"hook": [True]},
    None,
])
def test_unusable_arc_answers_are_refused(answer: dict[str, object] | None) -> None:
    from reelbox.stages.plan import plan_blocks, read_arc

    plan, bounds, t, scenes = _arc_plan()
    assert read_arc(answer, plan_blocks(plan, bounds, t.words, scenes)) is None


def test_source_arc_keeps_the_order() -> None:
    from reelbox.stages.plan import arrange, plan_blocks, source_arc

    plan, bounds, t, scenes = _arc_plan()
    arc = source_arc(plan_blocks(plan, bounds, t.words, scenes))
    out = arrange(plan, bounds, t.words, scenes, arc)
    assert [s.start for s in out.segments] == [s.start for s in plan.segments]
    assert [s.beat for s in out.segments] == ["hook", "build", "build", "payoff"]
