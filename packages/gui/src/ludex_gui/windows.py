"""Raise the window of a running game.

A Wayland client cannot un-minimize or focus another client's window, and many games minimize
themselves when they lose the focus, so the launcher asks the window manager instead: KWin's scripting
interface (KDE, X11 and Wayland windows), else the EWMH ``_NET_ACTIVE_WINDOW`` request through
``wmctrl`` or ``xdotool`` (X11 sessions and XWayland windows). Windows are matched by the game's pids.
Other compositors have no way to do this; the caller then falls back to getting out of the way.
KWin cannot say whether its script found a window, so a game that has no window yet counts as raised.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from collections.abc import Collection
from pathlib import Path

from PySide6.QtDBus import QDBusConnection, QDBusInterface, QDBusMessage

_SCRIPT = """\
const pids = %s;
let best = null, area = 0;
for (const w of (workspace.windowList ? workspace.windowList() : workspace.clientList())) {
    const g = w.frameGeometry;
    if (pids.indexOf(w.pid) >= 0 && w.normalWindow && g.width * g.height >= area) { best = w; area = g.width * g.height; }
}
if (best) {
    best.minimized = false;
    if (workspace.activeWindow !== undefined) workspace.activeWindow = best; else workspace.activeClient = best;
}
"""
_NAME = "ludex-raise-game"
_TIMEOUT_MS = 2000


def _call(iface: QDBusInterface, method: str, *args: object) -> QDBusMessage | None:
    reply = iface.call(method, *args)
    return None if reply.type() == QDBusMessage.MessageType.ErrorMessage else reply


def _kwin(pids: Collection[int]) -> bool | None:
    """True when KWin ran the script, False when it refused, None when the session has no KWin."""
    bus = QDBusConnection.sessionBus()
    if not bus.isConnected() or not bus.interface().isServiceRegistered("org.kde.KWin").value():
        return None
    scripting = QDBusInterface("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", bus)
    scripting.setTimeout(_TIMEOUT_MS)
    with tempfile.TemporaryDirectory(prefix="ludex-kwin-") as directory:
        script = Path(directory, "raise.js")
        script.write_text(_SCRIPT % sorted(int(pid) for pid in pids), encoding="utf-8")
        name = f"{_NAME}-{os.getpid()}"
        try:
            loaded = _call(scripting, "loadScript", str(script), name)
            if loaded is None or not loaded.arguments():
                return False
            number = int(loaded.arguments()[0])
            for path in (f"/Scripting/Script{number}", f"/{number}"):  # KWin 6, KWin 5
                runner = QDBusInterface("org.kde.KWin", path, "org.kde.kwin.Script", bus)
                runner.setTimeout(_TIMEOUT_MS)
                if _call(runner, "run") is not None:
                    return True
            return False
        finally:  # also when the load reply came too late to be read
            _call(scripting, "unloadScript", name)


def _run(argv: list[str]) -> str | None:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=3, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout


def _x11(pids: Collection[int]) -> bool:
    wanted = {str(int(pid)) for pid in pids}
    if shutil.which("wmctrl"):
        listing = _run(["wmctrl", "-lGp"])  # id desktop pid x y width height host title
        best, area = None, -1
        for line in (listing or "").splitlines():
            parts = line.split(None, 8)
            if len(parts) >= 7 and parts[2] in wanted and parts[5].isdigit() and parts[6].isdigit() and int(parts[5]) * int(parts[6]) > area:
                best, area = parts[0], int(parts[5]) * int(parts[6])
        return best is not None and _run(["wmctrl", "-i", "-a", best]) is not None
    if shutil.which("xdotool"):
        best, area = None, -1
        for pid in sorted(wanted):
            for window in (_run(["xdotool", "search", "--pid", pid]) or "").split():
                size = dict(line.split("=", 1) for line in (_run(["xdotool", "getwindowgeometry", "--shell", window]) or "").splitlines() if "=" in line)
                if size.get("WIDTH", "").isdigit() and size.get("HEIGHT", "").isdigit() and int(size["WIDTH"]) * int(size["HEIGHT"]) > area:
                    best, area = window, int(size["WIDTH"]) * int(size["HEIGHT"])
        return best is not None and _run(["xdotool", "windowactivate", best]) is not None
    return False


def activate_windows(pids: Collection[int]) -> bool:
    """Raise and focus the window of the game whose processes are ``pids``; whether it was asked to."""
    if not pids:
        return False
    asked = _kwin(pids)
    return _x11(pids) if asked is None else asked
