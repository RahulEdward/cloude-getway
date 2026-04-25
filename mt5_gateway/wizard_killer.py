"""Auto-dismiss MT5's blocking 'Open an Account' wizard.

On a fresh portable MT5 instance, the terminal pops a modal 'Open an Account'
dialog on startup. That modal blocks IPC, so the Python API's
`mt5.initialize()` times out with -10005 IPC timeout even though the
/login /password /server CLI flags have succeeded underneath.

This module uses the Win32 API (via ctypes — no extra dependency) to
enumerate top-level windows owned by the terminal's PID and PostMessage
WM_CLOSE to any whose title matches the wizard.
"""
from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes
from typing import Callable, List, Optional, Tuple

_user32 = ctypes.windll.user32

_EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

_user32.EnumWindows.argtypes = [_EnumWindowsProc, wintypes.LPARAM]
_user32.EnumWindows.restype = wintypes.BOOL
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowTextW.restype = ctypes.c_int
_user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_user32.GetWindowTextLengthW.restype = ctypes.c_int
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.IsWindowVisible.restype = wintypes.BOOL
_user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.PostMessageW.restype = wintypes.BOOL

_WM_CLOSE = 0x0010

# Substrings (case-insensitive) that identify blocking setup dialogs.
# We deliberately do NOT include "Settings" / "Options" which are user-opened.
BLOCKING_TITLE_PATTERNS: Tuple[str, ...] = (
    "open an account",
    "open a demo account",
    "open a real account",
    "register a demo account",
    "select trading server",
)


def _windows_for_pid(pid: int) -> List[Tuple[int, str]]:
    """Return [(hwnd, title)] for all visible top-level windows owned by pid."""
    out: List[Tuple[int, str]] = []

    def _callback(hwnd, _lparam):
        if not _user32.IsWindowVisible(hwnd):
            return True
        owner = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value != pid:
            return True
        n = _user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        _user32.GetWindowTextW(hwnd, buf, n + 1)
        out.append((hwnd, buf.value))
        return True

    _user32.EnumWindows(_EnumWindowsProc(_callback), 0)
    return out


def close_blocking_dialogs(pid: int) -> List[str]:
    """Single pass: WM_CLOSE to each blocking dialog; returns titles closed."""
    closed: List[str] = []
    for hwnd, title in _windows_for_pid(pid):
        low = title.lower()
        if any(p in low for p in BLOCKING_TITLE_PATTERNS):
            _user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0)
            closed.append(title)
    return closed


def start_killer_thread(
    pid: int,
    duration_s: float = 30.0,
    poll_s: float = 0.5,
    on_closed: Optional[Callable[[List[str]], None]] = None,
) -> threading.Thread:
    """Spawn a daemon thread that polls for blocking dialogs for `duration_s`.

    The thread terminates automatically when the deadline passes. If
    `on_closed` is given it is invoked with the list of titles each time a
    pass actually closes something.
    """
    def _run():
        deadline = time.time() + duration_s
        while time.time() < deadline:
            try:
                closed = close_blocking_dialogs(pid)
                if closed and on_closed:
                    on_closed(closed)
            except Exception:
                # Never let a Win32 hiccup kill the worker
                pass
            time.sleep(poll_s)

    t = threading.Thread(target=_run, name=f"wizkill-{pid}", daemon=True)
    t.start()
    return t
