"""
Converts a script file to an MP3 narration.

Two backends:
  * edge-tts (default, free) — now tuned with rate/pitch instead of flat
    defaults, and defaults to a more natural-sounding neural voice.
  * ElevenLabs (optional, paid) — meaningfully more human-sounding; used
    automatically when ELEVENLABS_API_KEY is set in .env, with no other
    code changes needed. This is the real lever for "sounds human, not
    like TTS" if edge-tts's ceiling isn't enough.

Visual cue stripping:
  Anything inside square brackets (e.g. [VISUAL: show terminal]) is removed
  before synthesis so it never appears in the narration.
"""
import asyncio
import logging
import re
from pathlib import Path

import edge_tts
import requests

from config import (
    ELEVENLABS_API_KEY, ELEVENLABS_VOICE_ID,
    TTS_PITCH, TTS_RATE, TTS_VOICE,
)

logger = logging.getLogger(__name__)

_BRACKET_RE = re.compile(r"\[.*?\]", re.DOTALL)
_MULTI_BLANK_RE = re.compile(r"\n{3,}")


def _clean(raw: str) -> str:
    """Strip visual cues and normalise whitespace."""
    text = _BRACKET_RE.sub("", raw)
    text = _MULTI_BLANK_RE.sub("\n\n", text)
    # Collapse any double-spaces left by the stripping
    text = re.sub(r" {2,}", " ", text)
    return text.strip()


# ── edge-tts backend (default, free) ────────────────────────────────────────────

async def _synthesize_edge(text: str, dest: str, voice: str, rate: str, pitch: str) -> None:
    communicate = edge_tts.Communicate(text, voice=voice, rate=rate, pitch=pitch)
    await communicate.save(dest)


# ── ElevenLabs backend (optional, paid, more natural) ───────────────────────────

def _synthesize_elevenlabs(text: str, dest: Path, voice_id: str, api_key: str) -> None:
    """
    ElevenLabs' TTS is a single REST call — no extra SDK dependency needed,
    `requests` (already a project dependency) is enough. Raises on failure
    so the caller can fall back to edge-tts rather than silently producing
    no audio.
    """
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
    resp = requests.post(
        url,
        headers={"xi-api-key": api_key, "Content-Type": "application/json"},
        json={
            "text": text,
            "model_id": "eleven_multilingual_v2",
            "voice_settings": {"stability": 0.45, "similarity_boost": 0.75, "style": 0.35},
        },
        timeout=300,
    )
    resp.raise_for_status()
    part = dest.with_name(dest.stem + ".part" + dest.suffix)
    part.write_bytes(resp.content)
    part.replace(dest)


# ── Public entry point ───────────────────────────────────────────────────────────

def generate_voice(
    script_path: Path,
    output_path: Path,
    voice: str = TTS_VOICE,
) -> None:
    """
    Read *script_path*, strip [VISUAL:] cues, synthesise speech → *output_path*.
    Skips synthesis if *output_path* already exists. Uses ElevenLabs when
    ELEVENLABS_API_KEY is configured, otherwise edge-tts with tuned prosody.
    """
    if output_path.exists():
        logger.info(f"Voice cache hit → {output_path}")
        return

    raw = script_path.read_text(encoding="utf-8")
    clean_text = _clean(raw)
    word_count = len(clean_text.split())

    if ELEVENLABS_API_KEY:
        logger.info(f"Synthesising {word_count:,} words with ElevenLabs ({ELEVENLABS_VOICE_ID})…")
        try:
            _synthesize_elevenlabs(clean_text, output_path, ELEVENLABS_VOICE_ID, ELEVENLABS_API_KEY)
            logger.info(f"Voice saved (ElevenLabs) → {output_path}")
            return
        except Exception as exc:
            logger.warning(f"ElevenLabs synthesis failed, falling back to edge-tts: {exc}")

    logger.info(f"Synthesising {word_count:,} words with voice '{voice}' (rate {TTS_RATE}, pitch {TTS_PITCH})…")
    # Write to a .part file and rename on success: voice.mp3 existing means
    # "done" to every later run, so a crash mid-synthesis must not leave a
    # truncated file at the real path.
    part = output_path.with_name(output_path.stem + ".part" + output_path.suffix)
    # The free voice service is flaky (it sometimes closes before sending audio): retry with
    # back-off, then fall back to another natural voice of the same language.
    import random
    import time
    from tutorial.voice import FALLBACKS
    lang = voice.split("-")[0].lower()
    voices = [voice] + [v for v in FALLBACKS.get(lang, []) if v != voice]
    last: Exception | None = None
    try:
        for v in voices:
            for attempt in range(4):
                try:
                    asyncio.run(_synthesize_edge(clean_text, str(part), v, TTS_RATE, TTS_PITCH))
                    if not part.exists() or part.stat().st_size == 0:
                        raise RuntimeError("no audio received")
                    part.replace(output_path)
                    if v != voice:
                        logger.warning(f"Voice {voice} unavailable — used {v}")
                    logger.info(f"Voice saved (edge-tts, {v}) → {output_path}")
                    return
                except Exception as exc:
                    last = exc
                    wait = min(8.0, 0.8 * 2 ** attempt) + random.uniform(0, 0.5)
                    logger.info(f"edge-tts {v} attempt {attempt + 1} failed ({type(exc).__name__}); retry in {wait:.1f}s")
                    time.sleep(wait)
    finally:
        part.unlink(missing_ok=True)
    raise RuntimeError(f"Text-to-speech failed for every voice: {last}")
