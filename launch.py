"""
One-click start for Windows and Mac: "START-WINDOWS.bat" and "START-MAC.command" both run this.

It checks everything the system needs, fixes what it safely can, and then starts the dashboard
(which opens in the browser by itself):
  1. Python 3.10 or newer   — explained, with the download page, when missing
  2. FFmpeg + ffprobe       — offered through winget (Windows) or Homebrew (Mac) when missing
  3. The Python packages    — installed with pip when missing (small CPU or large NVIDIA download)
  4. The .env file          — copied from .env.example and opened for your keys

Only the standard library is used here, so it runs before anything is installed.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
DASHBOARD = "http://127.0.0.1:8000"
PYTHON_PAGE = "https://www.python.org/downloads/" + ("windows/" if IS_WIN else "macos/")
PYTORCH_CPU = "https://download.pytorch.org/whl/cpu"

# import name -> package name, for the packages the dashboard needs on its first screen.
REQUIRED = (
    ("fastapi", "fastapi"), ("uvicorn", "uvicorn"), ("jinja2", "jinja2"), ("numpy", "numpy"),
    ("PIL", "Pillow"), ("requests", "requests"), ("anthropic", "anthropic"),
    ("googleapiclient", "google-api-python-client"), ("dotenv", "python-dotenv"), ("psutil", "psutil"),
    ("webview", "pywebview"), ("pystray", "pystray"),                    # the desktop app window + tray
)
# Installed with PyTorch: heavy, so the user chooses the small (CPU) or the large (NVIDIA) download.
PYTORCH = ("torch", "torchvision", "torchaudio")


def say(text: str = "") -> None:
    print(text, flush=True)


def ask(prompt: str, default: str = "") -> str:
    """A typed answer, or *default* when nobody can answer (no keyboard attached)."""
    if not sys.stdin.isatty():
        return default
    try:
        return input(prompt).strip() or default
    except EOFError:
        return default


def run(command: list[str]) -> bool:
    say("  > " + " ".join(command))
    try:
        return subprocess.call(command, cwd=str(ROOT)) == 0
    except OSError as exc:
        say(f"  could not run it: {exc}")
        return False


def open_file(path: Path) -> None:
    try:
        if IS_WIN:
            os.startfile(str(path))  # noqa: S606  (the user's own settings file)
        elif IS_MAC:
            subprocess.call(["open", str(path)])
        else:
            subprocess.call(["xdg-open", str(path)])
    except OSError:
        pass


# ── 1. Python ──────────────────────────────────────────────────────────────────

def python_is_new_enough() -> bool:
    return sys.version_info >= (3, 10)


# ── 2. FFmpeg ──────────────────────────────────────────────────────────────────

def ffmpeg_found() -> bool:
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        return True
    if IS_WIN:                                   # winget keeps its shims here, not always on PATH
        links = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links"
        return (links / "ffmpeg.exe").exists() and (links / "ffprobe.exe").exists()
    return False


def install_ffmpeg() -> bool:
    if IS_WIN and shutil.which("winget"):
        return run(["winget", "install", "--id", "Gyan.FFmpeg", "-e",
                    "--accept-source-agreements", "--accept-package-agreements"])
    if IS_MAC and shutil.which("brew"):
        return run(["brew", "install", "ffmpeg"])
    say("  Windows:  winget install --id Gyan.FFmpeg -e")
    say("  Mac:      brew install ffmpeg      (from https://brew.sh)")
    say(f"  or download it from https://ffmpeg.org/download.html and add it to the PATH.")
    return False


# ── 3. packages ────────────────────────────────────────────────────────────────

def missing_packages(required=REQUIRED) -> list[str]:
    """Names of the required packages that are not installed."""
    missing = []
    for module, package in required:
        try:
            found = importlib.util.find_spec(module) is not None
        except (ImportError, ValueError):
            found = False
        if not found:
            missing.append(package)
    return missing


def pytorch_missing() -> bool:
    return importlib.util.find_spec("torch") is None


def pip_command(*args: str) -> list[str]:
    return [sys.executable, "-m", "pip", "install", *args]


def install_packages(choice: str) -> bool:
    """Install what is missing. *choice* "1" = small CPU download, "2" = NVIDIA download."""
    ok = True
    if pytorch_missing() and not IS_MAC and choice != "2":
        ok = run(pip_command(*PYTORCH, "--index-url", PYTORCH_CPU))
    return run(pip_command("-r", "requirements.txt")) and ok


def inside_venv() -> bool:
    return sys.prefix != sys.base_prefix


def use_venv_on_mac() -> None:
    """Homebrew's Python refuses to install packages system-wide; work in the project's own folder."""
    if not IS_MAC or inside_venv():
        return
    venv = ROOT / ".venv"
    python = venv / "bin" / "python3"
    if not python.exists():
        say("Creating a private Python environment (.venv) for this project…")
        if not run([sys.executable, "-m", "venv", str(venv)]):
            say("  could not create it — continuing with the system Python.")
            return
    os.execv(str(python), [str(python), str(Path(__file__).resolve())])


# ── 4. .env ────────────────────────────────────────────────────────────────────

def key_is_set(env: Path, name: str = "ANTHROPIC_API_KEY") -> bool:
    """True when *name* has a real value in the .env file (never prints the value)."""
    try:
        lines = env.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    for line in lines:
        if line.startswith(f"{name}="):
            value = line.split("=", 1)[1].strip().strip('"').strip("'")
            return bool(value) and "XXXXXXXX" not in value.upper()
    return False


def prepare_env() -> None:
    env = ROOT / ".env"
    if not env.exists():
        shutil.copyfile(ROOT / ".env.example", env)
        say("Created .env (a copy of .env.example).")
    if key_is_set(env):
        return
    say()
    say("  One thing left before the first video: your API keys.")
    say("  The .env file is opening now. Paste your Anthropic key (required) and your free Pexels")
    say("  key (footage) into it, save it, then come back here.")
    open_file(env)
    ask("\n  Press Enter when the file is saved… ", "")


# ── start ──────────────────────────────────────────────────────────────────────

def dashboard_running() -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(DASHBOARD, timeout=1.5) as response:
            return response.status == 200
    except Exception:
        return False


def start_desktop() -> int | None:
    """Open the desktop app (its own window, tray on Windows). None = not possible, use the browser."""
    if "--browser" in sys.argv[1:] or missing_packages((("webview", "pywebview"),)):
        return None
    marker = ROOT / "data" / "desktop_shortcut_offered"
    if not marker.exists() and (IS_WIN or IS_MAC):
        where = "on the Desktop and in the Start menu" if IS_WIN else "in your Applications folder"
        if ask(f"  Create a ytauto Studio app shortcut {where}? [Y/n]: ", "y") in ("y", "yes", ""):
            run([sys.executable, "desktop.py", "--install"])
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("1", encoding="utf-8")
    say()
    say("Opening ytauto Studio in its own window." + (" Closing the window keeps it running in the tray "
                                                     "(right-click the tray icon to quit)." if IS_WIN else ""))
    exe = sys.executable
    if IS_WIN:
        w = Path(exe).with_name("pythonw.exe")
        exe = str(w if w.exists() else exe)
        subprocess.Popen([exe, "desktop.py"], cwd=str(ROOT), creationflags=0x00000008 | 0x00000200)  # detached
        say("You can close this window now.")
        return 0
    return subprocess.call([exe, "desktop.py"], cwd=str(ROOT))


def start_dashboard() -> int:
    desktop = start_desktop()
    if desktop is not None:
        return desktop
    if dashboard_running():
        say("The dashboard is already running — opening it in your browser.")
        webbrowser.open(DASHBOARD)
        return 0
    say()
    say("Starting the dashboard. It opens in your browser; keep this window open and press Ctrl+C here to stop.")
    child = subprocess.Popen([sys.executable, "dashboard.py"], cwd=str(ROOT))
    try:
        return child.wait()
    except KeyboardInterrupt:                  # Ctrl+C reaches both processes; let the dashboard finish
        say("\nStopping…")
        try:
            return child.wait(timeout=30)
        except subprocess.TimeoutExpired:
            child.terminate()
            return 0


def main(check_only: bool = False) -> int:
    say("=" * 62)
    say("  ytauto — one-click start" + (" (check only)" if check_only else ""))
    say("=" * 62)
    if not python_is_new_enough():
        say(f"  Python 3.10 or newer is needed (this is {sys.version.split()[0]}).")
        say(f"  Install it from {PYTHON_PAGE} and double-click the start file again.")
        ask("  Press Enter to open the download page… ", "")
        webbrowser.open(PYTHON_PAGE)
        return 1
    if check_only:
        return check_system()

    use_venv_on_mac()

    say()
    say("[1/3] FFmpeg (builds the videos)")
    if ffmpeg_found():
        say("  found")
    else:
        say("  not found.")
        if ask("  Install it now? [Y/n]: ", "y") in ("y", "yes", ""):
            say("  installed" if install_ffmpeg() else "  NOT installed — videos cannot be built without FFmpeg.")
        else:
            say("  skipped — videos cannot be built without FFmpeg.")

    say()
    say("[2/3] Python packages")
    missing = missing_packages()
    if missing:
        say(f"  {len(missing)} package(s) missing: {', '.join(missing)}")
        choice = "1"
        if pytorch_missing() and not IS_MAC:
            say("  PyTorch (captions and the memory search) is needed as well:")
            say("    [1] this computer has no NVIDIA graphics card -> small download (recommended)")
            say("    [2] this computer has an NVIDIA graphics card    -> large download, GPU acceleration")
            choice = ask("  Your choice [1]: ", "1")
        if ask("  Install everything now? [Y/n]: ", "y") in ("y", "yes", ""):
            ok = install_packages(choice)
            still = missing_packages()
            if ok and not still:
                say("  installed")
            else:
                say(f"  NOT finished: {', '.join(still) or 'see the messages above'}.")
                say("  If a package keeps failing, copy the red lines above and ask for help.")
    else:
        say("  all installed")

    say()
    say("[3/3] Settings file (.env)")
    prepare_env()
    return start_dashboard()


def check_system() -> int:
    """Report what is ready and what is not, without installing or starting anything."""
    say()
    say(f"FFmpeg:      {'found' if ffmpeg_found() else 'NOT found'}")
    missing = missing_packages()
    say(f"Packages:    {'all installed' if not missing else 'missing ' + ', '.join(missing)}")
    say(f"PyTorch:     {'installed' if not pytorch_missing() else 'not installed (captions and memory search need it)'}")
    env = ROOT / ".env"
    say(f".env file:   {'present' if env.exists() else 'NOT present (will be created from .env.example)'}")
    say(f"Anthropic key: {'set' if key_is_set(env) else 'NOT set'}")
    say(f"Pexels key:  {'set' if key_is_set(env, 'PEXELS_API_KEY') else 'NOT set (free, for footage)'}")
    return 0 if ffmpeg_found() and not missing else 1


if __name__ == "__main__":
    try:
        sys.exit(main(check_only="--check" in sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
