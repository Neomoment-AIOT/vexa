"""Speech-to-text on the transcription host: faster-whisper large-v3, language auto, chunked.

Language is never forced — the calls are Urdu and English mixed, and a forced language makes
Whisper translate the other one. Long audio is decoded once and fed to the model in bounded
chunks so a 2-hour call does not hold one 2-hour decode window in the model; neighbouring chunks
overlap by a couple of seconds so a word on the boundary is heard whole, and a segment that starts
inside the stretch the previous chunk already covered is dropped.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import threading
import time
from typing import Callable, Sequence

SAMPLE_RATE = 16000
DEFAULT_CHUNK_SECONDS = 600
DEFAULT_OVERLAP_SECONDS = 2
MIN_TRANSCRIPTION_TIMEOUT_SECONDS = 900


def transcription_timeout_seconds(audio_seconds: float) -> int:
    """Scale transcription timeout with audio length: max(900, ceil(audio_s * 3 + 300))."""
    return max(MIN_TRANSCRIPTION_TIMEOUT_SECONDS, math.ceil(max(0.0, float(audio_seconds)) * 3 + 300))


@dataclass
class Segment:
    start: float
    end: float
    text: str


def plan_chunks(total_samples: int, sample_rate: int = SAMPLE_RATE,
                chunk_seconds: int = DEFAULT_CHUNK_SECONDS,
                overlap_seconds: int = DEFAULT_OVERLAP_SECONDS) -> list[tuple[int, int]]:
    """[start, end) sample windows covering the audio; each at most ``chunk_seconds`` long."""
    if total_samples <= 0:
        return []
    size = chunk_seconds * sample_rate
    overlap = overlap_seconds * sample_rate
    if overlap >= size:
        raise ValueError("overlap must be shorter than a chunk")
    chunks: list[tuple[int, int]] = []
    start = 0
    while True:
        end = min(start + size, total_samples)
        chunks.append((start, end))
        if end >= total_samples:
            return chunks
        start = end - overlap


def format_ts(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    return f"[{hours:d}:{mins:02d}:{secs:02d}]" if hours else f"[{mins:02d}:{secs:02d}]"


def render_transcript(segments: Sequence[Segment]) -> str:
    return "".join(f"{format_ts(s.start)} {s.text}\n" for s in segments)


def _load_large_v3():
    from faster_whisper import WhisperModel  # the transcription host's venv only

    return WhisperModel("large-v3", device="cpu", compute_type="int8")


def _decode(path) -> Sequence[float]:
    from faster_whisper.audio import decode_audio  # PyAV-backed; no ffmpeg binary needed

    return decode_audio(str(path), sampling_rate=SAMPLE_RATE)


class ChunkedTranscriber:
    def __init__(self, model_factory: Callable = _load_large_v3, decode: Callable = _decode,
                 sample_rate: int = SAMPLE_RATE, chunk_seconds: int = DEFAULT_CHUNK_SECONDS,
                 overlap_seconds: int = DEFAULT_OVERLAP_SECONDS, log: Callable[[str], None] = print,
                 monotonic: Callable[[], float] = time.monotonic):
        self._model_factory = model_factory
        self._model = None
        self._decode = decode
        self._sr = sample_rate
        self._chunk_s = chunk_seconds
        self._overlap_s = overlap_seconds
        self._log = log
        self._monotonic = monotonic
        self._lock = threading.Lock()

    def _get_model(self):
        if self._model is None:
            self._model = self._model_factory()
        return self._model

    def transcribe(self, path) -> list[Segment]:
        with self._lock:
            audio = self._decode(path)
            audio_s = len(audio) / self._sr if self._sr else 0.0
            timeout_s = transcription_timeout_seconds(audio_s)
            deadline = self._monotonic() + timeout_s
            windows = plan_chunks(len(audio), self._sr, self._chunk_s, self._overlap_s)
            model = self._get_model()
            out: list[Segment] = []
            # Two neighbouring chunks both hear the overlap; its midpoint is the seam. A segment
            # belongs to the chunk on whose side of the seam it starts, so it is kept exactly once.
            seam = 0.0
            for i, (s, e) in enumerate(windows, 1):
                if self._monotonic() > deadline:
                    raise TimeoutError(
                        f"transcription exceeded scaled timeout of {timeout_s}s "
                        f"for {audio_s:.1f}s audio at chunk {i}/{len(windows)}"
                    )
                offset = s / self._sr
                last = i == len(windows)
                next_seam = float("inf") if last else e / self._sr - self._overlap_s / 2
                segments, info = model.transcribe(
                    audio[s:e], task="transcribe", language=None, beam_size=5, vad_filter=True,
                )
                kept = 0
                for seg in segments:
                    text = (seg.text or "").strip()
                    start = offset + float(seg.start)
                    if not text or start < seam or start >= next_seam:
                        continue
                    out.append(Segment(start, offset + float(seg.end), text))
                    kept += 1
                seam = next_seam
                self._log(f"chunk {i}/{len(windows)}: lang={getattr(info, 'language', '?')} "
                          f"segments={kept} timeout={timeout_s}s")
            return out
