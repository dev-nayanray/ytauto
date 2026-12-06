# PyInstaller spec for the downloadable ytauto Studio app. Run through desktop_build/build.py, which
# first stages the source tree (desktop_build/.stage/app_src + modules.json) and ffmpeg.
# ruff: noqa
import json
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

HERE = Path(SPECPATH).resolve()
ROOT = HERE.parent
STAGE = HERE / ".stage"
IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform == "win32"

app_modules = json.loads((STAGE / "modules.json").read_text(encoding="utf-8"))

# torch-sized optional extras stay out: captions (Whisper), semantic memory (sentence-transformers)
# and the torch path of the 3D depth model; the app uses onnxruntime for depth instead.
EXCLUDES = ["torch", "torchvision", "torchaudio", "whisper", "sentence_transformers", "transformers",
            "tensorflow", "keras", "jax", "pytest", "_pytest", "IPython", "matplotlib", "pandas.tests",
            "tkinter", "onnxruntime.training", "sklearn"]

hidden = list(app_modules)
for pkg in ("uvicorn", "websockets", "googleapiclient", "google_auth_oauthlib", "edge_tts", "anthropic",
            "multipart", "pystray", "webview"):
    try:
        hidden += collect_submodules(pkg)
    except Exception:
        pass

datas = [(str(STAGE / "app_src"), "app_src")]
if (STAGE / "ffmpeg").is_dir():
    datas.append((str(STAGE / "ffmpeg"), "ffmpeg"))
for pkg in ("googleapiclient", "certifi", "webview", "pytrends"):
    try:
        datas += collect_data_files(pkg)
    except Exception:
        pass

a = Analysis(
    [str(HERE / "app_entry.py")],
    pathex=[str(ROOT)],
    hiddenimports=hidden,
    excludes=EXCLUDES,
    datas=datas,
    noarchive=False,
)
# ytauto's own modules were analysed only to find what they import; the app runs them from the home
# folder (plain files, updated in place), so the frozen copies are dropped.
own = set(app_modules)
a.pure = [m for m in a.pure if m[0] not in own and m[0].split(".")[0] not in {x.split(".")[0] for x in own if "." in x}]

# Windows: some wheels carry an old Visual C++ runtime (msvcp140 14.28); onnxruntime needs >= 14.40 and
# crashes on import with the old one. Ship the build machine's current runtime instead.
if IS_WIN:
    import os
    sys32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    runtime = {"msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "vcruntime140.dll", "vcruntime140_1.dll",
               "concrt140.dll"}
    fixed = []
    for i, entry in enumerate(a.binaries):
        name = Path(entry[0]).name.lower()
        if name in runtime and (sys32 / name).exists():
            a.binaries[i] = (entry[0], str(sys32 / name), entry[2])
            fixed.append(name)
    print("Visual C++ runtime taken from System32:", sorted(set(fixed)))

pyz = PYZ(a.pure)
icon = str(STAGE / ("app_icon.icns" if IS_MAC else "app_icon.ico"))
exe = EXE(
    pyz,
    a.scripts,
    [("X utf8_mode=1", None, "OPTION")],
    exclude_binaries=True,
    name="ytauto Studio",
    console=False,
    icon=icon if Path(icon).exists() else None,
    upx=False,
    argv_emulation=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="ytauto Studio", upx=False)
if IS_MAC:
    app = BUNDLE(
        coll,
        name="ytauto Studio.app",
        icon=icon if Path(icon).exists() else None,
        bundle_identifier="com.ytauto.desktop",
        version=(STAGE / "version.txt").read_text().strip(),
        info_plist={
            "CFBundleDisplayName": "ytauto Studio",
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "11.0",
            "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
        },
    )
