import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest  # noqa: E402

from post_call_mom.transcribe import Segment  # noqa: E402

MOM_JSON = """{
  "summary": "Team agreed to ship the Urdu transcription pipeline next week.",
  "attendees": ["Suhail", "Ali"],
  "decisions": ["Ship pipeline on laptop .6", "Use large-v3"],
  "actions": [
    {"task": "Wire the webhook", "owner": "Ali", "due": "2026-12-24"},
    {"task": "Review minutes", "owner": "Suhail", "due": "2026-12-22"}
  ]
}"""


def completed_envelope(meeting_id=11367, event_id="evt_1", event_type="meeting.completed"):
    return {
        "event_id": event_id,
        "event_type": event_type,
        "api_version": "2026-03-01",
        "created_at": "2026-12-20T10:42:00.000Z",
        "data": {
            "meeting": {
                "id": meeting_id,
                "platform": "google_meet",
                "native_meeting_id": "abc-defg-hij",
                "status": "completed",
                "start_time": "2026-12-20T10:00:00.000Z",
                "end_time": "2026-12-20T10:42:00.000Z",
                "data": {"name": "Weekly sync"},
            }
        },
    }


class FakeAudio:
    def __init__(self, missing=False):
        self.missing = missing
        self.calls = []

    def fetch(self, meeting_id, dest_dir):
        from post_call_mom.errors import NoAudioError

        self.calls.append(meeting_id)
        if self.missing:
            raise NoAudioError(f"meeting {meeting_id} has no audio recording")
        p = Path(dest_dir) / "audio.webm"
        p.write_bytes(b"fake")
        return p


class FakeTranscriber:
    def __init__(self):
        self.calls = []

    def transcribe(self, path):
        self.calls.append(path)
        return [
            Segment(0.0, 4.0, "السلام علیکم، let's start the sync."),
            Segment(4.0, 9.0, "Pipeline ko next week ship karte hain."),
        ]


class FakeRouter:
    def __init__(self, fail_times=0, reply=MOM_JSON):
        self.fail_times = fail_times
        self.reply = reply
        self.calls = 0

    def complete(self, messages):
        from post_call_mom.errors import RouterError

        self.calls += 1
        if self.calls <= self.fail_times:
            raise RouterError(f"router 503 on attempt {self.calls}")
        return self.reply


class FakeSink:
    def __init__(self):
        self.cards = []

    def insert(self, card):
        self.cards.append(card)
        return len(self.cards)


@pytest.fixture
def fakes(tmp_path):
    from post_call_mom.pipeline import Pipeline

    def make(missing_audio=False, router_fail_times=0, attempts=3):
        audio = FakeAudio(missing=missing_audio)
        tx = FakeTranscriber()
        router = FakeRouter(fail_times=router_fail_times)
        sink = FakeSink()
        pipe = Pipeline(
            audio_source=audio, transcriber=tx, router=router, card_sink=sink,
            out_root=tmp_path / "out", router_attempts=attempts, sleep=lambda s: None,
        )
        return pipe, audio, tx, router, sink

    return make
