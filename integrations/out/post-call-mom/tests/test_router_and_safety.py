"""Router config guard, secret hygiene, signature check, no financial content."""
import hashlib
import hmac
import json

import pytest

from post_call_mom.errors import ConfigError, RouterError
from post_call_mom.mom import parse_mom, strip_financial
from post_call_mom.router import RouterClient
from post_call_mom.server import verify_signature

SECRET_KEY = "sk-test-DO-NOT-PRINT-1234567890"


@pytest.mark.parametrize("url", ["https://api.anthropic.com/v1", "https://api.openai.com/v1"])
def test_router_refuses_anthropic_and_openai(url):
    with pytest.raises(ConfigError):
        RouterClient(base_url=url, api_key=SECRET_KEY, model="x", http_post=lambda *a, **k: None)


@pytest.mark.parametrize("model", ["claude-opus-5-5", "gpt-5", "anthropic/claude", "openai/gpt-4o"])
def test_router_refuses_anthropic_and_openai_models(model):
    with pytest.raises(ConfigError):
        RouterClient(base_url="http://router.local/v1", api_key=SECRET_KEY, model=model,
                     http_post=lambda *a, **k: None)


def test_router_posts_openai_compatible_body_and_returns_content():
    seen = {}

    def post(url, body, headers, timeout):
        seen.update(url=url, body=json.loads(body), headers=headers)
        return 200, json.dumps({"choices": [{"message": {"content": "hi"}}]}).encode()

    rc = RouterClient(base_url="http://router.local/v1/", api_key=SECRET_KEY,
                      model="deepseek-chat", http_post=post)
    assert rc.complete([{"role": "user", "content": "x"}]) == "hi"
    assert seen["url"] == "http://router.local/v1/chat/completions"
    assert seen["body"]["model"] == "deepseek-chat"


def test_router_error_never_contains_the_key():
    def post(url, body, headers, timeout):
        return 401, f"bad key {SECRET_KEY}".encode()

    rc = RouterClient(base_url="http://router.local/v1", api_key=SECRET_KEY,
                      model="glm-4.6", http_post=post)
    with pytest.raises(RouterError) as ei:
        rc.complete([{"role": "user", "content": "x"}])
    assert SECRET_KEY not in str(ei.value)
    assert SECRET_KEY not in repr(rc)


def test_signature_verification():
    secret, ts, body = "whsec", "1766220000", b'{"a":1}'
    good = "sha256=" + hmac.new(secret.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    assert verify_signature(secret, ts, body, good)
    assert not verify_signature(secret, ts, body + b" ", good)
    assert not verify_signature(secret, ts, body, None)


def test_parse_mom_accepts_fenced_json():
    m = parse_mom('```json\n{"summary":"s","attendees":["A"],"decisions":[],"actions":'
                  '[{"task":"t","owner":"A","due":"2026-12-21"}]}\n```')
    assert m.actions[0].owner == "A"


def test_parse_mom_rejects_garbage():
    with pytest.raises(ValueError):
        parse_mom("no json here")


def test_strip_financial_removes_amounts():
    text = "Agreed budget of $12,000 and PKR 450,000; Rs. 5000 for hosting. Ship on Monday."
    out = strip_financial(text)
    assert "12,000" not in out and "450,000" not in out and "5000" not in out
    assert "Ship on Monday." in out
