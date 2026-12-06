"""Desktop app: icon, Mac app bundle / login agent, closing keeps it running, schedule text, launcher."""
import plistlib

import pytest

import desktop


def test_icon_is_made_once(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop, "ASSETS", tmp_path)
    monkeypatch.setattr(desktop, "ICON_PNG", tmp_path / "i.png")
    monkeypatch.setattr(desktop, "ICON_ICO", tmp_path / "i.ico")
    assert desktop.make_icon() == tmp_path / "i.png"
    from PIL import Image
    assert Image.open(tmp_path / "i.png").size == (512, 512) and (tmp_path / "i.ico").stat().st_size > 1000


def test_mac_app_bundle_and_login_agent(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop, "_mac_icns", lambda: None)
    app = desktop.mac_app_bundle(tmp_path / "ytauto.app")
    info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    assert info["CFBundleExecutable"] == "ytauto" and info["CFBundleIdentifier"] == "com.ytauto.desktop"
    launcher = (app / "Contents" / "MacOS" / "ytauto").read_text()
    assert "desktop.py" in launcher and launcher.startswith("#!/bin/bash")
    agent = plistlib.loads(desktop.mac_launch_agent(tmp_path / "a.plist").read_bytes())
    assert agent["RunAtLoad"] is True and agent["ProgramArguments"][-1] == "--hidden"


class _Win:
    def __init__(self, confirm=False):
        self.calls, self.confirm = [], confirm

    def hide(self):
        self.calls.append("hide")

    def minimize(self):
        self.calls.append("minimize")

    def create_confirmation_dialog(self, *a):
        return self.confirm


class _Icon:
    def __init__(self):
        self.notes = []

    def notify(self, msg, title):
        self.notes.append(msg)


def test_closing_on_windows_hides_to_the_tray(monkeypatch):
    monkeypatch.setattr(desktop, "IS_WIN", True)
    monkeypatch.setattr(desktop, "IS_MAC", False)
    app = desktop.App()
    app.window, app.icon = _Win(), _Icon()
    assert app.on_closing() is False and app.window.calls == ["hide"] and len(app.icon.notes) == 1
    assert app.on_closing() is False and len(app.icon.notes) == 1          # told only once
    app.quitting = True
    assert app.on_closing() is True


def test_closing_on_mac_asks(monkeypatch):
    monkeypatch.setattr(desktop, "IS_WIN", False)
    monkeypatch.setattr(desktop, "IS_MAC", True)
    app = desktop.App()
    app.window = _Win(confirm=False)
    assert app.on_closing() is False and app.window.calls == ["minimize"]
    app.window = _Win(confirm=True)
    assert app.on_closing() is True and app.quitting


def test_app_url_signs_in_with_the_dashboard_token(monkeypatch):
    monkeypatch.setenv("DASHBOARD_TOKEN", "a b&c")
    assert desktop.app_url() == "http://127.0.0.1:8000/?token=a%20b%26c"
    monkeypatch.setenv("DASHBOARD_TOKEN", "")
    assert desktop.app_url() == "http://127.0.0.1:8000"


def test_tray_shows_the_next_scheduled_run(monkeypatch, tmp_path):
    import json
    monkeypatch.setattr(desktop, "ROOT", tmp_path)
    assert desktop.next_run_text() == "Schedule: off"
    (tmp_path / "schedule.json").write_text(json.dumps({"meditation": {"enabled": True, "slots": [{"time": "03:00"}]}}))
    assert desktop.next_run_text().startswith("Next video: ") and desktop.next_run_text().endswith("03:00")


def test_launcher_opens_the_desktop_app_unless_browser_is_asked(monkeypatch):
    import launch
    monkeypatch.setattr(launch, "missing_packages", lambda req=None: [])
    monkeypatch.setattr(launch.sys, "argv", ["launch.py", "--browser"])
    assert launch.start_desktop() is None
    monkeypatch.setattr(launch, "missing_packages", lambda req=None: ["pywebview"])
    monkeypatch.setattr(launch.sys, "argv", ["launch.py"])
    assert launch.start_desktop() is None
    assert ("webview", "pywebview") in launch.REQUIRED


@pytest.mark.skipif(not desktop.IS_WIN, reason="Windows shortcut")
def test_windows_shortcut_points_at_the_app(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop, "ICON_ICO", tmp_path / "x.ico")
    link = tmp_path / "t.lnk"
    desktop._win_shortcut(link, "--hidden")
    assert link.exists() and link.stat().st_size > 100


def _ports(monkeypatch, tmp_path, listening, ytauto, saved=None):
    monkeypatch.setattr(desktop, "PORT_FILE", tmp_path / "port.txt")
    if saved:
        (tmp_path / "port.txt").write_text(str(saved))
    monkeypatch.setattr(desktop, "_listening", lambda p: p in listening)
    monkeypatch.setattr(desktop, "is_ytauto", lambda p, timeout=1.0: p in ytauto)
    monkeypatch.setattr(desktop, "_bindable", lambda p: True)


def test_port_taken_by_another_program_is_skipped(monkeypatch, tmp_path):
    _ports(monkeypatch, tmp_path, listening={8000}, ytauto=set())          # e.g. a Docker backend on 8000
    assert desktop.choose_port() == (8001, False)


def test_a_running_ytauto_is_reused(monkeypatch, tmp_path):
    _ports(monkeypatch, tmp_path, listening={8000, 8003}, ytauto={8003}, saved=8003)
    assert desktop.choose_port() == (8003, True)
    (tmp_path / "port.txt").unlink()
    _ports(monkeypatch, tmp_path, listening=set(), ytauto=set())
    assert desktop.choose_port() == (8000, False)


def test_healthz_says_it_is_ytauto():
    from fastapi.testclient import TestClient

    import dashboard
    assert TestClient(dashboard.app).get("/healthz").json() == {"status": "ok", "app": "ytauto"}


def test_no_console_streams_go_to_a_log(monkeypatch, tmp_path):
    # pythonw (shortcut / tray start) has no console; uvicorn's logging setup crashed on None streams
    monkeypatch.setattr(desktop.sys, "stdout", None)
    monkeypatch.setattr(desktop.sys, "stderr", None)
    desktop.ensure_streams(tmp_path / "app.log")
    print("hello from the app")
    import logging.config

    import uvicorn
    logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG)      # the call that used to fail
    desktop.sys.stdout.flush()
    assert "hello from the app" in (tmp_path / "app.log").read_text(encoding="utf-8")
