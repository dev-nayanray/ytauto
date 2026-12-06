"""
Voice for the AI Operations Manager: speech-to-text and text-to-speech behind
one small provider interface. Everything runs on the server — API keys never
reach the browser.

Speech-to-text (STT)
  whisper_local  OpenAI Whisper running on this PC (package `openai-whisper`,
                 already used by the video pipeline for captions). Free, private.
  openai         OpenAI's hosted transcription API (needs OPENAI_API_KEY).

Text-to-speech (TTS)
  edge           Microsoft Edge neural voices via `edge-tts` (free, no key).
  elevenlabs     ElevenLabs (needs ELEVENLABS_API_KEY; paid per character).
  openai         OpenAI speech API (needs OPENAI_API_KEY).

"auto" picks the first provider that is available, free ones first.

Every transcript carries a confidence estimate. A low-confidence transcript is
marked `uncertain`; the manager must then ask the owner to confirm before it
does anything that changes the system (enforced in ops/manager.py, not just
asked for in the prompt).
"""
from __future__ import annotations

import asyncio
import math
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Any, Optional

MAX_AUDIO_BYTES = 15 * 1024 * 1024          # ~15 MB ≈ several minutes of opus audio
MAX_TTS_CHARS = 4000
AUDIO_SUFFIX = {"audio/webm": ".webm", "audio/ogg": ".ogg", "audio/wav": ".wav", "audio/x-wav": ".wav",
                "audio/mpeg": ".mp3", "audio/mp4": ".m4a", "audio/aac": ".aac"}

STT_LABELS = {"whisper_local": "Whisper (runs on this PC, free)", "openai": "OpenAI transcription (API)"}
TTS_LABELS = {"edge": "Microsoft Edge neural voices (free)", "elevenlabs": "ElevenLabs (paid)",
              "openai": "OpenAI speech (API)"}
WHISPER_MODELS = ("tiny", "base", "small", "medium")

_BENGALI = re.compile(r"[ঀ-৿]")


class VoiceError(Exception):
    """A provider is missing, misconfigured or failed — the message is safe to show the owner."""


def _cfg() -> dict:
    from ops import settings as ops_settings
    return ops_settings.load().get("voice") or {}


def _key(name: str) -> str:
    try:
        import config
        val = getattr(config, name, "") or ""
    except Exception:
        val = ""
    return val or os.environ.get(name, "")


def _has_module(name: str) -> bool:
    import importlib.util
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _ffmpeg() -> bool:
    import shutil
    return shutil.which("ffmpeg") is not None


# ── Availability ──────────────────────────────────────────────────────────────

def stt_available(provider: str) -> tuple[bool, str]:
    if provider == "whisper_local":
        if not _has_module("whisper"):
            return False, "the openai-whisper package is not installed (pip install openai-whisper)"
        if not _ffmpeg():
            return False, "ffmpeg is not on PATH"
        return True, ""
    if provider == "openai":
        return (True, "") if _key("OPENAI_API_KEY") else (False, "OPENAI_API_KEY is not set (⚙ Settings → API keys)")
    return False, f"unknown provider {provider!r}"


def tts_available(provider: str) -> tuple[bool, str]:
    if provider == "edge":
        return (True, "") if _has_module("edge_tts") else (False, "the edge-tts package is not installed")
    if provider == "elevenlabs":
        return (True, "") if _key("ELEVENLABS_API_KEY") else (False, "ELEVENLABS_API_KEY is not set")
    if provider == "openai":
        return (True, "") if _key("OPENAI_API_KEY") else (False, "OPENAI_API_KEY is not set")
    return False, f"unknown provider {provider!r}"


def resolve_stt(choice: Optional[str] = None) -> str:
    choice = choice or _cfg().get("stt") or "auto"
    order = ["whisper_local", "openai"] if choice == "auto" else [choice]
    reasons = []
    for p in order:
        ok, why = stt_available(p)
        if ok:
            return p
        reasons.append(f"{STT_LABELS.get(p, p)}: {why}")
    raise VoiceError("No speech-to-text provider is ready — " + "; ".join(reasons))


def resolve_tts(choice: Optional[str] = None) -> str:
    choice = choice or _cfg().get("tts") or "auto"
    order = ["edge", "openai", "elevenlabs"] if choice == "auto" else [choice]
    reasons = []
    for p in order:
        ok, why = tts_available(p)
        if ok:
            return p
        reasons.append(f"{TTS_LABELS.get(p, p)}: {why}")
    raise VoiceError("No text-to-speech provider is ready — " + "; ".join(reasons))


def status() -> dict:
    """What the configuration screen shows. Says which keys exist, never their values."""
    cfg = _cfg()
    stt = [{"id": p, "label": STT_LABELS[p], "available": stt_available(p)[0], "reason": stt_available(p)[1]}
           for p in STT_LABELS]
    tts = [{"id": p, "label": TTS_LABELS[p], "available": tts_available(p)[0], "reason": tts_available(p)[1]}
           for p in TTS_LABELS]
    active: dict[str, Any] = {}
    for kind, fn in (("stt", resolve_stt), ("tts", resolve_tts)):
        try:
            active[kind] = fn()
        except VoiceError as exc:
            active[kind] = None
            active[f"{kind}_error"] = str(exc)
    return {"settings": cfg, "stt": stt, "tts": tts, "active": active,
            "whisper_models": list(WHISPER_MODELS), "whisper_loaded": sorted(_WHISPER),
            "ready": bool(cfg.get("enabled", True) and active.get("stt") and active.get("tts"))}


# ── Speech-to-text ────────────────────────────────────────────────────────────

_WHISPER: dict[str, Any] = {}
_WHISPER_LOCK = threading.Lock()


def _whisper_model(name: str):
    with _WHISPER_LOCK:
        if name not in _WHISPER:
            import whisper
            _WHISPER[name] = whisper.load_model(name)
        return _WHISPER[name]


def warmup() -> dict:
    """Load the local Whisper model ahead of the first question (first use downloads it)."""
    provider = resolve_stt()
    if provider == "whisper_local":
        _whisper_model(_cfg().get("whisper_model") or "base")
    return {"ok": True, "provider": provider}


def _confidence(segments: list[dict]) -> tuple[float, float]:
    """(confidence 0..1 from Whisper's avg log-probabilities, highest no-speech probability)."""
    if not segments:
        return 0.0, 1.0
    total = sum(max(0.01, float(s.get("end", 0)) - float(s.get("start", 0))) for s in segments)
    conf = sum(math.exp(min(0.0, float(s.get("avg_logprob", -5.0))))
               * max(0.01, float(s.get("end", 0)) - float(s.get("start", 0))) for s in segments) / total
    no_speech = max(float(s.get("no_speech_prob", 0.0)) for s in segments)
    return round(conf, 3), round(no_speech, 3)


def _language_hint(cfg: dict) -> Optional[str]:
    lang = (cfg.get("language") or "auto").strip().lower()
    return None if lang in ("", "auto") else lang


def _stt_whisper_local(path: str, cfg: dict) -> dict:
    model = _whisper_model(cfg.get("whisper_model") or "base")
    res = model.transcribe(path, fp16=False, language=_language_hint(cfg), task="transcribe",
                           condition_on_previous_text=False)
    segs = res.get("segments") or []
    conf, no_speech = _confidence(segs)
    return {"text": (res.get("text") or "").strip(), "language": res.get("language"),
            "confidence": conf, "no_speech": no_speech}


def _stt_openai(path: str, cfg: dict) -> dict:
    import requests
    data = {"model": "whisper-1", "response_format": "verbose_json"}
    if _language_hint(cfg):
        data["language"] = _language_hint(cfg)
    with open(path, "rb") as fh:
        r = requests.post("https://api.openai.com/v1/audio/transcriptions",
                          headers={"Authorization": f"Bearer {_key('OPENAI_API_KEY')}"},
                          data=data, files={"file": (Path(path).name, fh)}, timeout=120)
    if r.status_code != 200:
        raise VoiceError(f"OpenAI transcription failed ({r.status_code}): {r.text[:200]}")
    res = r.json()
    conf, no_speech = _confidence(res.get("segments") or [])
    if not res.get("segments") and res.get("text"):
        conf, no_speech = 0.8, 0.0          # no per-segment scores returned: neutral confidence
    return {"text": (res.get("text") or "").strip(), "language": res.get("language"),
            "confidence": conf, "no_speech": no_speech}


_RUN_LOCK = threading.Lock()


def transcribe(audio: bytes, mime: str = "audio/webm", interim: bool = False) -> dict:
    """Audio bytes → {"text", "language", "confidence", "uncertain", "reason", "provider"}.
    interim=True is a live caption while the owner is still talking: it never waits behind
    another transcription (returns busy instead) so the final transcript is never delayed."""
    if not _RUN_LOCK.acquire(blocking=not interim):
        return {"text": "", "busy": True, "interim": True, "uncertain": True, "reason": "busy",
                "confidence": 0.0, "no_speech": 0.0, "language": None, "provider": None}
    try:
        out = _transcribe(audio, mime)
    finally:
        _RUN_LOCK.release()
    if interim:
        out["interim"] = True
    return out


def _transcribe(audio: bytes, mime: str) -> dict:
    if not audio:
        raise VoiceError("No audio was received.")
    if len(audio) > MAX_AUDIO_BYTES:
        raise VoiceError("That recording is too long — keep voice messages under a few minutes.")
    cfg = _cfg()
    provider = resolve_stt()
    suffix = AUDIO_SUFFIX.get((mime or "").split(";")[0].strip().lower(), ".webm")
    fd, path = tempfile.mkstemp(prefix="ops_voice_", suffix=suffix)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(audio)
        try:
            out = _stt_whisper_local(path, cfg) if provider == "whisper_local" else _stt_openai(path, cfg)
        except VoiceError:
            raise
        except Exception as exc:
            raise VoiceError(f"Transcription failed: {type(exc).__name__}: {str(exc)[:200]}") from None
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    min_conf = float(cfg.get("min_confidence", 0.55))
    reason = ""
    if not out["text"]:
        reason = "I didn't catch any words."
    elif out["no_speech"] > 0.6:
        reason = "It sounded mostly like background noise."
    elif out["confidence"] < min_conf:
        reason = f"I'm only {round(out['confidence'] * 100)}% sure I heard that right."
    out.update(provider=provider, uncertain=bool(reason), reason=reason)
    return out


# ── Text-to-speech ────────────────────────────────────────────────────────────

def speakable(text: str) -> str:
    """Strip Markdown, links and code so the voice reads naturally."""
    t = re.sub(r"```.*?```", " ", text or "", flags=re.S)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"https?://\S+", "the link", t)
    t = re.sub(r"^\s{0,3}#{1,6}\s*", "", t, flags=re.M)
    t = re.sub(r"^\s*[-*•]\s+", "", t, flags=re.M)
    t = re.sub(r"[*_~|>]+", "", t)
    t = re.sub(r"\n{2,}", ".\n", t)
    t = re.sub(r"[ \t]+", " ", t).strip()
    return t[:MAX_TTS_CHARS]


def _voice_for(text: str, cfg: dict) -> str:
    if _BENGALI.search(text):
        return cfg.get("tts_voice_bn") or "bn-BD-NabanitaNeural"
    return cfg.get("tts_voice") or "en-US-AvaMultilingualNeural"


def _tts_edge(text: str, cfg: dict) -> bytes:
    import edge_tts

    async def run() -> bytes:
        comm = edge_tts.Communicate(text, voice=_voice_for(text, cfg), rate=cfg.get("tts_rate") or "+0%")
        buf = bytearray()
        async for chunk in comm.stream():
            if chunk.get("type") == "audio":
                buf.extend(chunk["data"])
        return bytes(buf)

    # Called from a worker thread: give it its own event loop.
    return asyncio.run(run())


def _tts_openai(text: str, cfg: dict) -> bytes:
    import requests
    r = requests.post("https://api.openai.com/v1/audio/speech",
                      headers={"Authorization": f"Bearer {_key('OPENAI_API_KEY')}"},
                      json={"model": "gpt-4o-mini-tts", "voice": cfg.get("openai_voice") or "alloy",
                            "input": text, "response_format": "mp3"}, timeout=120)
    if r.status_code != 200:
        raise VoiceError(f"OpenAI speech failed ({r.status_code}): {r.text[:200]}")
    return r.content


def _tts_elevenlabs(text: str, cfg: dict) -> bytes:
    import requests
    voice_id = cfg.get("elevenlabs_voice_id") or _key("ELEVENLABS_VOICE_ID") or "21m00Tcm4TlvDq8ikWAM"
    r = requests.post(f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
                      headers={"xi-api-key": _key("ELEVENLABS_API_KEY"), "Accept": "audio/mpeg"},
                      json={"text": text, "model_id": "eleven_multilingual_v2"}, timeout=120)
    if r.status_code != 200:
        raise VoiceError(f"ElevenLabs failed ({r.status_code}): {r.text[:200]}")
    return r.content


def synthesize(text: str) -> tuple[bytes, str, str]:
    """Text → (mp3 bytes, mime type, provider)."""
    clean = speakable(text)
    if not clean:
        raise VoiceError("Nothing to say.")
    cfg = _cfg()
    provider = resolve_tts()
    fn = {"edge": _tts_edge, "openai": _tts_openai, "elevenlabs": _tts_elevenlabs}[provider]
    try:
        audio = fn(clean, cfg)
    except VoiceError:
        raise
    except Exception as exc:
        raise VoiceError(f"Speech synthesis failed: {type(exc).__name__}: {str(exc)[:200]}") from None
    if not audio:
        raise VoiceError("The voice provider returned no audio.")
    return audio, "audio/mpeg", provider
