"""The one-click launcher: it checks, explains, and never starts a half-ready system by surprise."""
import launch


def test_check_reports_what_is_ready_without_starting_anything(monkeypatch, capsys):
    def must_not_start():
        raise AssertionError("check mode must not start the dashboard")

    monkeypatch.setattr(launch, "start_dashboard", must_not_start)
    monkeypatch.setattr(launch, "ffmpeg_found", lambda: True)
    monkeypatch.setattr(launch, "missing_packages", lambda required=launch.REQUIRED: [])
    monkeypatch.setattr(launch, "key_is_set", lambda env, name="ANTHROPIC_API_KEY": True)
    assert launch.main(check_only=True) == 0
    out = capsys.readouterr().out
    assert "FFmpeg:      found" in out and "Packages:    all installed" in out
    assert "Anthropic key: set" in out and "NOT" not in out


def test_check_says_what_is_missing_and_fails(monkeypatch, capsys):
    monkeypatch.setattr(launch, "ffmpeg_found", lambda: False)
    monkeypatch.setattr(launch, "missing_packages", lambda required=launch.REQUIRED: ["numpy", "Pillow"])
    monkeypatch.setattr(launch, "key_is_set", lambda env, name="ANTHROPIC_API_KEY": False)
    assert launch.main(check_only=True) == 1
    out = capsys.readouterr().out
    assert "FFmpeg:      NOT found" in out and "missing numpy, Pillow" in out and "Anthropic key: NOT set" in out


def test_missing_packages_looks_up_the_import_names():
    assert launch.missing_packages((("os", "os"), ("json", "json"))) == []
    assert launch.missing_packages((("os", "os"), ("no_such_module_xyz", "no-such-package"))) == ["no-such-package"]


def test_key_check_reads_only_the_named_key_and_accepts_no_placeholder(tmp_path):
    env = tmp_path / ".env"
    env.write_text("ANTHROPIC_API_KEY=\nPEXELS_API_KEY=abc123\n", encoding="utf-8")
    assert not launch.key_is_set(env) and launch.key_is_set(env, "PEXELS_API_KEY")
    env.write_text("ANTHROPIC_API_KEY=sk-ant-api03-XXXXXXXX\n", encoding="utf-8")
    assert not launch.key_is_set(env)
    assert not launch.key_is_set(tmp_path / "missing.env")


def test_first_run_creates_the_env_file_opens_it_and_then_starts(tmp_path, monkeypatch):
    monkeypatch.setattr(launch, "ROOT", tmp_path)
    (tmp_path / ".env.example").write_text("ANTHROPIC_API_KEY=\n", encoding="utf-8")
    happened = []
    monkeypatch.setattr(launch, "open_file", lambda path: happened.append(path.name))
    monkeypatch.setattr(launch, "ffmpeg_found", lambda: True)
    monkeypatch.setattr(launch, "missing_packages", lambda required=launch.REQUIRED: [])
    monkeypatch.setattr(launch, "use_venv_on_mac", lambda: None)
    monkeypatch.setattr(launch, "start_dashboard", lambda: happened.append("started") or 0)
    assert launch.main() == 0
    assert happened == [".env", "started"]
    assert (tmp_path / ".env").read_text(encoding="utf-8") == "ANTHROPIC_API_KEY=\n"


def test_packages_are_installed_with_the_small_download_unless_an_nvidia_card_is_chosen(monkeypatch):
    calls = []
    monkeypatch.setattr(launch, "run", lambda command: calls.append(command) or True)
    monkeypatch.setattr(launch, "pytorch_missing", lambda: True)
    assert launch.install_packages("1")
    assert calls[0][4:7] == list(launch.PYTORCH) and calls[0][-1] == launch.PYTORCH_CPU
    assert calls[1][-2:] == ["-r", "requirements.txt"]
    calls.clear()
    assert launch.install_packages("2")
    assert len(calls) == 1 and calls[0][-2:] == ["-r", "requirements.txt"]
