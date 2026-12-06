"""
Build the downloadable ytauto Studio app for the computer this runs on.

    python desktop_build/build.py            # Windows: installer .exe + portable .zip / Mac: .dmg
    python desktop_build/build.py --no-ffmpeg   # skip bundling ffmpeg (then it must be installed)

Needs Python 3.10+ and: pip install -r requirements-app.txt pyinstaller (a clean virtual env keeps the app small).
On a Mac just run: bash desktop_build/build_mac.sh   (finds Python 3.10+, makes the env, builds).
Output goes to desktop_build/dist/. GitHub Actions builds Windows + Mac (Apple Silicon and Intel) the
same way: .github/workflows/desktop-app.yml.

Only files tracked by git are bundled, so .env, logins (token*.json, tokens/), client_secrets.json,
data/ and made videos never end up in the app.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import textwrap
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
STAGE = HERE / ".stage"
DIST = HERE / "dist"
APP = "ytauto Studio"
IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

# never shipped, even when tracked: tests, CI, build tooling, server-only files
SKIP_PREFIXES = ("tests/", ".github/", "desktop_build/", "examples/", ".claude/")  # .claude = private channel notes
SKIP_FILES = {"Dockerfile", "docker-entrypoint.sh", ".dockerignore", "requirements-ci.txt", ".gitignore",
              "pytest.ini", "ruff.toml"}
SECRET_NAMES = {".env", "token.json", "client_secrets.json", "token_meditation.json"}

FFMPEG = {
    "win": "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
    "mac-arm64": ["https://ffmpeg.martin-riedl.de/redirect/latest/macos/arm64/release/ffmpeg.zip",
                  "https://ffmpeg.martin-riedl.de/redirect/latest/macos/arm64/release/ffprobe.zip"],
    "mac-x86_64": ["https://ffmpeg.martin-riedl.de/redirect/latest/macos/amd64/release/ffmpeg.zip",
                   "https://ffmpeg.martin-riedl.de/redirect/latest/macos/amd64/release/ffprobe.zip"],
}


def run(cmd: list[str], **kw) -> str:
    print("$", " ".join(str(c) for c in cmd), flush=True)
    return subprocess.run(cmd, check=True, text=True, capture_output=kw.pop("quiet", False), **kw).stdout or ""


def tracked_files() -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True).stdout
    return sorted(f.decode("utf-8") for f in out.split(b"\0") if f)


def shippable(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    if rel.startswith(SKIP_PREFIXES) or rel in SKIP_FILES or name in SECRET_NAMES:
        return False
    if rel.startswith("tokens/") or rel.startswith("data/") or name.endswith((".mp4", ".log", ".db")) or name.startswith("log.txt"):
        return False
    return (ROOT / rel).is_file()


def module_name(rel: str) -> str | None:
    if not rel.endswith(".py") or "/" in rel and not (ROOT / rel.split("/")[0] / "__init__.py").exists():
        return None
    parts = rel[:-3].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts) if parts and all(p.isidentifier() for p in parts) else None


def version() -> str:
    tag = os.environ.get("GITHUB_REF_NAME", "")
    sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True,
                         text=True).stdout.strip() or "local"
    base = tag.split("v", 1)[1] if tag.startswith(("v", "desktop-v")) and "v" in tag else "1.0.0"
    return f"{base}+{sha}"


def stage() -> list[str]:
    if STAGE.exists():
        shutil.rmtree(STAGE)
    src = STAGE / "app_src"
    files = [f for f in tracked_files() if shippable(f)]
    for rel in files:
        dest = src / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, dest)
    ver = version()
    (src / ".app_manifest.json").write_text(json.dumps({"version": ver, "files": files}, indent=1), encoding="utf-8")
    (STAGE / "version.txt").write_text(ver.split("+")[0], encoding="utf-8")
    modules = sorted({m for m in (module_name(f) for f in files) if m} - {"desktop_build"})
    (STAGE / "modules.json").write_text(json.dumps(modules), encoding="utf-8")
    shutil.copy2(ROOT / "assets" / "app_icon.ico", STAGE / "app_icon.ico")
    if IS_MAC:
        make_icns(ROOT / "assets" / "app_icon.png", STAGE / "app_icon.icns")
    print(f"staged {len(files)} files, {len(modules)} modules, version {ver}")
    return files


def make_icns(png: Path, dest: Path) -> None:
    iconset = STAGE / "app_icon.iconset"
    iconset.mkdir(exist_ok=True)
    for size in (16, 32, 128, 256, 512):
        for scale in (1, 2):
            px = size * scale
            name = f"icon_{size}x{size}{'@2x' if scale == 2 else ''}.png"
            run(["sips", "-z", str(px), str(px), str(png), "--out", str(iconset / name)], quiet=True)
    run(["iconutil", "-c", "icns", str(iconset), "-o", str(dest)])


def _download(url: str) -> bytes:
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "ytauto-build"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return r.read()


def fetch_ffmpeg() -> None:
    """ffmpeg + ffprobe for this computer, into .stage/ffmpeg (cached in desktop_build/.cache)."""
    out = STAGE / "ffmpeg"
    out.mkdir(parents=True, exist_ok=True)
    cache = HERE / ".cache" / "ffmpeg" / (("mac-" + platform.machine()) if IS_MAC else "win")
    names = ["ffmpeg", "ffprobe"]
    exe = [n + (".exe" if IS_WIN else "") for n in names]
    if not all((cache / e).exists() for e in exe):
        cache.mkdir(parents=True, exist_ok=True)
        if IS_WIN:
            with zipfile.ZipFile(io.BytesIO(_download(FFMPEG["win"]))) as z:
                for member in z.namelist():
                    if member.endswith(tuple("/bin/" + e for e in exe)):
                        (cache / member.rsplit("/", 1)[-1]).write_bytes(z.read(member))
                    elif member.endswith("/LICENSE"):
                        (cache / "FFMPEG-LICENSE.txt").write_bytes(z.read(member))
        elif IS_MAC:
            arch = "mac-arm64" if platform.machine() == "arm64" else "mac-x86_64"
            for url in FFMPEG[arch]:
                with zipfile.ZipFile(io.BytesIO(_download(url))) as z:
                    for member in z.namelist():
                        if member.rsplit("/", 1)[-1] in names:
                            (cache / member.rsplit("/", 1)[-1]).write_bytes(z.read(member))
        else:
            raise SystemExit("ffmpeg bundling is set up for Windows and Mac only")
    for f in cache.iterdir():
        shutil.copy2(f, out / f.name)
        if not IS_WIN:
            (out / f.name).chmod(0o755)
    missing = [e for e in exe if not (out / e).exists()]
    if missing:
        raise SystemExit(f"ffmpeg download did not contain {missing}")


def pyinstaller() -> Path:
    run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--distpath", str(DIST / "app"),
         "--workpath", str(HERE / ".work"), str(HERE / "ytauto.spec")])
    return DIST / "app" / (f"{APP}.app" if IS_MAC else APP)


def smoke_test(built: Path) -> None:
    """The built app must start its Python, find ytauto's code and run a module the way the dashboard does."""
    exe = built / "Contents" / "MacOS" / APP if IS_MAC else built / f"{APP}.exe"
    import tempfile
    # outside the repo: python-dotenv looks for .env in parent folders and must not find a real one
    home = Path(tempfile.mkdtemp(prefix="ytauto_smoke_"))
    env = dict(os.environ, YTAUTO_HOME=str(home))
    # code is installed on the first window start; for the check, copy it in the same way
    sys.path.insert(0, str(HERE))
    from app_entry import sync_code
    sync_code(STAGE / "app_src", home)
    # every ytauto module must import (a library missing from the app fails the build, not the user);
    # only the torch-sized extras that the spec leaves out may be missing
    probe = textwrap.dedent(f"""
        import importlib, json, config, onnxruntime, cv2, webview, uvicorn
        bad = []
        optional = ('torch', 'whisper', 'sentence_transformers', 'transformers')
        for m in json.load(open(r'{STAGE / 'modules.json'}')):
            try:
                importlib.import_module(m)
            except ModuleNotFoundError as e:
                if (e.name or '').split('.')[0] not in optional:
                    bad.append(f'{{m}}: {{e}}')
            except Exception as e:
                bad.append(f'{{m}}: {{type(e).__name__}}: {{e}}')
        print('BAD', bad)
        print('FFMPEG', config.FFMPEG_EXE)
        print('SMOKE-OK' if not bad else 'SMOKE-FAIL')
    """)
    out = subprocess.run([str(exe), "-u", "-c", probe], env=env, capture_output=True, text=True, timeout=600,
                         cwd=str(home))
    print(out.stdout[-2000:], out.stderr[-3000:])
    if "SMOKE-OK" not in out.stdout:
        raise SystemExit("smoke test failed: the built app could not load ytauto")
    ff = out.stdout.split("FFMPEG ", 1)[-1].splitlines()[0].strip()
    if not (ff and Path(ff).exists() and Path(ff).resolve().is_relative_to(built.resolve())):
        raise SystemExit(f"smoke test: the bundled ffmpeg is not used ({ff})")


def package_windows(built: Path) -> list[Path]:
    ver = (STAGE / "version.txt").read_text().strip()
    outs = []
    portable = DIST / f"ytauto-Studio-{ver}-windows-portable.zip"
    shutil.make_archive(str(portable.with_suffix("")), "zip", built.parent, built.name)
    outs.append(portable)
    iscc = shutil.which("iscc") or next((str(p) for p in (
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Inno Setup 6" / "ISCC.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Inno Setup 6" / "ISCC.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe") if p.exists()), None)
    if iscc:
        run([iscc, f"/DAppVersion={ver}", f"/DSourceDir={built}", f"/DOutDir={DIST}",
             f"/DIconFile={STAGE / 'app_icon.ico'}", str(HERE / "installer.iss")])
        outs.append(DIST / f"ytauto-Studio-{ver}-windows-setup.exe")
    else:
        print("Inno Setup not found: only the portable zip was made (install Inno Setup 6 for the installer)")
    return outs


def package_mac(built: Path) -> list[Path]:
    ver = (STAGE / "version.txt").read_text().strip()
    arch = "apple-silicon" if platform.machine() == "arm64" else "intel"
    folder = HERE / ".work" / "dmg"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    run(["ditto", str(built), str(folder / built.name)])
    (folder / "Applications").symlink_to("/Applications")
    try:                                   # ad-hoc signature (PyInstaller already signs each binary)
        run(["codesign", "--force", "--deep", "--sign", "-", str(folder / built.name)])
    except subprocess.CalledProcessError as exc:
        print(f"codesign skipped ({exc}); the app keeps PyInstaller's own ad-hoc signatures")
    dmg = DIST / f"ytauto-Studio-{ver}-mac-{arch}.dmg"
    dmg.unlink(missing_ok=True)
    run(["hdiutil", "create", "-volname", APP, "-srcfolder", str(folder), "-ov", "-format", "UDZO", str(dmg)])
    return [dmg]


MIN_PYTHON = (3, 10)


def check_python(version=None, executable: str | None = None) -> str | None:
    """Why this Python cannot build the app, or None when it can."""
    version = tuple(version or sys.version_info)[:2]
    executable = executable or sys.executable
    if version < MIN_PYTHON:
        hint = ("install Python 3.12 from https://www.python.org/downloads/macos/ and run:\n"
                "    bash desktop_build/build_mac.sh" if IS_MAC else
                "install Python 3.12 from https://www.python.org/downloads/ and build from a fresh virtual env.")
        return (f"Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer is needed to build ytauto Studio.\n"
                f"This is Python {version[0]}.{version[1]} ({executable}).\n"
                f"Apple's built-in Python 3.9 cannot install the app's libraries: {hint}")
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        return ("PyInstaller is not installed in this Python. Run:\n"
                "    python -m pip install --upgrade pip\n"
                "    python -m pip install -r requirements-app.txt pyinstaller"
                + ("\nor simply: bash desktop_build/build_mac.sh" if IS_MAC else ""))
    return None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-ffmpeg", action="store_true", help="do not bundle ffmpeg")
    ap.add_argument("--skip-smoke", action="store_true", help="do not run the built app once")
    args = ap.parse_args()
    problem = check_python()
    if problem:
        sys.exit("\n" + problem + "\n")
    DIST.mkdir(parents=True, exist_ok=True)
    stage()
    if not args.no_ffmpeg:
        fetch_ffmpeg()
    built = pyinstaller()
    if not args.skip_smoke:
        smoke_test(built)
    outs = package_windows(built) if IS_WIN else package_mac(built) if IS_MAC else []
    print("\nBuilt:")
    for o in outs:
        print(f"  {o}  ({o.stat().st_size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
