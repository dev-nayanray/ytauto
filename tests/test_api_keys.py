"""Settings modal → API keys are saved to .env and applied live (no restart)."""
import os
import sys
import types

import pytest

import api_keys
import config


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    monkeypatch.setattr(api_keys, "ENV_FILE", f)
    for name in ("ANTHROPIC_API_KEY", "PEXELS_API_KEY", "TTS_VOICE", "YOUTUBE_API_KEY"):
        monkeypatch.setenv(name, os.environ.get(name, ""))
        monkeypatch.setattr(config, name, getattr(config, name), raising=False)
    return f


def test_save_writes_env_and_applies_live(env_file, monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    fake = types.ModuleType("fake_engine")
    fake.ANTHROPIC_API_KEY = ""            # like `from config import ANTHROPIC_API_KEY`
    monkeypatch.setitem(sys.modules, "fake_engine", fake)

    res = api_keys.save({"ANTHROPIC_API_KEY": "  sk-ant-api03-abcdefghijkl  "})

    assert res["errors"] == {} and res["saved"] == ["ANTHROPIC_API_KEY"]
    assert "ANTHROPIC_API_KEY=sk-ant-api03-abcdefghijkl" in env_file.read_text()
    assert os.environ["ANTHROPIC_API_KEY"] == "sk-ant-api03-abcdefghijkl"
    assert config.ANTHROPIC_API_KEY == "sk-ant-api03-abcdefghijkl"
    assert fake.ANTHROPIC_API_KEY == "sk-ant-api03-abcdefghijkl"


def test_save_preserves_other_lines_and_replaces_in_place(env_file):
    env_file.write_text("# comment\nTELEGRAM_CHAT_ID=1\nPEXELS_API_KEY=old\nPEXELS_API_KEY=dupe\n")
    api_keys.save({"PEXELS_API_KEY": "newkey123"})
    text = env_file.read_text()
    assert text.startswith("# comment\nTELEGRAM_CHAT_ID=1\nPEXELS_API_KEY=newkey123\n")
    assert "old" not in text and "dupe" not in text


def test_empty_value_keeps_existing_secret(env_file):
    env_file.write_text("PEXELS_API_KEY=keepme\n")
    res = api_keys.save({"PEXELS_API_KEY": ""})
    assert res["saved"] == []
    assert "PEXELS_API_KEY=keepme" in env_file.read_text()


def test_wrong_prefix_is_rejected_and_nothing_written(env_file):
    res = api_keys.save({"ANTHROPIC_API_KEY": "AIzaWrongKey", "PEXELS_API_KEY": "ok123456"})
    assert "ANTHROPIC_API_KEY" in res["errors"]
    assert not env_file.exists()


def test_pasted_env_line_and_quotes_are_cleaned(env_file):
    api_keys.save({"ANTHROPIC_API_KEY": 'ANTHROPIC_API_KEY="sk-ant-xyz12345"'})
    assert os.environ["ANTHROPIC_API_KEY"] == "sk-ant-xyz12345"


def test_unknown_keys_are_ignored(env_file):
    res = api_keys.save({"PATH": "/evil", "DASHBOARD_TOKEN": "x"})
    assert res["saved"] == [] and not env_file.exists()


def test_clear_removes_key(env_file, monkeypatch):
    env_file.write_text("TTS_VOICE=en-US-GuyNeural\nPEXELS_API_KEY=abc\n")
    monkeypatch.setenv("TTS_VOICE", "en-US-GuyNeural")
    api_keys.save({}, clear=["TTS_VOICE"])
    assert "TTS_VOICE" not in env_file.read_text()
    assert "TTS_VOICE" not in os.environ


def test_status_never_returns_secrets(env_file, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-supersecretvalue")
    st = api_keys.status()
    item = next(k for k in st["keys"] if k["name"] == "ANTHROPIC_API_KEY")
    assert item["is_set"] and "value" not in item
    assert "supersecret" not in str(st)
    assert item["hint"].endswith("alue")


def test_endpoints_roundtrip(env_file, monkeypatch):
    from fastapi.testclient import TestClient
    import dashboard
    monkeypatch.setenv("PEXELS_API_KEY", "")
    monkeypatch.setenv("DASHBOARD_TOKEN", "tok-test")
    client = TestClient(dashboard.app)
    client.headers["Authorization"] = "Bearer tok-test"
    r = client.post("/api/settings/keys", json={"values": {"PEXELS_API_KEY": "pex12345678"}})
    assert r.status_code == 200, r.text
    assert r.json()["saved"] == ["PEXELS_API_KEY"]
    st = client.get("/api/settings/keys").json()
    assert next(k for k in st["keys"] if k["name"] == "PEXELS_API_KEY")["is_set"]
    bad = client.post("/api/settings/keys", json={"values": {"ANTHROPIC_API_KEY": "nope"}})
    assert bad.status_code == 400 and "ANTHROPIC_API_KEY" in bad.json()["errors"]


def test_example_placeholders_count_as_missing(env_file, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-XXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX")
    item = next(k for k in api_keys.status()["keys"] if k["name"] == "ANTHROPIC_API_KEY")
    assert not item["is_set"] and item["placeholder_value"]
    assert "ANTHROPIC_API_KEY" in api_keys.status()["missing_required"]
    res = api_keys.save({"ANTHROPIC_API_KEY": "sk-ant-api03-XXXXXXXXXXXXXXXX"})
    assert "ANTHROPIC_API_KEY" in res["errors"]
    assert config.is_placeholder("AIzaSyXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX")
    assert not config.is_placeholder("sk-ant-api03-realLookingKey123")
