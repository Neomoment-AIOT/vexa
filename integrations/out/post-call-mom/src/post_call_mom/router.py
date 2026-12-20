"""Client for our own LLM router (DeepSeek / ZAI behind an OpenAI-compatible /chat/completions).

Anthropic and OpenAI endpoints and models are refused at construction: this pipeline must never
spend those keys. The API key is held privately and never appears in an error, a log or a repr.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

from .errors import ConfigError, RouterError

_FORBIDDEN_HOSTS = ("anthropic.com", "openai.com", "claude.ai")
_FORBIDDEN_MODEL = re.compile(r"(^|/)(claude|anthropic|openai|gpt-|o\d)", re.I)


def _urllib_post(url: str, body: bytes, headers: dict, timeout: float):
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RouterError(f"router unreachable: {type(e).__name__}") from None


class RouterClient:
    def __init__(self, *, base_url: str, api_key: str, model: str, http_post=_urllib_post,
                 timeout: float = 180.0, temperature: float = 0.2):
        if not base_url or not model:
            raise ConfigError("router base_url and model are required")
        if any(h in base_url.lower() for h in _FORBIDDEN_HOSTS):
            raise ConfigError("router base_url points at a forbidden provider")
        if _FORBIDDEN_MODEL.search(model):
            raise ConfigError(f"model {model!r} is a forbidden provider's model")
        self._url = base_url.rstrip("/") + "/chat/completions"
        self.__key = api_key or ""
        self.model = model
        self._post = http_post
        self._timeout = timeout
        self._temperature = temperature

    def __repr__(self):
        return f"RouterClient(url={self._url!r}, model={self.model!r}, key=***)"

    def _scrub(self, text: str) -> str:
        return text.replace(self.__key, "***") if self.__key else text

    def complete(self, messages: list[dict]) -> str:
        body = json.dumps({"model": self.model, "messages": messages,
                           "temperature": self._temperature}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.__key:
            headers["Authorization"] = f"Bearer {self.__key}"
        status, raw = self._post(self._url, body, headers, self._timeout)
        text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
        if status != 200:
            raise RouterError(f"router HTTP {status}: {self._scrub(text)[:200]}")
        try:
            return json.loads(text)["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise RouterError(f"router reply not in chat-completions shape: {self._scrub(text)[:200]}")
