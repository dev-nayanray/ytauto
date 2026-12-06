"""Multi-account channels, per-channel identity profiles and per-channel Channel SEO."""
import asyncio
import json

import pytest

import channels


@pytest.fixture
def reg(tmp_path, monkeypatch):
    """An isolated registry, token folder, profiles and pipeline settings."""
    monkeypatch.setattr(channels, "REGISTRY_FILE", tmp_path / "data" / "channels.json")
    monkeypatch.setattr(channels, "TOKENS_DIR", tmp_path / "tokens")
    monkeypatch.setattr(channels, "PROFILES_FILE", tmp_path / "channel_profiles.json")
    monkeypatch.setattr(channels, "BASE", tmp_path)
    import config
    monkeypatch.setattr(config, "YOUTUBE_TOKEN_FILE", tmp_path / "token.json")
    import channel_settings
    store = {}
    monkeypatch.setattr(channel_settings, "save", lambda d: store.update(d))
    monkeypatch.setattr(channel_settings, "load", lambda: {"channel_niche": "AI tools", "channel_description": "d",
                                                           "seed_topics": ["ai"], **store})
    monkeypatch.setattr(channel_settings, "get", lambda k, default=None: store.get(k, default))
    from meditation import settings as ms
    med = {"token_file": str(tmp_path / "token_meditation.json")}

    class _S:
        channel_name = "Calm Waves"

        @property
        def token_path(self):
            from pathlib import Path
            p = Path(med["token_file"])
            return p if p.is_absolute() else tmp_path / p
    monkeypatch.setattr(ms, "save", lambda d: med.update(d))
    monkeypatch.setattr(ms, "load", lambda: _S())
    return {"store": store, "med": med, "tmp": tmp_path}


def _token(scopes=("https://www.googleapis.com/auth/youtube",)):
    return json.dumps({"token": "t", "refresh_token": "r", "scopes": list(scopes)})


def test_any_number_of_channels_and_switching_pipelines(reg):
    channels.register("UC_TECH", "Code Creativity Bd", _token())
    channels.register("UC_CALM", "Calm Waves", _token())
    channels.register("UC_THIRD", "Third channel", _token())
    assert {c["id"] for c in channels.list_channels()} == {"UC_TECH", "UC_CALM", "UC_THIRD"}

    channels.assign("meditation", "UC_CALM")
    channels.assign("main", "UC_TECH")
    assert channels.resolve("meditation") == "UC_CALM" and channels.resolve("main") == "UC_TECH"
    assert (reg["tmp"] / "token.json").exists()                                  # main pipeline login
    assert reg["med"]["token_file"].endswith("UC_CALM.json")                      # meditation login
    assert channels.roles_of("UC_CALM") == ["meditation"]

    channels.assign("meditation", "UC_THIRD")                                    # switch, no new login
    assert channels.roles_of("UC_CALM") == [] and reg["med"]["token_file"].endswith("UC_THIRD.json")


def test_disconnect_unassigns_and_removes_the_login(reg):
    channels.register("UC_TECH", "Tech", _token())
    channels.assign("main", "UC_TECH")
    channels.disconnect("UC_TECH")
    assert channels.list_channels() == [] and channels.resolve("main") is None
    assert not (reg["tmp"] / "token.json").exists() and not (reg["tmp"] / "tokens" / "UC_TECH.json").exists()


def test_full_access_is_read_from_the_login(reg):
    import upload
    channels.register("UC_A", "A", _token(upload.SCOPES))
    channels.register("UC_B", "B", _token())
    by_id = {c["id"]: c for c in channels.list_channels()}
    assert by_id["UC_A"]["full_access"] and not by_id["UC_B"]["full_access"]


def test_identity_belongs_to_the_channel_and_feeds_its_pipeline(reg):
    channels.register("UC_TECH", "Code Creativity Bd", _token())
    channels.register("UC_CALM", "Calm Waves", _token())
    channels.assign("main", "UC_TECH")
    channels.assign("meditation", "UC_CALM")
    assert "sleep" in channels.load_profile("meditation")["niche"].lower()       # role defaults
    channels.save_profile("UC_TECH", {"niche": "AI tutorials in Bangla", "language": "Bangla"})
    channels.save_profile("UC_CALM", {"name": "Calm Waves", "keywords": "rain sounds, sleep music"})
    assert channels.load_profile("main")["niche"] == "AI tutorials in Bangla"     # role → its channel
    assert channels.load_profile("UC_CALM")["keywords"] == ["rain sounds", "sleep music"]
    assert reg["store"]["channel_niche"] == "AI tutorials in Bangla"            # main pipeline mirror
    assert reg["med"]["channel_name"] == "Calm Waves"
    assert "Bangla" in channels.profile_brief("main") and "Bangla" not in channels.profile_brief("meditation")


def test_unknown_channel_is_rejected(reg):
    with pytest.raises(KeyError):
        channels.load_profile("UC_NOPE")
    with pytest.raises(KeyError):
        channels.assign("main", "UC_NOPE")


def test_youtube_client_never_logs_in_for_an_unconnected_channel(reg):
    with pytest.raises(PermissionError):
        channels.youtube("main")


def test_only_one_google_login_at_a_time(reg):
    assert channels.login_lock.acquire(blocking=False)
    try:
        with pytest.raises(RuntimeError, match="already open"):
            channels.connect_new(role="meditation")
    finally:
        channels.login_lock.release()


class _Req:
    def __init__(self, body):
        self.body = body

    async def json(self):
        return self.body


def test_seo_current_for_unconnected_role_explains_what_to_do(reg):
    from web import channel_seo
    r = asyncio.run(channel_seo.fetch_current_channel_seo(channel="meditation"))
    body = json.loads(r.body)
    assert r.status_code == 400 and body["needs_connect"] and "Account page" in body["error"]
    bad = asyncio.run(channel_seo.fetch_current_channel_seo(channel="UC_NOPE"))
    assert bad.status_code == 404


def test_generate_uses_the_channels_identity_and_keeps_state_per_channel(monkeypatch, reg):
    from web import channel_seo
    import claude_json
    channels.register("UC_CALM", "Calm Waves", _token())
    channels.save_profile("UC_CALM", {"name": "Calm Waves", "niche": "sleep music"})
    saved = {}
    monkeypatch.setattr(channel_seo, "_channel_seo_save", lambda data, cid="main": saved.__setitem__(cid, data))
    monkeypatch.setattr(channel_seo, "_channel_seo_load", lambda cid="main": saved.get(cid, {}))
    prompts = []

    def fake_ask(schema, prompt, stage, system="", effort="medium", **kw):
        prompts.append(prompt)
        return {"description": "Calm <sleep> music " * 80, "keywords": ["sleep music", "rain sounds"],
                "improvement_notes": [], "trailer_hook": "", "banner_tagline": "", "about_links": [],
                "featured_sections": [], "seo_tips": []}
    monkeypatch.setattr(claude_json, "ask_json", fake_ask)
    r = asyncio.run(channel_seo.generate_channel_seo(_Req({"channel": "UC_CALM"})))
    data = json.loads(r.body)
    assert r.status_code == 200 and data["channel"] == "UC_CALM"
    assert "Calm Waves" in prompts[0] and "sleep music" in prompts[0]
    assert "<" not in data["description"] and len(data["description"]) <= 1000
    assert list(saved) == ["UC_CALM"]                                # other channels' SEO untouched


def test_claude_failures_come_back_as_readable_errors(monkeypatch, reg):
    from web import channel_seo
    import claude_json

    def boom(*a, **k):
        raise claude_json.ClaudeUnavailable("Anthropic credit is exhausted")
    monkeypatch.setattr(claude_json, "ask_json", boom)
    r = asyncio.run(channel_seo.analyze_channel_seo(_Req({"channel": "main", "current_description": "x"})))
    assert r.status_code == 503 and "credit" in json.loads(r.body)["error"]


def test_apply_targets_the_selected_channels_login(monkeypatch, reg):
    from web import channel_seo
    channels.register("UC_CALM", "Calm Waves", _token())
    used = []

    class _Exec:
        def __init__(self, v):
            self.v = v

        def execute(self):
            return self.v

    class _Ch:
        def list(self, **k):
            return _Exec({"items": [{"id": "UC_CALM", "brandingSettings": {"channel": {"description": "old"}}}]})

        def update(self, **k):
            used.append(k["body"]["brandingSettings"]["channel"]["description"])
            return _Exec({})

    class _YT:
        def channels(self):
            return _Ch()
    monkeypatch.setattr(channels, "youtube", lambda cid: used.append(cid) or _YT())
    store = {}
    monkeypatch.setattr(channel_seo, "_channel_seo_load", lambda cid="main": store.get(cid, {}))
    monkeypatch.setattr(channel_seo, "_channel_seo_save", lambda data, cid="main": store.__setitem__(cid, data))

    async def _nobroadcast(msg):
        return None
    monkeypatch.setattr(channel_seo._core, "_broadcast", _nobroadcast)
    r = asyncio.run(channel_seo.apply_channel_seo(_Req({"channel": "UC_CALM", "description": "New calm text",
                                                        "keywords": ["sleep music"]})))
    assert r.status_code == 200 and used == ["UC_CALM", "New calm text"]
    assert store["UC_CALM"]["history"][-1]["previous"]["description"] == "old"


def test_login_is_loaded_with_its_own_granted_scopes(tmp_path):
    """Requesting more scopes than granted breaks the hourly refresh — never do that."""
    import upload
    tok = tmp_path / "t.json"
    tok.write_text(json.dumps({"token": "a", "refresh_token": "r", "client_id": "c", "client_secret": "s",
                               "scopes": ["https://www.googleapis.com/auth/youtube"],
                               "expiry": "2999-01-01T00:00:00Z"}), encoding="utf-8")
    creds = upload.load_credentials(tok)
    assert creds.scopes == ["https://www.googleapis.com/auth/youtube"]


def test_drive_and_sheets_use_their_own_login(tmp_path, monkeypatch):
    import upload
    monkeypatch.setattr(upload, "WORKSPACE_TOKEN_FILE", tmp_path / "token_google.json")
    monkeypatch.setattr(upload, "YOUTUBE_TOKEN_FILE", tmp_path / "token.json")
    (tmp_path / "token.json").write_text(json.dumps({"scopes": upload.YOUTUBE_FULL_SCOPES}))
    assert upload.workspace_token_file() is None                      # a YouTube login is not enough
    (tmp_path / "token_google.json").write_text(json.dumps({"scopes": upload.WORKSPACE_SCOPES}))
    assert upload.workspace_token_file() == tmp_path / "token_google.json"
    assert not set(upload.YOUTUBE_FULL_SCOPES) & set(upload.WORKSPACE_SCOPES)   # never mixed in one login


def test_reconnecting_a_known_channel_is_reported(monkeypatch, reg):
    import upload
    channels.register("UC_TECH", "Code Creativity Bd", _token())

    class _Creds:
        def to_json(self):
            return _token()
    monkeypatch.setattr(upload, "run_login", lambda sc: _Creds())
    monkeypatch.setattr(channels, "_whoami", lambda tok, sc: ("UC_TECH", "Code Creativity Bd"))
    r = channels.connect_new(role=None, full=True)
    assert r["already"] and len(channels.list_channels()) == 1
    monkeypatch.setattr(channels, "_whoami", lambda tok, sc: ("UC_CALM", "Calm Waves"))
    r = channels.connect_new(role="meditation")
    assert not r["already"] and channels.resolve("meditation") == "UC_CALM"


def test_google_login_always_shows_the_account_picker(monkeypatch, tmp_path):
    import upload
    seen = {}

    class _Flow:
        def run_local_server(self, **kw):
            seen.update(kw)
            return "creds"
    monkeypatch.setattr(upload, "_check_secrets_type", lambda: {"redirect": ("localhost", 8090, True)})
    monkeypatch.setattr(upload, "YOUTUBE_CLIENT_SECRETS", tmp_path / "cs.json")
    (tmp_path / "cs.json").write_text("{}")
    import google_auth_oauthlib.flow as gf
    monkeypatch.setattr(gf.InstalledAppFlow, "from_client_secrets_file", classmethod(lambda cls, *a, **k: _Flow()))
    assert upload.run_login(["x"]) == "creds"
    assert "select_account" in seen["prompt"] and seen["port"] == 8090


def test_overview_lists_every_channel_with_totals_and_errors(monkeypatch, reg):
    channels.register("UC_TECH", "Code Creativity Bd", _token())
    channels.register("UC_CALM", "SereneScape", _token())
    channels.assign("main", "UC_TECH")
    channels.assign("meditation", "UC_CALM")

    def live(cid):
        if cid == "UC_CALM":
            raise RuntimeError("invalid_grant: Token has been expired or revoked")
        return {"title": "Code Creativity Bd", "subscribers": 7, "views": 575, "videos": 55, "recent": []}
    monkeypatch.setattr(channels, "_channel_live", live)
    monkeypatch.setattr(channels, "_pipeline_counts", lambda role: {"made": 1, "waiting": 1, "scheduled": 0,
                                                                    "uploaded": 0})
    data = channels.overview(refresh=True)
    by = {c["id"]: c for c in data["channels"]}
    assert set(by) == {"UC_TECH", "UC_CALM"} and data["totals"]["channels"] == 2
    assert data["totals"]["subscribers"] == 7 and by["UC_TECH"]["roles"] == ["main"]
    assert "reconnect" in by["UC_CALM"]["error"] and by["UC_CALM"]["pipelines"]["meditation"]["waiting"] == 1
    # cached until channels change
    assert channels.overview() is data
    channels.assign("meditation", None)
    assert channels.overview() is not data


# ── the checklist score and the step that completes a text to 100 ─────────────

_KEYWORDS = ["deep sleep music", "rain sounds", "relaxing music", "sleep sounds", "meditation music",
             "calming music", "ocean waves", "nature sounds", "study music", "stress relief music",
             "white noise for sleep", "432 Hz music", "fireplace sounds", "night ambience", "Calm Waves"]


def test_channel_seo_checklist_scores_the_same_way_as_the_dashboard():
    from web import channel_seo as cs
    short = cs.rate_channel_seo("Welcome.", "sleep music")
    assert 0 < short["score"] < 40 and short["missing_keywords"] == ["sleep music"]
    full = ("Deep sleep music and rain sounds for calm nights. " * 10
            + "New videos every day. Check out our playlists. Subscribe for more. "
            + ", ".join(_KEYWORDS[1:]) + ".")
    rating = cs.rate_channel_seo(full, _KEYWORDS)
    assert rating["score"] == 100 and rating["grade"] == "A" and rating["kws_in_desc"] == 15
    assert cs.rate_channel_seo(full, ", ".join(_KEYWORDS))["score"] == 100      # a string works too


def test_completion_brings_a_description_to_100_without_changing_its_meaning():
    from web import channel_seo as cs
    desc = ("Welcome to Calm Waves. Peaceful nature videos for quiet evenings, made for sleeping, "
            "studying and unwinding.")
    before = cs.rate_channel_seo(desc, _KEYWORDS)
    assert before["score"] < 50 and "relaxing music" in before["missing_keywords"]
    new_desc, new_kws = cs.complete_channel_seo(desc, _KEYWORDS, schedule="1 video daily")
    after = cs.rate_channel_seo(new_desc, new_kws)
    assert after["score"] == 100 and after["missing_keywords"] == []
    assert new_desc.startswith("Deep sleep music, rain sounds and relaxing music. ") and desc in new_desc
    assert "New videos daily." in new_desc and "Check out our playlists" in new_desc
    assert "Subscribe and turn on notifications" in new_desc and 700 <= len(new_desc) <= 1000
    assert new_kws == _KEYWORDS


def test_completion_keeps_what_matters_when_the_text_is_too_long_for_youtube():
    from web import channel_seo as cs
    base = " ".join(f"Filler sentence number {n} says nothing that the checklist needs." for n in range(60))
    new_desc, new_kws = cs.complete_channel_seo(base, _KEYWORDS, schedule="")
    assert len(new_desc) <= 1000
    assert cs.rate_channel_seo(new_desc, new_kws)["score"] == 100       # filler gave way, nothing required did
    assert "Check out our playlists" in new_desc and "Subscribe" in new_desc


def test_generated_channel_seo_is_completed_before_it_is_returned(monkeypatch, reg):
    from web import channel_seo
    import claude_json
    channels.register("UC_CALM", "Calm Waves", _token())
    channels.save_profile("UC_CALM", {"name": "Calm Waves", "niche": "sleep music",
                                      "upload_schedule": "New videos every day."})
    monkeypatch.setattr(channel_seo, "_channel_seo_save", lambda data, cid="main": None)
    monkeypatch.setattr(channel_seo, "_channel_seo_load", lambda cid="main": {})

    def fake_ask(schema, prompt, stage, system="", effort="medium", **kw):
        # a good text that still misses two keywords and the "Check out" line
        text = ("Deep sleep music by Calm Waves. " + ", ".join(_KEYWORDS[:13])
                + ". New videos every day. Subscribe and turn on notifications so you never miss a new video.")
        return {"description": text, "keywords": list(_KEYWORDS), "improvement_notes": [], "trailer_hook": "",
                "banner_tagline": "", "about_links": [], "featured_sections": [], "seo_tips": []}

    monkeypatch.setattr(claude_json, "ask_json", fake_ask)
    data = json.loads(asyncio.run(channel_seo.generate_channel_seo(_Req({"channel": "UC_CALM"}))).body)
    assert data["seo_score"] == 100 and data["seo_missing_keywords"] == []
    assert channel_seo.rate_channel_seo(data["description"], data["keywords"])["score"] == 100


def test_complete_endpoint_needs_text_and_adds_nothing_when_nothing_is_missing():
    from web import channel_seo
    assert asyncio.run(channel_seo.complete_seo(_Req({"channel": "main", "description": "  "}))).status_code == 400
    full = ("Deep sleep music and rain sounds for calm nights. " * 10
            + "New videos every day. Check out our playlists. Subscribe for more. " + ", ".join(_KEYWORDS[1:]) + ".")
    body = json.loads(asyncio.run(channel_seo.complete_seo(
        _Req({"channel": "main", "description": full, "keywords": _KEYWORDS}))).body)
    assert body["score"] == 100 and body["description"] == full

