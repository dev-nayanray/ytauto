"""
Run control shared by master.py, the dashboard and Telegram.

* Run lock (data/run.lock, holds the PID): only one pipeline run at a time,
  whichever scheduler started it (dashboard scheduler, scheduler.py,
  run.bat / Task Scheduler, a manual CLI run). A lock left by a crashed
  process is detected by its dead PID and taken over.
* Stop flag (STOP file in the project root): the dashboard /stop button and
  Telegram /stop create it; master.py checks it between videos and exits
  cleanly. Previously "stop" only terminated the process after the final
  "Pipeline complete:" line — i.e. after all the work was already done.
"""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).parent
LOCK_FILE = BASE_DIR / "data" / "run.lock"
STOP_FILE = BASE_DIR / "STOP"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        exit_code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return exit_code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def lock_holder() -> int | None:
    """PID of the live process holding the run lock, or None."""
    try:
        pid = int(LOCK_FILE.read_text().strip())
    except Exception:
        return None
    return pid if _pid_alive(pid) else None


def acquire_run_lock() -> bool:
    """Take the run lock for this process. False if another live run holds it."""
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(str(LOCK_FILE), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if lock_holder() is not None:
                return False
            LOCK_FILE.unlink(missing_ok=True)   # stale lock from a crashed run
            continue
        with os.fdopen(fd, "w") as fh:
            fh.write(str(os.getpid()))
        return True
    return False


def release_run_lock() -> None:
    try:
        if LOCK_FILE.read_text().strip() == str(os.getpid()):
            LOCK_FILE.unlink()
    except Exception:
        pass


def request_stop() -> None:
    STOP_FILE.write_text("stop requested\n", encoding="utf-8")


def stop_requested() -> bool:
    return STOP_FILE.exists()


def clear_stop() -> None:
    STOP_FILE.unlink(missing_ok=True)
