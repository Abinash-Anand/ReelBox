import json
import urllib.error
from email.message import Message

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
