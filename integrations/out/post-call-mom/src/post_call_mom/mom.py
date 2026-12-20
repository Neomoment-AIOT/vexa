"""Minutes of Meeting: the prompt, the parse of the router's JSON, and the markdown."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

MAX_TRANSCRIPT_CHARS = 120_000

SYSTEM_PROMPT = (
    "You write Minutes of Meeting in English from a call transcript. The transcript is Urdu and "
    "English mixed (Urdu may be in Urdu script or romanised); translate faithfully. "
    "Reply with ONE JSON object and nothing else: "
    '{"summary": str (2-3 sentences), "attendees": [str], "decisions": [str], '
    '"actions": [{"task": str, "owner": str, "due": "YYYY-MM-DD" or "TBD"}]}. '
    "Every action has an owner; use \"TBD\" when the call did not name one. "
    "Do not include any financial content: no prices, amounts, budgets, salaries, invoices or "
    "account numbers. Do not invent anything the transcript does not say."
)

_CURRENCY = r"(?:\$|USD|PKR|Rs\.?|INR|AED|SAR|EUR|€|£|GBP)"
_AMOUNT = r"\d[\d,]*(?:\.\d+)?\s*(?:k|K|m|M|million|lakh|crore)?"
_MONEY = re.compile(rf"{_CURRENCY}\s*{_AMOUNT}|{_AMOUNT}\s*{_CURRENCY}")


def strip_financial(text: str) -> str:
    """Belt and braces after the prompt: redact any currency amount that still slipped through."""
    return _MONEY.sub("[amount removed]", text or "")


@dataclass
class Action:
    task: str
    owner: str
    due: str


@dataclass
class MoM:
    summary: str
    attendees: list[str] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)
    actions: list[Action] = field(default_factory=list)


def build_messages(transcript: str, meeting: dict) -> list[dict]:
    title = ((meeting.get("data") or {}).get("name")) or meeting.get("native_meeting_id") or ""
    body = transcript
    if len(body) > MAX_TRANSCRIPT_CHARS:
        half = MAX_TRANSCRIPT_CHARS // 2
        body = body[:half] + "\n[... middle of transcript omitted for length ...]\n" + body[-half:]
    user = (f"Meeting: {title}\nPlatform: {meeting.get('platform', '')}\n"
            f"Started: {meeting.get('start_time', '')}  Ended: {meeting.get('end_time', '')}\n\n"
            f"Transcript:\n{body}")
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]


def parse_mom(text: str) -> MoM:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ValueError("router reply holds no JSON object")
    data = json.loads(m.group(0))
    if not isinstance(data, dict) or "summary" not in data:
        raise ValueError("router reply JSON has no summary")

    def strs(key):
        return [strip_financial(str(x)) for x in (data.get(key) or []) if str(x).strip()]

    actions = [
        Action(task=strip_financial(str(a.get("task", ""))), owner=str(a.get("owner") or "TBD"),
               due=str(a.get("due") or "TBD"))
        for a in (data.get("actions") or []) if isinstance(a, dict) and a.get("task")
    ]
    return MoM(summary=strip_financial(str(data["summary"])), attendees=strs("attendees"),
               decisions=strs("decisions"), actions=actions)


def _cell(s: str) -> str:
    return s.replace("|", "/").replace("\n", " ")


def render_mom_md(mom: MoM, meeting: dict) -> str:
    title = ((meeting.get("data") or {}).get("name")) or f"Meeting {meeting.get('id')}"
    lines = [
        f"# Minutes of Meeting — {title}", "",
        f"- **Vexa meeting id:** {meeting.get('id')}",
        f"- **Platform:** {meeting.get('platform', '')}",
        f"- **Start:** {meeting.get('start_time', '')}",
        f"- **End:** {meeting.get('end_time', '')}",
        "- **Status:** DRAFT — machine-generated, awaiting review", "",
        "## Summary", "", mom.summary, "",
        "## Attendees", "",
        *([f"- {a}" for a in mom.attendees] or ["- _not identified_"]), "",
        "## Decisions", "",
        *([f"- {d}" for d in mom.decisions] or ["- _none recorded_"]), "",
        "## Actions", "",
        "| Action | Owner | Due |", "|---|---|---|",
        *[f"| {_cell(a.task)} | {_cell(a.owner)} | {_cell(a.due)} |" for a in mom.actions],
        "",
    ]
    return "\n".join(lines)
