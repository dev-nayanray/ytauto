"""
ytauto desktop app for Windows and Mac: the dashboard in its own app window instead of the browser.

* Starts the dashboard server inside the app (or uses one that is already running).
* Windows: closing the window keeps ytauto running in the system tray, so the daily schedule keeps
  working; the tray menu shows the next scheduled run, "Start with Windows" and Quit.
* Mac: closing the window asks whether to quit; "keep running" minimises it to the Dock.
* Shortcuts:   python desktop.py --install      Desktop + Start menu shortcut (Windows) /
                                                ~/Applications/ytauto.app (Mac), with the app icon
               python desktop.py --autostart on|off   start with the computer, hidden in the tray
               python desktop.py --uninstall    remove the shortcuts and the autostart entry
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
HOST, PORT = "127.0.0.1", int(os.environ.get("YTAUTO_PORT") or 8000)
FROZEN = bool(getattr(sys, "frozen", False))        # the downloadable app (desktop_build/), not python
URL = f"http://{HOST}:{PORT}"
APP_NAME = "ytauto Studio"
IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
ASSETS = ROOT / "assets"
ICON_PNG = ASSETS / "app_icon.png"
ICON_ICO = ASSETS / "app_icon.ico"
MAC_APP = Path.home() / "Applications" / "ytauto.app"
MAC_AGENT = Path.home() / "Library" / "LaunchAgents" / "com.ytauto.desktop.plist"


# ── icon ───────────────────────────────────────────────────────────────────────

def make_icon() -> Path:
    """Draw the app icon (a calm moon over waves) once: app_icon.png and app_icon.ico."""
    if ICON_PNG.exists() and ICON_ICO.exists():
        return ICON_PNG
    from PIL import Image, ImageDraw
    ASSETS.mkdir(exist_ok=True)
    n = 512
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    bg = Image.new("RGBA", (n, n))
    px = bg.load()
    for y in range(n):                                   # deep indigo -> teal
        t = y / (n - 1)
        for x in range(n):
            px[x, y] = (int(28 + 10 * t), int(30 + 120 * t), int(90 + 60 * t), 255)
    mask = Image.new("L", (n, n), 0)
    ImageDraw.Draw(mask).rounded_rectangle((16, 16, n - 16, n - 16), radius=110, fill=255)
    img.paste(bg, (0, 0), mask)
    import math
    moon = Image.new("L", (n, n), 0)                     # crescent = disc minus an offset disc
    md = ImageDraw.Draw(moon)
    md.ellipse((140, 80, 340, 280), fill=255)
    md.ellipse((200, 56, 384, 240), fill=0)
    img.paste(Image.new("RGBA", (n, n), (255, 236, 190, 255)), (0, 0), moon)
    d = ImageDraw.Draw(img)
    d.ellipse((350, 120, 362, 132), fill=(255, 255, 255, 200))            # two small stars
    d.ellipse((392, 196, 400, 204), fill=(255, 255, 255, 160))
    for i, y0 in enumerate((330, 382, 434)):                              # three calm sine waves
        pts = [(x, y0 + 14 * math.sin((x - 60) / 392 * 4 * math.pi + i)) for x in range(70, 443, 4)]
        d.line(pts, fill=(225, 246, 255, 240 - 55 * i), width=16, joint="curve")
    img.save(ICON_PNG)
    img.save(ICON_ICO, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    return ICON_PNG


# ── server ─────────────────────────────────────────────────────────────────────

PORT_FILE = ROOT / "data" / "desktop_port.txt"
SPARE_PORTS = range(8001, 8021)


def is_ytauto(port: int, timeout: float = 1.0) -> bool:
    """True when the server on *port* is ytauto's dashboard (not another program on the same port)."""
    import json
    try:
        with urllib.request.urlopen(f"http://{HOST}:{port}/healthz", timeout=timeout) as r:
            return r.status == 200 and json.loads(r.read() or b"{}").get("app") == "ytauto"
    except Exception:
        return False


def server_up(timeout: float = 1.0) -> bool:
    return is_ytauto(PORT, timeout)


def _listening(port: int) -> bool:
    import socket
    with socket.socket() as s:
        s.settimeout(3)
        return s.connect_ex((HOST, port)) == 0


def _bindable(port: int) -> bool:
    import socket
    with socket.socket() as s:
        try:
            s.bind((HOST, port))
            return True
        except OSError:
            return False


def choose_port() -> tuple[int, bool]:
    """
    (port, ytauto already runs there). Reuses a running ytauto; otherwise the first free port of: the
    last one used, 8000 (or YTAUTO_PORT), 8001-8020. A port another program holds (Docker, another
    dev server...) is skipped - on Windows binding it can still "work" and then nothing answers.
    """
    saved = None
    try:
        saved = int(PORT_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        pass
    seen = []
    for port in [saved, PORT, *SPARE_PORTS]:
        if not port or port in seen:
            continue
        seen.append(port)
        if _listening(port):
            if is_ytauto(port):
                return port, True
            continue                                     # someone else's server
        if _bindable(port):
            return port, False
    raise RuntimeError(f"no free port for the dashboard (tried {seen[0]}-{seen[-1]})")


def use_port(port: int) -> None:
    global PORT, URL
    PORT, URL = port, f"http://{HOST}:{port}"


def ensure_streams(log: Path | None = None) -> None:
    """
    pythonw (the shortcut / tray start) has no console: sys.stdout and sys.stderr are None, and
    uvicorn's logging setup then fails, so the dashboard never starts. Send them to data/app.log.
    """
    if sys.stdout is not None and sys.stderr is not None:
        return
    log = log or ROOT / "data" / "app.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        if log.exists() and log.stat().st_size > 5_000_000:
            log.replace(log.with_suffix(".old.log"))
        sink = open(log, "a", encoding="utf-8", buffering=1)
    except OSError:
        sink = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = sink
    if sys.stderr is None:
        sys.stderr = sink


def start_server():
    """Run the dashboard in a background thread of this app. Returns the uvicorn server."""
    ensure_streams()
    os.chdir(ROOT)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import uvicorn
    server = uvicorn.Server(uvicorn.Config("dashboard:app", host=HOST, port=PORT, log_level="warning"))
    threading.Thread(target=server.run, name="dashboard", daemon=True).start()
    try:
        PORT_FILE.parent.mkdir(parents=True, exist_ok=True)
        PORT_FILE.write_text(str(PORT), encoding="utf-8")
    except OSError:
        pass
    for _ in range(240):                                 # first start can take a while (imports, DB)
        if server_up(0.5):
            return server
        time.sleep(0.25)
    raise RuntimeError("the dashboard did not start within 60 seconds" + (
        f" - see {ROOT / 'data' / 'app.log'}" if FROZEN else
        " - run START-WINDOWS.bat / START-MAC.command once to see what is missing"))


def app_url() -> str:
    """The dashboard address; signs the window in when a DASHBOARD_TOKEN is set."""
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    except Exception:
        pass
    token = (os.environ.get("DASHBOARD_TOKEN") or "").strip()
    if token:
        from urllib.parse import quote
        return f"{URL}/?token={quote(token)}"
    return URL


def next_run_text() -> str:
    """'Next video: Sat 14:00' from the meditation schedule (what the tray shows)."""
    try:
        from datetime import datetime

        from jsonio import read_json
        from meditation import schedule as sch
        raw = (read_json(ROOT / "schedule.json", default={}) or {}).get("meditation") or {}
        runs = sch.next_runs(sch.normalize(raw), datetime.now(), 1)
        return f"Next video: {runs[0]['day']} {runs[0]['time']}" if runs else "Schedule: off"
    except Exception:
        return "Schedule: unknown"


# ── shortcuts & autostart ──────────────────────────────────────────────────────

def _pythonw() -> str:
    exe = Path(sys.executable)
    if IS_WIN:
        w = exe.with_name("pythonw.exe")                 # no console window behind the app
        return str(w if w.exists() else exe)
    return str(exe)


def _win_folder(name: str) -> Path:
    out = subprocess.run(["powershell", "-NoProfile", "-Command", f"[Environment]::GetFolderPath('{name}')"],
                         capture_output=True, text=True, timeout=30)
    return Path(out.stdout.strip())


def _win_shortcut(path: Path, args: str = "") -> None:
    ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:YT_LNK);"
          "$s.TargetPath=$env:YT_TARGET;$s.Arguments=$env:YT_ARGS;$s.WorkingDirectory=$env:YT_DIR;"
          "$s.IconLocation=$env:YT_ICON;$s.Description='ytauto Studio';$s.Save()")
    if FROZEN:                                       # the installed app's own .exe
        target, arguments, icon = sys.executable, args, f"{sys.executable},0"
    else:
        target, arguments, icon = _pythonw(), f'"{ROOT / "desktop.py"}" {args}'.strip(), str(ICON_ICO)
    env = dict(os.environ, YT_LNK=str(path), YT_TARGET=target, YT_ARGS=arguments, YT_DIR=str(ROOT), YT_ICON=icon)
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], env=env, check=True, timeout=60)


def windows_startup_link() -> Path:
    return _win_folder("Startup") / "ytauto Studio.lnk"


def _mac_icns() -> Path | None:
    """app_icon.icns from the PNG with macOS's own tools (sips + iconutil); None when they're missing."""
    icns = ASSETS / "app_icon.icns"
    if icns.exists():
        return icns
    iconset = ASSETS / "app_icon.iconset"
    try:
        iconset.mkdir(exist_ok=True)
        for size in (16, 32, 128, 256, 512):
            for scale in (1, 2):
                px = size * scale
                name = f"icon_{size}x{size}{'@2x' if scale == 2 else ''}.png"
                subprocess.run(["sips", "-z", str(px), str(px), str(ICON_PNG), "--out", str(iconset / name)],
                               capture_output=True, check=True)
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(icns)], capture_output=True, check=True)
        return icns
    except Exception:
        return None


def mac_app_bundle(dest: Path = MAC_APP) -> Path:
    """~/Applications/ytauto.app: a tiny app bundle that starts desktop.py with this Python."""
    macos = dest / "Contents" / "MacOS"
    res = dest / "Contents" / "Resources"
    macos.mkdir(parents=True, exist_ok=True)
    res.mkdir(parents=True, exist_ok=True)
    launcher = macos / "ytauto"
    launcher.write_text(f'#!/bin/bash\ncd "{ROOT}"\nexec "{sys.executable}" "{ROOT / "desktop.py"}" "$@"\n',
                        encoding="utf-8")
    launcher.chmod(0o755)
    icns = _mac_icns()
    if icns:
        (res / "app_icon.icns").write_bytes(icns.read_bytes())
    (dest / "Contents" / "Info.plist").write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>{APP_NAME}</string>
  <key>CFBundleDisplayName</key><string>{APP_NAME}</string>
  <key>CFBundleIdentifier</key><string>com.ytauto.desktop</string>
  <key>CFBundleVersion</key><string>1.0</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>ytauto</string>
  <key>CFBundleIconFile</key><string>app_icon</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict></plist>
""", encoding="utf-8")
    return dest


def mac_launch_agent(path: Path = MAC_AGENT) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    program = (f"<string>{sys.executable}</string>" if FROZEN
               else f"<string>{sys.executable}</string><string>{ROOT / 'desktop.py'}</string>")
    path.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.ytauto.desktop</string>
  <key>ProgramArguments</key><array>
    {program}<string>--hidden</string>
  </array>
  <key>WorkingDirectory</key><string>{ROOT}</string>
  <key>RunAtLoad</key><true/>
</dict></plist>
""", encoding="utf-8")
    return path


def autostart_enabled() -> bool:
    try:
        return windows_startup_link().exists() if IS_WIN else MAC_AGENT.exists() if IS_MAC else False
    except Exception:
        return False


def set_autostart(on: bool) -> str:
    make_icon()
    if IS_WIN:
        link = windows_startup_link()
        if on:
            _win_shortcut(link, "--hidden")
        else:
            link.unlink(missing_ok=True)
        return f"Start with Windows: {'on' if on else 'off'}"
    if IS_MAC:
        if on:
            mac_launch_agent()
        else:
            MAC_AGENT.unlink(missing_ok=True)
        return f"Start at login: {'on' if on else 'off'}"
    return "autostart is only set up on Windows and Mac"


def install() -> list[str]:
    make_icon()
    done = []
    if IS_WIN:
        for folder in ("Desktop", "Programs"):
            link = _win_folder(folder) / "ytauto Studio.lnk"
            _win_shortcut(link)
            done.append(str(link))
    elif IS_MAC:
        if FROZEN:                                   # already an app: it lives in Applications
            return [str(Path(sys.executable).parents[2])]
        done.append(str(mac_app_bundle()))
    else:
        raise SystemExit("Shortcuts are made for Windows and Mac only - on Linux run: python desktop.py")
    return done


def uninstall() -> list[str]:
    gone = []
    if IS_WIN:
        for folder in ("Desktop", "Programs", "Startup"):
            link = _win_folder(folder) / "ytauto Studio.lnk"
            if link.exists():
                link.unlink()
                gone.append(str(link))
    elif IS_MAC:
        import shutil
        if MAC_APP.exists():
            shutil.rmtree(MAC_APP)
            gone.append(str(MAC_APP))
        if MAC_AGENT.exists():
            MAC_AGENT.unlink()
            gone.append(str(MAC_AGENT))
    return gone


# ── the app ────────────────────────────────────────────────────────────────────

class App:
    def __init__(self, hidden: bool = False):
        self.hidden = hidden
        self.quitting = False
        self.server = None
        self.window = None
        self.icon = None
        self.told_tray = False

    def quit(self, *_):
        self.quitting = True
        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception:
                pass
        if self.window is not None:
            self.window.destroy()

    def show(self, *_):
        if self.window is not None:
            self.window.show()
            self.window.restore()

    def on_closing(self) -> bool:
        """False keeps the app running (Windows: hidden in the tray; Mac: minimised)."""
        if self.quitting:
            return True
        if IS_WIN and self.icon is not None:
            self.window.hide()
            if not self.told_tray:
                self.told_tray = True
                try:
                    self.icon.notify("ytauto keeps running in the tray so your schedule still works. "
                                     "Right-click the tray icon to quit.", APP_NAME)
                except Exception:
                    pass
            return False
        if IS_MAC:
            really = self.window.create_confirmation_dialog(
                "Quit ytauto?", "Scheduled videos are only made while ytauto is open.\n\n"
                                "OK = quit · Cancel = keep it running in the Dock")
            if really:
                self.quitting = True
                return True
            self.window.minimize()
            return False
        return True

    def start_tray(self):
        """Windows tray icon (pystray) with Open, the next scheduled run, Start with Windows and Quit."""
        try:
            import pystray
            from PIL import Image
        except Exception:
            return
        menu = pystray.Menu(
            pystray.MenuItem("Open ytauto", self.show, default=True),
            pystray.MenuItem(lambda _item: next_run_text(), None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Start with Windows", lambda _i, _x: set_autostart(not autostart_enabled()),
                             checked=lambda _item: autostart_enabled()),
            pystray.MenuItem("Quit ytauto", self.quit),
        )
        self.icon = pystray.Icon("ytauto", Image.open(make_icon()), APP_NAME, menu)
        self.icon.run_detached()

    def run(self) -> int:
        import webview
        make_icon()
        problem = ""
        try:
            port, running = choose_port()
            use_port(port)
        except Exception:
            running = False
        if not running:
            try:
                self.server = start_server()
            except Exception as exc:                      # show why instead of silently doing nothing
                import traceback
                problem = f"{type(exc).__name__}: {exc}"
                log = ROOT / "data" / "desktop_error.log"
                log.parent.mkdir(parents=True, exist_ok=True)
                log.write_text(traceback.format_exc(), encoding="utf-8")
        if problem:
            from html import escape
            self.window = webview.create_window(APP_NAME, html=(
                "<body style='font:15px system-ui;background:#0b1020;color:#e5e7eb;padding:40px'>"
                "<h2>ytauto Studio could not start</h2><p>" + escape(problem) + "</p>"
                "<p>Details: " + escape(str(ROOT / "data" / "desktop_error.log")) + "</p>"
                "<p>Is another copy of ytauto already running? Quit it from the tray and open this app again.</p>"
                "</body>"), width=760, height=420)
            webview.start()
            return 1
        self.window = webview.create_window(APP_NAME, app_url(), width=1440, height=920, min_size=(1000, 640),
                                            hidden=self.hidden, background_color="#0b1020")
        self.window.events.closing += self.on_closing
        if IS_WIN:
            self.start_tray()
        webview.start(private_mode=False, storage_path=str(ROOT / "data" / "webview"),
                      icon=str(ICON_ICO if IS_WIN else ICON_PNG))   # Windows windows need an .ico
        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception:
                pass
        if self.server is not None:
            self.server.should_exit = True
        return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="ytauto desktop app")
    ap.add_argument("--install", action="store_true", help="create the desktop / Start menu / Applications shortcut")
    ap.add_argument("--uninstall", action="store_true", help="remove the shortcuts and autostart")
    ap.add_argument("--autostart", choices=("on", "off"), help="start ytauto with the computer (hidden)")
    ap.add_argument("--hidden", action="store_true", help="start in the tray without showing the window")
    a = ap.parse_args(argv)
    ensure_streams()
    if a.install:
        for p in install():
            print(f"created {p}")
        return 0
    if a.uninstall:
        for p in uninstall():
            print(f"removed {p}")
        return 0
    if a.autostart:
        print(set_autostart(a.autostart == "on"))
        return 0
    try:
        import webview  # noqa: F401
    except ImportError:
        print("The desktop window needs pywebview:  pip install pywebview pystray   (opening the browser instead)")
        import webbrowser
        port, running = choose_port()
        use_port(port)
        if not running:
            start_server()
        webbrowser.open(app_url())
        while True:                                       # keep the server of this process alive
            time.sleep(3600)
    return App(hidden=a.hidden and IS_WIN).run()


if __name__ == "__main__":
    sys.exit(main())
