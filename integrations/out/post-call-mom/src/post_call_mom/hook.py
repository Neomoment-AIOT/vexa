"""The post-call hook: one Vexa webhook envelope in, at most one pipeline run per meeting.

Two guards stand before the pipeline:

1. the local claim ledger — one run per meeting on this host, however often Vexa redelivers;
2. ``prior_card(meeting_id)`` — True when ops_items already holds a card for the meeting (another
   producer, e.g. the n8n 2-minute calendar watcher, got there first). The meeting is then left
   alone. A failing check does not block the call's minutes: the run goes ahead and the card
   insert's ``ON CONFLICT (id) DO NOTHING`` still holds our own side to one row.
"""
from __future__ import annotations

COMPLETED = "meeting.completed"


def handle_event(envelope: dict, *, ledger, pipeline, prior_card=None, log=print) -> dict:
    if envelope.get("event_type") != COMPLETED:
        return {"status": "ignored", "event_type": envelope.get("event_type")}
    meeting = ((envelope.get("data") or {}).get("meeting")) or {}
    meeting_id = meeting.get("id")
    if meeting_id is None:
        return {"status": "ignored", "reason": "envelope carries no meeting id"}
    if not ledger.claim(f"meeting:{meeting_id}"):
        return {"status": "duplicate", "meeting_id": meeting_id}

    check = "not_configured"
    if prior_card is not None:
        try:
            if prior_card(meeting_id):
                return {"status": "skipped", "meeting_id": meeting_id,
                        "reason": "card already exists"}
            check = "none_found"
        except Exception as e:  # noqa: BLE001 — any DB fault; the error type alone is logged
            check = "error"
            log(f"meeting {meeting_id}: prior-card check failed ({type(e).__name__}); proceeding")

    result = pipeline.run(meeting)
    return {"status": "processed", "meeting_id": meeting_id, "outcome": result["status"],
            "prior_card_check": check}
