"""
Fresh, niche-matched music for every meditation video, with its cost under control.

1. Music brief (per video): the script writer (Claude) picks a style, instruments, tempo and mood for
   the niche and current trends, and must not reuse the styles of the channel's last videos. Without
   Claude a style is drawn from STYLE_BANK for the theme's purpose, again skipping recent styles.
2. Composer: the ElevenLabs Music API (POST /v1/music) writes original instrumental tracks from the
   brief (needs ELEVENLABS_API_KEY on a paid plan, which includes the commercial licence).
3. Track library (music_ai/<niche>/ + index.json): every track made is kept with its style and the
   videos that used it. A track used by any of the last `music_avoid_recent` videos is never used
   again; older ones may be reused for free when no new track can be made (no key, AI switch off,
   or the video's budget is spent).
4. Quality check: every track is decoded and measured (length, level, clipping, silence and looped /
   repeated passages) and a bad one is thrown away.
5. Real nature sounds: missing sfx/<stem> recordings can be made with ElevenLabs sound effects.

Every paid request first asks ai_guard ("meditation_music") and the per-video budget
(`max_cost_per_video_usd`), and is written to the cost log under the video's slug.
"""
from __future__ import annotations

import hashlib
import logging
import os
import random
import re
import subprocess
from datetime import datetime
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

ELEVENLABS_URL = "https://api.elevenlabs.io/v1"
MUSIC_MODEL = "music_v1"
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac"}
FEATURE = "meditation_music"

# Styles the local planner rotates through per purpose (Claude normally writes the brief itself).
STYLE_BANK: dict[str, list[dict]] = {
    "sleep": [
        {"style": "felt piano lullaby", "instruments": ["felt piano", "soft string pad"], "tempo_bpm": 56,
         "mood": "tender, drowsy, warm"},
        {"style": "deep ambient drone", "instruments": ["warm analog pads", "sub bass swells"], "tempo_bpm": 50,
         "mood": "dark, weightless, enveloping"},
        {"style": "celestial music box", "instruments": ["music box", "glass harmonica", "airy pads"],
         "tempo_bpm": 58, "mood": "dreamy, nostalgic, gentle"},
        {"style": "slow cello and pads", "instruments": ["solo cello", "ambient pads"], "tempo_bpm": 52,
         "mood": "melancholic, safe, slow"},
        {"style": "lo-fi sleep keys", "instruments": ["mellow electric piano", "tape-warm pads"], "tempo_bpm": 60,
         "mood": "cozy, hazy, soft"},
        {"style": "nordic ambient strings", "instruments": ["muted strings", "soft choir pad"], "tempo_bpm": 54,
         "mood": "cold air, warm heart, still"},
    ],
    "meditation": [
        {"style": "handpan meditation", "instruments": ["handpan", "soft drone"], "tempo_bpm": 64,
         "mood": "grounded, mindful, open"},
        {"style": "tibetan bowl ambient", "instruments": ["singing bowls", "low drone", "soft chimes"],
         "tempo_bpm": 50, "mood": "sacred, spacious, still"},
        {"style": "bamboo flute zen", "instruments": ["shakuhachi flute", "koto", "pads"], "tempo_bpm": 60,
         "mood": "serene, natural, airy"},
        {"style": "kalimba and pads", "instruments": ["kalimba", "warm pads"], "tempo_bpm": 66,
         "mood": "light, gentle, present"},
        {"style": "indian drone meditation", "instruments": ["tanpura drone", "bansuri flute"], "tempo_bpm": 56,
         "mood": "devotional, deep, calm"},
    ],
    "relaxation": [
        {"style": "cinematic ambient piano", "instruments": ["grand piano", "string ensemble", "pads"],
         "tempo_bpm": 66, "mood": "uplifting, open, peaceful"},
        {"style": "acoustic guitar calm", "instruments": ["fingerpicked nylon guitar", "soft pads"],
         "tempo_bpm": 70, "mood": "warm, sunny, easy"},
        {"style": "harp and strings", "instruments": ["concert harp", "light strings"], "tempo_bpm": 62,
         "mood": "graceful, flowing, gentle"},
        {"style": "spa ambient", "instruments": ["soft piano", "water-like synth", "chimes"], "tempo_bpm": 64,
         "mood": "clean, soothing, luxurious"},
        {"style": "chillout ambient", "instruments": ["rhodes piano", "warm synth pads", "soft bass"],
         "tempo_bpm": 72, "mood": "mellow, modern, relaxed"},
    ],
    "focus": [
        {"style": "minimal piano study", "instruments": ["felt piano", "soft pulse pad"], "tempo_bpm": 76,
         "mood": "clear, steady, focused"},
        {"style": "lo-fi focus beats", "instruments": ["mellow keys", "very soft brushed beat", "vinyl warmth"],
         "tempo_bpm": 80, "mood": "steady, cozy, productive"},
        {"style": "ambient electronic flow", "instruments": ["evolving synth arpeggio", "pads"], "tempo_bpm": 84,
         "mood": "flowing, bright, concentrated"},
        {"style": "post-rock ambient", "instruments": ["clean reverb guitar", "pads"], "tempo_bpm": 72,
         "mood": "spacious, motivating, calm"},
    ],
    "spiritual": [
        {"style": "sacred drone", "instruments": ["low drone", "oud", "soft pads"], "tempo_bpm": 54,
         "mood": "reverent, peaceful, deep"},
        {"style": "desert night ambient", "instruments": ["ney flute", "warm pads"], "tempo_bpm": 56,
         "mood": "vast, quiet, devotional"},
    ],
}

_PERCUSSION_OK = re.compile(r"\b(beat|beats|lo-?fi|brushed)\b", re.I)


# ── 1. music brief ───────────────────────────────────────────────────────────────

def _norm(style: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", str(style or "").lower()).split())


def recent_styles(out_root, limit: int = 10) -> list[str]:
    """Music styles of the channel's last *limit* videos (newest last), from their plan.json."""
    try:
        root = Path(out_root) if out_root else None
        if not root or not root.exists():
            return []
        dirs = sorted((d for d in root.iterdir() if d.is_dir() and d.name.startswith("med_")),
                      key=lambda d: d.stat().st_mtime)[-limit:]
    except OSError:
        return []
    from jsonio import read_json
    out = []
    for d in dirs:
        plan = (read_json(d / "plan.json", default={}) or {}).get("plan") or {}
        style = ((plan.get("music") or {}).get("brief") or {}).get("style")
        if style:
            out.append(str(style))
    return out


def avoid_text(out_root, limit: int = 10) -> str:
    """Prompt line telling the script writer which music styles are taken."""
    used = list(dict.fromkeys(recent_styles(out_root, limit)))
    if not used:
        return "No music styles used yet: choose the strongest style for this niche."
    return ("Music styles of the channel's last videos - choose a clearly DIFFERENT style (other lead "
            "instrument or other feel): " + "; ".join(used))


def _is_recent(style: str, recent: list[str]) -> bool:
    n = _norm(style)
    return bool(n) and any(n == _norm(r) for r in recent)


def local_brief(theme: dict, recent: list[str], seed: str = "") -> dict:
    """A style from STYLE_BANK for the theme's purpose that none of the recent videos used."""
    bank = STYLE_BANK.get(theme.get("purpose") or "", STYLE_BANK["relaxation"])
    fresh = [b for b in bank if not _is_recent(b["style"], recent)] or bank
    pick = dict(random.Random(f"music-{seed}").choice(fresh))
    pick["instruments"] = list(pick["instruments"])
    pick["by"] = "local"
    return pick


def clean_brief(raw: dict | None, theme: dict, recent: list[str], seed: str = "") -> dict:
    """Validate Claude's brief; a missing one or a style the recent videos used falls back to local_brief."""
    raw = raw if isinstance(raw, dict) else {}
    style = " ".join(str(raw.get("style") or "").split())[:60]
    instruments = [" ".join(str(i).split())[:40] for i in raw.get("instruments") or [] if str(i).strip()][:5]
    if not style or not instruments or _is_recent(style, recent):
        return local_brief(theme, recent, seed)
    try:
        bpm = int(round(float(raw.get("tempo_bpm") or 60)))
    except (TypeError, ValueError):
        bpm = 60
    return {"style": style, "instruments": instruments, "tempo_bpm": max(40, min(100, bpm)),
            "mood": " ".join(str(raw.get("mood") or "").split())[:80] or "calm, gentle",
            "trend_note": " ".join(str(raw.get("trend_note") or "").split())[:160], "by": "claude"}


def compose_prompt(brief: dict, theme: dict, part: int = 1) -> str:
    """The text the composer gets: an instrumental piece in the brief's style for this niche."""
    perc = ("very soft, sparse percussion only" if _PERCUSSION_OK.search(brief.get("style", ""))
            else "no drums, no percussion")
    sections = ("a slow opening that gently blooms", "a soft middle variation with a new melodic idea",
                "a calm, spacious passage that slowly settles")[(part - 1) % 3]
    return (f"Instrumental {brief['style']} for a {theme.get('label', 'relaxation')} video. "
            f"Instruments: {', '.join(brief['instruments'])}. Around {brief['tempo_bpm']} BPM, "
            f"{brief.get('mood') or 'calm'}. Part {part}: {sections}. "
            f"High-fidelity studio recording, warm and natural reverb, soft dynamics, {perc}, no vocals, "
            "no sudden changes or loud hits, no fade to silence, smooth continuous flow for long listening.")


# ── settings helpers ─────────────────────────────────────────────────────────────

def api_key() -> str:
    return (os.environ.get("ELEVENLABS_API_KEY") or "").strip()


def enabled(s) -> tuple[bool, str]:
    """(may compose new music now, reason)."""
    if not getattr(s, "ai_music", True):
        return False, "AI music is off in meditation settings"
    if getattr(s, "music_provider", "library") not in ("library", "elevenlabs"):
        return False, f"music provider is {getattr(s, 'music_provider', '')}"
    if not api_key():
        return False, "ELEVENLABS_API_KEY is not set (add it in Settings; needs a paid ElevenLabs plan)"
    try:
        import ai_guard
        ok, why = ai_guard.check(FEATURE)
        if not ok:
            return False, why
    except Exception:
        pass
    return True, "ok"


def track_cost(s) -> float:
    return round(float(getattr(s, "ai_music_track_minutes", 3.0)) * float(getattr(s, "ai_music_price_per_min", 0.15)), 4)


def video_spent(slug: str) -> float:
    """What this video has already cost (all stages logged under its slug)."""
    try:
        import cost_tracker
        return round(sum(float(e.get("cost_usd") or 0) for e in cost_tracker.get_all() if e.get("slug") == slug), 4)
    except Exception:
        return 0.0


def budget_left(s, slug: str) -> float | None:
    cap = float(getattr(s, "max_cost_per_video_usd", 0) or 0)
    if cap <= 0:
        return None                                 # no cap
    return round(cap - video_spent(slug), 4)


# ── 2. composer ──────────────────────────────────────────────────────────────────

def compose_track(prompt: str, seconds: float, dest: Path, session=None) -> Path:
    """One original instrumental track from the ElevenLabs Music API. Raises on failure."""
    import requests
    http = session or requests
    r = http.post(f"{ELEVENLABS_URL}/music",
                  headers={"xi-api-key": api_key(), "Content-Type": "application/json", "Accept": "audio/mpeg"},
                  json={"prompt": prompt[:4000], "music_length_ms": int(max(10.0, min(300.0, seconds)) * 1000),
                        "force_instrumental": True, "model_id": MUSIC_MODEL},
                  timeout=600)
    if not r.ok:
        raise RuntimeError(f"ElevenLabs music HTTP {r.status_code}: {r.text[:300]}")
    if len(r.content) < 20_000:
        raise RuntimeError("ElevenLabs music returned too little audio")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(r.content)
    return dest


# ── 3. track library ─────────────────────────────────────────────────────────────

def library_dir(s) -> Path:
    from meditation.settings import BASE_DIR
    p = Path(getattr(s, "ai_music_dir", "music_ai") or "music_ai")
    return p if p.is_absolute() else BASE_DIR / p


def niche_of(theme: dict) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(theme.get("key") or theme.get("label") or "general").lower()).strip("_")


def load_index(root: Path) -> dict:
    from jsonio import read_json
    data = read_json(root / "index.json", default={}) or {}
    data.setdefault("tracks", [])
    data.setdefault("history", [])                 # slugs in the order their video took music
    return data


def save_index(root: Path, data: dict) -> None:
    from jsonio import atomic_write_json
    root.mkdir(parents=True, exist_ok=True)
    atomic_write_json(root / "index.json", data)


def recently_used(data: dict, videos: int, exclude: str = "") -> set[str]:
    """Files used by the last *videos* videos (other than *exclude*)."""
    recent = [h for h in data.get("history", []) if h != exclude][-videos:] if videos > 0 else []
    return {t["file"] for t in data["tracks"] if set(t.get("used_by") or []) & set(recent)}


def reusable(data: dict, root: Path, niche: str, style: str, videos: int, slug: str) -> list[dict]:
    """Good library tracks of this niche not used by the recent videos; same style first, oldest use first."""
    blocked = recently_used(data, videos, exclude=slug)
    rows = [t for t in data["tracks"] if t.get("niche") == niche and t.get("ok", True)
            and t["file"] not in blocked and (root / t["file"]).exists()]
    order = {h: i for i, h in enumerate(data.get("history", []))}
    return sorted(rows, key=lambda t: (_norm(t.get("style")) != _norm(style),
                                       max([order.get(u, -1) for u in t.get("used_by") or []] or [-1])))


def mark_used(data: dict, files: list[str], slug: str) -> None:
    for t in data["tracks"]:
        if t["file"] in files and slug not in (t.get("used_by") or []):
            t.setdefault("used_by", []).append(slug)
    if slug not in data["history"]:
        data["history"].append(slug)
    data["history"] = data["history"][-500:]


# ── 4. quality check ─────────────────────────────────────────────────────────────

def _decode(path: Path, sr: int = 11025) -> np.ndarray:
    from config import FFMPEG_EXE
    proc = subprocess.run([FFMPEG_EXE, "-hide_banner", "-nostats", "-i", str(path), "-ac", "1", "-ar", str(sr),
                           "-f", "f32le", "-"], capture_output=True, timeout=600)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode("utf-8", "replace")[-300:])
    return np.frombuffer(proc.stdout, dtype=np.float32)


def repetition(x: np.ndarray, sr: int, win_s: float = 4.0) -> float:
    """Share of 4-second passages that are a near-exact copy of an earlier passage (looped audio)."""
    hop = int(0.1 * sr)
    frames = len(x) // hop
    if frames < int(3 * win_s / 0.1):
        return 0.0
    fr = x[:frames * hop].reshape(frames, hop) * np.hanning(hop).astype(np.float32)
    spec = np.abs(np.fft.rfft(fr, axis=1))
    edges = np.unique(np.geomspace(2, spec.shape[1] - 1, 25).astype(int))
    bands = np.log1p(np.stack([spec[:, a:b].sum(axis=1) for a, b in zip(edges[:-1], edges[1:])], axis=1))
    w = int(win_s / 0.1)
    starts = range(0, frames - w + 1, w // 2)
    feats = []
    for st in starts:
        f = bands[st:st + w].ravel()
        f = f - f.mean()
        nrm = np.linalg.norm(f)
        feats.append(f / nrm if nrm > 1e-9 else f)
    feats = np.array(feats)
    sims = feats @ feats.T
    gap = int(2 * win_s / (w // 2 * 0.1))           # compare only passages at least 2 windows apart
    rep = 0
    for i in range(len(feats)):
        earlier = sims[i, :max(0, i - gap)]
        if earlier.size and earlier.max() > 0.97:
            rep += 1
    return round(rep / len(feats), 3)


def check_track(path: Path, expect_s: float | None = None) -> dict:
    """{"ok", "problems", "seconds", "rms_db", "peak_db", "clipped", "silence", "repeated"}."""
    sr = 11025
    try:
        x = _decode(path, sr)
    except Exception as exc:
        return {"ok": False, "problems": [f"cannot decode: {exc}"[:200]]}
    if x.size < sr * 5:
        return {"ok": False, "problems": ["shorter than 5 seconds"], "seconds": round(x.size / sr, 1)}
    secs = x.size / sr
    peak = float(np.max(np.abs(x)))
    rms = float(np.sqrt(np.mean(x.astype(np.float64) ** 2)))
    db = (lambda v: round(20 * np.log10(max(v, 1e-9)), 1))
    n = int(0.05 * sr)
    blocks = x[: x.size // n * n].reshape(-1, n)
    silence = float(np.mean(np.sqrt(np.mean(blocks.astype(np.float64) ** 2, axis=1)) < 10 ** (-55 / 20)))
    clipped = float(np.mean(np.abs(x) >= 0.999))
    rep = repetition(x, sr)
    problems = []
    if expect_s and secs < 0.6 * expect_s:
        problems.append(f"too short ({secs:.0f}s of {expect_s:.0f}s)")
    if db(rms) < -45:
        problems.append(f"almost silent ({db(rms)} dB)")
    if clipped > 0.001:
        problems.append(f"clipping ({clipped * 100:.2f}% of samples)")
    if silence > 0.2:
        problems.append(f"{silence * 100:.0f}% silence")
    if rep > 0.5:
        problems.append(f"{rep * 100:.0f}% repeated passages (looped)")
    return {"ok": not problems, "problems": problems, "seconds": round(secs, 1), "rms_db": db(rms),
            "peak_db": db(peak), "clipped": round(clipped, 5), "silence": round(silence, 3), "repeated": rep}


# ── the whole step: tracks for one video ─────────────────────────────────────────

def tracks_for_video(theme: dict, work: Path, s, slug: str) -> tuple[list[Path], dict]:
    """
    Music tracks for one video and a report of how they were found:
    {"brief", "generated", "reused", "rejected", "cost_usd", "skipped"}.
    New tracks are composed while the AI switch and the video's budget allow; the rest is filled with
    library tracks of the same niche that the recent videos did not use. Resumable: a finished choice
    is kept in work/ai_music/chosen.json.
    """
    from jsonio import atomic_write_json, read_json
    cache = work / "ai_music" / "chosen.json"
    saved = read_json(cache, default=None)
    root = library_dir(s)
    if isinstance(saved, dict) and saved.get("files"):
        paths = [root / f for f in saved["files"] if (root / f).exists()]
        if len(paths) == len(saved["files"]):
            return paths, saved.get("report") or {}

    avoid = int(getattr(s, "music_avoid_recent", 10) or 0)
    brief = theme.get("music_brief") or local_brief(theme, recent_styles(getattr(s, "out_root", None), avoid), slug)
    want = max(0, int(getattr(s, "ai_music_tracks", 2) or 0))
    secs = float(getattr(s, "ai_music_track_minutes", 3.0)) * 60.0
    niche = niche_of(theme)
    data = load_index(root)
    report = {"brief": brief, "generated": [], "reused": [], "rejected": [], "cost_usd": 0.0, "skipped": ""}
    chosen: list[str] = []

    ok, why = enabled(s)
    per = track_cost(s)
    for part in range(1, want + 1):
        if not ok:
            report["skipped"] = why
            break
        left = budget_left(s, slug)
        if left is not None and left < per:
            report["skipped"] = (f"video budget: ${max(left, 0):.2f} left of "
                                 f"${float(getattr(s, 'max_cost_per_video_usd', 0)):.2f}, a track costs ${per:.2f}")
            break
        name = (f"{niche}/{re.sub(r'[^a-z0-9]+', '_', _norm(brief['style']))}_"
                f"{hashlib.sha1(f'{slug}-{part}'.encode()).hexdigest()[:8]}.mp3")
        dest = root / name
        try:
            compose_track(compose_prompt(brief, theme, part), secs, dest)
        except Exception as exc:
            report["skipped"] = f"composer failed: {exc}"[:240]
            logger.warning(f"AI music: {report['skipped']}")
            break
        _log_cost("meditation_music", per, slug)
        report["cost_usd"] = round(report["cost_usd"] + per, 4)
        q = check_track(dest, secs)
        row = {"file": name, "niche": niche, "style": brief["style"], "instruments": brief["instruments"],
               "seconds": q.get("seconds"), "created": datetime.now().isoformat(timespec="seconds"),
               "cost_usd": per, "quality": q, "ok": q["ok"], "used_by": []}
        data["tracks"].append(row)
        if q["ok"]:
            chosen.append(name)
            report["generated"].append(name)
        else:
            report["rejected"].append({"file": name, "problems": q["problems"]})
            dest.unlink(missing_ok=True)
            logger.warning(f"AI music: discarded {name}: {', '.join(q['problems'])}")

    need = max(want, 1) - len(chosen)
    if need > 0:
        for t in reusable(data, root, niche, brief["style"], avoid, slug):
            if need <= 0:
                break
            if t["file"] in chosen:
                continue
            chosen.append(t["file"])
            report["reused"].append(t["file"])
            need -= 1
    if chosen:
        mark_used(data, chosen, slug)
    if data["tracks"]:
        save_index(root, data)
    paths = [root / f for f in chosen]
    if paths:
        atomic_write_json(cache, {"files": chosen, "report": report})
    return paths, report


def _log_cost(stage: str, cost: float, slug: str) -> None:
    try:
        from cost_tracker import log_fixed_cost
        log_fixed_cost(stage, "elevenlabs_" + ("music" if stage.endswith("music") else "sfx"), cost, slug=slug)
    except Exception:
        pass


# ── 5. real nature sounds (sound effects) ────────────────────────────────────────

SFX_PROMPTS = {
    "rain_window": "steady gentle rain tapping on a window pane, calm, close, no thunder, continuous",
    "heavy_rain": "heavy steady rainfall on a roof and leaves, full and continuous, no thunder",
    "distant_thunder": "soft rain with occasional distant low rolling thunder far away",
    "fireplace_crackle": "cozy wood fireplace crackling softly, small pops, continuous, close",
    "ocean_waves": "calm ocean waves rolling slowly onto a sandy beach, continuous, no gulls",
    "forest_stream": "gentle forest stream flowing over small stones, continuous, natural",
    "night_wind": "soft night wind moving through pine trees, calm, continuous",
    "birds_forest": "soft morning forest ambience with distant songbirds, calm, sparse",
}


def ensure_sfx_stem(stem: str, sfx_dir: Path, s, slug: str, have: int = 0) -> Path | None:
    """Make one real-sounding nature recording for *stem* with ElevenLabs sound effects, when the folder has
    fewer than `ai_sfx_variants` recordings. One per stem per video, within the AI switch and the budget."""
    if stem not in SFX_PROMPTS or not getattr(s, "ai_sfx", True):
        return None
    if have >= int(getattr(s, "ai_sfx_variants", 3) or 0):
        return None
    ok, _ = enabled(s)
    cost = float(getattr(s, "ai_sfx_cost_usd", 0.2))
    left = budget_left(s, slug)
    if not ok or (left is not None and left < cost):
        return None
    import requests
    dest = sfx_dir / stem / f"elevenlabs_{stem}_{hashlib.sha1(slug.encode()).hexdigest()[:8]}.mp3"
    body = {"text": SFX_PROMPTS[stem], "duration_seconds": 30.0, "prompt_influence": 0.5, "loop": True}
    try:
        r = requests.post(f"{ELEVENLABS_URL}/sound-generation",
                          headers={"xi-api-key": api_key(), "Content-Type": "application/json"}, json=body, timeout=180)
        if r.status_code in (400, 422):              # older API without "loop"
            body.pop("loop")
            r = requests.post(f"{ELEVENLABS_URL}/sound-generation",
                              headers={"xi-api-key": api_key(), "Content-Type": "application/json"}, json=body,
                              timeout=180)
        if not r.ok or len(r.content) < 20_000:
            logger.warning(f"AI nature sound '{stem}' failed: HTTP {r.status_code}")
            return None
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(r.content)
    except Exception as exc:
        logger.warning(f"AI nature sound '{stem}' failed: {exc}")
        return None
    _log_cost("meditation_sfx", cost, slug)
    q = check_track(dest, 30.0)
    if not q["ok"] and any("repeated" not in p for p in q["problems"]):   # a loop is meant to repeat
        dest.unlink(missing_ok=True)
        return None
    return dest


# ── cost management ──────────────────────────────────────────────────────────────

def _category(stage: str) -> str:
    stage = stage or ""
    if stage.startswith("meditation_music"):
        return "music"
    if stage.startswith("meditation_sfx"):
        return "nature_sounds"
    if stage.startswith("meditation_vision"):
        return "vision"
    if stage.endswith("_web_search"):
        return "web_search"
    if stage.startswith("meditation_") and "image" in stage:
        return "images"
    return "claude"


def video_costs(entries: list[dict] | None = None) -> dict[str, dict]:
    """{slug: {"total", "claude", "music", "nature_sounds", "vision", "web_search", "images"}} for meditation videos."""
    if entries is None:
        import cost_tracker
        entries = cost_tracker.get_all()
    out: dict[str, dict] = {}
    for e in entries:
        slug = e.get("slug") or ""
        if not slug.startswith("med_") or slug == "med_research":   # research before the video had a name
            continue
        row = out.setdefault(slug, {"total": 0.0, "claude": 0.0, "music": 0.0, "nature_sounds": 0.0,
                                    "vision": 0.0, "web_search": 0.0, "images": 0.0, "first": e.get("timestamp")})
        c = float(e.get("cost_usd") or 0)
        row["total"] += c
        row[_category(e.get("stage"))] += c
    for row in out.values():
        for k, v in row.items():
            if isinstance(v, float):
                row[k] = round(v, 4)
    return out


def estimate(s, minutes: float | None = None, entries: list[dict] | None = None) -> dict:
    """What the next video will probably cost, and a 30-day forecast at the current upload rate."""
    costs = video_costs(entries)
    recent = sorted(costs.values(), key=lambda r: str(r.get("first") or ""))[-10:]
    other = [r["total"] - r["music"] - r["nature_sounds"] for r in recent]
    claude = round(sum(other) / len(other), 3) if other else 0.40
    ok, why = enabled(s)
    music = round(int(getattr(s, "ai_music_tracks", 2) or 0) * track_cost(s), 3) if ok else 0.0
    sfx = round(float(getattr(s, "ai_sfx_cost_usd", 0.2)), 3) if ok and getattr(s, "ai_sfx", True) else 0.0
    cap = float(getattr(s, "max_cost_per_video_usd", 0) or 0)
    total = claude + music + sfx
    if cap > 0:
        total = min(total, max(cap, claude))
    per_day = max(1, int(getattr(s, "uploads_per_day", 1) or 1))
    return {"claude_and_vision": claude, "music": music, "nature_sounds_max": sfx, "per_video": round(total, 3),
            "cap": cap or None, "music_on": ok, "music_reason": why, "based_on_videos": len(recent),
            "per_month": round(total * per_day * 30, 2), "uploads_per_day": per_day,
            "track_minutes": float(getattr(s, "ai_music_track_minutes", 3.0)),
            "tracks": int(getattr(s, "ai_music_tracks", 2) or 0)}


def library_summary(s) -> dict:
    root = library_dir(s)
    data = load_index(root)
    by_niche: dict[str, int] = {}
    for t in data["tracks"]:
        if t.get("ok", True) and (root / t["file"]).exists():
            by_niche[t.get("niche", "?")] = by_niche.get(t.get("niche", "?"), 0) + 1
    return {"tracks": sum(by_niche.values()), "by_niche": by_niche,
            "rejected": sum(1 for t in data["tracks"] if not t.get("ok", True)),
            "spent_usd": round(sum(float(t.get("cost_usd") or 0) for t in data["tracks"]), 2)}
