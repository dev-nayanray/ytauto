"""
Natural two-character narration for role-play lessons, with exact subtitle timing.

The Mentor and the Learner are two different voices. The default provider is
Microsoft's neural voices (edge-tts): free and natural, but flaky — the same
request sometimes closes before any audio arrives, so synthesize() retries with
back-off and falls back to another voice of the same language. It also returns
word timings (WordBoundary events), so subtitles are synced to the voice exactly.

ElevenLabs is an optional provider (ELEVENLABS_API_KEY) for more expressive
voices; it returns no word timings, so they are estimated from the audio length.
When it is unavailable the lesson falls back to the free voices.

The mouth of the character on screen is driven by the real speech audio:
visemes() measures the loudness of every animation frame and maps it to a mouth
shape (closed / half / open / wide).
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import math
import os
import random
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

logger = logging.getLogger("tutorial.voice")

# Voices of the same language to fall back to, best first.
FALLBACKS = {
    "en": ["en-US-AndrewMultilingualNeural", "en-US-AvaMultilingualNeural", "en-US-BrianMultilingualNeural",
           "en-US-EmmaMultilingualNeural"],
    "bn": ["bn-BD-PradeepNeural", "bn-BD-NabanitaNeural", "bn-IN-BashkarNeural", "bn-IN-TanishaaNeural"],
}
MOUTHS = ("closed", "half", "open", "wide")
ELEVENLABS_URL = "https://api.elevenlabs.io/v1"


@dataclass
class Speech:
    path: Path
    duration: float
    words: list[tuple[float, float, str]] = field(default_factory=list)   # (start_s, end_s, word)
    voice: str = ""
    provider: str = "edge"
    exact_timing: bool = True        # False = word timings estimated from the audio length


def _lang_of(voice: str) -> str:
    return voice.split("-")[0].lower()


async def _stream(text: str, voice: str, rate: str, pitch: str = "+0Hz") -> tuple[bytes, list[tuple[float, float, str]]]:
    import edge_tts
    com = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch, boundary="WordBoundary")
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


# ── ElevenLabs (optional) ──────────────────────────────────────────────────────

# How expressive each emotion should sound (stability lower = more expressive).
_ELEVEN_MOOD = {
    "explaining": {"stability": 0.55, "style": 0.15},
    "curious": {"stability": 0.40, "style": 0.45},
    "confused": {"stability": 0.38, "style": 0.50},
    "excited": {"stability": 0.30, "style": 0.70},
    "thinking": {"stability": 0.50, "style": 0.25},
    "happy": {"stability": 0.35, "style": 0.60},
    "neutral": {"stability": 0.50, "style": 0.20},
}


def elevenlabs_key() -> str:
    return (os.environ.get("ELEVENLABS_API_KEY") or "").strip()


def elevenlabs_ready() -> tuple[bool, str]:
    """(usable, reason) — the key is checked with a free account call, so a bad key never wastes a lesson."""
    key = elevenlabs_key()
    if not key:
        return False, "ELEVENLABS_API_KEY is not set"
    import requests
    try:
        r = requests.get(f"{ELEVENLABS_URL}/user", headers={"xi-api-key": key}, timeout=15)
        if r.status_code == 200:
            return True, "ready"
        return False, f"ElevenLabs rejected the key (HTTP {r.status_code})"
    except Exception as exc:
        return False, f"ElevenLabs unreachable ({type(exc).__name__})"


_READY: dict[str, tuple[float, bool, str]] = {}      # the last key check, for 10 minutes


def _elevenlabs_ready_cached() -> tuple[bool, str]:
    """elevenlabs_ready(), but at most one check per 10 minutes: a lesson has many turns."""
    import hashlib
    import time
    key = elevenlabs_key()
    if not key:
        return False, "ELEVENLABS_API_KEY is not set"
    fp = hashlib.sha256(key.encode()).hexdigest()[:16]
    hit = _READY.get(fp)
    if hit is None or time.time() - hit[0] > 600:
        ready, reason = elevenlabs_ready()
        hit = _READY[fp] = (time.time(), ready, reason)
    return hit[1], hit[2]


def _speed(rate: str) -> float:
    """'+2%' -> 1.02, clamped to the range ElevenLabs accepts."""
    try:
        pct = float(str(rate).strip().rstrip("%"))
    except ValueError:
        pct = 0.0
    return max(0.7, min(1.2, 1.0 + pct / 100.0))


def _elevenlabs(text: str, voice_id: str, rate: str, emotion: str, model: str, key: str) -> bytes:
    import requests
    mood = _ELEVEN_MOOD.get(emotion, _ELEVEN_MOOD["neutral"])
    r = requests.post(
        f"{ELEVENLABS_URL}/text-to-speech/{voice_id}",
        headers={"xi-api-key": key, "Content-Type": "application/json", "Accept": "audio/mpeg"},
        params={"output_format": "mp3_44100_128"},
        json={"text": text, "model_id": model,
              "voice_settings": {**mood, "similarity_boost": 0.8, "use_speaker_boost": True, "speed": _speed(rate)}},
        timeout=180,
    )
    if r.status_code != 200 or not r.content:
        raise RuntimeError(f"ElevenLabs HTTP {r.status_code}: {r.text[:160]}")
    return r.content


def estimate_words(text: str, duration: float) -> list[tuple[float, float, str]]:
    """Word timings spread over *duration*: each word gets a share based on its length (+ a pause after punctuation)."""
    words = text.split()
    if not words or duration <= 0:
        return []
    weights = [max(1, len(w)) + (3 if w[-1] in ".,?!:;।" else 0) for w in words]
    total = float(sum(weights)) or 1.0
    out, cursor = [], 0.0
    for w, wt in zip(words, weights):
        sec = duration * wt / total
        out.append((cursor, cursor + sec, w))
        cursor += sec
    return out


# ── synthesis ──────────────────────────────────────────────────────────────────

def synthesize(text: str, dest: Path, voice: str, rate: str = "+0%", attempts: int = 4, pitch: str = "+0Hz",
               provider: str = "edge", emotion: str = "neutral", voice_id: str = "", model: str = "") -> Speech:
    """Speak *text* into *dest* (mp3). Reuses an existing file (timings are cached next to it)."""
    meta = dest.with_suffix(".json")
    if dest.exists() and dest.stat().st_size > 0 and meta.exists():
        m = json.loads(meta.read_text(encoding="utf-8"))
        return Speech(dest, m["duration"], [tuple(w) for w in m["words"]], m.get("voice", voice),
                      m.get("provider", "edge"), m.get("exact_timing", True))

    def _keep(audio: bytes, timed: callable, used_voice: str, used: str, exact: bool) -> Speech:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(audio)
        words = timed()
        dur = probe_duration(dest) or (words[-1][1] if words else 0.0)
        meta.write_text(json.dumps({"duration": dur, "words": words, "voice": used_voice, "provider": used,
                                    "exact_timing": exact}, ensure_ascii=False), encoding="utf-8")
        return Speech(dest, dur, words, used_voice, used, exact)

    if provider == "elevenlabs":
        ok, why = _elevenlabs_ready_cached()
        if ok:
            try:
                audio = _elevenlabs(text, voice_id or voice, rate, emotion, model, elevenlabs_key())
                # no word timings from this provider: estimate them from the length of the audio
                return _keep(audio, lambda: estimate_words(text, probe_duration(dest)),
                             voice_id or voice, "elevenlabs", False)
            except Exception as exc:
                logger.warning(f"ElevenLabs voice failed ({exc}) — using the free voices for this line")
        else:
            logger.warning(f"ElevenLabs unavailable ({why}) — using the free voices")

    voices = [voice] + [v for v in FALLBACKS.get(_lang_of(voice), []) if v != voice]
    last = None
    for v in voices:
        for i in range(attempts):
            try:
                audio, words = asyncio.run(_stream(text, v, rate, pitch))
                if v != voice:
                    logger.warning(f"Voice {voice} unavailable — used {v} for this line")
                return _keep(audio, lambda: words, v, "edge", True)
            except Exception as exc:                      # flaky service: back off and retry
                last = exc
                time_s = min(8.0, 0.8 * (2 ** i)) + random.uniform(0, 0.5)
                logger.info(f"TTS {v} attempt {i + 1} failed ({type(exc).__name__}); retrying in {time_s:.1f}s")
                import time
                time.sleep(time_s)
    raise RuntimeError(f"Text-to-speech failed for all voices ({type(last).__name__}: {last})")


def persona(role: str, s) -> str:
    """How the character should sound (used by voice providers that accept a direction)."""
    name = (getattr(s, "mentor_name", "Rafi") if role == "mentor" else getattr(s, "learner_name", "Maya")).strip()
    if role == "mentor":
        return (f"{name} is a warm, patient software mentor. Speaks in a relaxed, natural, conversational way — "
                "like explaining to a friend next to the screen, never like an announcer.")
    return (f"{name} is a friendly beginner developer. Asks questions and reacts naturally: curious, sometimes "
            "unsure, genuinely excited when something clicks. Casual and warm, never childish.")


def _accepted_kwargs(fn, wanted: dict) -> dict:
    """Only the keyword arguments *fn* actually accepts (older callers and test doubles may take fewer)."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return wanted
    return {k: v for k, v in wanted.items() if k in params}


def speak_turn(text: str, dest: Path, role: str, s, voices: dict[str, str], emotion: str = "neutral") -> Speech:
    """Speak one dialogue turn with the voice, pace and direction of that character."""
    provider = getattr(s, "voice_provider", "edge")
    wanted = {
        "rate": s.speaking_rate if role == "mentor" else getattr(s, "learner_speaking_rate", "+0%"),
        "pitch": getattr(s, "mentor_pitch", "+0Hz") if role == "mentor" else getattr(s, "learner_pitch", "+0Hz"),
        "provider": provider,
        "emotion": emotion,
        "voice_id": (getattr(s, "elevenlabs_mentor_voice", "") if role == "mentor"
                     else getattr(s, "elevenlabs_learner_voice", "")) or voices[role],
        "model": getattr(s, "elevenlabs_model", "eleven_multilingual_v2"),
    }
    return synthesize(text, dest, voices[role], attempts=4, **_accepted_kwargs(synthesize, wanted))


def silence(dest: Path, seconds: float) -> Path:
    """Silence of exactly *seconds*. A .wav file is exact to the sample (used for the dialogue timeline)."""
    from assemble import _ffmpeg
    if not dest.exists():
        if dest.suffix.lower() == ".wav":
            _ffmpeg("-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-t", f"{seconds:.4f}", "-c:a", "pcm_s16le",
                    str(dest))
        else:
            _ffmpeg("-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", f"{seconds:.2f}", "-c:a", "libmp3lame",
                    "-b:a", "64k", str(dest))
    return dest


# ── exact timing: joining voices as samples ────────────────────────────────────

SAMPLE_RATE = 48000


def wav_twin(path: Path) -> tuple[Path, float]:
    """*path* decoded to 48 kHz mono 16-bit WAV (kept next to it) and its exact length in seconds.
    An MP3 carries encoder padding of up to ~50 ms per file, so its real length is only known after decoding."""
    out = Path(path).with_suffix(".wav")
    if not out.exists() or out.stat().st_size <= 44:
        from assemble import _ffmpeg
        _ffmpeg("-i", str(path), "-vn", "-ar", str(SAMPLE_RATE), "-ac", "1", "-c:a", "pcm_s16le", str(out))
    return out, pcm_seconds(out)


def pcm_seconds(wav: Path) -> float:
    import wave
    with wave.open(str(wav), "rb") as w:
        return w.getnframes() / float(w.getframerate() or SAMPLE_RATE)


# ── lip-sync: mouth shapes from the real speech audio ──────────────────────────

def polish_filters(enabled: bool = True) -> str:
    """Light voice polish: remove rumble below the voice and even out the level. Off = untouched voices."""
    return "highpass=f=85,acompressor=threshold=-14dB:ratio=2:attack=10:release=200" if enabled else "anull"


def studio_audio(parts: list[Path], dest: Path, polish: bool = True) -> tuple[Path, float]:
    """
    Join the spoken parts of a segment into one 48 kHz stereo track. Returns (file, exact seconds).
    The parts are joined as raw samples (not as MP3 frames), so the timeline that drives the lip-sync
    and the subtitles matches the sound to the sample, however many turns the segment has.
    """
    import wave
    from assemble import _ffmpeg
    names = [Path(p).name for p in parts]
    meta = dest.with_suffix(".json")
    if dest.exists() and dest.stat().st_size > 0 and meta.exists():
        saved = json.loads(meta.read_text(encoding="utf-8"))
        if saved.get("parts") == names:                  # the same parts in the same order
            return dest, float(saved.get("seconds") or 0.0)
    full = dest.with_name("voice.wav")                 # all parts end to end, as samples
    with wave.open(str(full), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        for p in parts:
            wav, _ = wav_twin(p)
            with wave.open(str(wav), "rb") as r:
                w.writeframes(r.readframes(r.getnframes()))
    seconds = pcm_seconds(full)
    _ffmpeg("-i", str(full), "-af", f"aresample={SAMPLE_RATE},{polish_filters(polish)}", "-ar", str(SAMPLE_RATE),
            "-ac", "2", "-c:a", "aac", "-b:a", "192k", str(dest))
    meta.write_text(json.dumps({"seconds": seconds, "parts": names}), encoding="utf-8")
    return dest, seconds


def audio_levels(path: Path, fps: int = 12, sr: int = 16000) -> np.ndarray:
    """Loudness (RMS, 0..1) of every 1/fps-second window of an audio file."""
    from config import FFMPEG_EXE
    raw = subprocess.run([FFMPEG_EXE, "-v", "error", "-i", str(path), "-vn", "-f", "s16le", "-ac", "1",
                          "-ar", str(sr), "-"], capture_output=True, timeout=180).stdout
    pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if pcm.size == 0:
        return np.zeros(0, dtype=np.float32)
    hop = sr / fps
    n = int(math.ceil(pcm.size / hop))
    levels = np.zeros(n, dtype=np.float32)
    for i in range(n):
        seg = pcm[int(i * hop):int((i + 1) * hop)]
        if seg.size:
            levels[i] = float(np.sqrt(np.mean(seg * seg)))
    return levels


def visemes(path: Path, fps: int = 12) -> list[str]:
    """
    One mouth shape per animation frame of *path*, from the loudness of the speech:
    quiet = closed, louder = wider. The level rises fast and falls slowly and single-frame
    flicker is removed, so the mouth moves smoothly.
    """
    lv = audio_levels(path, fps)
    if lv.size == 0:
        return []
    voiced = lv[lv > 1e-4]
    if not voiced.size:
        return ["closed"] * lv.size
    peak = max(float(np.percentile(voiced, 92)), 1e-6)
    rel = np.clip(lv / peak, 0.0, 1.0)
    sm = np.zeros_like(rel)
    cur = 0.0
    for i, v in enumerate(rel):
        cur = float(v) if v > cur else cur * 0.55 + float(v) * 0.45
        sm[i] = cur
    shapes = ["closed" if v < 0.07 else "half" if v < 0.30 else "open" if v < 0.62 else "wide" for v in sm]
    return [sorted(shapes[max(0, i - 1):i + 2])[1] for i in range(len(shapes))]


_norm_word = re.compile(r"[^\w]", re.UNICODE)


def with_punctuation(text: str, words: list[tuple[float, float, str]]) -> list[tuple[float, float, str]]:
    """
    The voice service returns bare words ('Nice', 'I', …); the subtitles read better with the original
    punctuation ('Nice, I have wanted to learn this for a while.'). When the spoken words line up with
    the written words one to one, the written words are shown with the timing of the spoken ones.
    """
    tokens = str(text or "").split()
    if not tokens or len(tokens) != len(words):
        return words

    def key(w: str) -> str:
        return _norm_word.sub("", w).lower()[:3]
    same = sum(1 for (_, _, w), tok in zip(words, tokens) if key(w) and (key(tok).startswith(key(w)) or key(w).startswith(key(tok))))
    if same < 0.8 * len(tokens):
        return words
    return [(s, e, tok) for (s, e, _), tok in zip(words, tokens)]


def caption_chunks(words: list[tuple[float, float, str]], offset: float = 0.0,
                   max_words: int = 8, max_chars: int = 46,
                   speaker: str = "", until: float | None = None) -> list[tuple]:
    """
    Group word timings into readable subtitle lines: a line ends at the end of a sentence, at a comma
    (once the line is getting long), or when it gets too long. With *speaker* each line is
    (start, end, text, speaker) so subtitles can be coloured per character. *until* (absolute time)
    stops the last line when the character stops talking, so it never covers the next one's first line.
    """
    out: list[list] = []
    cur: list[str] = []
    start = None

    def flush(end: float) -> None:
        nonlocal cur, start
        if cur:
            out.append([start, end, " ".join(cur)])
        cur, start = [], None

    for s, e, w in words:
        if start is None:
            start = s
        cur.append(w)
        text = " ".join(cur)
        sentence_end = w.endswith((".", "?", "!", "।"))
        pause = w.endswith((",", ":", ";"))
        # a comma only ends a line once the line is getting long, otherwise the lines become choppy
        if sentence_end or pause and (len(cur) >= 6 or len(text) >= 34) or len(cur) >= max_words or len(text) >= max_chars:
            flush(e)
    flush(words[-1][1] if words else 0.0)
    # a line of one or two words reads badly: keep it on the line before when that line is not a finished sentence
    merged: list[list] = []
    for s, e, t in out:
        if merged:
            n_prev, n_last = len(merged[-1][2].split()), len(t.split())
            joined = merged[-1][2] + " " + t
            if (n_last < 3 and n_prev + n_last <= max_words + 2 and len(joined) <= max_chars + 12
                    and not merged[-1][2].endswith((".", "?", "!", "।"))):
                merged[-1][1], merged[-1][2] = e, joined
                continue
        merged.append([s, e, t])
    out = merged
    # never show a line for less than 0.8 s; stop it before the next one starts
    fixed = []
    for i, (s, e, t) in enumerate(out):
        nxt = out[i + 1][0] if i + 1 < len(out) else None
        e = max(e, s + 0.8)
        if nxt is not None:
            e = min(e, nxt - 0.02)
        if until is not None:                           # *until* is already an absolute time
            if s + offset >= until - 0.02:
                continue
            e = max(s + 0.2, min(e + offset, until - 0.02)) - offset
        fixed.append((s + offset, e + offset, t, speaker) if speaker else (s + offset, e + offset, t))
    return fixed
