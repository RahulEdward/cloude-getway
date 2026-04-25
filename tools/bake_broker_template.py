"""Pre-bake C:\\MT5_TEMPLATE with broker server configs via UI automation.

Walks the MT5 "Open an Account" wizard for each broker in BROKERS, lets MT5
download each broker's server list (which gets cached as .srv files under
bases/<Broker Name>/), then closes the wizard and the terminal.

Run this ONCE on a machine with an active desktop session (RDP is fine):

    .venv\\Scripts\\python.exe tools\\bake_broker_template.py

After it completes, the bases/ folder of C:\\MT5_TEMPLATE will contain
configs for every listed broker, and any user with a login on those brokers
can /connect through the gateway without further wizard popups.

The script does NOT submit credentials — it only triggers MT5 to fetch the
broker's server list and back out at the login form.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Tuple

from pywinauto import Application, Desktop, findwindows
from pywinauto.keyboard import send_keys

TEMPLATE = Path(r"C:\MT5_TEMPLATE")
EXE = TEMPLATE / "terminal64.exe"

# Search strings to type into the broker-search field. MT5 auto-suggests
# matches; we accept whatever the first row resolves to.
BROKERS: List[str] = [
    "Exness",
    "Vantage",
    "IC Markets",
    "OctaFX",
    "FXTM",
    "XM",
    "FBS",
    "Pepperstone",
    "RoboForex",
    "Tickmill",
    "OANDA",
    "FxPro",
    "AvaTrade",
    "Eightcap",
    "BlackBull",
]


def _log(msg: str) -> None:
    print(f"[bake] {msg}", flush=True)


def _find_main_window(timeout: int = 30):
    """Return the main MetaTrader 5 window once it appears."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        for w in Desktop(backend="uia").windows():
            try:
                title = w.window_text() or ""
            except Exception:
                continue
            if "MetaTrader 5" in title:
                return w
        time.sleep(0.5)
    raise TimeoutError("MetaTrader 5 window not found")


def _wait_for_window(title_regex: str, timeout: int = 20):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            handles = findwindows.find_elements(
                title_re=title_regex, backend="uia"
            )
            if handles:
                return handles[0]
        except Exception as e:
            last = e
        time.sleep(0.4)
    raise TimeoutError(
        f"window matching {title_regex!r} not found ({last})"
    )


def _close_modals(main):
    """Best-effort: close any 'Open an Account' wizard that's already open."""
    for w in Desktop(backend="uia").windows():
        try:
            t = w.window_text() or ""
        except Exception:
            continue
        if "Open an Account" in t:
            try:
                w.close()
            except Exception:
                pass


def add_broker(main, name: str) -> bool:
    """Trigger File → Open an Account, search broker, click Next, cancel."""
    _log(f"adding broker: {name}")

    # Open menu via Ctrl+Shift+T which is not the right hotkey... use menu_select
    try:
        main.menu_select("File->Open an Account")
    except Exception as e:
        _log(f"menu_select failed: {e}; trying Alt+F shortcut")
        send_keys("%fo")  # Alt+F → O

    # Wait for the wizard
    try:
        wiz = _wait_for_window("Open an Account", timeout=15)
    except TimeoutError:
        _log("wizard did not appear; skipping")
        return False
    wiz_app = Application(backend="uia").connect(handle=wiz.handle)
    win = wiz_app.window(handle=wiz.handle)

    time.sleep(0.6)
    # Type the broker name into the focused search field
    send_keys(name, with_spaces=True, pause=0.02)
    time.sleep(2.0)  # let MT5 query and populate the list

    # Press Down to select first match, then Enter to highlight it
    send_keys("{DOWN}")
    time.sleep(0.3)

    # Click Next (button caption "Next" or ">")
    clicked = False
    for cap in ["Next", "Next >", "Next>"]:
        try:
            win.child_window(title=cap, control_type="Button").click_input()
            clicked = True
            break
        except Exception:
            pass
    if not clicked:
        # Fallback: Tab to Next button and press Enter
        send_keys("{TAB}{TAB}{TAB}{ENTER}")
    time.sleep(2.5)  # broker fetch happens here — server-list download

    # On the next page, MT5 either lists trade-server choices or asks for
    # account creation. Either way, server configs have been written.
    # Cancel out of the wizard.
    try:
        wiz2 = _wait_for_window("Open an Account", timeout=8)
        Application(backend="uia").connect(handle=wiz2.handle).window(
            handle=wiz2.handle
        ).close()
    except Exception:
        # Send Esc as a fallback
        send_keys("{ESC}")
    time.sleep(1.0)
    return True


def main() -> int:
    if not EXE.exists():
        print(f"terminal not found: {EXE}", file=sys.stderr)
        return 2

    _log(f"launching {EXE}")
    proc = subprocess.Popen([str(EXE), "/portable"], cwd=str(TEMPLATE))
    time.sleep(8)  # boot
    main_w = _find_main_window(timeout=40)
    _log(f"main window: {main_w.window_text()}")
    _close_modals(main_w)

    added: List[str] = []
    failed: List[Tuple[str, str]] = []
    for b in BROKERS:
        try:
            ok = add_broker(main_w, b)
            (added if ok else failed).append(b if ok else (b, "wizard timeout"))
        except Exception as e:
            failed.append((b, str(e)))
            _log(f"FAILED {b}: {e}")
            send_keys("{ESC}")
            time.sleep(1)

    _log(f"added: {added}")
    _log(f"failed: {failed}")

    # Close MT5 cleanly
    try:
        main_w.close()
    except Exception:
        pass
    time.sleep(2)
    try:
        proc.terminate()
    except Exception:
        pass

    # Show the new bases/ folder contents so user sees what was learned
    bases = TEMPLATE / "bases"
    if bases.exists():
        _log("bases/ now contains:")
        for d in sorted(bases.iterdir()):
            if d.is_dir():
                print(f"  {d.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
