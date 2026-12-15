"""Small client for an OpenAI-compatible chat API (GWDG / SAIA by default).

Today only text goes out (GWDG may also get media: SPEC, GWDG first). The API key is
read from the environment variable named in the style guide and is never written anywhere.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from reelbox.contracts import LLMStyle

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

    def chat_json(self, system: str, user: str, model: str | None = None) -> dict[str, Any]:
        """Ask the model and return the JSON object in its answer."""
        payload = {
            "model": model or self.style.plan_model,
            "temperature": self.style.temperature,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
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
