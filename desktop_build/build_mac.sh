#!/usr/bin/env bash
# Build the ytauto Studio .dmg on a Mac with one command:
#
#     bash desktop_build/build_mac.sh
#
# Finds a Python 3.10+ (Apple's built-in 3.9 cannot install the app's libraries), makes a clean
# virtual env in .venv-build, installs what the app needs plus PyInstaller, then builds.
# The .dmg ends up in desktop_build/dist/.
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$(pwd)"
VENV="$ROOT/.venv-build"

ok_python() {   # prints the python if it exists and is 3.10+
  local py="$1"
  [ -x "$py" ] || py="$(command -v "$py" 2>/dev/null || true)"
  [ -n "$py" ] && [ -x "$py" ] || return 1
  "$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null || return 1
  echo "$py"
}

PY=""
for cand in python3.12 python3.13 python3.11 python3.10 \
            /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 \
            /Library/Frameworks/Python.framework/Versions/3.13/bin/python3 \
            /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
            /Library/Frameworks/Python.framework/Versions/3.10/bin/python3 \
            /opt/homebrew/bin/python3.12 /opt/homebrew/bin/python3 \
            /usr/local/bin/python3.12 /usr/local/bin/python3 python3; do
  if PY="$(ok_python "$cand")"; then break; fi
  PY=""
done

if [ -z "$PY" ]; then
  echo
  echo "No Python 3.10 or newer found. Apple's built-in Python 3.9 cannot build ytauto Studio."
  echo "1. Download and install Python 3.12 (macOS 64-bit universal2 installer) from:"
  echo "     https://www.python.org/downloads/macos/"
  echo "2. Close and reopen Terminal, then run this again:"
  echo "     bash desktop_build/build_mac.sh"
  echo
  open "https://www.python.org/downloads/macos/" 2>/dev/null || true
  exit 1
fi
echo "Using $("$PY" --version) at $PY"

# a build env made with an old Python is useless: start it again
if [ -x "$VENV/bin/python" ] && ! "$VENV/bin/python" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
  echo "Removing the old build env (made with Python < 3.10)"
  rm -rf "$VENV"
fi
[ -x "$VENV/bin/python" ] || "$PY" -m venv "$VENV"

"$VENV/bin/python" -m pip install --upgrade pip setuptools wheel
"$VENV/bin/python" -m pip install -r requirements-app.txt pyinstaller
"$VENV/bin/python" desktop_build/build.py "$@"

echo
echo "Done. Your .dmg is in: $ROOT/desktop_build/dist"
open "$ROOT/desktop_build/dist" 2>/dev/null || true
