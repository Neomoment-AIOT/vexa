"""audio → transcript.txt → router → mom.md → one ops_items card. Every failure ends in a card."""
from __future__ import annotations

import time
from pathlib import Path

from . import cards
from .errors import NoAudioError, RouterError
from .mom import build_messages, parse_mom, render_mom_md
from .transcribe import render_transcript


class Pipeline:
    def __init__(self, *, audio_source, transcriber, router, card_sink, out_root,
                 router_attempts: int = 3, backoff_seconds: float = 20.0, sleep=time.sleep,
                 log=print):
        self.audio = audio_source
        self.transcriber = transcriber
        self.router = router
        self.sink = card_sink
        self.out_root = Path(out_root)
        self.attempts = max(1, router_attempts)
        self.backoff = backoff_seconds
        self.sleep = sleep
        self.log = log

    def _minutes(self, transcript: str, meeting: dict):
        messages = build_messages(transcript, meeting)
        last = ""
        for attempt in range(1, self.attempts + 1):
            try:
                return parse_mom(self.router.complete(messages))
            except (RouterError, ValueError) as e:
                last = str(e)
                self.log(f"meeting {meeting.get('id')}: router attempt {attempt} failed: {last}")
                if attempt < self.attempts:
                    self.sleep(self.backoff * attempt)
        raise RouterError(f"router failed after {self.attempts} attempts; last error: {last}")

    def run(self, meeting: dict) -> dict:
        mid = meeting.get("id")
        out_dir = self.out_root / f"vexa-{mid}"
        out_dir.mkdir(parents=True, exist_ok=True)

        try:
            audio_path = self.audio.fetch(mid, out_dir)
        except NoAudioError as e:
            self.sink.insert(cards.error_card(meeting, "No audio for call", str(e), str(out_dir)))
            return {"status": "error", "stage": "audio", "out_dir": out_dir}

        segments = self.transcriber.transcribe(audio_path)
        transcript = render_transcript(segments)
        transcript_path = out_dir / "transcript.txt"
        transcript_path.write_text(transcript, encoding="utf-8")
        if not transcript.strip():
            self.sink.insert(cards.error_card(
                meeting, "No speech in call audio",
                f"faster-whisper heard no speech in {audio_path.name}", str(transcript_path),
                transcript_path=transcript_path))
            return {"status": "error", "stage": "transcribe", "out_dir": out_dir}

        try:
            mom = self._minutes(transcript, meeting)
        except RouterError as e:
            self.sink.insert(cards.error_card(
                meeting, "Minutes generation failed",
                f"{e}. Transcript is saved; re-run minutes from it.", str(transcript_path),
                transcript_path=transcript_path))
            return {"status": "error", "stage": "router", "out_dir": out_dir}

        mom_path = out_dir / "mom.md"
        mom_path.write_text(render_mom_md(mom, meeting), encoding="utf-8")
        self.sink.insert(cards.success_card(meeting, mom.summary, mom_path, transcript_path))
        return {"status": "ok", "out_dir": out_dir}
