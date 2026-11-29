"""Second audit pass — shorts, thumbnails, Drive, Sheets, analytics, Telegram."""
import sys
import types
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pytest

# gdrive/sheets import googleapiclient at module level — stub it where absent.
for _m in ("googleapiclient", "googleapiclient.discovery", "googleapiclient.http"):
    sys.modules.setdefault(_m, types.ModuleType(_m))
sys.modules["googleapiclient.discovery"].build = getattr(sys.modules["googleapiclient.discovery"], "build", None)
sys.modules["googleapiclient.http"].MediaFileUpload = getattr(sys.modules["googleapiclient.http"], "MediaFileUpload", object)


# ── Shorts ──────────────────────────────────────────────────────────────────────

def test_short_picks_sharpest_portrait_not_smallest():
    import shorts
    files = [
        {"link": "a", "width": 240, "height": 426},
        {"link": "b", "width": 720, "height": 1280},
        {"link": "c", "width": 1080, "height": 1920},
        {"link": "d", "width": 2160, "height": 3840},     # 4K: too big to need
        {"link": "e", "width": 1920, "height": 1080},     # landscape
    ]
    assert shorts.pick_portrait_file(files)["link"] == "c"


def test_short_upload_respects_publish_guard(tmp_path):
    import shorts
    import upload
    (tmp_path / "short").mkdir()
    (tmp_path / "rejected.json").write_text("{}")
    with mock.patch.object(upload, "get_youtube_service", side_effect=AssertionError("must not upload")):
        with pytest.raises(upload.PublishBlocked):
            shorts.upload_short(tmp_path / "short" / "video.mp4", "kw", tmp_path)


# ── Thumbnails ──────────────────────────────────────────────────────────────────

def test_concepts_spread_over_frames_and_styles():
    import thumb
    frames = ["f0", "f1", "f2"]
    styles = [(f"s{i}", None) for i in range(5)]
    combos = thumb.concept_combos(frames, styles, 10)
    assert len(combos) == 10
    assert len({c[1] for c in combos}) == 3            # all frames used (was 2)
    assert len({c[2] for c in combos}) == 5            # all styles used
    assert len({(c[1], c[2]) for c in combos}) == 10   # no duplicate pair


def test_style_index_is_stable():
    import thumb
    assert thumb._style_index("Best AI tools") == thumb._style_index("Best AI tools")
    assert 0 <= thumb._style_index("x") < 4


def test_thumbnail_saved_under_youtube_limit(tmp_path, monkeypatch):
    import random
    from PIL import Image
    import thumb
    monkeypatch.setattr(thumb, "YOUTUBE_THUMB_MAX_BYTES", 150_000)
    rnd = random.Random(1)
    img = Image.frombytes("RGB", (1280, 720), bytes(rnd.getrandbits(8) for _ in range(1280 * 720 * 3)))
    out = tmp_path / "t.jpg"
    thumb.save_thumbnail_jpeg(img, out)
    assert out.stat().st_size <= 150_000


def test_vision_scoring_skipped_when_credit_exhausted(tmp_path, monkeypatch):
    import thumb
    monkeypatch.setattr(thumb, "ANTHROPIC_API_KEY", "k")
    with mock.patch("cost_tracker.is_anthropic_known_exhausted", return_value=True), \
         mock.patch("anthropic.Anthropic", side_effect=AssertionError("no API call")):
        assert thumb._score_concept_llm(tmp_path / "x.jpg", "t") == {}


# ── Drive ───────────────────────────────────────────────────────────────────────

def test_drive_query_escaping():
    import gdrive
    assert gdrive._q("what's new") == "what\\'s new"
    assert gdrive._q("a\\b") == "a\\\\b"


def test_drive_backup_private_by_default_and_retries_failures(tmp_path, monkeypatch):
    import gdrive
    (tmp_path / "video.mp4").write_bytes(b"v")
    (tmp_path / "script.txt").write_text("s")
    seg = tmp_path / "clips" / "segments"
    seg.mkdir(parents=True)
    (seg / "seg_000.mp4").write_bytes(b"c")
    svc = mock.MagicMock()
    monkeypatch.setattr(gdrive, "_drive_service", lambda: svc)
    monkeypatch.setattr(gdrive, "_get_or_create_folder", lambda s, name, parent_id=None: f"id-{name}")
    monkeypatch.setattr(gdrive, "_existing_names", lambda s, pid: set())
    uploaded = []

    def fake_upload(s, path, parent, name=None):
        if path.name == "script.txt":
            raise RuntimeError("network")
        uploaded.append(name or path.name)
        return "fid"
    monkeypatch.setattr(gdrive, "_upload_file", fake_upload)
    gdrive.backup_full_folder(tmp_path, "what's new in AI")
    assert "segments__seg_000.mp4" in uploaded                 # segment clips are backed up
    svc.permissions().create.assert_not_called()               # not shared publicly
    assert not (tmp_path / "drive_folder_id.txt").exists()     # incomplete → retried next time


# ── Sheets ──────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("value,expected", [
    ("=IMPORTXML(\"http://evil\")", "'=IMPORTXML(\"http://evil\")"),
    ("+1 trick", "'+1 trick"),
    ("@everyone", "'@everyone"),
    ("-5", "-5"),                       # real numbers stay numbers
    ("Best AI tools", "Best AI tools"),
])
def test_sheet_cells_cannot_become_formulas(value, expected):
    import sheets
    assert sheets.safe_cell(value) == expected


def test_created_sheet_id_is_reused_without_env(monkeypatch):
    import sheets
    import state_store
    monkeypatch.delenv("GOOGLE_SHEET_ID", raising=False)
    state_store.save("google_sheet", {"id": "pytest_sheet_123"})
    svc = mock.MagicMock()
    assert sheets._ensure_spreadsheet(svc) == "pytest_sheet_123"
    svc.spreadsheets().create.assert_not_called()
    state_store.save("google_sheet", {})


# ── Analytics ───────────────────────────────────────────────────────────────────

def test_analytics_start_date_never_in_future():
    import youtube_analytics as ya
    future = (date.today() + timedelta(days=3)).isoformat() + "T15:00:00+00:00"
    assert ya._safe_start_date(future) == date.today().isoformat()
    assert ya._safe_start_date("2025-01-02T00:00:00Z") == "2025-01-02"
    assert ya._safe_start_date("garbage") == (date.today() - timedelta(days=730)).isoformat()


def test_analytics_service_is_cached(monkeypatch):
    import youtube_analytics as ya
    calls = []
    monkeypatch.setattr(ya, "_build_service", lambda: calls.append(1) or object())
    ya._SERVICE_CACHE.update(svc=None, at=0.0)
    a, b = ya._service(), ya._service()
    assert a is b and len(calls) == 1
    ya._SERVICE_CACHE.update(svc=None, at=0.0)
