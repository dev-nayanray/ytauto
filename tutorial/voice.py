"""
Professional narration with exact subtitle timing.

Microsoft's neural voices (edge-tts) are free and sound natural, but the
service is flaky: the same request sometimes closes before any audio arrives.
synthesize() therefore retries with back-off and falls back to the other
voice of the same language, and returns word timings (WordBoundary events)
so subtitles are synced to the voice exactly.
"""
from __future__ import annotations

import asyncio
import logging
import random
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger("tutorial.voice")

# Voices of the same language to fall back to, best first.
FALLBACKS = {
    "en": ["en-US-AndrewMultilingualNeural", "en-US-AvaMultilingualNeural", "en-US-BrianMultilingualNeural",
           "en-US-EmmaMultilingualNeural"],
    "bn": ["bn-BD-PradeepNeural", "bn-BD-NabanitaNeural", "bn-IN-BashkarNeural", "bn-IN-TanishaaNeural"],
}


@dataclass
class Speech:
    path: Path
    duration: float
    words: list[tuple[float, float, str]] = field(default_factory=list)   # (start_s, end_s, word)
    voice: str = ""


def _lang_of(voice: str) -> str:
    return voice.split("-")[0].lower()


async def _stream(text: str, voice: str, rate: str) -> tuple[bytes, list[tuple[float, float, str]]]:
    import edge_tts
    com = edge_tts.Communicate(text, voice, rate=rate, boundary="WordBoundary")
    audio, words = bytearray(), []
    async for ch in com.stream():
        if ch["type"] == "audio":
            audio += ch["data"]
        elif ch["type"] == "WordBoundary":
            start = ch["offset"] / 1e7
            words.append((start, start + ch["duration"] / 1e7, ch["text"]))
    if not audio:
        raise RuntimeError("no audio received")
    return bytes(audio), words


def probe_duration(path: Path) -> float:
    from config import FFPROBE_EXE
    out = subprocess.run([FFPROBE_EXE, "-v", "error", "-show_entries", "format=duration", "-of",
                          "default=nw=1:nk=1", str(path)], capture_output=True, text=True)
    try:
        return float(out.stdout.strip())
    except ValueError:
        return 0.0


def synthesize(text: str, dest: Path, voice: str, rate: str = "+0%", attempts: int = 4) -> Speech:
    """Speak *text* into *dest* (mp3). Reuses an existing file (timings are cached next to it)."""
    import json
    meta = dest.with_suffix(".json")
    if dest.exists() and dest.stat().st_size > 0 and meta.exists():
        m = json.loads(meta.read_text(encoding="utf-8"))
        return Speech(dest, m["duration"], [tuple(w) for w in m["words"]], m.get("voice", voice))
    voices = [voice] + [v for v in FALLBACKS.get(_lang_of(voice), []) if v != voice]
    last = None
    for v in voices:
        for i in range(attempts):
            try:
                audio, words = asyncio.run(_stream(text, v, rate))
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(audio)
                dur = probe_duration(dest) or (words[-1][1] if words else 0.0)
                meta.write_text(json.dumps({"duration": dur, "words": words, "voice": v}, ensure_ascii=False),
                                encoding="utf-8")
                if v != voice:
                    logger.warning(f"Voice {voice} unavailable — used {v} for this segment")
                return Speech(dest, dur, words, v)
            except Exception as exc:                      # flaky service: back off and retry
                last = exc
                time_s = min(8.0, 0.8 * (2 ** i)) + random.uniform(0, 0.5)
                logger.info(f"TTS {v} attempt {i + 1} failed ({type(exc).__name__}); retrying in {time_s:.1f}s")
                import time
                time.sleep(time_s)
    raise RuntimeError(f"Text-to-speech failed for all voices ({type(last).__name__}: {last})")


def silence(dest: Path, seconds: float) -> Path:
    from assemble import _ffmpeg
    if not dest.exists():
        _ffmpeg("-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", f"{seconds:.2f}", "-c:a", "libmp3lame",
                "-b:a", "64k", str(dest))
    return dest


def caption_chunks(words: list[tuple[float, float, str]], offset: float = 0.0,
                   max_words: int = 8, max_chars: int = 46) -> list[tuple[float, float, str]]:
    """Group word timings into readable subtitle lines (break at punctuation or length)."""
    out, cur, start = [], [], None
    for s, e, w in words:
        if start is None:
            start = s
        cur.append(w)
        text = " ".join(cur)
        if len(cur) >= max_words or len(text) >= max_chars or w.endswith((".", "?", "!", "।", ",", ":")):
            out.append((start + offset, e + offset, text))
            cur, start = [], None
    if cur:
        out.append((start + offset, words[-1][1] + offset, " ".join(cur)))
    # never show a line for less than 0.8 s; stop it before the next one starts
    fixed = []
    for i, (s, e, t) in enumerate(out):
        nxt = out[i + 1][0] if i + 1 < len(out) else None
        e = max(e, s + 0.8)
        if nxt is not None:
            e = min(e, nxt - 0.02)
        fixed.append((s, e, t))
    return fixed
