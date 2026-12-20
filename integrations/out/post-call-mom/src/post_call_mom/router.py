"""Client for our own LLM router (DeepSeek, then ZAI — both OpenAI-compatible /chat/completions).

Anthropic and OpenAI endpoints and models are refused at construction: this pipeline must never
spend those keys. The API key is held privately and never appears in an error, a log or a repr.

Defaults (each overridable from the environment):

- primary  ``MOM_LLM_ROUTER_URL`` = https://api.deepseek.com/chat/completions,
  ``MOM_LLM_MODEL`` = deepseek-chat, key ``MOM_LLM_ROUTER_KEY`` or ``DEEPSEEK_API_KEY``;
- fallback ``MOM_LLM_FALLBACK_URL`` = https://api.z.ai/api/paas/v4/chat/completions,
  ``MOM_LLM_FALLBACK_MODEL`` = glm-4.7-flashx, key ``ZAI_API_KEY``.

A provider without a key is left out; with no key at all, configuration fails loudly.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

from .errors import ConfigError, RouterError

_FORBIDDEN_HOSTS = ("anthropic.com", "openai.com", "claude.ai")
_CHAT_PATH = "/chat/completions"

DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
DEEPSEEK_MODEL = "deepseek-chat"
ZAI_URL = "https://api.z.ai/api/paas/v4/chat/completions"
ZAI_MODEL = "glm-4.7-flashx"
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
        url = base_url.rstrip("/")
        self.url = url if url.endswith(_CHAT_PATH) else url + _CHAT_PATH
        self.__key = api_key or ""
        self.model = model
        self._post = http_post
        self._timeout = timeout
        self._temperature = temperature

    def __repr__(self):
        return f"RouterClient(url={self.url!r}, model={self.model!r}, key=***)"

    def scrub(self, text: str) -> str:
        return text.replace(self.__key, "***") if self.__key else text

    def complete(self, messages: list[dict]) -> str:
        body = json.dumps({"model": self.model, "messages": messages,
                           "temperature": self._temperature}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.__key:
            headers["Authorization"] = f"Bearer {self.__key}"
        status, raw = self._post(self.url, body, headers, self._timeout)
        text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
        if status != 200:
            raise RouterError(f"router HTTP {status}: {self.scrub(text)[:200]}")
        try:
            return json.loads(text)["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise RouterError(f"router reply not in chat-completions shape: {self.scrub(text)[:200]}")


class FallbackRouter:
    """Asks each router in order; the first chat-completions answer wins."""

    def __init__(self, routers: list):
        if not routers:
            raise ConfigError("no LLM router configured")
        self.routers = list(routers)

    def __repr__(self):
        return f"FallbackRouter({self.routers!r})"

    def complete(self, messages: list[dict]) -> str:
        errors = []
        for r in self.routers:
            try:
                return r.complete(messages)
            except RouterError as e:
                errors.append(f"{r.model}: {e}")
        message = "; ".join(errors)
        for r in self.routers:  # one provider's error body may echo another provider's key
            message = r.scrub(message)
        raise RouterError(message)


def routers_from_env(env, http_post=_urllib_post) -> list:
    """The configured router chain: DeepSeek first, ZAI second, each only if it has a key."""
    chain = [
        (env.get("MOM_LLM_ROUTER_URL") or DEEPSEEK_URL, env.get("MOM_LLM_MODEL") or DEEPSEEK_MODEL,
         env.get("MOM_LLM_ROUTER_KEY") or env.get("DEEPSEEK_API_KEY")),
        (env.get("MOM_LLM_FALLBACK_URL") or ZAI_URL,
         env.get("MOM_LLM_FALLBACK_MODEL") or ZAI_MODEL, env.get("ZAI_API_KEY")),
    ]
    routers = [RouterClient(base_url=url, api_key=key, model=model, http_post=http_post)
               for url, model, key in chain if key]
    if not routers:
        raise ConfigError("no LLM router key: set DEEPSEEK_API_KEY (or MOM_LLM_ROUTER_KEY) "
                          "and/or ZAI_API_KEY")
    return routers
