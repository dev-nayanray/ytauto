"""System check, phase 1: lost Telegram alerts, the gambling false positive, research promises the
settings can't keep, and naive-UTC timestamps without the deprecated utcnow()."""
from datetime import datetime, timezone

import pytest

import content_policy
import telegram_bot
from meditation import director, settings as ms


class _Resp:
    def __init__(self, ok, status, text=""):
        self.ok, self.status_code, self.text = ok, status, text


def test_telegram_has_one_api_and_resends_bad_html_as_plain_text(monkeypatch):
    import inspect
    src = inspect.getsource(telegram_bot)
    assert src.count("def _api(") == 1 and src.count("def esc(") == 1
    monkeypatch.setattr(telegram_bot, "TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setattr(telegram_bot, "TELEGRAM_CHAT_ID", "c")
    sent = []

    def post(url, timeout=None, **kw):
        sent.append(kw["json"])
        if "parse_mode" in kw["json"]:
            return _Resp(False, 400, 'Bad Request: can\'t parse entities: Unsupported start tag "httperror"')
        return _Resp(True, 200)
    monkeypatch.setattr(telegram_bot.requests, "post", post)
    assert telegram_bot.send("❌ <b>failed</b>\n<HttpError 400 bad>") is True
    assert len(sent) == 2 and "parse_mode" not in sent[1]
    assert sent[1]["text"] == "❌ failed\n"                       # tags stripped in the plain-text copy


def test_meditation_alerts_escape_error_text(monkeypatch):
    from meditation import pipeline
    got = []
    monkeypatch.setattr(telegram_bot, "send", lambda text, **k: got.append(text) or True)
    pipeline._notify(f"❌ <b>failed</b>\n{pipeline._esc('<HttpError 400 when requesting None>')}")
    assert "&lt;HttpError 400" in got[0] and "<b>failed</b>" in got[0]


@pytest.mark.parametrize("text,ok", [
    ("They're betting that quantum computers will decrypt it in the future", True),
    ("It's a safe bet that you will like this", True),
    ("best betting sites in 2026", False),
    ("sports betting tips for beginners", False),
    ("how I bet on football every weekend", False),
    ("online casino bonus", False),
    ("online gambling apps", False),
])
def test_gambling_rule_needs_a_gambling_context(text, ok):
    assert content_policy.check_text(text).ok is ok


def test_research_promises_the_settings_cannot_keep_are_removed():
    s = ms.MeditationSettings()
    s.music_fade_out_minutes = s.sleep_dim_minutes = s.black_screen_after = 0
    angle = ("Steady rain on a dark bedroom window at night. A quiet pad sits underneath and fades out after about "
             "20 minutes, leaving only rain. The picture slowly dims, so the screen is near-dark from 30 minutes on. "
             "Built for falling asleep.")
    out = director.strip_unsupported(angle, s)
    assert out == "Steady rain on a dark bedroom window at night. Built for falling asleep."
    assert director.strip_unsupported("Rain on a cabin roof with the screen fading to a black screen", s) == "Rain on a cabin roof"
    s.music_fade_out_minutes = 20
    assert "fades out" in director.strip_unsupported(angle, s) and "dims" not in director.strip_unsupported(angle, s)
    s.black_screen_after = 30                                         # a black screen also covers "dims"
    assert director.strip_unsupported(angle, s) == angle


def test_research_prompt_carries_the_real_capabilities(monkeypatch, tmp_path):
    s = ms.MeditationSettings()
    s.output_dir = str(tmp_path)
    s.web_research = False
    seen = {}

    def fake_ask(s_, schema, prompt, slug, stage, **kw):
        seen["prompt"] = prompt
        return {"theme": "rain_sleep", "angle": "Rain at night. The music fades out after an hour.",
                "audience": "sleepers", "working_title": "Rain", "keywords": ["rain"], "trend_notes": ""}
    monkeypatch.setattr(director, "_ask", fake_ask)
    monkeypatch.setattr(director, "_youtube_trends", lambda: [])
    concept, by = director.research(s, [], "med_x", theme="rain_sleep")
    assert "VERIFIED PRODUCTION CAPABILITIES" in seen["prompt"] and "never promise" in seen["prompt"]
    assert by == "claude" and concept["angle"] == "Rain at night."


def test_cost_log_timestamps_stay_naive_utc(monkeypatch):
    import cost_tracker
    rows = []
    monkeypatch.setattr(cost_tracker, "_insert_entries", lambda e: rows.extend(e))
    monkeypatch.setattr(cost_tracker, "_migrate_json_once", lambda: None)
    cost_tracker.log_fixed_cost("x", "m", 0.1)
    ts = datetime.fromisoformat(rows[0]["timestamp"])
    assert ts.tzinfo is None
    assert abs((datetime.now(timezone.utc).replace(tzinfo=None) - ts).total_seconds()) < 5
