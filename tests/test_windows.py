from __future__ import annotations

import pytest

from ludex_gui import windows

LISTING = """0x01 0 100 0 0 1920 1080 host Game
0x02 0 100 0 0 400 300 host Launcher dialog
0x03 0 200 0 0 3000 3000 host Other app
"""


@pytest.fixture
def x11(monkeypatch):
    """A session without KWin with ``wmctrl``; ``calls`` records what ran."""
    calls: list[list[str]] = []
    monkeypatch.setattr(windows, "_kwin", lambda pids: None)
    monkeypatch.setattr(windows.shutil, "which", lambda name: name if name == "wmctrl" else None)

    def run(argv):
        calls.append(argv)
        return LISTING if argv[1] == "-lGp" else ""

    monkeypatch.setattr(windows, "_run", run)
    return calls


def test_without_kwin_the_largest_window_of_the_games_processes_is_raised(x11):
    assert windows.activate_windows({100, 101}) is True
    assert x11[-1] == ["wmctrl", "-i", "-a", "0x01"]  # not the dialog, not another app's bigger window


def test_a_game_with_no_window_raises_nothing(x11):
    assert windows.activate_windows({300}) is False
    assert windows.activate_windows(set()) is False
    assert all(call[1] == "-lGp" for call in x11)


def test_kwin_decides_alone_when_it_is_running(monkeypatch):
    monkeypatch.setattr(windows, "_kwin", lambda pids: False)
    monkeypatch.setattr(windows, "_x11", lambda pids: pytest.fail("X11 tried although KWin answered"))
    assert windows.activate_windows({1}) is False


def test_without_wmctrl_xdotool_raises_the_largest_window_of_the_game(monkeypatch):
    calls: list[list[str]] = []
    monkeypatch.setattr(windows, "_kwin", lambda pids: None)
    monkeypatch.setattr(windows.shutil, "which", lambda name: name if name == "xdotool" else None)
    sizes = {"11": "WIDTH=1\nHEIGHT=1", "12": "WIDTH=1920\nHEIGHT=1080"}

    def run(argv):
        calls.append(argv)
        return {"search": "11\n12\n", "getwindowgeometry": sizes.get(argv[-1], "")}.get(argv[1], "")

    monkeypatch.setattr(windows, "_run", run)
    assert windows.activate_windows({100}) is True
    assert calls[-1] == ["xdotool", "windowactivate", "12"]
