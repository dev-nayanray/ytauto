"""Downloadable desktop app: command-line dispatch, code install/update in the home folder, what ships."""
import json
import plistlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop_build"))
import app_entry  # noqa: E402
import build  # noqa: E402


@pytest.mark.parametrize("argv,expected", [
    (["-u", "-m", "meditation", "run", "--count", "1"], ("module", "meditation", ["meditation", "run", "--count", "1"])),
    (["-u", "D:/x/master.py", "--count", "2"], ("script", "D:/x/master.py", ["D:/x/master.py", "--count", "2"])),
    (["-c", "print(1)"], ("code", "print(1)", ["-c"])),
    ([], ("app", "", ["desktop.py"])),
    (["--hidden"], ("app", "", ["desktop.py", "--hidden"])),
])
def test_command_lines_are_read_like_python(argv, expected):
    assert app_entry.plan(argv) == expected


def _bundle(tmp_path, version, files):
    src = tmp_path / f"src_{version}"
    for rel, text in files.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(text, encoding="utf-8")
    (src / app_entry.MANIFEST).write_text(json.dumps({"version": version, "files": list(files)}), encoding="utf-8")
    return src


def test_code_is_installed_updated_and_data_is_kept(tmp_path):
    home = tmp_path / "home"
    v1 = _bundle(tmp_path, "1", {"config.py": "A = 1", "old.py": "x", "web/a.py": "a"})
    assert app_entry.sync_code(v1, home) == "installed"
    (home / ".env").write_text("SECRET=1")                      # the user's own files
    (home / "data").mkdir()
    (home / "data" / "ytauto.db").write_text("db")
    assert app_entry.sync_code(v1, home) == "current"
    v2 = _bundle(tmp_path, "2", {"config.py": "A = 2", "web/a.py": "a2"})
    assert app_entry.sync_code(v2, home) == "updated"
    assert (home / "config.py").read_text() == "A = 2" and not (home / "old.py").exists()
    assert (home / ".env").read_text() == "SECRET=1" and (home / "data" / "ytauto.db").exists()


def test_a_developer_checkout_is_never_overwritten(tmp_path):
    home = tmp_path / "repo"
    (home / ".git").mkdir(parents=True)
    (home / "config.py").write_text("mine")
    assert app_entry.sync_code(_bundle(tmp_path, "9", {"config.py": "theirs"}), home) == "dev"
    assert (home / "config.py").read_text() == "mine"


def test_manifest_paths_cannot_escape_the_home(tmp_path):
    src = _bundle(tmp_path, "1", {"ok.py": "1"})
    (src / app_entry.MANIFEST).write_text(json.dumps({"version": "1", "files": ["ok.py", "../evil.py"]}))
    app_entry.sync_code(src, tmp_path / "home")
    assert (tmp_path / "home" / "ok.py").exists() and not (tmp_path / "evil.py").exists()


def test_home_folder(monkeypatch, tmp_path):
    monkeypatch.setenv("YTAUTO_HOME", str(tmp_path / "h"))
    assert app_entry.default_home() == tmp_path / "h"
    monkeypatch.delenv("YTAUTO_HOME")
    assert app_entry.default_home().name in ("ytauto Studio", "ytauto-studio")


def test_secrets_and_user_data_never_ship():
    for rel in (".env", "token.json", "client_secrets.json", "token_meditation.json", "tokens/UC1.json",
                "data/ytauto.db", "tests/test_x.py", ".github/workflows/a.yml", "desktop_build/build.py",
                ".claude/CHANNEL-IDENTITY.md", "log.txt"):
        assert not build.shippable(rel), rel
    assert build.shippable("config.py") and build.shippable("templates/index.html")


def test_module_names():
    assert build.module_name("config.py") == "config"
    assert build.module_name("meditation/pipeline.py") == "meditation.pipeline"
    assert build.module_name("meditation/__init__.py") == "meditation"
    assert build.module_name("templates/index.html") is None


def test_shipped_files_cover_the_app():
    files = [f for f in build.tracked_files() if build.shippable(f)]
    for needed in ("desktop.py", "dashboard.py", "templates/index.html", "assets/app_icon.ico",
                   "meditation/parallax.py", "web/meditation.py"):
        assert needed in files
    assert not [f for f in files if Path(f).name in build.SECRET_NAMES]


def test_build_stops_early_on_apples_old_python():
    problem = build.check_python((3, 9), "/Library/Developer/CommandLineTools/usr/bin/python3")
    assert problem and "3.10" in problem and "3.9" in problem
    ok = build.check_python((3, 12), "/x/python3")
    assert ok is None or "PyInstaller" in ok                  # 3.12 passes; only a missing PyInstaller is left


def test_mac_build_script_is_valid():
    script = Path(__file__).resolve().parent.parent / "desktop_build" / "build_mac.sh"
    text = script.read_text(encoding="utf-8")
    assert "requirements-app.txt pyinstaller" in text and "(3, 10)" in text and "\r\n" not in text


def test_installed_app_shortcuts_point_at_the_app(monkeypatch, tmp_path):
    import desktop
    monkeypatch.setattr(desktop, "FROZEN", True)
    monkeypatch.setattr(desktop.sys, "executable", r"C:\Apps\ytauto Studio\ytauto Studio.exe")
    seen = {}
    monkeypatch.setattr(desktop.subprocess, "run", lambda cmd, env=None, **k: seen.update(env))
    desktop._win_shortcut(tmp_path / "x.lnk", "--hidden")
    assert seen["YT_TARGET"].endswith("ytauto Studio.exe") and seen["YT_ARGS"] == "--hidden"
    agent = plistlib.loads(desktop.mac_launch_agent(tmp_path / "a.plist").read_bytes())
    assert agent["ProgramArguments"] == [r"C:\Apps\ytauto Studio\ytauto Studio.exe", "--hidden"]
