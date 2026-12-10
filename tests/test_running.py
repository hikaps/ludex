from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import pytest

from ludex.accounts import add_account
from ludex.library import import_account, list_games
from ludex.paths import state_paths
from ludex.plugins import OwnedGame, Provider, SourceError
from ludex import running as running_mod
from ludex.errors import LudexError
from ludex.running import game_pids, running_games, stop_running_game
from ludex.sources import heroic, steam
from ludex.storage import connect


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("LUDEX_HOME", str(tmp_path / "home"))
    paths = state_paths()
    return paths, connect(paths.database)


def _titles(conn, ids):
    return {g["title"] for g in list_games(conn) if g["id"] in ids}


def test_a_game_runs_when_a_copy_does_and_a_broken_client_is_skipped(world):
    paths, conn = world
    import_account(conn, "a", [OwnedGame("store", "1", "Up"), OwnedGame("store", "2", "Down")], store="store")
    import_account(conn, "b", [OwnedGame("bad", "9", "Unknown")], store="bad")
    store = Provider("store", "s", (), lambda c: None, running=lambda c: ["1", "7"])
    bad = Provider("bad", "b", (), lambda c: None, running=lambda c: (_ for _ in ()).throw(SourceError("x", "no")))
    quiet = Provider("quiet", "q", (), lambda c: None)
    for source in ("store", "bad", "quiet"):
        add_account(paths, "main", source, {})
    assert _titles(conn, running_games(paths, {"store": store, "bad": bad, "quiet": quiet}, conn)) == {"Up"}


def test_steam_names_the_apps_under_reaper(monkeypatch):
    monkeypatch.setattr(steam, "processes", lambda: [
        (11, ["/home/u/.steam/ubuntu12_32/reaper", "SteamLaunch", "AppId=1245620", "--", "/proton", "run", "eldenring.exe"]),
        (12, ["/usr/bin/firefox", "AppId=999"]),  # not a Steam launch
        (13, ["/usr/bin/steam"]),
    ])
    assert steam.running({}) == {"1245620"}
    assert steam.running_pids({}) == {"1245620": [11]}


def test_heroic_names_games_whose_program_is_running(tmp_path, monkeypatch):
    games = [
        {"app_name": "bg3", "title": "BG3", "runner": "sideload", "is_installed": True, "folder_name": "/mnt/g/bg3/bin", "install": {"executable": "/mnt/g/bg3/bin/bg3.exe"}},
        {"app_name": "gow", "title": "GoW", "runner": "sideload", "is_installed": True, "folder_name": "/mnt/g/gow", "install": {"executable": "/mnt/g/gow/gow.exe"}},
        {"app_name": "nat", "title": "Native", "runner": "sideload", "is_installed": True, "folder_name": "/mnt/g/nat", "install": {"executable": "/mnt/g/nat/run.sh"}},
        {"app_name": "off", "title": "Off", "runner": "sideload", "is_installed": False, "folder_name": "/mnt/g/off", "install": {}},
    ]
    (tmp_path / "sideload_apps").mkdir()
    (tmp_path / "sideload_apps" / "library.json").write_text(json.dumps({"games": games}))
    monkeypatch.setattr(heroic, "processes", lambda: [
        (21, ["wine64", "Z:\\mnt\\g\\bg3\\bin\\bg3.exe"]),   # Wine shows a Windows path
        (22, ["/mnt/g/nat/run.sh"]),                          # a native game is its own program
        (23, ["nano", "/mnt/g/gow/notes.txt"]),               # a file in the folder is not the game
        (24, ["bash"]),
    ])
    assert sorted(heroic.running({"heroic_dir": str(tmp_path)})) == ["bg3", "nat"]
    assert heroic.running_pids({"heroic_dir": str(tmp_path)}) == {"bg3": [21], "nat": [22]}


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()[:1] not in ("", "Z")


@pytest.fixture
def stoppable(world, monkeypatch):
    """A store whose client "runs" game ``1`` as whatever pids the test puts in ``pids``."""
    paths, conn = world
    monkeypatch.setattr(running_mod, "TERM_WAIT", 0.6)
    monkeypatch.setattr(running_mod, "KILL_WAIT", 2)
    import_account(conn, "a", [OwnedGame("store", "1", "Up"), OwnedGame("store", "2", "Other")], store="store")
    add_account(paths, "main", "store", {})
    pids: dict[str, list[int]] = {}
    provider = Provider("store", "s", (), lambda c: None, running=lambda c: list(pids), running_pids=lambda c: pids)
    spawned: list[subprocess.Popen] = []

    def spawn(code):
        proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        proc.first = proc.stdout.readline().strip()  # "ready", or what the game printed first
        spawned.append(proc)
        return proc

    yield paths, conn, {"store": provider}, pids, spawn
    for proc in spawned:
        proc.kill()
        proc.wait()


_SLEEP = "print('ready', flush=True)\nimport time\ntime.sleep(60)"
_DEAF = "import signal\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n" + _SLEEP


def test_stopping_a_client_owned_game_ends_the_named_processes_and_those_below_them(stoppable):
    paths, conn, providers, pids, spawn = stoppable
    parent = spawn("import subprocess, sys\nchild = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\nprint(child.pid, flush=True)\nimport time\ntime.sleep(60)")
    child = int(parent.first)
    other = spawn(_SLEEP)
    pids.update({"1": [parent.pid], "2": [other.pid]})
    assert parent.pid in stop_running_game(paths, providers, conn, 1)
    parent.wait(timeout=5)
    assert not _alive(child) and _alive(other.pid)  # the game's own tree, not the other game


def test_a_game_that_ignores_sigterm_is_killed(stoppable):
    paths, conn, providers, pids, spawn = stoppable
    game = spawn(_DEAF)
    pids["1"] = [game.pid]
    stop_running_game(paths, providers, conn, 1)
    assert game.wait(timeout=5) == -9


def test_a_pid_that_became_another_process_is_not_signalled(stoppable, monkeypatch):
    paths, conn, providers, pids, spawn = stoppable
    game = spawn(_SLEEP)
    pids["1"] = [game.pid]
    reads = iter(["start A"])
    monkeypatch.setattr(running_mod, "_token", lambda pid: next(reads, "start B"))  # the pid's start time changed after it was read
    stop_running_game(paths, providers, conn, 1)
    assert _alive(game.pid)


def test_stopping_a_game_nothing_names_is_not_running(stoppable):
    paths, conn, providers, pids, spawn = stoppable
    other = spawn(_SLEEP)
    pids["2"] = [other.pid]  # another game
    with pytest.raises(LudexError) as info:
        stop_running_game(paths, providers, conn, 1)
    assert info.value.code == "not_running" and _alive(other.pid)
    pids["1"] = [os.getpid(), 1, True]  # never ludex itself, init or a bool
    with pytest.raises(LudexError) as info:
        stop_running_game(paths, providers, conn, 1)
    assert info.value.code == "not_running"


def test_a_provider_that_fails_or_cannot_name_pids_stops_nothing(stoppable):
    paths, conn, _, _, _ = stoppable
    broken = Provider("store", "s", (), lambda c: None, running_pids=lambda c: (_ for _ in ()).throw(SourceError("x", "no")))
    plain = Provider("store", "s", (), lambda c: None, running=lambda c: ["1"])
    for provider in (broken, plain):
        with pytest.raises(LudexError) as info:
            stop_running_game(paths, {"store": provider}, conn, 1)
        assert info.value.code == "not_running"


def test_game_pids_are_the_named_processes_and_those_below_them_and_nothing_for_other_games(stoppable):
    paths, conn, providers, pids, spawn = stoppable
    parent = spawn("import subprocess, sys\nchild = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\nprint(child.pid, flush=True)\nimport time\ntime.sleep(60)")
    pids["1"] = [parent.pid]
    assert game_pids(paths, providers, conn, 1) == {parent.pid, int(parent.first)}
    assert game_pids(paths, providers, conn, 2) == set()
    assert game_pids(paths, providers, conn, 99) == set()  # not a game of the library
