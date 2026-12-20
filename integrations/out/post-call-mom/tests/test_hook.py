"""The hook fires ONCE per call — however many times Vexa (re)delivers meeting.completed."""
import threading

from conftest import completed_envelope
from post_call_mom.hook import handle_event
from post_call_mom.ledger import Ledger


def test_hook_fires_once_for_redelivered_event(tmp_path, fakes):
    pipe, audio, tx, router, sink = fakes()
    ledger = Ledger(tmp_path / "ledger.sqlite")
    env = completed_envelope(event_id="evt_same")

    first = handle_event(env, ledger=ledger, pipeline=pipe)
    second = handle_event(env, ledger=ledger, pipeline=pipe)

    assert first["status"] == "processed"
    assert second["status"] == "duplicate"
    assert audio.calls == [11367]
    assert len(sink.cards) == 1


def test_hook_fires_once_when_second_producer_uses_new_event_id(tmp_path, fakes):
    pipe, audio, _, _, sink = fakes()
    ledger = Ledger(tmp_path / "ledger.sqlite")

    handle_event(completed_envelope(event_id="evt_a"), ledger=ledger, pipeline=pipe)
    again = handle_event(completed_envelope(event_id="evt_b"), ledger=ledger, pipeline=pipe)

    assert again["status"] == "duplicate"
    assert audio.calls == [11367]
    assert len(sink.cards) == 1


def test_hook_fires_once_under_concurrent_delivery(tmp_path, fakes):
    pipe, audio, _, _, sink = fakes()
    ledger_path = tmp_path / "ledger.sqlite"
    results = []

    def deliver(i):
        results.append(handle_event(completed_envelope(event_id=f"evt_{i}"),
                                    ledger=Ledger(ledger_path), pipeline=pipe)["status"])

    threads = [threading.Thread(target=deliver, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results.count("processed") == 1
    assert results.count("duplicate") == 7
    assert len(sink.cards) == 1


def test_each_distinct_call_fires_its_own_hook(tmp_path, fakes):
    pipe, audio, _, _, sink = fakes()
    ledger = Ledger(tmp_path / "ledger.sqlite")

    handle_event(completed_envelope(meeting_id=1, event_id="e1"), ledger=ledger, pipeline=pipe)
    handle_event(completed_envelope(meeting_id=2, event_id="e2"), ledger=ledger, pipeline=pipe)

    assert audio.calls == [1, 2]
    assert len(sink.cards) == 2


def test_non_completion_events_do_not_fire(tmp_path, fakes):
    pipe, audio, _, _, sink = fakes()
    ledger = Ledger(tmp_path / "ledger.sqlite")

    for et in ("meeting.started", "meeting.status_change", "bot.failed", "recording.ready"):
        out = handle_event(completed_envelope(event_type=et, event_id=et), ledger=ledger, pipeline=pipe)
        assert out["status"] == "ignored"

    assert audio.calls == []
    assert sink.cards == []
