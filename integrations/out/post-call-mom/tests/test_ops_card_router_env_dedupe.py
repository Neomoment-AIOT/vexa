"""ops_items row shape, idempotent insert, dry-run SQL, router env defaults, watcher dedupe."""
import json

import pytest

from conftest import completed_envelope
from post_call_mom import cards
from post_call_mom.errors import ConfigError, RouterError
from post_call_mom.hook import handle_event
from post_call_mom.ledger import Ledger
from post_call_mom.router import FallbackRouter, RouterClient, routers_from_env

DS_KEY = "sk-deepseek-DO-NOT-PRINT-111"
ZAI_KEY = "zai-DO-NOT-PRINT-222"


def _meeting():
    return completed_envelope()["data"]["meeting"]


# ---------------------------------------------------------------- FIX 1: ops_items row shape

def test_success_card_matches_ops_items_schema():
    card = cards.success_card(_meeting(), "Summary text", "C:/out/mom.md", "C:/out/transcript.txt")

    assert card["id"] == "MOM-11367-202612201042"  # meeting end_time, UTC, yyyymmddHHMM
    assert card["kind"] == "decision"
    assert card["project"] == "notetaker"
    assert card["owner"] == "Claude"
    assert card["status"] == "IN_AUDIT"
    assert card["source"] == "post-call-mom"
    assert card["title"]
    assert "source_ref" not in card  # there is no source_ref column
    assert set(card["links"]) == {"next", "url", "transcript_path", "meeting_id", "source_ref"}
    assert card["links"]["next"] == "Summary text"
    assert card["links"]["url"] == "C:/out/mom.md"
    assert card["links"]["transcript_path"] == "C:/out/transcript.txt"
    assert card["links"]["meeting_id"] == 11367
    assert card["links"]["source_ref"] == "vexa-meeting:11367"


def test_card_id_is_stable_for_the_same_meeting():
    a = cards.success_card(_meeting(), "s", "m", "t")
    b = cards.error_card(_meeting(), "No audio for call", "detail")
    assert a["id"] == b["id"] == "MOM-11367-202612201042"


def test_card_id_falls_back_to_start_time_when_no_end_time():
    m = dict(_meeting(), end_time=None)
    assert cards.success_card(m, "s", "m", "t")["id"] == "MOM-11367-202612201000"


class FakeCursor:
    def __init__(self, log, rows):
        self.log, self.rows = log, rows

    def execute(self, sql, params):
        self.log.append((sql, params))

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeConn(FakeCursor):
    def cursor(self):
        return FakeCursor(self.log, self.rows)


def test_postgres_sink_inserts_id_and_project_with_on_conflict_do_nothing():
    log = []
    sink = cards.PostgresCardSink("postgresql://ignored", connect=lambda dsn: FakeConn(log, [("x",)]))
    card = cards.success_card(_meeting(), "s", "m", "t")

    sink.insert(card)

    sql, params = log[0]
    norm = " ".join(sql.split()).lower()
    assert "insert into ops_items (id, kind, project, title, owner, status, links, source)" in norm
    assert "on conflict (id) do nothing" in norm
    assert "source_ref" not in norm
    assert params[0] == "MOM-11367-202612201042"
    assert params[1:3] == ("decision", "notetaker")
    assert json.loads(params[6])["source_ref"] == "vexa-meeting:11367"
    assert params[7] == "post-call-mom"


def test_postgres_sink_retry_returns_none_instead_of_raising():
    log = []
    sink = cards.PostgresCardSink("dsn", connect=lambda dsn: FakeConn(log, []))  # conflict: no row
    assert sink.insert(cards.success_card(_meeting(), "s", "m", "t")) is None


def test_dry_run_sink_prints_sql_and_never_connects():
    printed = []
    sink = cards.DryRunCardSink(out=printed.append)
    card = cards.success_card(_meeting(), "It's agreed", "m", "t")

    sink.insert(card)

    sql = "\n".join(printed)
    assert "INSERT INTO ops_items" in sql and "ON CONFLICT (id) DO NOTHING" in sql
    assert "'MOM-11367-202612201042'" in sql
    assert "\"next\": \"It''s agreed\"" in sql  # quote doubled inside the jsonb literal
    assert "%s" not in sql
    assert sink.has_card_for_meeting(11367) is False


# ---------------------------------------------------------------- FIX 2: router defaults

def test_full_chat_completions_url_is_not_double_suffixed():
    seen = {}

    def post(url, body, headers, timeout):
        seen["url"] = url
        return 200, json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode()

    rc = RouterClient(base_url="https://api.deepseek.com/chat/completions", api_key=DS_KEY,
                      model="deepseek-chat", http_post=post)
    rc.complete([{"role": "user", "content": "x"}])
    assert seen["url"] == "https://api.deepseek.com/chat/completions"


def test_env_defaults_to_deepseek_then_zai():
    rs = routers_from_env({"DEEPSEEK_API_KEY": DS_KEY, "ZAI_API_KEY": ZAI_KEY})
    assert [(r.url, r.model) for r in rs] == [
        ("https://api.deepseek.com/chat/completions", "deepseek-chat"),
        ("https://api.z.ai/api/paas/v4/chat/completions", "glm-4.7-flashx"),
    ]
    for r in rs:
        assert DS_KEY not in repr(r) and ZAI_KEY not in repr(r)


def test_env_with_only_zai_key_uses_zai():
    rs = routers_from_env({"ZAI_API_KEY": ZAI_KEY})
    assert [r.model for r in rs] == ["glm-4.7-flashx"]


def test_env_without_any_key_is_a_config_error_naming_the_vars():
    with pytest.raises(ConfigError) as ei:
        routers_from_env({})
    assert "DEEPSEEK_API_KEY" in str(ei.value) and "ZAI_API_KEY" in str(ei.value)


def test_env_override_to_anthropic_is_still_refused():
    with pytest.raises(ConfigError):
        routers_from_env({"DEEPSEEK_API_KEY": DS_KEY,
                          "MOM_LLM_ROUTER_URL": "https://api.anthropic.com/v1/messages"})


def test_fallback_router_uses_zai_when_deepseek_fails():
    calls = []

    def post(url, body, headers, timeout):
        calls.append(url)
        if "deepseek" in url:
            return 503, b"busy"
        return 200, json.dumps({"choices": [{"message": {"content": "from zai"}}]}).encode()

    fr = FallbackRouter(routers_from_env({"DEEPSEEK_API_KEY": DS_KEY, "ZAI_API_KEY": ZAI_KEY},
                                         http_post=post))
    assert fr.complete([{"role": "user", "content": "x"}]) == "from zai"
    assert len(calls) == 2


def test_fallback_router_error_names_every_provider_and_hides_keys():
    def post(url, body, headers, timeout):
        return 401, f"bad {DS_KEY} {ZAI_KEY}".encode()

    fr = FallbackRouter(routers_from_env({"DEEPSEEK_API_KEY": DS_KEY, "ZAI_API_KEY": ZAI_KEY},
                                         http_post=post))
    with pytest.raises(RouterError) as ei:
        fr.complete([{"role": "user", "content": "x"}])
    msg = str(ei.value)
    assert "deepseek-chat" in msg and "glm-4.7-flashx" in msg
    assert DS_KEY not in msg and ZAI_KEY not in msg


# ---------------------------------------------------------------- FIX 3: watcher dedupe

def test_hook_skips_when_a_card_already_exists_for_the_meeting(tmp_path, fakes):
    pipe, audio, _, _, sink = fakes()
    ledger = Ledger(tmp_path / "ledger.sqlite")
    asked = []

    def prior_card(mid):
        asked.append(mid)
        return True

    out = handle_event(completed_envelope(), ledger=ledger, pipeline=pipe, prior_card=prior_card)

    assert out["status"] == "skipped" and out["reason"] == "card already exists"
    assert asked == [11367]
    assert audio.calls == [] and sink.cards == []
    # the skip is remembered: a redelivery does not even ask the DB again
    again = handle_event(completed_envelope(event_id="e2"), ledger=ledger, pipeline=pipe,
                         prior_card=prior_card)
    assert again["status"] == "duplicate" and asked == [11367]


def test_hook_still_processes_when_the_prior_card_check_errors(tmp_path, fakes):
    pipe, audio, _, _, sink = fakes()

    def broken(mid):
        raise OSError("db down")

    out = handle_event(completed_envelope(), ledger=Ledger(tmp_path / "l.sqlite"), pipeline=pipe,
                       prior_card=broken)
    assert out["status"] == "processed"
    assert out["prior_card_check"] == "error"
    assert len(sink.cards) == 1


def test_postgres_sink_prior_card_query_matches_meeting_id_or_source_ref():
    log = []
    sink = cards.PostgresCardSink("dsn", connect=lambda dsn: FakeConn(log, [(1,)]))

    assert sink.has_card_for_meeting(11367) is True

    sql, params = log[0]
    norm = " ".join(sql.split()).lower()
    assert "from ops_items" in norm
    assert "links->>'meeting_id'" in norm and "links->>'source_ref'" in norm
    assert "11367" in params and "vexa-meeting:11367" in params
