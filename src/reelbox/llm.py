"""Small client for an OpenAI-compatible chat API (GWDG / SAIA by default).

Text, stills and short clips go out (GWDG first: SPEC). The API key is read from the
environment variable named in the style guide and is never written anywhere. Every answer
is kept in the job folder (`ask_cached`).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from reelbox.contracts import CachedAnswer, LLMStyle
from reelbox.store import load_artifact, save_artifact

ANSWERS_DIR = "llm"  # in the job folder


@dataclass(frozen=True)
class Attachment:
    """A still (JPEG) or a short clip (MP4) sent with the question."""

    kind: Literal["image", "video"]
    data: bytes

    def part(self) -> dict[str, Any]:
        encoded = base64.b64encode(self.data).decode()
        if self.kind == "image":
            return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{encoded}"}}
        return {"type": "video_url", "video_url": {"url": f"data:video/mp4;base64,{encoded}"}}

# (url, body, headers, timeout_s) -> response body. Raises urllib errors like urlopen does.
Transport = Callable[[str, bytes, dict[str, str], float], bytes]

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_MAX_WAIT_S = 30.0


class LLMError(Exception):
    """The model could not give a usable answer. The message is safe to show the user."""


def _urlopen(url: str, body: bytes, headers: dict[str, str], timeout_s: float) -> bytes:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=timeout_s) as response:
        data: bytes = response.read()
        return data


def extract_json(text: str) -> dict[str, Any]:
    """The first JSON object in a reply, ignoring <think> blocks and code fences."""
    cleaned = _THINK.sub("", text)
    start = cleaned.find("{")
    while start != -1:
        try:
            value, _ = json.JSONDecoder().raw_decode(cleaned[start:])
        except json.JSONDecodeError:
            start = cleaned.find("{", start + 1)
            continue
        if isinstance(value, dict):
            return value
        start = cleaned.find("{", start + 1)
    raise LLMError("The model's answer had no JSON object in it.")


class LLMClient:
    def __init__(
        self,
        style: LLMStyle,
        api_key: str,
        transport: Transport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.style = style
        self._api_key = api_key
        self._transport = transport or _urlopen
        self._sleep = sleep

    @classmethod
    def from_env(cls, style: LLMStyle) -> LLMClient | None:
        """A client when the key's environment variable is set, else None."""
        key = os.environ.get(style.api_key_env, "").strip()
        return cls(style, key) if key else None

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        url = self.style.base_url.rstrip("/") + "/chat/completions"
        body = json.dumps(payload).encode()
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        last = ""
        for attempt in range(self.style.max_retries + 1):
            wait = min(2.0**attempt, _MAX_WAIT_S)
            try:
                raw = self._transport(url, body, headers, self.style.timeout_s)
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise LLMError("The model API sent an answer that is not a JSON object.")
                return data
            except urllib.error.HTTPError as error:
                if error.code in (401, 403):
                    raise LLMError(
                        f"The model API refused the key (HTTP {error.code}). "
                        f"Check {self.style.api_key_env}."
                    ) from None
                if error.code == 404:
                    raise LLMError(
                        f"The model API has no model '{payload['model']}' (HTTP 404). "
                        "Set llm.plan_model in the style file to one from /v1/models."
                    ) from None
                if error.code != 429 and error.code < 500:
                    raise LLMError(
                        f"The model API rejected the request (HTTP {error.code})."
                    ) from None
                last = f"HTTP {error.code}"
                retry_after = error.headers.get("Retry-After") if error.headers else None
                if retry_after and retry_after.strip().isdigit():
                    wait = min(float(retry_after), _MAX_WAIT_S)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
                last = type(error).__name__
            except json.JSONDecodeError:
                last = "an answer that is not JSON"
            if attempt < self.style.max_retries:
                self._sleep(wait)
        raise LLMError(
            f"The model API did not answer after {self.style.max_retries + 1} tries ({last})."
        )

    def chat_json(
        self, system: str, user: str, model: str | None = None,
        attachments: Sequence[Attachment] = (),
    ) -> dict[str, Any]:
        """Ask the model (with stills or clips attached) and return the JSON in its answer."""
        content: str | list[dict[str, Any]] = user
        if attachments:
            content = [{"type": "text", "text": user}, *(a.part() for a in attachments)]
        payload = {
            "model": model or self.style.plan_model,
            "temperature": self.style.temperature,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": content},
            ],
        }
        data = self._post(payload)
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise LLMError("The model API's answer had no message in it.") from None
        if not isinstance(content, str):
            raise LLMError("The model API's answer had no text in it.")
        return extract_json(content)

    def transcribe_text(self, audio: bytes, model: str) -> str:
        """Speech to text with the API's audio endpoint (WAV in, plain text out)."""
        boundary = "reelbox" + hashlib.sha256(audio).hexdigest()[:16]
        body = b"".join([
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\n"
            f"{model}\r\n".encode(),
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
            f"filename=\"audio.wav\"\r\nContent-Type: audio/wav\r\n\r\n".encode(),
            audio, f"\r\n--{boundary}--\r\n".encode(),
        ])
        url = self.style.base_url.rstrip("/") + "/audio/transcriptions"
        headers = {"Authorization": f"Bearer {self._api_key}",
                   "Content-Type": f"multipart/form-data; boundary={boundary}"}
        try:
            raw = self._transport(url, body, headers, self.style.timeout_s)
            text = json.loads(raw).get("text")
        except urllib.error.HTTPError as error:
            raise LLMError(f"The transcription API refused the request (HTTP {error.code}).") \
                from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError,
                AttributeError) as error:
            raise LLMError(f"The transcription API did not answer ({type(error).__name__}).") \
                from None
        if not isinstance(text, str):
            raise LLMError("The transcription API's answer had no text in it.")
        return text


class Asker(Protocol):
    """What `ask_cached` needs: LLMClient, or a fake in tests."""

    def chat_json(self, system: str, user: str, model: str | None = None,
                  attachments: Sequence[Attachment] = ()) -> dict[str, Any]: ...


def _digest(*parts: bytes) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update(hashlib.sha256(part).digest())
    return h.hexdigest()


def _cached(
    folder: Path, name: str, key: str, model: str, refresh: bool,
    ask: Callable[[], dict[str, Any]] | None,
) -> dict[str, Any] | None:
    rel = f"{ANSWERS_DIR}/{name}.json"
    if not refresh and (folder / rel).is_file():
        try:
            saved = load_artifact(folder, rel, CachedAnswer)
        except (ValueError, OSError):
            saved = None
        if saved is not None and saved.prompt_sha256 == key:
            return saved.answer
    if ask is None:
        return None
    answer = ask()
    (folder / ANSWERS_DIR).mkdir(parents=True, exist_ok=True)
    save_artifact(folder, rel, CachedAnswer(prompt_sha256=key, model=model, answer=answer))
    return answer


def ask_cached(
    client: Asker | None, folder: Path, name: str, system: str, user: str, model: str,
    attachments: Sequence[Attachment] = (), refresh: bool = False,
) -> dict[str, Any] | None:
    """The model's JSON answer, from `<folder>/llm/<name>.json` while the model, prompt and
    media are unchanged, else asked now and saved. None when there is no client and no
    saved answer. Raises LLMError when asking fails."""
    key = _digest(model.encode(), system.encode(), user.encode(),
                  *(a.kind.encode() + a.data for a in attachments))
    ask = None if client is None else (
        lambda: client.chat_json(system, user, model, attachments))
    return _cached(folder, name, key, model, refresh, ask)


class Transcriber(Protocol):
    """What `transcribe_cached` needs: LLMClient, or a fake in tests."""

    def transcribe_text(self, audio: bytes, model: str) -> str: ...


def transcribe_cached(
    client: Transcriber | None, folder: Path, name: str, audio: bytes, model: str,
    refresh: bool = False,
) -> str | None:
    """GWDG Whisper's text for this audio (WAV), saved like a chat answer."""
    key = _digest(model.encode(), audio)
    ask = None if client is None else (
        lambda: {"text": client.transcribe_text(audio, model)})
    answer = _cached(folder, name, key, model, refresh, ask)
    text = None if answer is None else answer.get("text")
    return text if isinstance(text, str) else None
