#!/bin/bash
# One-click start for macOS: double-click this file.
# It checks Python, FFmpeg and the packages, then opens the dashboard in your browser.
# To only see what is ready:  ./START-MAC.command --check
#
# If macOS refuses to open it the first time: right-click the file -> Open.
# If it says "permission denied": run   chmod +x "START-MAC.command"   once in Terminal.
cd "$(dirname "$0")" || exit 1

PY="$(command -v python3 || true)"
if [ -z "$PY" ]; then
  echo "Python 3 was not found."
  echo "Install it from https://www.python.org/downloads/macos/ (or: brew install python),"
  echo "then double-click this file again."
  open "https://www.python.org/downloads/macos/" 2>/dev/null
  read -r -p "Press Enter to close... " _
  exit 1
fi

"$PY" launch.py "$@"
if [ $? -ne 0 ]; then
  echo
  read -r -p "ytauto could not start. Read the lines above, then press Enter to close... " _
fi
