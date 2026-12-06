"""Uploads only go to the channel assigned to the role; every API key the system uses can be entered."""
import pytest

import api_keys
import channels


class _YT:
    def __init__(self, cid, title="X", fail=False):
        self.cid, self.title, self.fail = cid, title, fail

    def channels(self):
        return self

    def list(self, **kw):
        return self

    def execute(self):
        if self.fail:
            raise RuntimeError("network")
        return {"items": [{"id": self.cid, "snippet": {"title": self.title}}] if self.cid else []}


@pytest.fixture
def registry(monkeypatch):
    reg = {"assign": {"meditation": "UC_serene"}, "channels": {"UC_serene": {"title": "SereneScape"}}}
    monkeypatch.setattr(channels, "_read_registry", lambda: reg)
    return reg


def test_the_assigned_channel_may_upload(registry):
    assert channels.verify_login("meditation", _YT("UC_serene")) == (True, "ok")


def test_a_login_for_another_channel_is_blocked(registry):
    ok, why = channels.verify_login("meditation", _YT("UC_tech", "Code Creativity Bd"))
    assert not ok and "Code Creativity Bd" in why and "SereneScape" in why


def test_unassigned_role_and_network_errors_do_not_block(registry):
    assert channels.verify_login("main", _YT("UC_any"))[0]
    assert channels.verify_login("meditation", _YT("UC_x", fail=True))[0]


def test_publish_checks_the_channel_before_uploading():
    import inspect

    from meditation import publish
    src = inspect.getsource(publish.upload_meditation)
    assert src.index("verify_login") < src.index("def upload(") or src.index("verify_login") < src.index("video_id = upload(")


def test_every_footage_and_sound_key_can_be_entered():
    names = {k["name"] for k in api_keys.KEYS}
    assert {"PIXABAY_API_KEY", "FREESOUND_API_KEY", "ELEVENLABS_API_KEY", "PEXELS_API_KEY"} <= names
    assert "music" in next(k for k in api_keys.KEYS if k["name"] == "ELEVENLABS_API_KEY")["help"]


def test_pixabay_key_test(monkeypatch):
    import requests

    class R:
        def __init__(self, ok, code):
            self.ok, self.status_code = ok, code
    monkeypatch.setattr(requests, "get", lambda url, **k: R(True, 200))
    assert api_keys.test("PIXABAY_API_KEY", "12345678-abcdef")[0]
    monkeypatch.setattr(requests, "get", lambda url, **k: R(False, 400))
    ok, why = api_keys.test("PIXABAY_API_KEY", "12345678-abcdef")
    assert not ok and "rejected" in why
