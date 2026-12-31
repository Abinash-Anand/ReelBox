"""Data contracts shared by all stages. Stages import from here, never from each other.

Times are seconds (float) in the source video's timeline.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class StageError(Exception):
    """A stage could not finish. `message` says what happened; `hint` says what to check next."""

    def __init__(self, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint

    def __str__(self) -> str:
        return f"{self.message} {self.hint}".strip()


class JobStatus(StrEnum):
    WAITING = "waiting"
    RUNNING = "running"
    DONE = "done"
    NEEDS_ATTENTION = "needs_attention"


class MediaInfo(BaseModel):
    """What ffprobe reports about the source file."""

    duration_s: float = Field(ge=0)
    width: int = Field(ge=0)
    height: int = Field(ge=0)
    fps: float = Field(ge=0)
    rotation: int = 0
    video_codec: str
    has_audio: bool
    audio_codec: str | None = None
    audio_sample_rate: int | None = None
    video_duration_s: float | None = None  # per stream, when the file says
    audio_duration_s: float | None = None
    # Colour, as ffprobe reports the video stream (None: not tagged).
    pix_fmt: str | None = None
    color_range: str | None = None  # "pc" (full) or "tv" (limited)
    color_space: str | None = None
    color_transfer: str | None = None  # smpte2084 = PQ (HDR10), arib-std-b67 = HLG
    color_primaries: str | None = None
    bit_depth: int | None = None

    @property
    def hdr(self) -> Literal["none", "pq", "hlg"]:
        """Which HDR transfer the clip uses, from its colour tags ("none": SDR or untagged)."""
        return {"smpte2084": "pq", "arib-std-b67": "hlg"}.get(  # type: ignore[return-value]
            self.color_transfer or "", "none")


class StageRecord(BaseModel):
    """One run of one stage inside a job."""

    name: str
    status: JobStatus
    started_at: datetime
    finished_at: datetime | None = None
    message: str = ""
    warnings: list[str] = Field(default_factory=list)


def utc_now() -> datetime:
    return datetime.now(UTC)


class SourceClip(BaseModel):
    """One recording of a job. A job joins its clips, in order, into one source timeline."""

    path: str
    name: str
    hash: str = Field(min_length=64, max_length=64)
    media: MediaInfo | None = None  # set by ingest


class OutputFormat(BaseModel):
    """The size and frame rate a job's final Reel is rendered at (kept for reruns)."""

    resolution: str  # key of render.resolutions
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    fps: float = Field(gt=0)


class Job(BaseModel):
    """One recording turned into one Reel version. Stored as jobs/<id>/job.json."""

    id: str
    source_path: str
    source_name: str
    source_hash: str = Field(min_length=64, max_length=64)
    version: int = Field(ge=1)
    status: JobStatus = JobStatus.WAITING
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    media: MediaInfo | None = None
    stages: list[StageRecord] = Field(default_factory=list)
    message: str = ""
    warnings: list[str] = Field(default_factory=list)
    output: Output | None = None
    mood: str | None = None  # preset from config/presets/; None = the plain style guide
    style_patch: dict[str, Any] = Field(default_factory=dict)  # --override/--job-config
    title: str | None = None  # title card text (--title); None = no title card
    length_s: float | None = Field(default=None, gt=0)  # --length: replaces pacing.max_length_s
    brief: str | None = None  # --brief: what to focus on and the vibe, given to the story model
    broll_dir: str | None = None  # --broll: folder of clips and photos shown over the talk
    output_format: OutputFormat | None = None  # None (older jobs): the style's default
    # The clips, in order. source_path / media describe the first; source_hash covers all.
    sources: list[SourceClip] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _one_clip_jobs(cls, data: object) -> object:
        """Jobs from before multi-clip support have one clip: describe it in `sources`."""
        if isinstance(data, dict) and not data.get("sources") and "source_path" in data:
            data = {**data, "sources": [{
                "path": data["source_path"], "name": data.get("source_name", ""),
                "hash": data["source_hash"], "media": data.get("media"),
            }]}
        return data


class Word(BaseModel):
    """One spoken word. `text` keeps Whisper's punctuation, without surrounding spaces."""

    text: str = Field(min_length=1)
    start: float = Field(ge=0)
    end: float = Field(ge=0)
    probability: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def _end_after_start(self) -> Word:
        if self.end < self.start:
            raise ValueError(
                f"word {self.text!r} ends ({self.end}) before it starts ({self.start})"
            )
        return self


class Transcript(BaseModel):
    """Stored as jobs/<id>/transcript.json."""

    language: str = Field(min_length=2)
    language_probability: float = Field(ge=0, le=1)
    duration_s: float = Field(ge=0)
    backend: str
    model: str
    words: list[Word]
    fixes: list[str] = Field(default_factory=list)  # proofreading: "old -> new" per fixed word
    unheard: list[str] = Field(default_factory=list)  # sentences left out: the second opinion
    # didn't hear them and Whisper wasn't sure (noise turned into words)

    @model_validator(mode="after")
    def _words_in_order(self) -> Transcript:
        for prev, word in zip(self.words, self.words[1:], strict=False):
            if word.start < prev.start:
                raise ValueError(f"word {word.text!r} at {word.start} starts before {prev.text!r}")
        return self

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)


class TranscriptionStyle(BaseModel):
    model: str
    device: str  # auto (CUDA when there is an NVIDIA GPU), cpu or cuda
    compute_type: str  # on the CPU
    gpu_compute_type: str = "float16"  # on CUDA (medium fits a 4 GB card)
    languages: list[str] = Field(min_length=1)
    beam_size: int = Field(ge=1)
    # A word that repeats the end of the word before it, touching it and at low confidence,
    # is a Whisper echo ("textbook." + "book."): it is merged back into that word.
    echo_max_probability: float = Field(ge=0, le=1)
    echo_max_gap_ms: int = Field(ge=0)
    # Silent word edges are trimmed off, so pauses Whisper folded into words can be cut:
    # silence is under the noise floor + trim_floor_margin_db, and always at least
    # trim_below_db under the speech level (0 = off). Words keep trim_min_word_ms.
    trim_below_db: float = Field(default=0.0, ge=0)
    trim_floor_margin_db: float = Field(default=6.0, ge=0)
    trim_min_word_ms: int = Field(default=60, ge=0)
    # Voice detection (Silero, bundled with faster-whisper) before Whisper: wind, traffic and
    # room noise aren't speech, so Whisper can't invent words in them ("Thanks for watching!").
    vad: bool = False
    vad_min_silence_ms: int = Field(default=2000, ge=0)  # shorter gaps stay inside speech


class PacingStyle(BaseModel):
    max_pause_ms: int = Field(ge=0)  # longer gaps between words are shortened to this
    # Speechless stretches kept as scenes: "speechless_clips" (only clips with no speech) or
    # "clip_edges" (also the scenery before and after the speech in each clip).
    scenes: Literal["speechless_clips", "clip_edges"] = "speechless_clips"
    scene_min_s: float = Field(default=2.5, gt=0)  # shorter stretches aren't kept as scenes
    scene_max_s: float = Field(default=6.0, gt=0)  # longer ones are trimmed to this
    # A long speechless clip gives up to this many scenes (highlights), at least
    # scene_window_gap_s apart, steadiest first, played in source order.
    scene_windows: int = Field(default=1, ge=1, le=6)
    scene_window_gap_s: float = Field(default=2.0, ge=0)
    # Order of the blocks (hook, speech runs, scenes): "llm" asks the story model for
    # hook -> build -> payoff with the brief; "source" keeps the recording order.
    arc: Literal["llm", "source"] = "llm"
    sentence_pause_ms: int = Field(ge=0)  # allowance after . ! ? so points can land
    lead_in_ms: int = Field(ge=0)  # kept before the first word
    tail_ms: int = Field(ge=0)  # kept after the last word
    max_length_s: float = Field(gt=0)
    drop_fillers: bool
    fillers: dict[str, list[str]]  # language -> filler words, lower case


class CaptionStyle(BaseModel):
    font_file: str  # relative to the style file's folder
    font_name: str  # family name inside the font file
    font_size: int = Field(gt=0)  # at 1080x1920; shrunk per caption if a line is too wide
    min_font_size: int = Field(gt=0)
    max_chars: int = Field(gt=0)  # per line
    max_lines: int = Field(ge=1)
    min_duration_s: float = Field(ge=0)
    max_duration_s: float = Field(gt=0)
    color: str  # #RRGGBB
    outline_color: str
    outline_px: int = Field(ge=0)
    shadow_px: int = Field(ge=0)
    line_spacing: float = Field(gt=0)  # line height as a multiple of font size
    highlight: bool = False  # the word being spoken takes highlight_color (word by word)
    highlight_color: str = "#FFD400"


class SafeZone(BaseModel):
    """Fractions of the 9:16 frame that Instagram's UI may cover."""

    top: float = Field(ge=0, lt=0.5)
    bottom: float = Field(ge=0, lt=0.5)
    left: float = Field(ge=0, lt=0.5)
    right: float = Field(ge=0, lt=0.5)


class EncodeStyle(BaseModel):
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    crf: int = Field(ge=0, le=51)
    preset: str
    scale_flags: str  # ffmpeg scaler: lanczos (sharp) or fast_bilinear (quick previews)


class PeakRetry(BaseModel):
    """A stricter audio setting, tried when the encoded Reel's true peak is over the limit."""

    true_peak_db: float  # loudnorm ceiling for this try
    audio_bitrate: str


class Resolution(BaseModel):
    """A final output size (9:16) and the x264 quality used for it."""

    width: int = Field(gt=0)
    height: int = Field(gt=0)
    crf: int = Field(ge=0, le=51)


class FinalEncode(BaseModel):
    preset: str
    scale_flags: str


class RenderStyle(BaseModel):
    resolution: str  # default size, a key of `resolutions` ("1080p", "2k", "4k")
    fps: int | Literal["source"]  # default frame rate; "source" keeps the recording's
    max_fps: float = Field(gt=0)  # "source" above this is capped
    fallback_fps: int = Field(gt=0)  # "source" when the recording's rate is unknown
    standard_fps: list[float] = Field(default_factory=list)  # "source" snaps to the nearest
    standard_fps_within: float = Field(default=0.0, ge=0)  # ...if within this share
    resolutions: dict[str, Resolution] = Field(min_length=1)
    final: FinalEncode
    preview: EncodeStyle
    preview_max_fps: float = Field(gt=0)  # previews stay fast
    # Who draws the Reel: ffmpeg (libass captions, zoompan) or remotion (compositor/, SPEC 38;
    # falls back to ffmpeg with a warning when Node or the render fails).
    compositor: Literal["ffmpeg", "remotion"] = "ffmpeg"
    # Video encoder: cpu (libx264), nvenc (NVIDIA GPU) or auto (NVENC when a test encode works).
    # A failed NVENC render is redone with libx264.
    encoder: Literal["auto", "cpu", "nvenc"] = "cpu"
    nvenc_preset: str = "p5"  # p1 fastest ... p7 best
    audio_bitrate: str
    loudness_lufs: float
    # Speech pieces (a moved hook, another clip) are matched to their median level before the
    # Reel is levelled, by at most this many dB (0 = off); pieces under 1.5 s are left.
    level_match_max_db: float = Field(default=0.0, ge=0, le=12)
    # A Reel with no speech (scenery) keeps its background sound (wind, steps) this soft, under
    # a song added in Instagram; None levels it like speech.
    ambient_lufs: float | None = None
    true_peak_db: float  # the limit the finished file must meet (after AAC encoding)
    loudness_tolerance: float = Field(gt=0)  # integrated loudness may miss the target by this
    peak_retries: list[PeakRetry] = Field(default_factory=list)  # tried in order, audio only
    loudness_range: float = Field(gt=0)
    fade_ms: int = Field(ge=0)  # tiny audio fade at every cut, avoids clicks

    @model_validator(mode="after")
    def _known_defaults(self) -> RenderStyle:
        if self.resolution not in self.resolutions:
            raise ValueError(f"render.resolution {self.resolution!r} is not in render.resolutions")
        if isinstance(self.fps, int) and self.fps <= 0:
            raise ValueError("render.fps must be a positive number or 'source'")
        return self


class FramingStyle(BaseModel):
    face_model: str  # relative to the style file's folder
    min_confidence: float = Field(gt=0, le=1)
    sample_fps: float = Field(gt=0)  # frames per second checked for faces
    min_face_ratio: float = Field(ge=0, le=1)  # below this share of frames with a face: centre crop
    min_face_px: float = Field(default=0, ge=0)  # smaller faces (height, source px) are ignored
    face_target_y: float = Field(gt=0, lt=1)  # face centre height in the frame, from the top
    dead_zone: float = Field(ge=0)  # ignore face moves smaller than this share of crop width
    max_speed: float = Field(gt=0)  # max crop move per second, as a share of crop width
    max_scale: float = Field(ge=1)  # largest base zoom (lifting a low face, enlarging a small one)
    # A face smaller than this share of the frame height is zoomed towards it (stage talks
    # filmed from afar); 0 turns it off.
    min_face_share: float = Field(default=0.0, ge=0, lt=1)
    # Two people (SPEC 33): a second face counts when its area is at least this share of the
    # biggest. The two are together when the gap between them changes by less than
    # group_max_change face widths per sample for group_min_run_s or longer (people walking
    # past a crowd shot change every sample). Together in at least two_face_ratio of the
    # sampled frames: the crop follows the middle of both faces and keeps group_margin (share
    # of the crop width) beside them. two_face_ratio 0 turns it off.
    second_face_min_share: float = Field(default=0.35, gt=0, le=1)
    group_max_change: float = Field(default=0.5, gt=0)
    group_min_run_s: float = Field(default=1.5, ge=0)
    two_face_ratio: float = Field(default=0.30, ge=0, le=1)
    group_margin: float = Field(default=0.06, ge=0, lt=0.5)


class MotionStyle(BaseModel):
    """Camera moves on top of the framing: punch-ins at sentences, slow drifts."""

    # Slow motion on scenery from speechless clips: their scene plays at this speed (1 = off)
    # when the clip has at least this share of the frames it needs (snapped source fps x
    # speed against the Reel's fps), so frames are never repeated.
    scene_speed: float = Field(default=1.0, ge=0.25, le=1)
    slow_min_frame_share: float = Field(default=0.95, gt=0, le=1)

    # Punch-in at a new sentence: zoom_scale_min, or zoom_scale_max on a key point (the hook,
    # a question, an exclamation, a number). 1.0 for both turns zooms off.
    zoom_scale_min: float = Field(ge=1)
    zoom_scale_max: float = Field(ge=1)
    zoom_every_s: float = Field(gt=0)  # at most one zoom per this many output seconds
    zoom_hold_s: float = Field(gt=0)
    zoom_ramp_s: float = Field(ge=0)
    # Slow push-in / pull-out over a whole segment: "off", "scenery" (scenes and clips with
    # no face) or "all". The scale moves between drift_scale_min and _max at drift_speed.
    drift: Literal["off", "scenery", "all"] = "off"
    drift_scale_min: float = Field(default=1.02, ge=1)
    drift_scale_max: float = Field(default=1.05, ge=1)
    drift_speed: float = Field(default=0.006, gt=0)  # scale change per second

    @model_validator(mode="after")
    def _ranges(self) -> MotionStyle:
        if self.zoom_scale_max < self.zoom_scale_min:
            raise ValueError("motion.zoom_scale_max is below zoom_scale_min")
        if self.drift_scale_max < self.drift_scale_min:
            raise ValueError("motion.drift_scale_max is below drift_scale_min")
        return self


# dip = through black; zoom = push into the next shot; whip = a fast slide; blur = a soft smear
TransitionKind = Literal["crossfade", "dip", "zoom", "whip", "blur"]


class TransitionStyle(BaseModel):
    """How pieces meet. Only where the Reel jumps: between clips, and after a moved hook."""

    kind: Literal["cut"] | TransitionKind = "cut"
    duration_ms: int = Field(default=400, ge=0)  # shortened to fit short pieces; tiny = a cut
    at_clip_changes: bool = True
    after_hook: bool = False


class GraphicsStyle(BaseModel):
    """Title card, callout marker and caption accents, drawn on the caption canvas."""

    accent_color: str = "#FFD400"  # #RRGGBB, for callouts and accented words
    title_font_size: int = Field(default=64, gt=0)  # shrunk to fit the safe zone's width
    title_min_font_size: int = Field(default=40, gt=0)
    title_max_chars: int = Field(default=22, gt=0)  # per line, two lines at most
    title_margin_px: int = Field(default=24, ge=0)  # below the top of the safe zone
    title_in_ms: int = Field(default=300, ge=0)
    title_hold_ms: int = Field(default=2200, ge=0)
    title_out_ms: int = Field(default=400, ge=0)
    title_outline_px: float | None = Field(default=None, ge=0)  # None: the captions' outline
    title_blur: float = Field(default=0.0, ge=0)  # softens the outline into a halo (ASS \blur)
    callouts: bool = False  # a short bar above captions at key points
    callout_width_px: int = Field(default=90, gt=0)
    callout_height_px: int = Field(default=10, gt=0)
    callout_gap_px: int = Field(default=16, ge=0)
    accents_per_min: int = Field(default=0, ge=0)  # highlighted word + pop; 0 = none
    accent_pop: float = Field(default=1.08, ge=1)  # caption scale at the top of the pop
    accent_pop_ms: int = Field(default=120, ge=0)  # time to grow, and again to settle
    accent_min_letters: int = Field(default=5, ge=1)  # shorter words (no digits) aren't accented


class LLMStyle(BaseModel):
    """OpenAI-compatible chat API used to pick the hook and story (GWDG / SAIA by default)."""

    enabled: bool
    base_url: str
    plan_model: str
    api_key_env: str  # name of the environment variable holding the key
    temperature: float = Field(ge=0, le=2)
    timeout_s: float = Field(gt=0)
    max_retries: int = Field(ge=0)
    # Media for the models (GWDG first, SPEC): stills to the vision model, short low-res
    # clips to the video model.
    vision_model: str = "gemma-4-31b-it"
    video_model: str = "glm-5.3-flash"
    frame_height: int = Field(default=512, ge=64)  # stills sent at this height
    clip_height: int = Field(default=360, ge=64)  # clips sent at this height...
    clip_fps: float = Field(default=4.0, gt=0)  # ...and frame rate, without sound
    clip_max_s: float = Field(default=6.0, gt=0)  # longest clip sent


class WatchStyle(BaseModel):
    poll_interval_s: float = Field(gt=0)  # how often the folder is checked
    settle_s: float = Field(ge=0)  # a file must stay unchanged this long before it is used
    done_folder: str  # subfolder that finished recordings move to; "" leaves them in place

    @field_validator("done_folder")
    @classmethod
    def _plain_name(cls, value: str) -> str:
        if value and (value in (".", "..") or any(ch in value for ch in "/\\:")):
            raise ValueError(f"done_folder must be a plain folder name, not {value!r}")
        return value


class EvalStyle(BaseModel):
    """Settings for `reelbox eval` (the tuning harness)."""

    word_cut_tolerance_ms: float = Field(ge=0)  # a cut this close to a word's edge isn't "inside"
    silence_lufs: float  # momentary loudness below this is silence (no jump measured there)
    jitter_deadband: float = Field(ge=0)  # crop moves below this share of its width per frame
    contact_every_s: float = Field(gt=0)  # contact sheet: one frame every this many seconds
    contact_tile_width: int = Field(gt=0)  # tile size; height follows 9:16
    contact_columns: int = Field(gt=0)
    same_within: float = Field(ge=0)  # before/after: relative changes below this are "same"
    # face_in_frame: the rendered Reel is checked for a whole face in each speech piece from
    # a face-framed clip (at most face_checks_max pieces, frames face_check_px wide and half
    # that); it passes when this share of pieces shows one (a turned head is missed at times).
    face_share_min: float = Field(default=0.8, ge=0, le=1)
    face_check_px: int = Field(default=1080, ge=180)
    face_checks_max: int = Field(default=24, ge=1)


class ProofreadStyle(BaseModel):
    """GWDG fixes misheard words (names, terms) one word for one word; timing is kept."""

    enabled: bool = False
    word_list: str = ""  # file of names and terms spelled right, next to the style file
    second_opinion: bool = True  # also send the audio to GWDG Whisper and show its text
    transcription_model: str = "whisper-large-v3"
    max_audio_s: float = Field(default=600, gt=0)  # longer audio: no second opinion
    # A fix not on the word list needs the second opinion to have heard the new word, and to
    # look this much like the word it replaces (difflib ratio): no rewrites.
    min_similarity: float = Field(default=0.4, ge=0, le=1)
    # A sentence is noise, not speech, when its mean word probability is under
    # unheard_max_probability and the second opinion heard under unheard_max_share of its
    # words: it is left out (0 = off).
    unheard_max_probability: float = Field(default=0.0, ge=0, le=1)
    unheard_max_share: float = Field(default=0.25, ge=0, le=1)


class VoiceStyle(BaseModel):
    """Voice cleanup before levelling, for Reels with speech (ffmpeg filters; 0 = off)."""

    enabled: bool = False
    highpass_hz: float = Field(default=80, ge=0)  # rumble, handling noise, wind thumps
    denoise_db: float = Field(default=12, ge=0, le=97)  # afftdn noise reduction
    denoise_floor_db: float = Field(default=-50, ge=-80, le=-20)  # afftdn starting noise floor
    deess: float = Field(default=0.0, ge=0, le=1)  # deesser intensity
    compress_ratio: float = Field(default=1.0, ge=1, le=20)  # 1 = off
    compress_threshold_db: float = Field(default=-24, le=0)
    presence_db: float = Field(default=0.0, ge=-12, le=12)  # lift around 3 kHz: clarity


class ColorStyle(BaseModel):
    """HDR (PQ/HLG) clips are tone mapped to bt709 SDR before the grade (SPEC 30)."""

    # ffmpeg tonemap curve; "none" leaves HDR clips washed out. mobius kept mid-tones closest
    # to the SDR picture on PQ and HLG test clips (hable came out ~20% darker on PQ).
    tonemap: Literal["mobius", "hable", "reinhard", "clip", "none"] = "mobius"
    npl: float = Field(default=100, gt=0)  # nits that map to SDR white before the curve
    desat: float = Field(default=0.0, ge=0)  # desaturate highlights above this; 0 = off


class GradeStyle(BaseModel):
    """The colour grade, applied to the whole Reel before captions and graphics are drawn."""

    enabled: bool = False
    contrast: float = Field(default=1.0, ge=0.5, le=2.0)  # 1 = as shot
    saturation: float = Field(default=1.0, ge=0.0, le=2.0)
    brightness: float = Field(default=0.0, ge=-0.3, le=0.3)
    gamma: float = Field(default=1.0, ge=0.5, le=2.0)  # above 1 lifts the shadows
    temperature: float = Field(default=6500, ge=2000, le=12000)  # kelvin; lower = warmer
    vignette: float = Field(default=0.0, ge=0.0, le=1.2)  # lens angle in radians; 0 = off
    sharpen: float = Field(default=0.0, ge=0.0, le=1.5)  # unsharp luma amount; 0 = off
    # A .cube 3D LUT (relative to the style file's folder) replaces contrast, saturation,
    # brightness, gamma and temperature; missing: a warning and those are used (SPEC 31).
    lut: str = ""
    lut_strength: float = Field(default=1.0, ge=0.0, le=1.0)  # mix with the ungraded picture
    grain: float = Field(default=0.0, ge=0.0, le=20.0)  # temporal luma grain; 3 = subtle


class CueStyle(BaseModel):
    """Motion-graphic cues (SPEC 37): keyword pops and stat cards, drawn in the safe zone."""

    enabled: bool = True
    llm: bool = True  # GWDG picks the pop words and cards (rules when it can't)
    pops_per_min: float = Field(default=3.0, ge=0)  # 0 turns keyword pops off
    pop_s: float = Field(default=1.0, gt=0)
    pop_gap_s: float = Field(default=4.0, ge=0)  # output seconds between pops at least
    pop_font_size: int = Field(default=120, ge=20)
    pop_y: float = Field(default=0.30, ge=0, le=1)  # pop centre: share down the safe zone
    cards_max: int = Field(default=2, ge=0)
    card_s: float = Field(default=2.0, gt=0)
    card_font_size: int = Field(default=72, ge=20)
    card_y: float = Field(default=0.06, ge=0, le=1)  # card top: share down the safe zone
    card_box_color: str = "#111111"
    card_box_opacity: float = Field(default=0.7, ge=0, le=1)
    ramp_s: float = Field(default=0.6, ge=0)  # speed ramp into slow motion


class StabilizeStyle(BaseModel):
    """Shaky scenery is steadied with vid.stab (SPEC 32): only used centre-crop clips, never
    face-tracked ones (steadying a selfie makes the face swim)."""

    enabled: bool = True
    # mean shake (ShotSample units) over the used part above which a clip is steadied; steady
    # scenery measured 0.02-0.11, a handheld walk 0.95, walking with a phone 3-8
    shake_threshold: float = Field(default=0.3, ge=0)
    shakiness: int = Field(default=5, ge=1, le=10)  # vidstabdetect: how shaky the video is
    accuracy: int = Field(default=15, ge=1, le=15)
    smoothing: int = Field(default=15, ge=0)  # frames each side the camera path is averaged
    optzoom: Literal[0, 1, 2] = 1  # 1: one fixed zoom that hides the moving borders
    interpol: Literal["no", "linear", "bilinear", "bicubic"] = "bicubic"


class ShotStyle(BaseModel):
    """How scenery is judged: GWDG rates and describes each clip; shake is measured here."""

    enabled: bool = False
    vision: bool = True  # ask GWDG's vision model for a look score and a description per clip
    stills_per_clip: int = Field(default=6, ge=1, le=16)
    sample_fps: float = Field(default=10, gt=0, le=30)  # shake: frames per second compared
    analysis_px: int = Field(default=192, ge=64, le=640)  # shake: frames scaled to this square
    # Window choice: cost = mean shake + center_weight * distance from the middle (share of
    # the stretch), so steady stretches tie towards the middle.
    center_weight: float = Field(default=0.05, ge=0)


class BrollStyle(BaseModel):
    """B-roll from `--broll <folder>`, shown over the talk where it matches what is said."""

    enabled: bool = True
    lead_s: float = Field(default=0.2, ge=0)  # starts this long after the sentence's first word
    min_s: float = Field(default=1.2, gt=0)  # shorter room: no b-roll there
    max_s: float = Field(default=3.0, gt=0)
    per_min: float = Field(default=6.0, gt=0)  # at most this many per minute of Reel
    stills: int = Field(default=3, ge=1, le=8)  # stills of a video sent to GWDG to describe it
    fade_s: float = Field(default=0.15, ge=0)  # fades in and out over the talk


class PostStyle(BaseModel):
    """The post kit written next to a final Reel: cover image and post text."""

    enabled: bool = True
    cover_candidates: int = Field(default=6, ge=1, le=12)  # frames GWDG chooses the cover from
    max_hashtags: int = Field(default=8, ge=0, le=30)  # Instagram allows 30
    max_caption_chars: int = Field(default=600, ge=50, le=2200)


Bezier = tuple[float, float, float, float]  # CSS cubic-bezier(x1, y1, x2, y2)


class CompositorStyle(BaseModel):
    """The Remotion compositor (SPEC 38): look of the camera, captions and overlays."""

    punch_ease: Bezier = (0.33, 0.0, 0.2, 1.0)  # zoom punches in and out
    drift_ease: Bezier = (0.45, 0.0, 0.55, 1.0)  # Ken Burns drifts over scenes
    active_scale: float = Field(default=1.12, ge=1, le=1.6)  # the spoken word, sprung
    caption_rise_px: int = Field(default=24, ge=0)  # a caption springs up this far
    scrim_opacity: float = Field(default=0.55, ge=0, le=1)  # 0 = no scrim behind captions
    scrim_height: float = Field(default=0.34, gt=0, le=1)  # share of the frame, from the bottom
    progress_bar: bool = True
    progress_px: int = Field(default=6, ge=1)
    card_slide_px: int = Field(default=160, ge=0)  # stat cards slide in from the left
    pop_from: float = Field(default=0.55, gt=0, le=1)  # keyword pops spring from this scale
    whip_blur_px: float = Field(default=60, ge=0)  # whip-pan smear at its fastest
    blur_px: float = Field(default=40, ge=0)  # directional-blur transition at its start
    scale_fade_from: float = Field(default=1.15, ge=1)  # zoom transition starts this big
    plate_crf: int = Field(default=12, ge=0, le=30)  # ffmpeg plates (x264, kept for reruns)
    video_crf: int = Field(default=10, ge=1, le=30)  # Remotion's output, re-encoded after
    concurrency: int | None = Field(default=None, ge=1)  # Remotion browser tabs; None: its own
    timeout_s: int = Field(default=3600, gt=0)


class CameraMove(BaseModel):
    """A zoom over the plate, frames relative to the piece's first frame. Punches add up
    (scale is the peak, eased in and out over `ramp`); a drift goes from scale_from to
    scale_to and multiplies the result."""

    kind: Literal["punch", "drift"]
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    scale_from: float = Field(default=1.0, ge=1)
    scale_to: float = Field(ge=1)
    ramp: int = Field(default=0, ge=0)


class PlateProps(BaseModel):
    """One piece: its ffmpeg plate, where it plays, and the camera over it."""

    src: str  # file in the public folder
    start: int = Field(ge=0)  # composition frame of its first frame
    frames: int = Field(ge=1)
    width: int = Field(gt=0)  # plate pixels
    height: int = Field(gt=0)
    box_width: float = Field(gt=0)  # zoom-1 crop box in plate pixels (fills the canvas)
    box_height: float = Field(gt=0)
    track: list[tuple[float, float]] = Field(min_length=1)  # box top-left per frame (1: still)
    anchor_y: float = Field(default=0.5, ge=0, le=1)  # zooms keep this height of the box still
    moves: list[CameraMove] = Field(default_factory=list)
    transition: Literal["none", "crossfade", "dip", "zoom", "whip", "blur"] = "none"
    overlap: int = Field(default=0, ge=0)  # frames it plays over the piece before


class CaptionWordProps(BaseModel):
    text: str
    start: int = Field(ge=0)  # frame it is spoken (lit from here to the next word)
    accent: bool = False


class CaptionProps(BaseModel):
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    lines: list[list[CaptionWordProps]] = Field(min_length=1)
    font_size: int = Field(gt=0)
    pop: float = Field(default=1.0, ge=1)  # accent pop scale


class OverlayProps(BaseModel):
    kind: Literal["keyword_pop", "stat_card"]
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    text: str


class BrollProps(BaseModel):
    src: str
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    photo: bool = False
    fade: int = Field(default=0, ge=0)


class TitleProps(BaseModel):
    lines: list[str] = Field(min_length=1)
    font_size: int = Field(gt=0)
    top: float  # canvas px
    end: int = Field(ge=0)
    fade_in: int = Field(default=0, ge=0)
    fade_out: int = Field(default=0, ge=0)
    outline_px: float = Field(default=0, ge=0)
    blur: float = Field(default=0, ge=0)


class CompositorProps(BaseModel):
    """compositor/props.json: everything the Remotion composition draws. Times are frames
    of the composition, positions canvas pixels (1080x1920)."""

    fps: float = Field(gt=0)
    frames: int = Field(ge=1)
    width: int = 1080
    height: int = 1920
    font_src: str  # caption font file in the public folder
    font_family: str
    safe_left: float
    safe_top: float
    safe_right: float
    safe_bottom: float
    caption_color: str
    highlight_color: str
    highlight: bool
    accent_color: str
    outline_color: str
    outline_px: float
    shadow_px: float
    line_spacing: float
    captions_reserve: float  # canvas px above the safe bottom kept for captions
    look: CompositorStyle
    pop_font_size: int
    pop_y: float  # canvas px, the pop's centre
    card_font_size: int
    card_box_color: str
    card_box_opacity: float
    vignette: float = 0.0  # lens angle (radians) as in the grade; 0 = none
    plates: list[PlateProps] = Field(min_length=1)
    captions: list[CaptionProps] = Field(default_factory=list)
    overlays: list[OverlayProps] = Field(default_factory=list)
    broll: list[BrollProps] = Field(default_factory=list)
    title: TitleProps | None = None


class Style(BaseModel):
    """The style guide, loaded from config/style.yaml, with a mood's overrides merged in."""

    transcription: TranscriptionStyle
    pacing: PacingStyle
    captions: CaptionStyle
    safe_zone: SafeZone
    render: RenderStyle
    framing: FramingStyle
    motion: MotionStyle
    transitions: TransitionStyle = Field(default_factory=TransitionStyle)
    graphics: GraphicsStyle = Field(default_factory=GraphicsStyle)
    voice: VoiceStyle = Field(default_factory=VoiceStyle)
    grade: GradeStyle = Field(default_factory=GradeStyle)
    color: ColorStyle = Field(default_factory=ColorStyle)
    shots: ShotStyle = Field(default_factory=ShotStyle)
    stabilize: StabilizeStyle = Field(default_factory=StabilizeStyle)
    cues: CueStyle = Field(default_factory=CueStyle)
    compositor: CompositorStyle = Field(default_factory=CompositorStyle)
    broll: BrollStyle = Field(default_factory=BrollStyle)
    post: PostStyle = Field(default_factory=PostStyle)
    proofread: ProofreadStyle = Field(default_factory=ProofreadStyle)
    llm: LLMStyle
    watch: WatchStyle
    eval: EvalStyle
    mood: str | None = None  # set by the loader
    base_dir: str = ""  # set by the loader: folder of the style file, for relative paths


class Segment(BaseModel):
    """A kept stretch of the source, in (joined) source seconds."""

    start: float = Field(ge=0)
    end: float = Field(ge=0)
    kind: Literal["speech", "scene"] = "speech"  # scenes are speechless picture, cut at ends only
    speed: float = Field(default=1.0, gt=0, le=1)  # below 1: slow motion (scenes only)
    beat: Literal["hook", "build", "payoff"] | None = None  # its place in the story arc

    @model_validator(mode="after")
    def _positive(self) -> Segment:
        if self.end <= self.start:
            raise ValueError(f"segment ends ({self.end}) at or before it starts ({self.start})")
        return self

    @property
    def duration(self) -> float:
        """Source seconds."""
        return self.end - self.start

    @property
    def played(self) -> float:
        """Seconds it takes in the Reel (longer when slowed)."""
        return (self.end - self.start) / self.speed


class CaptionChunk(BaseModel):
    """Text shown together. Times are source seconds; render maps them to output time."""

    start: float = Field(ge=0)
    end: float = Field(ge=0)
    lines: list[str] = Field(min_length=1)
    word_indices: list[int] = Field(min_length=1)  # into Transcript.words
    word_starts: list[float] = Field(default_factory=list)  # source seconds, one per shown word


class Transition(BaseModel):
    """A crossfade, dip, zoom, whip or blur between segments[after] and segments[after + 1].
    The two overlap by `duration_s`, so the Reel is that much shorter (render may shorten it)."""

    after: int = Field(ge=0)
    kind: TransitionKind
    duration_s: float = Field(gt=0)


class ShotSample(BaseModel):
    """Camera shake around joined source time t: frame-to-frame change of the global shift,
    in pixels of a `shots.analysis_px` frame."""

    t: float
    shake: float = Field(ge=0)


class ClipShots(BaseModel):
    clip: int = Field(ge=0)
    description: str = ""
    look: float | None = Field(default=None, ge=0, le=10)  # GWDG's rating; None = not asked
    samples: list[ShotSample] = Field(default_factory=list)  # clips without speech only


class Shots(BaseModel):
    """Stored as jobs/<id>/shots.json by the plan stage: what each clip looks like."""

    clips: list[ClipShots] = Field(default_factory=list)


class BrollShot(BaseModel):
    """A b-roll file shown over the talk from `start` to `end` (joined source time, inside one
    speech segment); the voice and captions carry on underneath."""

    path: str
    start: float = Field(ge=0)
    end: float = Field(ge=0)
    clip_start: float = Field(default=0.0, ge=0)  # seconds into the file (photos: 0)
    photo: bool = False
    description: str = ""

    @model_validator(mode="after")
    def _positive(self) -> BrollShot:
        if self.end <= self.start:
            raise ValueError(f"b-roll ends ({self.end}) at or before it starts ({self.start})")
        return self


class Accent(BaseModel):
    """A highlighted word in captions[chunk]: lines[line].split(" ")[word]."""

    chunk: int = Field(ge=0)
    line: int = Field(ge=0)
    word: int = Field(ge=0)


CueKind = Literal["zoom_punch", "keyword_pop", "stat_card", "broll_cut", "speed_ramp"]


class Cue(BaseModel):
    """A motion-graphic cue from start to end (joined source seconds), anchored to a word
    (`word`, Transcript index) or a scene start."""

    kind: CueKind
    start: float = Field(ge=0)
    end: float = Field(ge=0)
    word: int | None = None
    text: str = ""  # keyword_pop: the word; stat_card: the card; broll_cut: what it shows
    scale: float = Field(default=1.0, ge=1)  # zoom_punch
    speed: float = Field(default=1.0, gt=0, le=1)  # speed_ramp: the slow speed it reaches
    ramp_s: float = Field(default=0.0, ge=0)  # zoom_punch / speed_ramp: easing in

    @model_validator(mode="after")
    def _positive(self) -> Cue:
        if self.end <= self.start:
            raise ValueError(f"cue ends ({self.end}) at or before it starts ({self.start})")
        return self


class EditPlan(BaseModel):
    """Stored as jobs/<id>/edit_plan.json. Segments are in output order."""

    segments: list[Segment] = Field(min_length=1)
    captions: list[CaptionChunk]
    dropped_words: list[int] = Field(default_factory=list)  # fillers removed, Transcript indices
    hook: Segment | None = None  # set by M5
    source: str = "rules"  # "rules" or "llm" (M5)
    transitions: list[Transition] = Field(default_factory=list)
    emphasis: list[int] = Field(default_factory=list)  # key-point caption chunks, by index
    accents: list[Accent] = Field(default_factory=list)
    broll: list[BrollShot] = Field(default_factory=list)
    cues: list[Cue] | None = None  # None: planned before cues existed

    @property
    def duration(self) -> float:
        return sum(s.played for s in self.segments)


class StoryPick(BaseModel):
    """The LLM's choice, by sentence number: the hook goes first, then `keep` in story order."""

    hook: list[int] = Field(min_length=1)
    keep: list[int] = Field(default_factory=list)
    reason: str = ""


class CachedAnswer(BaseModel):
    """Any model answer kept in the job folder (llm/<name>.json): reused while the model,
    prompt and attached media are unchanged; --refresh-llm asks again."""

    prompt_sha256: str = Field(min_length=64, max_length=64)
    model: str
    answer: dict[str, Any]


class CachedPick(BaseModel):
    """An LLM answer kept in the job folder (llm_pick.json) so reruns don't ask again."""

    prompt_sha256: str = Field(min_length=64, max_length=64)
    model: str
    pick: StoryPick


class CropBox(BaseModel):
    x: int = Field(ge=0)
    y: int = Field(ge=0)
    width: int = Field(gt=0)
    height: int = Field(gt=0)


class FacePoint(BaseModel):
    """Smoothed face centre at source time t, in upright source pixels."""

    t: float = Field(ge=0)
    x: float
    y: float


class Zoom(BaseModel):
    """A gentle punch-in between start and end (source seconds)."""

    start: float = Field(ge=0)
    end: float = Field(ge=0)
    scale: float = Field(ge=1)
    ramp_s: float = Field(ge=0)


class Drift(BaseModel):
    """A slow, steady scale change from scale_from to scale_to between start and end."""

    start: float = Field(ge=0)
    end: float = Field(ge=0)
    scale_from: float = Field(ge=1)
    scale_to: float = Field(ge=1)


class Framing(BaseModel):
    """Stored as jobs/<id>/framing.json. Pixel values are in the upright source frame.

    `crop` is the full 9:16 box at zoom 1. With a face path the box follows the face,
    keeping it at `face_target_y` of the box height when the frame allows.
    """

    source_width: int = Field(gt=0)
    source_height: int = Field(gt=0)
    crop: CropBox
    method: str = "center"  # "center", "face" or "group" (two people, framed together)
    path: list[FacePoint] = Field(default_factory=list)
    face_target_y: float = 0.5
    base_scale: float = Field(default=1.0, ge=1)
    zooms: list[Zoom] = Field(default_factory=list)
    drifts: list[Drift] = Field(default_factory=list)
    shake: float | None = None  # mean camera shake over the used part (centre crops)
    stabilize: str = ""  # vid.stab motion file, relative to the job folder; "" = as shot


class JobFraming(BaseModel):
    """Stored as jobs/<id>/framing.json: one Framing per clip, in clip order. Path and zoom
    times are joined source seconds, like every other stage time."""

    clips: list[Framing] = Field(min_length=1)

    @model_validator(mode="before")
    @classmethod
    def _one_clip_file(cls, data: object) -> object:
        """framing.json from before multi-clip support holds one Framing."""
        if isinstance(data, dict) and "clips" not in data and "crop" in data:
            return {"clips": [data]}
        return data


class Output(BaseModel):
    path: str
    kind: str  # "final" or "preview"
    width: int
    height: int
    duration_s: float
    fps: float | None = None  # None in jobs made before output formats


class EvalReport(BaseModel):
    """Scores for one finished job. Stored as jobs/<id>/evals/<label>.json."""

    job_id: str
    label: str
    created_at: datetime = Field(default_factory=utc_now)
    style_digest: str  # sha256 of the merged style the job was scored with
    kind: str  # "final" or "preview"
    hard: dict[str, bool]  # SPEC checks: pass or fail
    metrics: dict[str, float]  # soft numbers for tuning; ones that can't be computed are left out
    skipped: list[str] = Field(default_factory=list)  # checks left out, with the reason


class PostKit(BaseModel):
    """Stored as jobs/<id>/post.json: what to post with the Reel."""

    caption: str
    hashtags: list[str] = Field(default_factory=list)
    cover_time_s: float = Field(ge=0)  # Reel time of the cover frame
    cover_path: str
    text_path: str
    source: str = "rules"  # "llm" when GWDG wrote the text


class Verdict(BaseModel):
    """The user's comparison of this Reel with their own edit (jobs/<id>/evals/verdicts.json)."""

    created_at: datetime = Field(default_factory=utc_now)
    winner: Literal["reelbox", "mine", "tie"]
    note: str = ""
    style_digest: str = ""


class Verdicts(BaseModel):
    verdicts: list[Verdict] = Field(default_factory=list)


class ClipSet(BaseModel):
    """A tuning set (tuning/clips.yaml): finished jobs to score, kept apart as tune / held out.

    Lists job ids only; the recordings stay local and are never committed."""

    jobs_dir: str | None = None  # default: the --jobs-dir given to reelbox
    tune: list[str] = Field(min_length=1)
    held_out: list[str] = Field(default_factory=list)
