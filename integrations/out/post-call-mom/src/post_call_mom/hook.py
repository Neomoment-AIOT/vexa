"""The post-call hook: one Vexa webhook envelope in, at most one pipeline run per meeting."""
from __future__ import annotations

COMPLETED = "meeting.completed"


def handle_event(envelope: dict, *, ledger, pipeline) -> dict:
    if envelope.get("event_type") != COMPLETED:
        return {"status": "ignored", "event_type": envelope.get("event_type")}
    meeting = ((envelope.get("data") or {}).get("meeting")) or {}
    meeting_id = meeting.get("id")
    if meeting_id is None:
        return {"status": "ignored", "reason": "envelope carries no meeting id"}
    if not ledger.claim(f"meeting:{meeting_id}"):
        return {"status": "duplicate", "meeting_id": meeting_id}
    result = pipeline.run(meeting)
    return {"status": "processed", "meeting_id": meeting_id, "outcome": result["status"]}
