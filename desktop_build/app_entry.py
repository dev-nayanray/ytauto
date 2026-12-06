"""
Entry point of the downloadable ytauto Studio app (built with PyInstaller, see desktop_build/build.py).

The app holds its own Python and every library, plus ytauto's source code as plain files. On start:

1. The app's home folder is chosen: YTAUTO_HOME, else
   Windows  %LOCALAPPDATA%\\ytauto Studio
   Mac      ~/Library/Application Support/ytauto Studio
   Settings, API keys (.env), YouTube logins, the database and made videos all live there, so
   updating or reinstalling the app never touches them.
2. When this build's code is newer than the home's, the code files are copied in (data files are never
   touched; files an older version had and this one dropped are removed). A home that is a git checkout
   (a developer's folder) is used as it is and never overwritten.
3. The bundled ffmpeg / ffprobe are put first on PATH.
4. The command line decides what runs. ytauto starts its pipelines as `<python> -u -m meditation run ...`
   or `<python> -u master.py ...`, and sys.executable is this app, so the app answers those itself the
   way python would. Anything else opens the desktop window (desktop.py).
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

APP_NAME = "ytauto Studio"
MANIFEST = ".app_manifest.json"


def default_home() -> Path:
    if os.environ.get("YTAUTO_HOME"):
        return Path(os.environ["YTAUTO_HOME"]).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / APP_NAME
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "ytauto-studio"


def bundle_dir() -> Path:
    """Where PyInstaller unpacked the app's files (the source tree is in app_src/, ffmpeg in ffmpeg/)."""
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


def _read_manifest(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def sync_code(src: Path, home: Path) -> str:
    """
    Bring the code in *home* up to the bundled version in *src*. Returns what happened:
    'dev' (a git checkout, left alone), 'current', 'installed' or 'updated'.
    """
    home.mkdir(parents=True, exist_ok=True)
    if (home / ".git").exists():
        return "dev"
    new = _read_manifest(src / MANIFEST)
    old = _read_manifest(home / MANIFEST)
    if old and old.get("version") == new.get("version"):
        return "current"
    files = [f for f in new.get("files") or [] if f and not Path(f).is_absolute() and ".." not in Path(f).parts]
    for rel in files:
        dest = home / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / rel, dest)
    keep = set(files)
    for rel in old.get("files") or []:                  # code an older version had and this one dropped
        if rel not in keep and ".." not in Path(rel).parts:
            try:
                (home / rel).unlink()
            except OSError:
                pass
    shutil.copy2(src / MANIFEST, home / MANIFEST)      # last: a broken copy is retried next start
    return "updated" if old else "installed"


def add_ffmpeg_to_path(bundle: Path) -> None:
    ff = bundle / "ffmpeg"
    if ff.is_dir():
        os.environ["PATH"] = str(ff) + os.pathsep + os.environ.get("PATH", "")


def plan(argv: list[str]) -> tuple[str, str, list[str]]:
    """
    What a command line asks for, the way python would read it:
    ('module', name, argv) / ('script', path, argv) / ('code', source, argv) / ('app', '', argv).
    """
    args = list(argv)
    while args and args[0] in ("-u", "-B", "-s", "-E", "-I", "-O"):   # interpreter flags with no value
        args.pop(0)
    if args and args[0] == "-m" and len(args) > 1:
        return "module", args[1], [args[1]] + args[2:]
    if args and args[0] == "-c" and len(args) > 1:
        return "code", args[1], ["-c"] + args[2:]
    if args and args[0].endswith(".py"):
        return "script", args[0], args
    return "app", "", ["desktop.py"] + args


def _fix_streams(log: Path | None = None) -> None:
    """A windowed app may have no console: give print/logging somewhere to go (*log*), always UTF-8."""
    sink = None
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if stream is None:
            if sink is None:
                try:
                    log.parent.mkdir(parents=True, exist_ok=True)
                    if log.exists() and log.stat().st_size > 5_000_000:
                        log.replace(log.with_suffix(".old.log"))
                    sink = open(log, "a", encoding="utf-8", buffering=1)
                except (AttributeError, OSError):
                    sink = open(os.devnull, "w", encoding="utf-8")
            setattr(sys, name, sink)
        else:
            try:
                stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
            except (AttributeError, ValueError):
                pass


def main() -> None:
    import runpy
    home = default_home()
    home.mkdir(parents=True, exist_ok=True)
    _fix_streams(home / "data" / "app.log")
    bundle = bundle_dir()
    if str(home) not in sys.path:
        sys.path.insert(0, str(home))
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    os.environ["YTAUTO_APP"] = "1"
    add_ffmpeg_to_path(bundle)

    import multiprocessing
    multiprocessing.freeze_support()                     # render workers (ProcessPoolExecutor)

    kind, target, argv = plan(sys.argv[1:])
    # the window installs / updates the code; a pipeline worker only fills a home that has none yet
    # (updating under a running window could mix two versions)
    if kind == "app" or not (home / MANIFEST).exists() and not (home / ".git").exists():
        sync_code(bundle / "app_src", home)
    os.chdir(home)
    sys.argv = argv
    if kind == "module":
        runpy.run_module(target, run_name="__main__", alter_sys=True)
    elif kind == "script":
        script = Path(target)
        if not script.is_absolute():
            script = home / script
        sys.path.insert(0, str(script.parent))
        runpy.run_path(str(script), run_name="__main__")
    elif kind == "code":
        exec(compile(target, "<string>", "exec"), {"__name__": "__main__"})
    else:
        runpy.run_path(str(home / "desktop.py"), run_name="__main__")


if __name__ == "__main__":
    main()
