"""Audit Phase 4 — Telegram escaping, YouTube quota guard, post-publish comment, auto-reply safety."""
import json
from datetime import datetime, timedelta, timezone
from unittest import mock

import pytest

import auto_reply
import telegram_bot
import upload
import yt_quota


# ── Telegram ────────────────────────────────────────────────────────────────────

def test_esc_neutralises_html():
    assert telegram_bot.esc("<HttpError 429 & more>") == "&lt;HttpError 429 &amp; more&gt;"


def test_error_notification_escapes_exception_text(monkeypatch):
    sent = {}
    monkeypatch.setattr(telegram_bot, "send", lambda text, parse_mode="HTML": sent.setdefault("t", text))
    telegram_bot.notify_error("ai <tools>", "upload", "<HttpError 403 quotaExceeded>")
    assert "<HttpError" not in sent["t"] and "&lt;HttpError" in sent["t"]
    assert "<b>Pipeline Error</b>" in sent["t"]               # our own markup is kept


def test_plain_text_fallback_strips_tags():
    kw = telegram_bot._as_plain_text({"json": {"chat_id": 1, "text": "<b>Hi</b> &amp; bye", "parse_mode": "HTML"}})
    assert kw["json"]["text"] == "Hi & bye" and "parse_mode" not in kw["json"]


# ── YouTube quota guard ─────────────────────────────────────────────────────────

@pytest.fixture
def quota_file(tmp_path, monkeypatch):
    monkeypatch.setattr(yt_quota, "_STATE_FILE", tmp_path / "yt_quota.json")
    return tmp_path


def test_quota_error_pauses_calls_until_reset(quota_file):
    assert not yt_quota.is_exhausted()
    assert yt_quota.note_error(Exception("<HttpError 403 ... 'reason': 'quotaExceeded'>"))
    assert yt_quota.is_exhausted()
    assert not yt_quota.note_error(Exception("some other error"))


def test_quota_resets_on_a_new_pacific_day(quota_file, monkeypatch):
    yt_quota.note_error(Exception("quotaExceeded"))
    monkeypatch.setattr(yt_quota, "_pacific_day", lambda: "2999-01-01")
    assert not yt_quota.is_exhausted()


def test_competitor_scan_uses_uploads_playlist_not_search(quota_file, monkeypatch):
    import competitor
    monkeypatch.setattr(competitor, "YOUTUBE_API_KEY", "k")
    yt = mock.MagicMock()
    yt.playlistItems().list().execute.return_value = {"items": [{"contentDetails": {"videoId": "v1"}}]}
    yt.videos().list().execute.return_value = {"items": []}
    import sys
    import types
    disc = types.ModuleType("googleapiclient.discovery")
    disc.build = lambda *a, **k: yt
    monkeypatch.setitem(sys.modules, "googleapiclient", types.ModuleType("googleapiclient"))
    monkeypatch.setitem(sys.modules, "googleapiclient.discovery", disc)
    competitor.fetch_latest_uploads("UCabc123")
    yt.search.assert_not_called()
    kwargs = yt.playlistItems().list.call_args.kwargs
    assert kwargs["playlistId"] == "UUabc123"


# ── Post-publish engagement comment ─────────────────────────────────────────────

def test_comment_posted_only_after_publish_time(tmp_path, monkeypatch):
    monkeypatch.setattr(upload, "OUTPUT_DIR", tmp_path)
    now = datetime.now(timezone.utc)
    for name, when in (("live", now - timedelta(hours=1)), ("later", now + timedelta(days=1))):
        d = tmp_path / name
        d.mkdir()
        (d / "uploaded.txt").write_text(f"id_{name}")
        (d / "publish_at.txt").write_text(when.isoformat())
        (d / "seo.json").write_text(json.dumps({"title": name}))
    posted_on = []
    monkeypatch.setattr(upload, "get_youtube_service", lambda: object())
    monkeypatch.setattr(upload, "post_engagement_comment", lambda yt, vid, seo: posted_on.append(vid) or True)
    assert upload.post_publish_tasks() == 1
    assert posted_on == ["id_live"]
    assert upload.post_publish_tasks() == 0                    # never twice


# ── Auto-reply safety ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("text", ["check https://scam.example", "DM me on telegram", "best crypto investment plan"])
def test_spam_comments_are_skipped(text):
    assert auto_reply._should_skip_comment(text)


def test_reply_filter_blocks_skip_and_links():
    assert auto_reply._clean_reply("SKIP") is None
    assert auto_reply._clean_reply("Sure, see www.example.com") is None
    assert auto_reply._clean_reply("Glad it helped! Which tool will you try first?") is not None


def test_auto_reply_never_answers_own_channel(tmp_path, monkeypatch):
    yt = mock.MagicMock()
    yt.channels().list().execute.return_value = {"items": [{"id": "UCme"}]}
    yt.commentThreads().list().execute.return_value = {"items": [{
        "id": "c1",
        "snippet": {"totalReplyCount": 0, "topLevelComment": {"snippet": {
            "authorChannelId": {"value": "UCme"}, "authorDisplayName": "Me",
            "textDisplay": "What's your experience with this? Drop a comment"}}},
    }]}
    monkeypatch.setattr("upload.get_youtube_service", lambda: yt)
    gen = mock.Mock(return_value="should not be called")
    monkeypatch.setattr(auto_reply, "_generate_reply", gen)
    assert auto_reply.reply_to_comments("vid", tmp_path) == 0
    gen.assert_not_called()
    yt.comments().insert.assert_not_called()
