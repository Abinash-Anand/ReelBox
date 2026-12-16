import json
import urllib.error
from email.message import Message
from pathlib import Path

import pytest

from reelbox.contracts import LLMStyle
from reelbox.llm import LLMClient, LLMError, extract_json

STYLE = LLMStyle(
    enabled=True,
    base_url="https://llm.example/v1/",
    plan_model="test-model",
    api_key_env="REELBOX_TEST_KEY",
    temperature=0.2,
    timeout_s=5,
    max_retries=2,
)


def reply(content: str) -> bytes:
    return json.dumps({"choices": [{"message": {"content": content}}]}).encode()


def http_error(code: int, retry_after: str | None = None) -> urllib.error.HTTPError:
    headers = Message()
    if retry_after:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError("https://llm.example", code, "err", headers, None)


class FakeTransport:
    def __init__(self, *answers: bytes | Exception) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[str, dict[str, object], dict[str, str]]] = []

    def __call__(self, url: str, body: bytes, headers: dict[str, str], timeout: float) -> bytes:
        self.calls.append((url, json.loads(body), headers))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def client(transport: FakeTransport, waits: list[float] | None = None) -> LLMClient:
    sleeps = waits if waits is not None else []
    return LLMClient(STYLE, "secret", transport=transport, sleep=sleeps.append)


def test_extract_json_skips_think_and_fences() -> None:
    text = '<think>maybe {"hook": [9]}</think>\n```json\n{"hook": [2], "keep": [3]}\n```'
    assert extract_json(text) == {"hook": [2], "keep": [3]}
    with pytest.raises(LLMError):
        extract_json("no json here [1, 2]")


def test_sends_model_messages_and_key() -> None:
    transport = FakeTransport(reply('{"ok": true}'))
    assert client(transport).chat_json("sys", "user") == {"ok": True}
    url, body, headers = transport.calls[0]
    assert url == "https://llm.example/v1/chat/completions"
    assert body["model"] == "test-model"
    assert [m["role"] for m in body["messages"]] == ["system", "user"]  # type: ignore[attr-defined]
    assert headers["Authorization"] == "Bearer secret"


def test_retries_rate_limits_and_server_errors() -> None:
    waits: list[float] = []
    transport = FakeTransport(
        http_error(429, retry_after="7"), urllib.error.URLError("down"), reply('{"a": 1}')
    )
    assert client(transport, waits).chat_json("s", "u") == {"a": 1}
    assert waits == [7.0, 2.0]


def test_gives_up_after_max_retries() -> None:
    transport = FakeTransport(http_error(503), http_error(502), http_error(500))
    with pytest.raises(LLMError, match="3 tries"):
        client(transport).chat_json("s", "u")


def test_bad_key_and_unknown_model_fail_fast_with_hints() -> None:
    with pytest.raises(LLMError, match="REELBOX_TEST_KEY") as error:
        client(FakeTransport(http_error(401))).chat_json("s", "u")
    assert "secret" not in str(error.value)
    with pytest.raises(LLMError, match="plan_model"):
        client(FakeTransport(http_error(404))).chat_json("s", "u")


def test_from_env_needs_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("REELBOX_TEST_KEY", raising=False)
    assert LLMClient.from_env(STYLE) is None
    monkeypatch.setenv("REELBOX_TEST_KEY", "k")
    assert LLMClient.from_env(STYLE) is not None


def test_attachments_go_as_image_and_video_parts() -> None:
    from reelbox.llm import Attachment

    transport = FakeTransport(reply('{"score": 7}'))
    answer = client(transport).chat_json(
        "sys", "rate it", "vis", [Attachment("image", b"jpg"), Attachment("video", b"mp4")]
    )
    assert answer == {"score": 7}
    sent = transport.calls[0][1]
    assert sent["model"] == "vis"
    messages = sent["messages"]
    assert isinstance(messages, list)
    text, image, video = messages[1]["content"]
    assert text == {"type": "text", "text": "rate it"}
    assert image["image_url"]["url"] == "data:image/jpeg;base64,anBn"
    assert video["video_url"]["url"] == "data:video/mp4;base64,bXA0"


def test_answers_are_saved_and_reused_until_the_media_changes(tmp_path: Path) -> None:
    from reelbox.llm import Attachment, ask_cached

    transport = FakeTransport(reply('{"n": 1}'), reply('{"n": 2}'), reply('{"n": 3}'))
    c = client(transport)
    still = [Attachment("image", b"a")]
    assert ask_cached(c, tmp_path, "shot0", "s", "u", "vis", still) == {"n": 1}
    assert ask_cached(c, tmp_path, "shot0", "s", "u", "vis", still) == {"n": 1}
    assert ask_cached(None, tmp_path, "shot0", "s", "u", "vis", still) == {"n": 1}
    assert (tmp_path / "llm" / "shot0.json").is_file()
    other = [Attachment("image", b"b")]
    assert ask_cached(c, tmp_path, "shot0", "s", "u", "vis", other) == {"n": 2}
    assert ask_cached(c, tmp_path, "shot0", "s", "u", "vis", other, refresh=True) == {"n": 3}
    assert ask_cached(None, tmp_path, "other", "s", "u", "vis") is None
    assert len(transport.calls) == 3
