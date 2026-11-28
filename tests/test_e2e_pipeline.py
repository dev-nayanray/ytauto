"""
End-to-end smoke test: runs the REAL pipeline (master.main) for one keyword.

Real: keyword queue, config validation, run lock, script stages, visual
plan, FFmpeg scaling/concat/render with burned-in captions, SEO + chapters,
thumbnail concepts (Pillow) + JPEG size guard, Quality Gate, content policy,
publish guard + slot scheduling, sentinel files, per-video state machine,
idea/queue lifecycle, cost logging.

Faked (no network, no paid APIs): Anthropic (canned replies per prompt
type), edge-tts (FFmpeg sine tone of matching length), Whisper (evenly
spaced word timestamps), Pexels (FFmpeg test-pattern clips), YouTube
(in-memory upload service).

Needs ffmpeg + ffprobe on PATH; skipped otherwise. Takes ~30-90 s.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

pytestmark = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg/ffprobe not installed")

KEYWORD = "pytest e2e best ai tools for beginners"

SCRIPT = "\n\n".join([
    "[VISUAL: bold title card] Stop scrolling. These free AI tools will save you hours every single week.",
    "[VISUAL: laptop typing closeup] First, a writing assistant drafts emails, posts and summaries in seconds "
    "so you spend your time editing instead of staring at a blank page.",
    "[VISUAL: spreadsheet on screen] Second, an AI spreadsheet helper turns plain English into formulas, "
    "cleans messy data and builds charts without any coding at all.",
    "[VISUAL: phone voice notes] Third, a voice notes app records meetings, writes the transcript and pulls "
    "out the action items automatically, so nothing gets forgotten.",
    "[VISUAL: subscribe animation] Pick one tool today and try it on a real task. Subscribe for more "
    "practical AI tutorials every week.",
])


# ── Fake Anthropic ───────────────────────────────────────────────────────────────

def _reply(text: str):
    return SimpleNamespace(content=[SimpleNamespace(text=text)], stop_reason="end_turn",
                           usage=SimpleNamespace(input_tokens=100, output_tokens=50))


class FakeAnthropic:
    calls: list[str] = []

    def __init__(self, *a, **k):
        self.messages = self

    def create(self, **kw):
        msgs = kw.get("messages") or [{}]
        content = msgs[-1].get("content", "")
        if isinstance(content, list):          # thumbnail vision call
            FakeAnthropic.calls.append("vision")
            return _reply(json.dumps({"emotional_strength": 80, "curiosity": 75, "ctr_prediction": 78,
                                      "readability": 85, "mobile_visibility": 82, "trending_fit": 80,
                                      "reason": "clear and bold"}))
        p = str(content)
        if kw.get("system") and "SCRIPT:" not in p and '"titles"' not in p:
            FakeAnthropic.calls.append("draft")
            return _reply(SCRIPT)
        if '"main_takeaway"' in p:
            FakeAnthropic.calls.append("outline")
            return _reply(json.dumps({"main_takeaway": "AI tools save hours", "reveal": "voice notes",
                                      "sections": [{"title": "Writing assistant", "key_point": "drafts emails posts"},
                                                   {"title": "Spreadsheet helper", "key_point": "formulas charts data"},
                                                   {"title": "Voice notes", "key_point": "meetings transcript action items"}],
                                      "key_takeaways": ["pick one tool"]}))
        if '"hooks": [' in p:
            FakeAnthropic.calls.append("hook_gen")
            return _reply(json.dumps({"hooks": [f"Stop scrolling — hook number {i} about AI tools" for i in range(5)]}))
        if "drop_off_probability" in p:
            FakeAnthropic.calls.append("hook_score")
            n = len(re.findall(r'"index":\s*\d+', p)) or 5
            return _reply(json.dumps({"scores": [{"index": str(i), "drop_off_probability": 20, "ctr_influence": 80,
                                                  "curiosity_score": 80, "engagement_score": 75} for i in range(n)]}))
        if '"titles": [' in p:
            FakeAnthropic.calls.append("title_gen")
            cat = abs(hash(p)) % 1000
            return _reply(json.dumps({"titles": [f"7 Free AI Tools That Save Hours Every Week v{cat}-{i}"
                                                 for i in range(3)]}))
        if "Score each YouTube title" in p:
            FakeAnthropic.calls.append("title_score")
            n = len(re.findall(r'"index":\s*\d+', p))
            return _reply(json.dumps({"scores": [{"index": i, "search_match": 9, "curiosity_gap": 8,
                                                  "emotional_charge": 7, "truthfulness": 9, "length_fit": "8/10"}
                                                 for i in range(n)]}))
        if '"segments": [' in p or "For EACH segment" in p:
            FakeAnthropic.calls.append("visual_plan")
            idxs = sorted({int(i) for i in re.findall(r'"index":\s*(\d+)', p)})
            return _reply(json.dumps({"segments": [{"index": i, "visual_keywords": ["laptop", "office", "ai"],
                                                    "stock_footage_query": f"laptop office scene {i}",
                                                    "camera_movement": "slow_zoom_in" if i % 2 else "static",
                                                    "transition": "cut"} for i in idxs]}))
        if '"flags"' in p:
            FakeAnthropic.calls.append("fact_check")
            return _reply('{"flags": []}')
        if "SCRIPT:" in p:                       # retention / voice passes return the script
            FakeAnthropic.calls.append("pass")
            return _reply(p.split("SCRIPT:", 1)[1].strip())
        if '"hashtags"' in p or "HASHTAGS" in p:
            FakeAnthropic.calls.append("seo")
            return _reply(json.dumps({
                "title": "unused — Title AI wins",
                "description": "Save hours with these free AI tools.\n\n[TIMESTAMPS]\n\n[RELATED_LINKS]\n[CHANNEL_LINK]",
                "tags": ["ai tools", "free ai tools", "ai for beginners", "<bad>tag", "productivity"],
                "hashtags": ["#AITools", "#Productivity", "#AI"],
            }))
        FakeAnthropic.calls.append("other")
        return _reply("{}")


# ── Fake media services ─────────────────────────────────────────────────────────

def _ffmpeg(*args):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True)


def _probe(path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True, check=True)
    return float(out.stdout.strip())


def _fake_edge_tts_module():
    mod = types.ModuleType("edge_tts")

    class Communicate:
        def __init__(self, text, voice=None, rate=None, pitch=None):
            self.seconds = max(3.0, len(text.split()) / 2.6)   # ~156 wpm

        async def save(self, dest):
            _ffmpeg("-f", "lavfi", "-i", f"sine=frequency=220:duration={self.seconds:.2f}",
                    "-c:a", "libmp3lame", "-b:a", "64k", dest)
    mod.Communicate = Communicate
    return mod


def _fake_whisper_module():
    mod = types.ModuleType("whisper")

    class Model:
        def transcribe(self, audio_path, **kw):
            dur = _probe(audio_path)
            words = re.sub(r"\[VISUAL:[^\]]*\]", "", SCRIPT).split()
            step = dur / len(words)
            segs = []
            for s in range(0, len(words), 8):
                chunk = words[s:s + 8]
                segs.append({
                    "start": s * step, "end": (s + len(chunk)) * step,
                    "text": " " + " ".join(w.lower().strip(".,") for w in chunk),   # Whisper-style text
                    "words": [{"word": " " + w, "start": (s + j) * step, "end": (s + j + 1) * step}
                              for j, w in enumerate(chunk)],
                })
            return {"segments": segs}
    mod.load_model = lambda name: Model()
    return mod


def _fake_pexels_search(query, per_page, _retries=3):
    base = abs(hash(query)) % 10_000
    return [{"id": base * 100 + i, "duration": 4,
             "video_files": [{"link": f"fake://{base}-{i}.mp4", "width": 1280, "height": 720,
                              "quality": "hd", "file_type": "video/mp4"}]}
            for i in range(per_page)]


def _fake_download(url, dest):
    seed = abs(hash(url)) % 6
    pattern = ["testsrc", "testsrc2", "smptebars", "rgbtestsrc", "mandelbrot", "life"][seed]
    _ffmpeg("-f", "lavfi", "-i", f"{pattern}=size=640x360:rate=30", "-t", "4",
            "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", str(dest))


def _fake_youtube():
    yt = mock.MagicMock()
    req = mock.MagicMock()
    req.next_chunk.return_value = (None, {"id": "VIDpytest01"})
    yt.videos().insert.return_value = req
    yt.channels().list().execute.return_value = {"items": [{"id": "UCtest", "snippet": {"customUrl": "@pytest"}}]}
    yt.playlists().insert().execute.return_value = {"id": "PLtest"}
    return yt


# ── The test ────────────────────────────────────────────────────────────────────

@pytest.fixture
def pipeline_env(tmp_path, monkeypatch):
    out = tmp_path / "output"
    out.mkdir()
    monkeypatch.setitem(sys.modules, "edge_tts", _fake_edge_tts_module())
    monkeypatch.setitem(sys.modules, "whisper", _fake_whisper_module())
    # Patch the class on whatever anthropic module is already imported (real SDK
    # or the conftest stub) — modules that did `import anthropic` earlier keep
    # their reference to that module object.
    if "anthropic" not in sys.modules:
        sys.modules["anthropic"] = types.ModuleType("anthropic")
    monkeypatch.setattr(sys.modules["anthropic"], "Anthropic", FakeAnthropic, raising=False)
    try:                                   # the Google client is only needed for two classes here
        import googleapiclient.http, googleapiclient.errors  # noqa: F401
    except ImportError:
        g, http, errors = (types.ModuleType(n) for n in
                           ("googleapiclient", "googleapiclient.http", "googleapiclient.errors"))
        http.MediaFileUpload = lambda *a, **k: object()
        errors.HttpError = type("HttpError", (Exception,), {})
        g.http, g.errors = http, errors
        for name, m in (("googleapiclient", g), ("googleapiclient.http", http), ("googleapiclient.errors", errors)):
            monkeypatch.setitem(sys.modules, name, m)
    FakeAnthropic.calls = []

    import config
    for mod_name in ("config", "master", "upload", "quality_gate", "research", "seo"):
        mod = __import__(mod_name)
        if hasattr(mod, "OUTPUT_DIR"):
            monkeypatch.setattr(mod, "OUTPUT_DIR", out)
    monkeypatch.setattr(config, "PEXELS_API_KEY", "fake")
    monkeypatch.setattr(config, "YOUTUBE_API_KEY", "")
    monkeypatch.setattr(config, "TARGET_WORD_COUNT", 150)

    import runcontrol
    monkeypatch.setattr(runcontrol, "LOCK_FILE", tmp_path / "run.lock")
    monkeypatch.setattr(runcontrol, "STOP_FILE", tmp_path / "STOP")

    import visuals
    monkeypatch.setattr(visuals, "PEXELS_API_KEY", "fake")
    monkeypatch.setattr(visuals, "_search_pexels", _fake_pexels_search)
    monkeypatch.setattr(visuals, "_stream_download", _fake_download)

    import upload
    yt = _fake_youtube()
    monkeypatch.setattr(upload, "get_youtube_service", lambda: yt)
    monkeypatch.setattr(upload, "YOUTUBE_PRIVACY", "scheduled")

    import keywords_queue as kq
    kq.add_keywords([KEYWORD] + [f"pytest e2e filler {i}" for i in range(5)])
    yield SimpleNamespace(out=out, yt=yt, kq=kq)
    for item in kq.load_queue():
        if item["keyword"].startswith("pytest e2e"):
            kq.remove_keyword(item["keyword"])


def test_full_pipeline_produces_and_schedules_a_video(pipeline_env, monkeypatch):
    import db
    import master
    monkeypatch.setattr(sys, "argv", ["master.py", "--count", "1"])
    try:
        master.main()
    except SystemExit as exc:
        assert exc.code in (0, None), f"pipeline exited with {exc.code}"

    from config import slugify
    slug = slugify(KEYWORD)
    d = pipeline_env.out / slug

    # Every stage produced its artifact (and no half-written .part files remain)
    for name in ("script.txt", "outline.json", "voice.mp3", "video.mp4", "seo.json", "thumbnail.jpg",
                 "uploaded.txt", "publish_at.txt"):
        assert (d / name).exists(), f"missing {name}"
    assert not list(d.rglob("*.part*"))

    # Video length matches the narration (visual plan rescaled to real audio)
    assert abs(_probe(d / "video.mp4") - _probe(d / "voice.mp3")) < 1.0

    # Captions use the script's own words
    srt = (d / "work" / "captions.srt").read_text()
    assert "Stop scrolling." in srt and ",1000" not in srt

    # SEO: Title AI title, sanitized tags, valid chapters, placeholders resolved
    seo = json.loads((d / "seo.json").read_text())
    assert seo["title"].startswith("7 Free AI Tools")
    body = pipeline_env.yt.videos().insert.call_args.kwargs["body"]
    assert all("<" not in t for t in body["snippet"]["tags"])
    assert "[CHANNEL_LINK]" not in body["snippet"]["description"]
    assert body["status"]["privacyStatus"] == "private" and "publishAt" in body["status"]

    # Thumbnail under YouTube's 2 MB limit
    assert (d / "thumbnail.jpg").stat().st_size < 2_000_000

    # Gate passed on real (non-placeholder) scores; state machine reached "scheduled"
    v = db.get_video(slug)
    assert v["gate_passed"] == 1
    assert v["state"] == "scheduled" and v["video_id"] == "VIDpytest01"
    assert (d / "uploaded.txt").read_text() == "VIDpytest01"

    # Keyword left the queue only after success; lock released
    assert KEYWORD not in pipeline_env.kq.peek_keywords(100)
    import runcontrol
    assert runcontrol.lock_holder() is None

    # All AI stages were exercised
    for stage in ("outline", "hook_gen", "hook_score", "draft", "pass", "fact_check", "visual_plan",
                  "title_gen", "title_score", "seo", "vision"):
        assert stage in FakeAnthropic.calls, f"stage {stage} never called"
