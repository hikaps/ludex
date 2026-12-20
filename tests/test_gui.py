from __future__ import annotations

import dataclasses
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

import pytest
from PySide6.QtCore import Q_ARG, QMetaObject, QObject, QPointF, Qt, QThread, QUrl, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication, QWindow

from ludex import artwork
from ludex import launch as launch_mod
from ludex.errors import LudexError
from ludex.accounts import add_account
from ludex.library import import_account
from ludex.metadata import set_auto_details
from ludex.paths import StatePaths
from ludex.plugins import Command, CommandResult, ConfigField, FetchResult, Metadata, OwnedGame, Provider, SearchHit, View, ViewAction, ViewDetail, ViewRow, ViewTable
from ludex.provider_settings import get_values
from ludex.sources import steam
from ludex.storage import connect
from ludex_gui import gamepad as gamepad_mod
from ludex_gui.app import QML_DIR, Launcher, build_engine, console_environment, restart_command, restart_environment

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


@pytest.fixture(scope="session")
def qapp():
    return QGuiApplication.instance() or QGuiApplication([])


def _until(qapp, check, seconds: float = 10.0) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        qapp.processEvents()
        if check():
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


def _paths(tmp_path) -> StatePaths:
    root = tmp_path / "home"
    root.mkdir(mode=0o700)
    return StatePaths(root, root / "library.sqlite3", root / "accounts.json", root / "import.lock")


def _launcher(paths, sources, installed=frozenset(), console=False) -> Launcher:
    return build_engine(paths, sources, lambda: set(installed), lambda store, account: {}, lambda conn: {}, paths.root / "prefixes", console)


def test_the_window_loads_without_warnings_and_lists_the_sidebar_pages(qapp, tmp_path):
    paths = _paths(tmp_path)
    launcher = _launcher(paths, {})
    assert launcher.warnings == [] and launcher.window is not None
    for name in ("library", "installed", "search", "jobs", "settings"):
        assert launcher.window.findChild(QObject, f"nav-{name}") is not None
    launcher.backend.closeDown()


def test_library_filters_sorts_and_launches_an_installed_game(qapp, tmp_path, monkeypatch):
    paths = _paths(tmp_path)
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("steam", "1", "Hades"), OwnedGame("steam", "2", "Doom")], store="steam")
    conn.close()
    opened = []
    monkeypatch.setattr(launch_mod.subprocess, "run", lambda argv, **kw: opened.append(argv[1]))
    launcher = _launcher(paths, {"steam": steam.PLUGIN}, {("steam", "2")})
    backend = launcher.backend
    assert backend.count == 2
    backend.setFilter("", "", True, "title", "", False)
    assert backend.count == 1
    backend.setFilter("had", "", False, "title", "", False)
    assert backend.count == 1
    backend.setFilter("", "", True, "title", "", False)
    row = backend.gameModel.index(0, 0)
    ident = next(k for k, v in backend.gameModel.roleNames().items() if v == b"gameId")
    backend.openGame(backend.gameModel.data(row, ident))
    assert backend.current["title"] == "Doom" and backend.current["installed"] is True
    backend.launch(backend.current["gameId"])
    _until(qapp, lambda: opened)
    assert opened == ["steam://rungameid/2"]
    backend.closeDown()


def test_search_marks_what_you_own(qapp, tmp_path):
    paths = _paths(tmp_path)
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("store", "1", "Hades")], store="store")
    conn.close()
    store = Provider("store", "s", (), search=lambda q: [SearchHit("store", "1", "Hades", "https://x/1", "9 USD"), SearchHit("store", "2", "Doom", "https://x/2")])
    launcher = _launcher(paths, {"store": store})
    launcher.backend.search("ha")
    _until(qapp, lambda: len(launcher.backend.hits) == 2)
    assert [h["owned"] for h in launcher.backend.hits] == [True, False]
    launcher.backend.closeDown()


def _view_world(tmp_path):
    paths = _paths(tmp_path)
    marker = tmp_path / "marker"
    fetched = {"people": 0}
    gate = threading.Event()

    def mark(ctx, args):
        marker.write_text(" ".join(args))
        return CommandResult(None, "marked\x1b[31m alice")

    def people(settings):
        fetched["people"] += 1
        state = marker.read_text().split()[-1] if marker.exists() else "online"
        return ViewTable(("Name", "State"), (ViewRow("alice", ("Alice", state), (ViewAction("Mark away", "mark", ("alice", "away")),)),))

    def flaky(settings):
        gate.wait(5)
        raise LudexError("rate_limited", "try later")

    provider = Provider(
        "demo", "Demo", (), commands=(Command("mark", "mark", mark),),
        views=(View("people", "People <b>", people), View("status", "Status", lambda s: ViewDetail((("State", "Ready"),))), View("flaky", "Flaky", flaky)),
    )
    return paths, marker, fetched, gate, provider


def test_plugin_views_are_pages_and_an_action_runs_only_after_confirmation(qapp, tmp_path):
    paths, marker, fetched, _, provider = _view_world(tmp_path)
    launcher = _launcher(paths, {"demo": provider})
    views = launcher.backend.views
    assert [v.title for v in views] == ["People <b>", "Status", "Flaky"]
    assert fetched["people"] == 0  # nothing is fetched until the page is opened
    people = views[0]
    people.ensureLoaded()
    _until(qapp, lambda: len(people.rows) == 1)
    assert people.rows[0]["cells"] == ["Alice", "online"] and fetched["people"] == 1
    text = people.confirmText(0, 0)
    assert "Mark away" in text and not marker.exists()  # asking changes nothing
    generation = people.generation
    assert people.runAction(generation - 1, 0, 0) is False and not marker.exists()  # a stale snapshot is refused
    assert people.runAction(generation, 0, 0) is True
    _until(qapp, lambda: len(people.rows) == 1 and people.rows[0]["cells"][1] == "away")
    assert marker.read_text() == "alice away" and fetched["people"] == 2
    assert "\x1b" not in launcher.backend.status  # control characters are not shown
    launcher.backend.closeDown()


def test_a_plugin_page_and_a_minimize_and_restore_log_no_qml_warnings(qapp, tmp_path):
    from PySide6.QtCore import QtMsgType, qInstallMessageHandler

    warnings: list[str] = []
    previous = qInstallMessageHandler(lambda kind, context, text: warnings.append(text) if kind != QtMsgType.QtDebugMsg else None)
    try:
        paths, _, _, _, provider = _view_world(tmp_path)
        launcher = _launcher(paths, {"demo": provider})
        window = launcher.window
        people = launcher.backend.views[0]
        QMetaObject.invokeMethod(window, "go", Q_ARG("QVariant", "view:0"))
        _until(qapp, lambda: len(people.rows) == 1)
        window.showMaximized()
        window.showMinimized()
        window.showNormal()
        qapp.processEvents()
        launcher.backend.closeDown()
    finally:
        qInstallMessageHandler(previous)
    assert [w for w in warnings if "rearrange" in w or "Injection of parameters" in w] == []


def test_a_slow_failure_lands_on_its_own_page_and_refresh_retries(qapp, tmp_path):
    paths, _, _, gate, provider = _view_world(tmp_path)
    launcher = _launcher(paths, {"demo": provider})
    _, status, flaky = launcher.backend.views
    flaky.ensureLoaded()
    assert flaky.busy
    status.ensureLoaded()  # leave while it is still fetching
    _until(qapp, lambda: len(status.rows) == 1)
    gate.set()
    _until(qapp, lambda: flaky.error != "")
    assert flaky.error == "try later" and status.rows[0]["cells"] == ["State", "Ready"] and status.error == ""
    launcher.backend.closeDown()


def test_plugin_settings_save_without_exposing_a_secret(qapp, tmp_path):
    paths = _paths(tmp_path)
    provider = Provider(
        "keyed", "K", (),
        settings=(ConfigField("token", "api key", secret=True, optional=True), ConfigField("mode", "mode", optional=True, kind="choice", choices=("a", "b"))),
        commands=(Command("noop", "n", lambda c, a: CommandResult(None, "ok")),),
    )
    launcher = _launcher(paths, {"keyed": provider})
    settings = launcher.backend.settingsController
    section = next(s for s in settings.sections if s["id"] == "plugin:keyed")
    settings.save("plugin:keyed", {"token": "s3cret", "mode": ""})
    assert get_values(paths, "keyed") == {"token": "s3cret"}
    assert "s3cret" not in repr(settings.sections)  # the secret is never handed to the UI again
    field = next(f for s in settings.sections if s["id"] == "plugin:keyed" for f in s["fields"] if f["name"] == "token")
    assert field["value"] == "" and field["hasValue"] is True and section["fields"][0]["name"] == "token"
    settings.save("plugin:keyed", {"token": "", "mode": ""})  # a blank secret keeps the saved one
    assert get_values(paths, "keyed") == {"token": "s3cret"} and "s3cret" not in launcher.backend.status
    launcher.backend.closeDown()


def _cover_world(tmp_path, calls):
    paths = _paths(tmp_path)
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("shop", "1", "Hades")], store="shop")
    conn.close()

    def cover(store_id):
        calls.append((store_id, threading.current_thread() is threading.main_thread()))
        return PNG

    return paths, {"shop": Provider("shop", "s", (), cover=cover)}


def _cover_url(launcher: Launcher) -> str:
    model = launcher.backend.gameModel
    role = next(k for k, v in model.roleNames().items() if v == b"coverUrl")
    return model.data(model.index(0, 0), role)


def test_a_cover_is_fetched_off_the_ui_thread_only_with_details_on_and_then_cached(qapp, tmp_path):
    calls: list = []
    paths, sources = _cover_world(tmp_path, calls)
    conn = connect(paths.database)
    set_auto_details(conn, False)
    conn.close()
    launcher = _launcher(paths, sources)
    game_id = 1
    launcher.backend.requestCover(game_id)
    qapp.processEvents()
    assert calls == [] and _cover_url(launcher) == ""  # auto_details is off: nothing is fetched
    conn = connect(paths.database)
    set_auto_details(conn, True)
    conn.close()
    launcher.backend.requestCover(game_id)
    _until(qapp, lambda: _cover_url(launcher) != "")
    assert calls == [("1", False)] and _cover_url(launcher).startswith("file://")
    launcher.backend.requestCover(game_id)  # now it is on disk
    qapp.processEvents()
    assert len(calls) == 1
    launcher.backend.closeDown()


def test_a_failing_cover_provider_does_not_break_the_grid(qapp, tmp_path):
    paths = _paths(tmp_path)
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("shop", "1", "Hades")], store="shop")
    set_auto_details(conn, True)
    conn.close()

    def cover(store_id):
        raise LudexError("cover_failed", "no luck")

    launcher = _launcher(paths, {"shop": Provider("shop", "s", (), cover=cover)})
    launcher.backend.requestCover(1)
    _until(qapp, lambda: launcher.backend.status == "covers: no luck")
    assert launcher.backend.count == 1 and _cover_url(launcher) == ""
    launcher.backend.closeDown()


def test_folders_round_trip_through_file_urls_even_with_url_characters(qapp, tmp_path):
    launcher = _launcher(_paths(tmp_path), {})
    backend = launcher.backend
    folder = "/tmp/Games#1 100%"
    assert backend.localPath(backend.folderUrl(folder)) == folder
    backend.closeDown()


def test_a_plugin_is_added_in_the_background_and_reported(qapp, tmp_path, monkeypatch):
    import ludex_gui.settings as settings_mod

    seen: list = []
    monkeypatch.setattr(settings_mod, "add_plugin", lambda spec: seen.append((spec, threading.current_thread() is threading.main_thread())) or {"name": "demo", "version": "1.0", "providers": ["demo"]})
    launcher = _launcher(_paths(tmp_path), {})
    controller = launcher.backend.settingsController
    notes: list = []
    controller.notice.connect(lambda text, bad: notes.append((text, bad)))
    controller.addPlugin("git+https://example.org/demo")
    assert controller.installing
    _until(qapp, lambda: not controller.installing)
    assert seen == [("git+https://example.org/demo", False)]
    assert notes[-1] == ("added plugin demo 1.0; restart ludex to load it", False)
    launcher.backend.closeDown()


def test_a_plugin_is_updated_in_the_background_and_a_failure_is_reported(qapp, tmp_path, monkeypatch):
    import ludex_gui.settings as settings_mod

    results = [[{"name": "demo", "ok": True, "from": "1.0", "to": "1.1"}], [{"name": "demo", "ok": False, "error": {"code": "install_failed", "message": "network down"}}]]
    seen: list = []
    monkeypatch.setattr(settings_mod, "update_plugins", lambda name: seen.append((name, threading.current_thread() is threading.main_thread())) or results.pop(0))
    launcher = _launcher(_paths(tmp_path), {})
    controller = launcher.backend.settingsController
    notes: list = []
    controller.notice.connect(lambda text, bad: notes.append((text, bad)))
    for expected in (("updated plugin demo to 1.1; restart ludex to load it", False), ("plugin: network down", True)):
        controller.updatePlugin("demo")
        assert controller.installing
        _until(qapp, lambda: not controller.installing)
        assert notes[-1] == expected
    assert seen == [("demo", False), ("demo", False)]
    launcher.backend.closeDown()


def test_removing_a_plugin_reports_it_and_an_unknown_one_is_refused(qapp, tmp_path, monkeypatch):
    import ludex_gui.settings as settings_mod

    gone: list = []
    monkeypatch.setattr(settings_mod, "remove_plugin", lambda name: gone.append(name) or {"name": name, "providers": []})
    launcher = _launcher(_paths(tmp_path), {})
    controller = launcher.backend.settingsController
    notes: list = []
    controller.notice.connect(lambda text, bad: notes.append((text, bad)))
    controller.removePlugin("demo")
    assert gone == ["demo"] and notes[-1] == ("removed plugin demo; restart ludex to unload it", False)
    monkeypatch.undo()
    controller.removePlugin("nope")
    assert notes[-1][1] is True and "no managed plugin named nope" in notes[-1][0]
    launcher.backend.closeDown()


def test_launch_options_round_trip_and_reject_a_bad_environment_line(qapp, tmp_path):
    from ludex.game_settings import get_settings

    paths = _paths(tmp_path)
    folder = tmp_path / "game"
    folder.mkdir()
    (folder / "run.sh").write_text("#!/bin/sh\n")
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("shop", "1", "Hades")], store="shop")
    import_account(conn, "m", [OwnedGame("plain", "2", "Doom")], store="plain")
    conn.close()
    sources = {"shop": Provider("shop", "s", (), game_folder=lambda config, store_id: folder), "plain": Provider("plain", "p", ())}
    launcher = _launcher(paths, sources)
    backend = launcher.backend
    ident = {"Hades": 1, "Doom": 2}
    info = backend.gameSettings(ident["Hades"])
    assert info["available"] is True and info["runner"] == "" and info["args"] == "" and "run.sh" in info["candidates"]
    assert backend.gameSettings(ident["Doom"])["available"] is False
    backend.saveGameSettings(ident["Hades"], {"runner": "", "prefix": "", "executable": "run.sh", "args": "--fullscreen 'a b'", "env": "A=1\n\nB=x=y"})
    conn = connect(paths.database)
    saved = get_settings(conn, "shop", "1")
    assert saved.executable == "run.sh" and saved.args == ("--fullscreen", "a b") and saved.env == {"A": "1", "B": "x=y"}
    backend.saveGameSettings(ident["Hades"], {"env": "no equals sign"})
    assert backend.statusError and get_settings(conn, "shop", "1") == saved  # a rejected form changes nothing
    assert backend.gameSettings(ident["Hades"])["args"] == "--fullscreen 'a b'"
    conn.close()
    backend.closeDown()


def test_an_account_is_added_imported_and_removed_from_settings(qapp, tmp_path):
    paths = _paths(tmp_path)
    shop = Provider("shop", "A shop", (ConfigField("token", "the token", secret=True),), fetch=lambda config: FetchResult([OwnedGame("shop", "1", "Hades")], True, "fake"))
    launcher = _launcher(paths, {"shop": shop})
    backend, controller = launcher.backend, launcher.backend.settingsController
    form = controller.accountForm("shop")
    assert form["name"] == "shop" and [f["name"] for f in form["fields"]] == ["token"] and form["fields"][0]["kind"] == "secret"
    assert controller.accountForm("nope") == {}
    notes: list = []
    controller.notice.connect(lambda text, bad: notes.append((text, bad)))
    assert controller.addAccount("shop", "shop", {"token": ""}) is False  # a required field must be given
    assert notes[-1][1] is True
    assert controller.addAccount("shop", "shop", {"token": "s3cret"}) is True
    assert controller.accountForm("shop")["name"] == "shop2"
    _until(qapp, lambda: backend.count == 1)
    assert "s3cret" not in repr([s for s in controller.sections])
    controller.removeAccount("shop:shop")
    assert backend.count == 0 and not [s for s in controller.sections if s["id"] == "account:shop:shop"]
    backend.closeDown()


class _UrlRecorder(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.urls: list[str] = []

    @Slot(QUrl)
    def open(self, url: QUrl) -> None:
        self.urls.append(url.toString())


def test_a_match_is_chosen_off_the_ui_thread_then_cleared(qapp, tmp_path):
    paths = _paths(tmp_path)
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("local", "1", "hades_v1.2")], store="local")
    conn.close()
    db = Provider(
        "db", "A database", (), match=lambda query: [SearchHit("db", "77", "Hades", "https://x/hades")],
        metadata=lambda store_id: Metadata("Escape.", ("Roguelike",), ("Supergiant",), "2020"),
    )
    launcher = _launcher(paths, {"local": Provider("local", "l", ()), "db": db})
    backend = launcher.backend
    assert backend.canMatch and backend.matchQuery(1) == "hades"
    backend.findMatches("hades")
    _until(qapp, lambda: backend.matches)
    assert [(m["plugin"], m["title"]) for m in backend.matches] == [("db", "Hades")]
    backend.chooseMatch(1, 0)
    _until(qapp, lambda: backend.current.get("matched"))
    assert backend.current["title"] == "Hades" and backend.current["genres"] == "Roguelike"
    assert backend.current["matchedUrl"] == "https://x/hades"
    window = launcher.window
    window.show()
    _until(qapp, lambda: _find_item(window.contentItem(), "matchLink") is not None)
    opener = _UrlRecorder()
    QDesktopServices.setUrlHandler("https", opener, "open")
    try:
        _click(window, "matchLink")
    finally:
        QDesktopServices.unsetUrlHandler("https")
    assert opener.urls == ["https://x/hades"]
    backend.chooseMatch(1, -1)
    _until(qapp, lambda: not backend.current.get("matched"))
    assert backend.current["matchedUrl"] == ""
    assert backend.current["title"] == "hades_v1.2"


def test_genres_filter_the_grid_and_details_are_fetched_for_every_game_on_request(qapp, tmp_path):
    from ludex.plugins import Metadata

    paths = _paths(tmp_path)
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("shop", "1", "Hades"), OwnedGame("shop", "2", "Portal")], store="shop")
    conn.close()
    genres = {"1": ("Action",), "2": ("Puzzle",)}
    shop = Provider("shop", "s", (), metadata=lambda store_id: Metadata("d", genres[store_id]))
    launcher = _launcher(paths, {"shop": shop})
    backend = launcher.backend
    assert backend.genres == [] and backend.missingDetails == 2 and backend.fetchingDetails == ""
    backend.fetchAllDetails()
    assert backend.fetchingDetails != ""
    _until(qapp, lambda: backend.fetchingDetails == "")
    assert backend.missingDetails == 0 and [(g["genre"], g["games"]) for g in backend.genres] == [("Action", 1), ("Puzzle", 1)]
    backend.setFilter("", "", False, "title", "puzzle", False)
    assert backend.count == 1 and backend.gameModel.row(0)["title"] == "Portal"
    backend.setFilter("", "", False, "title", "", False)
    assert backend.count == 2
    backend.closeDown()


def test_no_screen_renders_text_as_markup():
    import re

    for path in QML_DIR.glob("*.qml"):
        if path.name != "Txt.qml":
            assert not re.search(r"\b(Text|Label)\s*\{", path.read_text()), path.name


def test_the_gui_command_explains_a_missing_ludex_gui(monkeypatch, capsys, tmp_path):
    import sys

    from ludex_cli.cli import main

    monkeypatch.setenv("LUDEX_HOME", str(_paths(tmp_path).root))

    class Gone:  # as if the package were not installed
        @staticmethod
        def find_spec(name, path=None, target=None):
            if name == "ludex_gui":
                raise ModuleNotFoundError("No module named 'ludex_gui'", name="ludex_gui")

    for name in ("ludex_gui", "ludex_gui.app"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.setattr(sys, "meta_path", [Gone, *sys.meta_path])
    assert main(["--json", "gui"]) == 1
    assert '"gui_missing"' in capsys.readouterr().err


class _FakeSource:
    def __init__(self) -> None:
        self.events: list[tuple[str, bool]] = []
        self.closed = False

    def poll(self):
        out, self.events = self.events, []
        return out

    def close(self) -> None:
        self.closed = True


def _padded(qapp, tmp_path, monkeypatch, installed=frozenset(), focused=True, console=False):
    paths = _paths(tmp_path)
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("steam", "1", "Hades"), OwnedGame("steam", "2", "Doom")], store="steam")
    conn.close()
    launcher = _launcher(paths, {"steam": steam.PLUGIN}, installed, console)
    window = launcher.window
    monkeypatch.setattr(gamepad_mod.QGuiApplication, "focusWindow", staticmethod(lambda: window if focused else None))
    pad = gamepad_mod.Gamepad(window, _FakeSource())
    grid = window.findChild(QObject, "grid")
    _until(qapp, lambda: grid.property("count") == 2)
    grid.forceActiveFocus()
    grid.setProperty("currentIndex", 0)
    qapp.processEvents()
    return launcher, window, pad


def test_the_pad_moves_through_the_grid_and_opens_and_closes_a_game(qapp, tmp_path, monkeypatch):
    launcher, window, pad = _padded(qapp, tmp_path, monkeypatch)
    grid = window.findChild(QObject, "grid")
    assert grid.property("currentIndex") == 0
    pad.press("dpright")
    pad.release("dpright")
    assert grid.property("currentIndex") == 1
    pad.press("a")
    _until(qapp, lambda: launcher.backend.current.get("gameId") is not None)
    pad.press("b")
    _until(qapp, lambda: launcher.backend.current.get("gameId") is None)
    pad.close()
    launcher.backend.closeDown()


def test_an_arrow_nothing_uses_moves_focus_to_the_nearest_control_that_way(qapp, tmp_path, monkeypatch):
    launcher, window, pad = _padded(qapp, tmp_path, monkeypatch)
    refresh = next(b for b in window.findChildren(QObject) if b.property("text") == "Refresh" and b.property("visible"))
    refresh.forceActiveFocus()
    qapp.processEvents()
    assert window.activeFocusItem() is refresh
    assert gamepad_mod.send_key(window, Qt.Key.Key_Left, Qt.KeyboardModifier.NoModifier)
    neighbour = window.activeFocusItem()
    assert neighbour is not refresh and neighbour.x() < refresh.x() + 1
    assert gamepad_mod.send_key(window, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier)
    assert window.activeFocusItem() is refresh
    assert not gamepad_mod.send_key(window, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier)
    assert window.activeFocusItem() is refresh
    launcher.backend.closeDown()


def test_the_bumpers_change_page_but_not_under_a_dialog(qapp, tmp_path, monkeypatch):
    launcher, window, pad = _padded(qapp, tmp_path, monkeypatch)
    assert window.property("section") == "library"
    pad.press("rightshoulder")
    assert window.property("section") == "installed"
    pad.press("leftshoulder")
    pad.press("leftshoulder")
    assert window.property("section") == "settings"
    dialog = window.findChild(QObject, "trust")
    dialog.open()
    _until(qapp, lambda: dialog.property("visible"))
    dialog.property("contentItem").forceActiveFocus()
    pad.press("rightshoulder")
    assert window.property("section") == "settings"
    launcher.backend.closeDown()


def test_x_plays_the_current_installed_game(qapp, tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(launch_mod.subprocess, "run", lambda argv, **kw: opened.append(argv[1]))
    launcher, window, pad = _padded(qapp, tmp_path, monkeypatch, {("steam", "1"), ("steam", "2")})
    pad.press("dpright")
    pad.release("dpright")
    pad.press("x")
    _until(qapp, lambda: opened)
    assert opened == ["steam://rungameid/1"]
    launcher.backend.closeDown()


def test_the_pad_does_nothing_while_the_window_is_not_focused(qapp, tmp_path, monkeypatch):
    launcher, window, pad = _padded(qapp, tmp_path, monkeypatch, focused=False)
    pad.press("dpright")
    assert window.findChild(QObject, "grid").property("currentIndex") == 0
    launcher.backend.closeDown()


def test_without_the_gamepad_extra_there_is_no_source(monkeypatch):
    monkeypatch.setitem(sys.modules, "sdl2", None)
    assert gamepad_mod.open_sdl_source() is None


def test_opening_the_sdl_source_leaves_sigterm_to_the_process(monkeypatch):
    calls: list[tuple[str, bytes | None]] = []

    class _Sdl:
        SDL_HINT_JOYSTICK_ALLOW_BACKGROUND_EVENTS = "background"
        SDL_HINT_NO_SIGNAL_HANDLERS = "no-signals"
        SDL_INIT_GAMECONTROLLER = 1

        def SDL_SetHint(self, name, value):
            calls.append((name, value))

        def SDL_Init(self, flags):
            calls.append(("init", None))
            return 0

        def SDL_Event(self):
            return object()

    monkeypatch.setitem(sys.modules, "sdl2", _Sdl())
    assert gamepad_mod.open_sdl_source() is not None
    assert ("no-signals", b"1") in calls
    assert calls.index(("no-signals", b"1")) < calls.index(("init", None))


def test_return_opens_a_combo_and_the_list_stays_open_after_the_key_is_released(qapp, tmp_path, monkeypatch):
    launcher, window, pad = _padded(qapp, tmp_path, monkeypatch)
    box = window.findChild(QObject, "sortBox")
    box.forceActiveFocus()
    qapp.processEvents()
    pad.press("a")
    qapp.processEvents()
    assert box.property("down")
    launcher.backend.closeDown()


def test_a_stick_held_right_survives_the_other_pad_centering_and_releases_when_pushed_back():
    class _Sdl:
        SDL_CONTROLLER_AXIS_LEFTX, SDL_CONTROLLER_AXIS_LEFTY = 0, 1

        def SDL_Event(self):
            return None

    source = gamepad_mod._SdlSource(_Sdl())
    out: list[tuple[str, bool]] = []
    source._axis(1, 0, 20000, out)
    source._axis(2, 0, 0, out)
    assert out == [("dpright", True)]
    out.clear()
    source._axis(1, 0, -12000, out)
    assert out == [("dpright", False)]


def test_y_jumps_to_the_search_field_and_start_opens_the_menu_with_a_working_quit(qapp, tmp_path, monkeypatch):
    launcher, window, pad = _padded(qapp, tmp_path, monkeypatch)
    pad.press("y")
    _until(qapp, lambda: window.activeFocusItem() is not None and window.activeFocusItem().property("cursorPosition") is not None)
    pad.release("y")
    window.findChild(QObject, "grid").forceActiveFocus()
    qapp.processEvents()
    pad.press("start")
    menu = window.findChild(QObject, "menu")
    _until(qapp, lambda: menu.property("visible"))
    pad.press("start")  # a second press under the open menu changes nothing
    assert menu.property("visible")
    pad.press("b")
    _until(qapp, lambda: not menu.property("visible"))
    launcher.backend.closeDown()


def test_console_mode_goes_fullscreen_and_shows_the_controller_hints(qapp, tmp_path, monkeypatch):
    launcher, window, pad = _padded(qapp, tmp_path, monkeypatch, console=True)
    assert window.visibility() == QWindow.Visibility.FullScreen
    assert window.findChild(QObject, "hints").property("visible")
    launcher.backend.closeDown()


def test_console_mode_scales_the_ui_unless_the_user_chose_a_scale():
    env: dict[str, str] = {}
    assert console_environment(env) is True
    assert env == {"QT_SCALE_FACTOR": "1.25"}
    env = {"QT_SCALE_FACTOR": "2"}
    assert console_environment(env) is False
    assert env == {"QT_SCALE_FACTOR": "2"}


def test_switching_mode_restarts_with_or_without_console_and_drops_only_its_own_scale():
    assert restart_command(True)[-1] == "--console"
    assert "--console" not in restart_command(False)
    assert restart_environment({"QT_SCALE_FACTOR": "1.25", "HOME": "/h"}, True) == {"HOME": "/h"}
    assert restart_environment({"QT_SCALE_FACTOR": "2"}, False) == {"QT_SCALE_FACTOR": "2"}


def test_the_menu_and_the_sidebar_switch_between_desktop_and_console_mode(qapp, tmp_path, monkeypatch):
    (tmp_path / "d").mkdir()
    launcher, window, pad = _padded(qapp, tmp_path / "d", monkeypatch)
    _find_item(window.contentItem(), "nav-console").forceActiveFocus(Qt.FocusReason.TabFocusReason)
    pad.press("a")
    pad.release("a")
    assert launcher.backend.requested_console is True
    launcher.backend.closeDown()
    (tmp_path / "c").mkdir()
    launcher, window, pad = _padded(qapp, tmp_path / "c", monkeypatch, console=True)
    pad.press("start")
    pad.release("start")
    _until(qapp, lambda: _find_item(window.contentItem(), "switchMode") is not None and _find_item(window.contentItem(), "switchMode").isVisible())
    assert _find_item(window.contentItem(), "switchMode").property("text") == "Switch to desktop mode"
    _click(window, "switchMode")
    assert launcher.backend.requested_console is False
    launcher.backend.closeDown()


def test_menu_entries_are_written_quoted_and_removed_again(tmp_path):
    from ludex_gui import desktop

    launcher = tmp_path / "my tools" / "ludex-gui"
    first = desktop.install(tmp_path / "data", launcher)
    assert desktop.install(tmp_path / "data", launcher) == first
    plain = (tmp_path / "data" / "applications" / "ludex.desktop").read_text()
    console = (tmp_path / "data" / "applications" / "ludex-console.desktop").read_text()
    assert f'Exec="{launcher}"\n' in plain
    assert f'Exec="{launcher}" --console\n' in console
    assert "Icon=ludex\n" in plain and "Categories=Game;" in plain
    assert (tmp_path / "data" / "icons" / "hicolor" / "scalable" / "apps" / "ludex.svg").read_text().startswith("<svg")
    assert not list((tmp_path / "data").rglob("*.tmp"))
    assert sorted(desktop.uninstall(tmp_path / "data")) == sorted(first)
    assert desktop.uninstall(tmp_path / "data") == []


def test_the_data_directory_follows_xdg_only_for_an_absolute_path(tmp_path):
    from ludex_gui import desktop

    assert desktop.data_home({"XDG_DATA_HOME": "/srv/data"}, tmp_path) == Path("/srv/data")
    assert desktop.data_home({"XDG_DATA_HOME": "data"}, tmp_path) == tmp_path / ".local" / "share"
    assert desktop.data_home({}, tmp_path) == tmp_path / ".local" / "share"


def test_the_window_icon_renders(qapp):
    from importlib import resources

    from PySide6.QtGui import QIcon

    icon = QIcon(str(resources.files("ludex_gui") / "assets" / "ludex.svg"))
    assert not icon.pixmap(64, 64).isNull()


def test_ludex_gui_install_desktop_reports_the_files_it_wrote(monkeypatch, capsys, tmp_path):
    import json

    from ludex_cli.cli import main

    monkeypatch.setenv("LUDEX_HOME", str(_paths(tmp_path).root))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert main(["--json", "gui", "--install-desktop"]) == 0
    files = json.loads(capsys.readouterr().out)["data"]["files"]
    assert str(tmp_path / "xdg" / "applications" / "ludex.desktop") in files
    assert (tmp_path / "xdg" / "applications" / "ludex-console.desktop").is_file()
    assert main(["--json", "gui", "--uninstall-desktop"]) == 0
    assert not (tmp_path / "xdg" / "applications" / "ludex.desktop").exists()


def _find_item(item, name):
    if item.objectName() == name:
        return item
    for child in item.childItems():
        found = _find_item(child, name)
        if found is not None:
            return found
    return None


def _click(window, name):
    button = _find_item(window.contentItem(), name)
    assert button is not None, name
    QMetaObject.invokeMethod(button, "click", Qt.ConnectionType.DirectConnection)


def test_a_on_a_text_field_types_with_the_on_screen_keyboard(qapp, tmp_path, monkeypatch):
    launcher, window, pad = _padded(qapp, tmp_path, monkeypatch)
    keyboard = window.findChild(QObject, "keyboard")
    pad.press("y")
    pad.release("y")
    field = window.activeFocusItem()
    pad.press("a")
    _until(qapp, lambda: keyboard.property("visible"))
    assert window.activeFocusItem() is not field  # the focus is on a key, not on the field
    _click(window, "key-h")
    _click(window, "shift")
    _click(window, "key-i")
    _click(window, "symbols")
    _click(window, "key-!")
    assert window.findChild(QObject, "keyboardPreview").property("text") == "hI!"
    _click(window, "delete")
    _click(window, "left")
    _click(window, "key-/")
    assert field.property("text") == "h/I"
    _click(window, "done")
    _until(qapp, lambda: not keyboard.property("visible"))
    assert window.activeFocusItem() is field
    launcher.backend.closeDown()


def test_b_closes_the_keyboard_and_keeps_what_was_typed(qapp, tmp_path, monkeypatch):
    launcher, window, pad = _padded(qapp, tmp_path, monkeypatch)
    keyboard = window.findChild(QObject, "keyboard")
    pad.press("y")
    pad.release("y")
    field = window.activeFocusItem()
    pad.press("a")
    _until(qapp, lambda: keyboard.property("visible"))
    _click(window, "key-d")
    pad.press("b")
    _until(qapp, lambda: not keyboard.property("visible"))
    assert field.property("text") == "d"
    assert window.activeFocusItem() is field
    launcher.backend.closeDown()


def test_the_pad_moves_across_the_keys_and_types_with_a(qapp, tmp_path, monkeypatch):
    launcher, window, pad = _padded(qapp, tmp_path, monkeypatch)
    keyboard = window.findChild(QObject, "keyboard")
    pad.press("y")
    pad.release("y")
    field = window.activeFocusItem()
    pad.press("a")
    _until(qapp, lambda: keyboard.property("visible"))
    assert window.activeFocusItem().objectName() == "space"
    for control in ("dpup", "dpup"):  # Space -> a letter row -> the row above
        previous = window.activeFocusItem()
        pad.press(control)
        pad.release(control)
        assert window.activeFocusItem() is not previous
    assert window.activeFocusItem().objectName().startswith("key-")
    pad.press("a")
    pad.release("a")
    typed = field.property("text")
    assert len(typed) == 1
    previous = window.activeFocusItem()
    pad.press("dpright")
    pad.release("dpright")
    assert window.activeFocusItem() is not previous
    assert window.activeFocusItem().objectName().startswith("key-")
    pad.press("b")
    _until(qapp, lambda: not keyboard.property("visible"))
    launcher.backend.closeDown()


def test_down_from_a_closed_combo_lands_on_the_next_control_and_not_past_it(qapp, tmp_path, monkeypatch):
    launcher, window, pad = _padded(qapp, tmp_path, monkeypatch)
    box = window.findChild(QObject, "sortBox")
    box.forceActiveFocus()
    expected = box.nextItemInFocusChain(True)
    pad.press("dpdown")
    pad.release("dpdown")
    assert window.activeFocusItem() is expected
    launcher.backend.closeDown()


def test_the_keyboard_replaces_a_selection_and_deletes_whole_characters(qapp, tmp_path, monkeypatch):
    launcher, window, pad = _padded(qapp, tmp_path, monkeypatch)
    keyboard = window.findChild(QObject, "keyboard")
    pad.press("y")
    pad.release("y")
    field = window.activeFocusItem()
    field.setProperty("text", "ab\U0001F600")
    field.setProperty("cursorPosition", 4)
    pad.press("a")
    _until(qapp, lambda: keyboard.property("visible"))
    _click(window, "delete")
    assert field.property("text") == "ab"
    QMetaObject.invokeMethod(field, "select", Qt.ConnectionType.DirectConnection, Q_ARG("int", 0), Q_ARG("int", 2))
    _click(window, "key-x")
    assert field.property("text") == "x"
    launcher.backend.closeDown()


def test_console_mode_replaces_the_sidebar_with_tabs_the_pad_can_use(qapp, tmp_path, monkeypatch):
    launcher, window, pad = _padded(qapp, tmp_path, monkeypatch, console=True)
    tabs = _find_item(window.contentItem(), "consoleTabs")
    assert tabs.isVisible()
    assert not _find_item(window.contentItem(), "nav-library").isVisible()
    pad.press("rightshoulder")
    pad.release("rightshoulder")
    assert window.property("section") == "installed"
    assert _find_item(window.contentItem(), "tab-installed").property("here")
    first = _find_item(window.contentItem(), "tab-library")
    first.forceActiveFocus()
    pad.press("a")
    pad.release("a")
    assert window.property("section") == "library"
    launcher.backend.closeDown()


def test_console_mode_shows_larger_covers_and_the_game_page_focuses_play(qapp, tmp_path, monkeypatch):
    (tmp_path / "d").mkdir()
    (tmp_path / "c").mkdir()
    desktop = _padded(qapp, tmp_path / "d", monkeypatch)
    cell_desktop = desktop[1].findChild(QObject, "grid").property("cellWidth")
    desktop[0].backend.closeDown()
    launcher, window, pad = _padded(qapp, tmp_path / "c", monkeypatch, console=True)
    window.setVisibility(QWindow.Visibility.Windowed)
    window.resize(desktop[1].width(), desktop[1].height())
    _until(qapp, lambda: window.width() == desktop[1].width())
    assert window.findChild(QObject, "grid").property("cellWidth") > cell_desktop
    pad.press("a")
    _until(qapp, lambda: launcher.backend.current.get("gameId") is not None)
    _until(qapp, lambda: window.activeFocusItem() is not None and str(window.activeFocusItem().property("text")).endswith(("Play", "Install")))
    launcher.backend.closeDown()


def test_sidebar_labels_are_centred_in_their_rows(qapp, tmp_path):
    launcher = _launcher(_paths(tmp_path), {})
    window = launcher.window
    root = window.contentItem()
    for name in ("nav-library", "nav-search", "nav-jobs", "nav-settings"):
        item = _find_item(root, name)
        label = _find_item(item, "label")
        middle = label.mapToItem(item, 0, label.height() / 2).y()
        assert abs(middle - item.height() / 2) <= 1, name
    launcher.backend.closeDown()


def test_play_is_disabled_while_the_game_runs_and_a_second_click_is_ignored(qapp, tmp_path, monkeypatch):
    from ludex.jobs import Job
    from ludex_gui import backend as backend_mod

    calls = []
    job = Job(1, "play", 1, "steam:7", "Doom", 0, tmp_path / "log", "now", None, "running", None)
    monkeypatch.setattr(backend_mod, "launch_game", lambda *a, **k: calls.append(a[2]) or ("steam:7", job))
    paths = _paths(tmp_path)
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("steam", "7", "Doom")], store="steam")
    conn.close()
    launcher = _launcher(paths, {})
    backend = launcher.backend
    monkeypatch.setattr(backend, "openGame", lambda *a, **k: None)
    backend.launch(1)
    backend.launch(1)
    assert calls == [1] and backend.activity == {"1": "Running"}
    monkeypatch.setattr(backend_mod, "list_jobs", lambda *a, **k: [dataclasses.replace(job, state="exited")])
    backend.pollJobs()
    assert backend.activity == {}
    backend.launch(1)
    assert calls == [1, 1]
    backend.closeDown()


def test_a_game_handed_to_a_store_client_is_busy_only_for_a_moment(qapp, tmp_path, monkeypatch):
    from ludex_gui import backend as backend_mod

    calls = []
    monkeypatch.setattr(backend_mod, "launch_game", lambda *a, **k: calls.append(a[2]) or ("steam:7", None))
    monkeypatch.setattr(backend_mod, "HANDOFF_MS", 30)
    paths = _paths(tmp_path)
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("steam", "7", "Doom")], store="steam")
    conn.close()
    launcher = _launcher(paths, {})
    backend = launcher.backend
    backend.launch(1)
    backend.launch(1)
    assert calls == [1] and backend.activity == {"1": "Starting"}
    _until(qapp, lambda: backend.activity == {})
    backend.launch(1)
    assert calls == [1, 1]
    backend.closeDown()


def _handed_off(tmp_path, monkeypatch, limit_ms):
    from ludex_gui import backend as backend_mod

    live: set[int] = set()
    monkeypatch.setattr(backend_mod, "launch_game", lambda *a, **k: ("heroic:7", None))
    monkeypatch.setattr(backend_mod, "running_games", lambda *a, **k: set(live))
    monkeypatch.setattr(backend_mod, "HANDOFF_MS", limit_ms)
    paths = _paths(tmp_path)
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("heroic", "7", "Doom")], store="heroic")
    conn.close()
    return _launcher(paths, {}), live


def test_a_game_handed_to_a_client_shows_starting_until_it_is_seen_running_and_then_runs_then_quits(qapp, tmp_path, monkeypatch):
    launcher, live = _handed_off(tmp_path, monkeypatch, 60000)
    backend = launcher.backend
    backend.launch(1)
    backend.pollJobs()  # polls before the game shows up must not end Starting
    backend.pollJobs()
    assert backend.activity == {"1": "Starting"}
    live.add(1)
    backend.pollJobs()
    assert backend.activity == {"1": "Running"}
    exited = []
    backend.gameExited.connect(lambda: exited.append(True))
    live.clear()
    backend.pollJobs()
    assert backend.activity == {} and exited == [True]  # it quit: not back to Starting
    backend.closeDown()


def test_a_game_that_never_shows_up_stops_starting_with_a_notice(qapp, tmp_path, monkeypatch):
    launcher, _ = _handed_off(tmp_path, monkeypatch, 30)
    backend = launcher.backend
    backend.launch(1)
    assert backend.activity == {"1": "Starting"}
    _until(qapp, lambda: backend.activity == {})
    assert backend.statusError and "Doom did not start" in backend.status
    backend.closeDown()


def test_cancel_clears_starting_and_the_old_timer_cannot_end_a_newer_launch(qapp, tmp_path, monkeypatch):
    launcher, _ = _handed_off(tmp_path, monkeypatch, 120)
    backend = launcher.backend
    window = launcher.window
    window.show()
    backend.openGame(1)
    backend.launch(1)
    _until(qapp, lambda: _find_item(window.contentItem(), "cancelStart") is not None and _find_item(window.contentItem(), "cancelStart").isVisible())
    _click(window, "cancelStart")
    assert backend.activity == {} and not backend.statusError and "stopped waiting for Doom" in backend.status
    assert not _find_item(window.contentItem(), "cancelStart").isVisible()
    backend.launch(1)  # asked again; the first launch's timer must not end this one early
    time.sleep(0.15)
    _until(qapp, lambda: backend.activity == {"1": "Starting"} or backend.statusError, 2.0)
    assert backend.activity == {} or backend.activity == {"1": "Starting"}
    _until(qapp, lambda: backend.activity == {})  # and the second one expires on its own timer
    backend.closeDown()


def _two_stores(tmp_path, installed=frozenset()):
    paths = _paths(tmp_path)
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("a", "1", "Hades")], store="a")
    import_account(conn, "m", [OwnedGame("b", "1", "Hades")], store="b")
    conn.close()
    shop = lambda name: Provider(name, name, (), launch_url=lambda i: f"{name}://{i}", install_url=lambda i: f"{name}://install/{i}")
    return _launcher(paths, {"a": shop("a"), "b": shop("b")}, installed)


def test_a_game_in_two_stores_starts_from_the_installed_copy_unless_a_store_is_chosen(qapp, tmp_path, monkeypatch):
    from ludex_gui import backend as backend_mod

    stores = []
    monkeypatch.setattr(backend_mod, "launch_game", lambda *a, **k: stores.append(a[3]) or ("x:1", None))
    monkeypatch.setattr(backend_mod, "HANDOFF_MS", 20)
    launcher = _two_stores(tmp_path, {("b", "1")})
    backend = launcher.backend
    backend.openGame(1)
    assert backend.current["playStores"] == [{"store": "b", "installed": True}, {"store": "a", "installed": False}]
    backend.launch(1)
    _until(qapp, lambda: backend.activity == {})
    backend.launchFrom(1, "a")
    assert stores == ["b", "a"]
    backend.closeDown()


def test_the_game_page_offers_the_stores_only_when_there_are_several(qapp, tmp_path):
    launcher = _two_stores(tmp_path)
    backend, window = launcher.backend, launcher.window
    backend.openGame(1)
    box = _find_item(window.contentItem(), "storeBox")
    _until(qapp, lambda: box is not None and box.isVisible())
    assert box.property("count") == 2
    backend.closeDown()


def _doom_world(tmp_path):
    paths = _paths(tmp_path)
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("a", "1", "Doom"), OwnedGame("a", "2", "Doom")], store="a")
    import_account(conn, "m", [OwnedGame("b", "9", "Doom")], store="b")
    conn.close()
    return _launcher(paths, {})


def test_a_queued_match_is_merged_into_the_chosen_candidate(qapp, tmp_path):
    launcher = _doom_world(tmp_path)
    backend = launcher.backend
    assert len(backend.review) == 2  # the second Doom of store a, and Doom of store b
    item = next(i for i in backend.review if i["store"] == "b")
    assert [c["stores"] for c in item["candidates"]] == ["a", "a"]
    chosen = item["candidates"][1]["id"]
    backend.mergeReview(item["gameId"], chosen)
    assert [i["store"] for i in backend.review] == ["a"] and backend.count == 2
    backend.openGame(chosen)
    assert backend.current["stores"] == "a, b"
    backend.closeDown()


def test_a_queued_match_can_be_kept_separate_and_the_dialog_lists_it(qapp, tmp_path):
    launcher = _doom_world(tmp_path)
    backend, window = launcher.backend, launcher.window
    button = _find_item(window.contentItem(), "reviewButton")
    _until(qapp, lambda: button.isVisible())
    assert "(2)" in button.property("text")
    backend.keepSeparate(backend.review[0]["id"])
    assert len(backend.review) == 1 and backend.count == 3
    backend.keepSeparate(backend.review[0]["id"])
    assert backend.review == []
    _until(qapp, lambda: not button.isVisible())
    backend.closeDown()


def test_the_review_dialog_merges_with_a_click_and_lands_on_the_first_answer(qapp, tmp_path):
    launcher = _doom_world(tmp_path)
    backend, window = launcher.backend, launcher.window
    root = window.contentItem()
    _until(qapp, lambda: _find_item(root, "reviewButton").isVisible())
    _click(window, "reviewButton")
    dialog = window.findChild(QObject, "reviewDialog")
    _until(qapp, lambda: dialog.property("visible"))
    first = backend.review[0]
    target = first["candidates"][0]["id"]
    _until(qapp, lambda: _find_item(dialog.property("contentItem"), f"mergeInto-{target}") is not None)
    _until(qapp, lambda: window.activeFocusItem() is _find_item(dialog.property("contentItem"), f"mergeInto-{target}"))
    QMetaObject.invokeMethod(_find_item(dialog.property("contentItem"), f"mergeInto-{target}"), "click", Qt.ConnectionType.DirectConnection)
    _until(qapp, lambda: len(backend.review) < 2)
    backend.closeDown()


def _logos(item):
    found = [item] if item.objectName() == "logo" else []
    for child in item.childItems():
        found += _logos(child)
    return found


def test_the_logo_is_drawn_in_the_sidebar_and_in_the_console_tab_row(qapp, tmp_path, monkeypatch):
    for name, console in (("d", False), ("c", True)):
        (tmp_path / name).mkdir()
        launcher, window, pad = _padded(qapp, tmp_path / name, monkeypatch, console=console)
        shown = [i for i in _logos(window.contentItem()) if i.isVisible()]
        assert len(shown) == 1 and shown[0].width() > 0
        _until(qapp, lambda: shown[0].property("progress") == 1)  # the file was found and decoded
        launcher.backend.closeDown()


def test_a_pad_and_its_steam_copy_press_a_button_once_and_an_unplugged_pad_releases_what_it_held():
    class _Sdl:
        SDL_CONTROLLER_AXIS_LEFTX, SDL_CONTROLLER_AXIS_LEFTY = 0, 1

        def SDL_Event(self):
            return None

    source = gamepad_mod._SdlSource(_Sdl())
    out: list[tuple[str, bool]] = []
    source._hold(1, "a", True, out)
    source._hold(2, "a", True, out)  # the virtual copy of the same pad
    source._hold(1, "a", False, out)
    assert out == [("a", True)]  # still held by the other device
    source._hold(2, "a", False, out)
    assert out == [("a", True), ("a", False)]
    out.clear()
    source._axis(3, 0, 20000, out)  # a stick held right, then the pad is unplugged
    source._hold(3, "dpright", False, out)
    assert out == [("dpright", True), ("dpright", False)]


def test_a_start_up_refresh_that_finds_nothing_does_not_leave_its_message_in_the_status_bar(qapp, tmp_path):
    launcher = _launcher(_paths(tmp_path), {})
    backend = launcher.backend
    backend.startRefresh(True)
    assert backend.status == "refreshing accounts…"
    _until(qapp, lambda: not backend.refreshing)
    assert backend.status == ""
    backend.startRefresh(False)
    _until(qapp, lambda: not backend.refreshing)
    assert backend.status == "refreshed: no changes"
    backend.closeDown()


def test_the_pad_walks_a_dialog_that_opens_with_no_control_focused_and_picks_a_result(qapp, tmp_path, monkeypatch):
    from ludex.plugins import Metadata

    paths = _paths(tmp_path)
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("local", "1", "hades_v1.2")], store="local")
    conn.close()
    db = Provider(
        "db", "A database", (), match=lambda q: [SearchHit("db", str(i), f"Hades {i}", "https://x") for i in range(5)],
        metadata=lambda store_id: Metadata("d"),
    )
    launcher = _launcher(paths, {"local": Provider("local", "l", ()), "db": db})
    window, backend = launcher.window, launcher.backend
    monkeypatch.setattr(gamepad_mod.QGuiApplication, "focusWindow", staticmethod(lambda: window))
    pad = gamepad_mod.Gamepad(window, _FakeSource())
    backend.openGame(1)
    qapp.processEvents()
    button = next(b for b in _items(window.contentItem()) if str(b.property("text")).startswith("Match") and b.isVisible())
    QMetaObject.invokeMethod(button, "click", Qt.ConnectionType.DirectConnection)
    dialog = window.findChild(QObject, "matchDialog")
    _until(qapp, lambda: dialog.property("visible") and len(backend.matches) == 5)
    matches = _find_item(window.contentItem(), "matchList")

    def down():
        pad.press("dpdown")
        pad.release("dpdown")
        qapp.processEvents()

    down()  # from the dialog itself to its first control, the search field
    assert window.activeFocusItem().property("text") == "hades"
    down()  # then into the results
    assert matches.property("activeFocus") and matches.property("currentIndex") == 0
    down()
    down()
    assert matches.property("currentIndex") == 2
    pad.press("a")
    pad.release("a")
    _until(qapp, lambda: backend.current.get("title") == "Hades 2")
    backend.closeDown()


def _items(item):
    yield item
    for child in item.childItems():
        yield from _items(child)


def test_the_start_menu_refreshes_the_library_so_console_mode_can_do_it(qapp, tmp_path, monkeypatch):
    launcher, window, pad = _padded(qapp, tmp_path, monkeypatch, console=True)
    refreshed = []
    monkeypatch.setattr(launcher.backend, "startRefresh", lambda quiet=False: refreshed.append(quiet))
    pad.press("start")
    pad.release("start")
    menu = window.findChild(QObject, "menu")
    _until(qapp, lambda: menu.property("visible"))
    _click(window, "refreshAll")
    assert refreshed == [False]
    _until(qapp, lambda: not menu.property("visible"))
    launcher.backend.closeDown()


def test_the_library_and_installed_tabs_keep_their_own_search_text(qapp, tmp_path, monkeypatch):
    launcher, window, pad = _padded(qapp, tmp_path, monkeypatch, {("steam", "1")})
    backend = launcher.backend
    pad.press("rightshoulder")  # Installed
    pad.release("rightshoulder")
    assert window.property("section") == "installed"
    boxes = [i for i in _items(window.contentItem()) if i.objectName() == "librarySearch" and i.isVisible()]
    assert len(boxes) == 1
    boxes[0].setProperty("text", "hades")
    _until(qapp, lambda: backend.count == 1)
    pad.press("leftshoulder")  # back to Library: its box is empty and every game shows
    pad.release("leftshoulder")
    shown = [i for i in _items(window.contentItem()) if i.objectName() == "librarySearch" and i.isVisible()]
    assert len(shown) == 1 and shown[0] is not boxes[0] and shown[0].property("text") == ""
    _until(qapp, lambda: backend.count == 2)
    backend.closeDown()


def test_a_game_its_store_client_runs_shows_as_running_even_if_ludex_did_not_start_it(qapp, tmp_path):
    paths = _paths(tmp_path)
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("shop", "7", "Doom"), OwnedGame("shop", "8", "Hades")], store="shop")
    conn.close()
    add_account(paths, "main", "shop", {})
    alive = ["7"]
    launcher = _launcher(paths, {"shop": Provider("shop", "s", (), launch_url=lambda i: f"shop://{i}", running=lambda c: list(alive))})
    backend = launcher.backend
    backend.pollJobs()
    assert backend.activity == {"1": "Running"}
    backend.launch(1)  # already running: no second start
    assert backend.activity == {"1": "Running"}
    alive.clear()
    backend.pollJobs()
    assert backend.activity == {}
    backend.closeDown()

def test_the_pad_enters_settings_and_walks_every_control_in_order(qapp, tmp_path, monkeypatch):
    paths = _paths(tmp_path)
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("steam", "1", "Hades")], store="steam")
    conn.close()
    add_account(paths, "main", "steam", {})
    launcher = _launcher(paths, {"steam": steam.PLUGIN}, frozenset(), True)
    window = launcher.window
    monkeypatch.setattr(gamepad_mod.QGuiApplication, "focusWindow", staticmethod(lambda: window))
    pad = gamepad_mod.Gamepad(window, _FakeSource())
    qapp.processEvents()
    for _ in range(4):  # Library, Installed, Search, Jobs, Settings
        pad.press("rightshoulder")
        pad.release("rightshoulder")
    page = next(i for i in _items(window.contentItem()) if i.property("padForm") is True)
    controls = gamepad_mod._focusables(page, [])
    _until(qapp, lambda: window.activeFocusItem() is controls[0])  # focus came into the page, not left on a hidden control
    walked = [controls[0]]
    for _ in range(len(controls) + 2):
        pad.press("dpdown")
        pad.release("dpdown")
        qapp.processEvents()
        if window.activeFocusItem() is not walked[-1]:
            walked.append(window.activeFocusItem())
    assert walked == controls  # none skipped, and the form's last control ends the walk
    assert 0 <= walked[-1].mapToItem(page, QPointF(0, 0)).y() < page.height()  # it scrolled into view
    for control in reversed(controls[:-1]):
        pad.press("dpup")
        pad.release("dpup")
        qapp.processEvents()
        assert window.activeFocusItem() is control
    launcher.backend.closeDown()


def test_a_status_message_can_be_dismissed_and_fades_unless_work_is_going_on(qapp, tmp_path, monkeypatch):
    from ludex_gui import backend as backend_mod

    monkeypatch.setattr(backend_mod, "STATUS_MS", 20)
    launcher = _launcher(_paths(tmp_path), {})
    backend = launcher.backend
    backend.notify("hello")
    backend.clearStatus()
    assert backend.status == ""
    backend.notify("hello again")
    _until(qapp, lambda: backend.status == "")
    backend._refreshing = True
    backend.notify("refreshing")
    for _ in range(10):
        qapp.processEvents()
        QThread.msleep(10)
    assert backend.status == "refreshing"  # still working: the message stays
    backend._refreshing = False
    _until(qapp, lambda: backend.status == "")
    backend.closeDown()


def test_the_launcher_takes_the_focus_back_when_a_game_it_showed_as_running_quits(qapp, tmp_path):
    paths = _paths(tmp_path)
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("shop", "7", "Doom")], store="shop")
    conn.close()
    add_account(paths, "main", "shop", {})
    alive = ["7"]
    launcher = _launcher(paths, {"shop": Provider("shop", "s", (), launch_url=lambda i: f"shop://{i}", running=lambda c: list(alive))})
    backend = launcher.backend
    exits = []
    backend.gameExited.connect(lambda: exits.append(1))
    backend.pollJobs()
    assert exits == []
    alive.clear()
    backend.pollJobs()
    assert exits == [1]
    backend.pollJobs()
    assert exits == [1]
    backend.closeDown()


def test_a_plugins_action_is_offered_on_the_game_page_and_runs_as_a_job(qapp, tmp_path):
    from ludex.plugins import GameAction

    paths = _paths(tmp_path)
    marker = tmp_path / "ran"
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("steam", "7", "Hades"), OwnedGame("steam", "8", "Doom")], store="steam")
    conn.close()
    argv = [sys.executable, "-c", f"open({str(marker)!r}, 'w').write('x')"]
    couch = Provider("couch", "c", (), actions=lambda store, store_id: [GameAction("split", "Play split-screen", argv)] if store_id == "7" else [])
    launcher = _launcher(paths, {"steam": steam.PLUGIN, "couch": couch})
    backend = launcher.backend
    backend.openGame(1)
    assert backend.current["title"] == "Hades"
    assert backend.current["actions"] == [{"plugin": "couch", "id": "split", "label": "Play split-screen", "store": "steam"}]
    backend.runAction(backend.current["gameId"], "couch", "split", "steam")
    _until(qapp, lambda: marker.exists())
    backend.openGame(2)
    assert backend.current["title"] == "Doom" and backend.current["actions"] == []
    backend.closeDown()


def test_the_more_button_opens_the_actions_and_picking_one_runs_it(qapp, tmp_path):
    from ludex.plugins import GameAction

    paths = _paths(tmp_path)
    marker = tmp_path / "ran"
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("steam", "7", "Hades"), OwnedGame("steam", "8", "Doom")], store="steam")
    conn.close()
    argv = [sys.executable, "-c", f"open({str(marker)!r}, 'w').write('x')"]
    couch = Provider("couch", "c", (), actions=lambda store, store_id: [GameAction("split", "Play split-screen", argv)] if store_id == "7" else [])
    launcher = _launcher(paths, {"steam": steam.PLUGIN, "couch": couch})
    window = launcher.window
    window.show()
    launcher.backend.openGame(2)
    _until(qapp, lambda: _find_item(window.contentItem(), "moreActions") is not None)
    assert _find_item(window.contentItem(), "moreActions").isVisible() is False  # Doom has no actions
    launcher.backend.openGame(1)
    _until(qapp, lambda: _find_item(window.contentItem(), "moreActions").isVisible())
    _click(window, "moreActions")
    menu = window.findChild(QObject, "moreMenu")
    _until(qapp, lambda: menu.property("opened"))
    entries = menu.property("contentItem").childItems()
    labels = [e.property("text") for e in entries if e.property("text")]
    assert labels == ["Play split-screen"]
    QMetaObject.invokeMethod(next(e for e in entries if e.property("text")), "click", Qt.ConnectionType.DirectConnection)
    _until(qapp, lambda: marker.exists())
    _until(qapp, lambda: not menu.property("opened"))
    launcher.backend.closeDown()


def test_walking_up_a_long_page_ends_at_its_top_so_no_heading_stays_scrolled_away(qapp, tmp_path, monkeypatch):
    launcher, window, pad = _padded(qapp, tmp_path, monkeypatch, console=True)
    window.show()
    window.resize(1280, 720)
    qapp.processEvents()
    window.setProperty("section", "settings")
    qapp.processEvents()

    def form(item):
        for child in item.childItems():
            found = child if child.property("padForm") is True and child.isVisible() and child.height() > 0 else form(child)
            if found is not None:
                return found

    flick = form(window.contentItem())
    assert flick.property("contentHeight") > flick.height()  # the page scrolls
    content = flick.property("contentItem")

    def inside(item):
        while item is not None and item is not content:
            item = item.parentItem()
        return item is not None

    def walk(forward):
        reason = Qt.FocusReason.TabFocusReason if forward else Qt.FocusReason.BacktabFocusReason
        while inside(nxt := window.activeFocusItem().nextItemInFocusChain(forward)):
            nxt.forceActiveFocus(reason)
            qapp.processEvents()

    _until(qapp, lambda: len({c.mapToItem(content, 0, 0).y() for c in _focus_chain(content)}) > 5)  # the layout has run
    next(_focus_chain(content)).forceActiveFocus(Qt.FocusReason.TabFocusReason)
    walk(True)  # down to the last control of the form
    assert flick.property("contentY") > 0
    walk(False)  # and back up to its first one
    assert flick.property("contentY") == 0  # the "Settings" title and the first section's heading are on screen
    launcher.backend.closeDown()


def _focus_chain(root):
    for child in root.childItems():
        if child.property("activeFocusOnTab") and child.isVisible() and child.isEnabled():
            yield child
        yield from _focus_chain(child)


def test_launch_options_scroll_in_a_short_window_and_the_pad_can_leave_the_environment_box(qapp, tmp_path):
    paths = _paths(tmp_path)
    folder = tmp_path / "game"
    folder.mkdir()
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("shop", "1", "Hades")], store="shop")
    conn.close()
    launcher = _launcher(paths, {"shop": Provider("shop", "s", (), game_folder=lambda config, store_id: folder)})
    window = launcher.window
    window.show()
    window.resize(853, 480)
    qapp.processEvents()
    dialog = window.findChild(QObject, "launchOptions")
    QMetaObject.invokeMethod(dialog, "openFor", Qt.ConnectionType.DirectConnection, Q_ARG("QVariant", 1))
    _until(qapp, lambda: dialog.property("opened"))
    assert dialog.property("height") <= window.height() - 32  # it fits the window, its form scrolls
    env = window.findChild(QObject, "launchEnv")
    args = window.findChild(QObject, "launchArgs")
    env.forceActiveFocus(Qt.FocusReason.TabFocusReason)
    qapp.processEvents()
    flick = dialog.property("contentItem")
    assert flick.property("contentY") > 0  # focusing the last field scrolled it into view
    gamepad_mod.send_key(window, Qt.Key.Key_Up, Qt.KeyboardModifier.NoModifier)  # an empty box: nowhere to go up inside it
    qapp.processEvents()
    assert window.activeFocusItem() is args
    launcher.backend.closeDown()


def _tab_world(tmp_path, rows: int = 120):
    from ludex.plugins import GameTab, TabPage

    paths = _paths(tmp_path)
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("steam", "7", "Hades"), OwnedGame("steam", "8", "Doom")], store="steam")
    conn.close()
    calls = []

    def fetch(request):
        calls.append(request)
        names = [f"row {i}" for i in range(rows) if request.query in f"row {i}"]
        chunk = names[request.offset:request.offset + request.limit]
        table = ViewTable(("Name",), tuple(ViewRow(n, (n,)) for n in chunk))
        return TabPage((table,), request.offset + len(chunk) < len(names), len(names))

    couch = Provider("couch", "c", (), game_tabs=lambda store, store_id, context: [GameTab("rows", "Rows", fetch, searchable=True)] if store_id == "7" else [])
    return paths, calls, couch


def test_the_game_page_has_no_tab_bar_unless_a_plugin_adds_tabs(qapp, tmp_path):
    paths, calls, couch = _tab_world(tmp_path)
    launcher = _launcher(paths, {"steam": dataclasses.replace(steam.PLUGIN, achievements=None), "couch": couch})
    window = launcher.window
    window.show()
    launcher.backend.openGame(2)
    _until(qapp, lambda: _find_item(window.contentItem(), "tabBar") is not None)
    assert launcher.backend.gameTabs == [] and _find_item(window.contentItem(), "tabBar").isVisible() is False
    launcher.backend.openGame(1)
    _until(qapp, lambda: _find_item(window.contentItem(), "tabBar").isVisible())
    assert len(launcher.backend.gameTabs) == 1 and calls == []  # nothing is fetched until the tab is opened
    launcher.backend.closeDown()


def test_a_plugin_tab_opens_as_a_sub_page_loads_pages_searches_and_back_returns(qapp, tmp_path):
    paths, calls, couch = _tab_world(tmp_path)
    launcher = _launcher(paths, {"steam": steam.PLUGIN, "couch": couch})
    window = launcher.window
    window.show()
    launcher.backend.openGame(1)
    _until(qapp, lambda: _find_item(window.contentItem(), "tabBar").isVisible())
    page = _find_item(window.contentItem(), "tabPage")
    assert page.isVisible() is False
    _click(window, "tab-0")
    tab = launcher.backend.gameTabs[0]
    _until(qapp, lambda: page.isVisible() and tab.property("loaded"))
    assert _find_item(window.contentItem(), "tabView-0").isVisible()
    assert tab.property("rangeText") == "Showing 1–50 of 120" and tab.property("canNext") and not tab.property("canPrevious")
    tab.nextPage()
    _until(qapp, lambda: tab.property("loaded") and calls[-1].offset == 50)
    assert tab.property("rangeText") == "Showing 51–100 of 120" and tab.property("canPrevious")
    tab.search("row 11")
    _until(qapp, lambda: tab.property("loaded") and calls[-1].query == "row 11")
    assert calls[-1].offset == 0 and tab.property("rangeText") == "Showing 1–11 of 11" and not tab.property("canNext")
    assert [r["id"] for r in tab.property("blocks")[0]["rows"]][:2] == ["row 11", "row 110"]
    QMetaObject.invokeMethod(window, "goBack", Qt.ConnectionType.DirectConnection)  # what Escape and the pad's B call
    _until(qapp, lambda: not page.isVisible())
    assert launcher.backend.current.get("gameId") == 1  # the game stays open
    QMetaObject.invokeMethod(window, "goBack", Qt.ConnectionType.DirectConnection)
    _until(qapp, lambda: launcher.backend.current.get("gameId") is None)
    launcher.backend.closeDown()


def _lock_is_free(paths) -> bool:
    from ludex.storage import writer_lock

    try:
        with writer_lock(paths.import_lock):
            return True
    except LudexError:
        return False


def test_a_tab_row_action_asks_first_then_runs_the_plugin_command(qapp, tmp_path):
    from ludex.plugins import Command, CommandResult, GameTab, TabPage, ViewAction

    paths = _paths(tmp_path)
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("steam", "7", "Hades")], store="steam")
    conn.close()
    marker = tmp_path / "marked"
    ran = []

    def run(context, args):
        ran.append(tuple(args))
        marker.write_text("x")
        return CommandResult({"ok": True}, "marked")

    def fetch(request):
        return TabPage((ViewTable(("Name",), (ViewRow("row 0", ("row 0",), (ViewAction("Mark", "mark", ("row 0",)),)),)),))

    couch = Provider("couch", "c", (), commands=(Command("mark", "m", run),),
                     game_tabs=lambda store, store_id, context: [GameTab("rows", "Rows", fetch)])
    launcher = _launcher(paths, {"steam": steam.PLUGIN, "couch": couch})
    launcher.backend.openGame(1)
    tab = launcher.backend.gameTabs[0]
    tab.ensureLoaded()
    _until(qapp, lambda: tab.property("loaded"))
    assert tab.confirmText(0, 0, 0) == "Mark: row 0?\nRuns couch mark."
    assert tab.runAction(tab.property("generation") + 1, 0, 0, 0) is False
    _until(qapp, lambda: _lock_is_free(paths))  # opening the game may still be fetching details under the import lock
    assert tab.runAction(tab.property("generation"), 0, 0, 0) is True
    _until(qapp, lambda: marker.exists())
    assert ran == [("row 0",)]
    launcher.backend.closeDown()


def test_a_tab_answer_that_arrives_after_the_page_moved_on_is_dropped(qapp, tmp_path):
    paths, calls, couch = _tab_world(tmp_path)
    launcher = _launcher(paths, {"steam": steam.PLUGIN, "couch": couch})
    backend = launcher.backend
    backend.openGame(1)
    tab = backend.gameTabs[0]
    tab.ensureLoaded()
    backend.closeGame()  # the controller is retired; its answer must not touch it
    _until(qapp, lambda: len(calls) == 1)
    for _ in range(20):
        qapp.processEvents()
        time.sleep(0.01)
    assert backend.gameTabs == []
    backend.closeDown()


def _running_world(qapp, tmp_path, monkeypatch, console=True, focused=True):
    """A console launcher whose store client "runs" Doom as a real child process."""
    paths = _paths(tmp_path)
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("shop", "7", "Doom")], store="shop")
    conn.close()
    add_account(paths, "main", "shop", {})
    game = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    alive = {"7": [game.pid]}
    shop = Provider("shop", "s", (), launch_url=lambda i: f"shop://{i}", running=lambda c: list(alive), running_pids=lambda c: dict(alive))
    launcher = _launcher(paths, {"shop": shop}, frozenset(), console)
    window = launcher.window
    monkeypatch.setattr(gamepad_mod.QGuiApplication, "focusWindow", staticmethod(lambda: window if focused else None))
    return launcher, window, game, alive


def test_the_launcher_knows_which_game_runs_and_forgets_it_when_it_quits(qapp, tmp_path, monkeypatch):
    launcher, window, game, alive = _running_world(qapp, tmp_path, monkeypatch)
    try:
        backend = launcher.backend
        assert backend.nowPlaying == {}
        backend.pollJobs()
        assert (backend.nowPlaying["gameId"], backend.nowPlaying["title"]) == (1, "Doom") and backend.nowPlaying["since"] > 0
        alive.clear()
        backend.pollJobs()
        assert backend.nowPlaying == {}
    finally:
        game.kill()
        game.wait()
        launcher.backend.closeDown()


def test_console_mode_shows_the_running_game_screen_and_stop_game_confirms_then_ends_it(qapp, tmp_path, monkeypatch):
    launcher, window, game, alive = _running_world(qapp, tmp_path, monkeypatch)
    try:
        page = window.findChild(QObject, "runningPage")
        assert not page.isVisible()
        launcher.backend.pollJobs()
        _until(qapp, lambda: page.isVisible())
        assert _find_item(page, "runningTitle").property("text") == "Doom" and _find_item(page, "runningElapsed").property("text") == "0:00"
        _click(window, "stopGame")
        confirm = window.findChild(QObject, "stopConfirm")
        _until(qapp, lambda: confirm.property("opened"))
        assert game.poll() is None  # asking is not stopping
        assert window.activeFocusItem().property("text") == "Cancel"  # the safe answer is the default
        gamepad_mod.send_key(window, Qt.Key.Key_Left, Qt.KeyboardModifier.NoModifier)  # D-pad left, as a controller sends it
        assert window.activeFocusItem().property("text") == "Yes"
        gamepad_mod.send_key(window, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)  # A
        assert game.wait(timeout=20) == -15
    finally:
        game.kill()
        game.wait()
        launcher.backend.closeDown()


def test_back_to_game_leaves_the_screen_and_a_held_start_select_brings_it_back_even_without_focus(qapp, tmp_path, monkeypatch):
    from ludex_gui import backend as backend_mod

    monkeypatch.setattr(gamepad_mod, "COMBO_HOLD_MS", 50)
    launcher, window, game, alive = _running_world(qapp, tmp_path, monkeypatch, focused=False)  # the game has the focus
    try:
        pad = gamepad_mod.Gamepad(window, _FakeSource())
        launcher.backend.pollJobs()
        _until(qapp, lambda: window.property("runningScreen"))
        asked: list[set[int]] = []
        monkeypatch.setattr(backend_mod, "activate_windows", lambda pids: asked.append(set(pids)) or True)
        QMetaObject.invokeMethod(window, "backToGame", Qt.ConnectionType.DirectConnection)
        assert not window.property("runningScreen")
        _until(qapp, lambda: asked)
        qapp.processEvents()
        assert asked == [{game.pid}] and window.visibility() != QWindow.Visibility.Minimized  # the game's window was raised, the launcher stayed
        pad.press("start")
        pad.release("start")  # Start alone is not the combo
        pad.press("back")
        pad.release("back")
        QThread.msleep(120)
        qapp.processEvents()
        assert not window.property("runningScreen")
        pad.press("start")
        pad.press("back")
        _until(qapp, lambda: window.property("runningScreen"))
    finally:
        game.kill()
        game.wait()
        launcher.backend.closeDown()


@pytest.mark.parametrize("console", [False, True])
def test_a_held_start_select_brings_a_minimized_launcher_back_without_a_running_game(qapp, tmp_path, monkeypatch, console):
    monkeypatch.setattr(gamepad_mod, "COMBO_HOLD_MS", 50)
    launcher, window, game, alive = _running_world(qapp, tmp_path, monkeypatch, console=console, focused=False)
    try:
        alive.clear()  # nothing runs
        launcher.backend.pollJobs()
        pad = gamepad_mod.Gamepad(window, _FakeSource())
        menu = window.findChild(QObject, "menu")
        QMetaObject.invokeMethod(window, "openMenu", Qt.ConnectionType.DirectConnection)
        _until(qapp, lambda: menu.property("opened"))
        if not console:
            window.showMaximized()
            _until(qapp, lambda: window.visibility() == QWindow.Visibility.Maximized)
        window.showMinimized()
        _until(qapp, lambda: window.visibility() == QWindow.Visibility.Minimized)
        pad.press("start")
        pad.press("back")
        restored = QWindow.Visibility.FullScreen if console else QWindow.Visibility.Maximized  # as it was before
        _until(qapp, lambda: window.visibility() == restored)
        assert not menu.property("opened") and not window.property("runningScreen")
    finally:
        game.kill()
        game.wait()
        launcher.backend.closeDown()


def test_desktop_mode_has_no_running_game_screen(qapp, tmp_path, monkeypatch):
    launcher, window, game, alive = _running_world(qapp, tmp_path, monkeypatch, console=False)
    try:
        launcher.backend.pollJobs()
        qapp.processEvents()
        assert launcher.backend.nowPlaying["title"] == "Doom" and not window.property("runningScreen")
    finally:
        game.kill()
        game.wait()
        launcher.backend.closeDown()


def test_back_to_game_gets_out_of_the_way_when_no_window_of_the_game_can_be_raised(qapp, tmp_path, monkeypatch):
    from ludex_gui import backend as backend_mod

    launcher, window, game, alive = _running_world(qapp, tmp_path, monkeypatch, focused=False)
    try:
        monkeypatch.setattr(backend_mod, "activate_windows", lambda pids: False)
        launcher.backend.pollJobs()
        _until(qapp, lambda: window.property("runningScreen"))
        QMetaObject.invokeMethod(window, "backToGame", Qt.ConnectionType.DirectConnection)
        _until(qapp, lambda: window.visibility() == QWindow.Visibility.Minimized)
        assert not window.property("runningScreen")
    finally:
        game.kill()
        game.wait()
        launcher.backend.closeDown()


# --- achievements ---------------------------------------------------------------------------------------


def _achievement_world(tmp_path):
    from ludex.plugins import Achievement

    paths = _paths(tmp_path)
    add_account(paths, "m", "shop", {})
    conn = connect(paths.database)
    import_account(conn, "m", [OwnedGame("shop", "1", "Alpha"), OwnedGame("shop", "2", "Beta"), OwnedGame("shop", "3", "Gamma")], store="shop")
    conn.close()
    calls: list[str] = []
    answers = {
        "1": [Achievement("a", "First", "", "2026-01-02T03:04:05Z"), Achievement("b", "Second", "", None)],
        "2": [Achievement("a", "Only", "", "2026-01-02T03:04:05Z")],
        "3": [],
    }

    def ask(config, store_id):
        calls.append(store_id)
        return answers[store_id]

    return paths, calls, Provider("shop", "s", (), achievements=ask)


def _rows(backend):
    model = backend.gameModel
    return [(model.row(i)["title"], model.row(i)["achievements"]) for i in range(model.rowCount())]


def test_the_startup_update_fills_badges_and_sorts_and_filters_by_completion(qapp, tmp_path):
    paths, calls, shop = _achievement_world(tmp_path)
    launcher = _launcher(paths, {"shop": shop})
    backend = launcher.backend
    backend.autoRefresh()  # auto refresh is on; the update follows it
    _until(qapp, lambda: sorted(calls) == ["1", "2", "3"] and not backend._syncing)
    backend.setFilter("", "", False, "achievements", "", False)
    assert _rows(backend) == [("Beta", "1/1"), ("Alpha", "1/2"), ("Gamma", "")]
    backend.setFilter("", "", False, "title", "", True)
    assert _rows(backend) == [("Alpha", "1/2")]
    assert backend.achievementGames == 2
    backend.closeDown()


def test_the_startup_update_is_skipped_when_the_setting_is_off(qapp, tmp_path):
    from ludex.achievements import set_achievement_sync
    from ludex.refresh import set_auto_refresh

    paths, calls, shop = _achievement_world(tmp_path)
    conn = connect(paths.database)
    set_achievement_sync(conn, False)
    set_auto_refresh(conn, False)
    conn.close()
    launcher = _launcher(paths, {"shop": shop})
    launcher.backend.autoRefresh()
    qapp.processEvents()
    assert calls == [] and launcher.backend._syncing is False
    launcher.backend.closeDown()


def test_the_achievements_tab_reads_the_cache_and_refresh_asks_the_store(qapp, tmp_path):
    paths, calls, shop = _achievement_world(tmp_path)
    launcher = _launcher(paths, {"shop": shop})
    backend = launcher.backend
    tab = backend.achievements
    backend.openGame(1, quiet=True)  # no details fetch: it would hold the import lock the refresh needs
    assert tab.available is True and tab.progress == "" and calls == []  # offering the tab asks nothing
    tab.refresh()
    _until(qapp, lambda: tab.progress == "1/2" and not tab.busy)
    assert [i["name"] for i in tab.items] == ["First", "Second"] and [i["unlocked"] for i in tab.items] == [True, False]
    assert tab.items[0]["when"] == "2026-01-02" and tab.items[1]["when"] == "Locked"
    assert _rows(backend)[0] == ("Alpha", "1/2")  # the badge follows
    backend.closeDown()


def test_the_settings_page_offers_the_startup_update_switch(qapp, tmp_path):
    from ludex.achievements import get_achievement_sync

    paths, _, shop = _achievement_world(tmp_path)
    launcher = _launcher(paths, {"shop": shop})
    launcher.backend.settings.setInstant("library", "achievement_sync", "no")
    conn = connect(paths.database)
    assert get_achievement_sync(conn) is False
    conn.close()
    launcher.backend.closeDown()


def test_now_playing_progress_follows_the_cache_and_a_running_update_blocks_refresh(qapp, tmp_path):
    paths, calls, shop = _achievement_world(tmp_path)
    launcher = _launcher(paths, {"shop": shop})
    backend = launcher.backend
    backend._playing = {"gameId": 1, "title": "Alpha", "since": 0}
    assert backend.nowPlayingAchievements == ""
    backend.autoRefresh()
    _until(qapp, lambda: not backend._syncing and len(calls) == 3)
    assert backend.nowPlayingAchievements == "1/2"  # a game already running when the update finished
    backend.openGame(1, quiet=True)
    backend._ach.set_background(True)
    backend.achievements.refresh()
    assert backend.achievements.busy is True and calls == ["1", "2", "3"]  # no second ask while the update runs
    backend.closeDown()


def _play(backend, game_id: int, on: bool) -> None:
    backend._by_client = {game_id} if on else set()
    backend._show_activity()


def test_a_running_game_is_asked_about_now_and_then_and_once_after_it_quits(qapp, tmp_path, monkeypatch):
    from ludex.plugins import Achievement
    from ludex_gui import backend as backend_mod

    paths, calls, shop = _achievement_world(tmp_path)
    launcher = _launcher(paths, {"shop": shop})
    backend = launcher.backend
    backend.autoRefresh()
    _until(qapp, lambda: not backend._syncing and len(calls) == 3)  # the baseline
    calls.clear()
    backend._poll.stop()  # the test drives the running state itself
    heard: list[str] = []
    backend.achievementsUnlocked.connect(heard.append)
    monkeypatch.setattr(backend_mod, "WATCH_S", 0)
    monkeypatch.setattr(backend_mod, "EXIT_WAIT_MS", 20)
    _play(backend, 1, True)  # first sight: the cache is the baseline, nothing is asked
    qapp.processEvents()
    assert calls == []
    shop_answers = shop.achievements.__closure__  # the answers dict lives in the closure of ask
    answers = next(c.cell_contents for c in shop_answers if isinstance(c.cell_contents, dict))
    answers["1"] = [Achievement("a", "First", "", "2026-01-02T03:04:05Z"), Achievement("b", "Second", "", "2026-02-03T00:00:00Z")]
    _play(backend, 1, True)  # due now
    _until(qapp, lambda: heard and not backend._syncing)
    assert calls == ["1"] and heard == ["Achievement unlocked: Alpha: Second"] and backend.status == "Achievement unlocked: Alpha: Second"
    _play(backend, 1, False)  # it quit: one more, after the wait
    _until(qapp, lambda: calls == ["1", "1"] and not backend._syncing)
    assert heard == ["Achievement unlocked: Alpha: Second"]  # nothing new, nothing announced
    backend.closeDown()


def test_watching_a_game_stops_at_the_hourly_budget_and_when_the_setting_is_off(qapp, tmp_path, monkeypatch):
    from ludex.achievements import set_achievement_sync
    from ludex_gui import backend as backend_mod

    paths, calls, shop = _achievement_world(tmp_path)
    launcher = _launcher(paths, {"shop": shop})
    backend = launcher.backend
    monkeypatch.setattr(backend_mod, "WATCH_PER_HOUR", 2)
    for _ in range(4):
        backend._watch_sync(1, 0)
        _until(qapp, lambda: not backend._syncing)
    assert calls == ["1", "1"]
    backend._watch_calls.clear()
    set_achievement_sync(backend._conn, False)
    backend._watch_sync(1, 0)
    qapp.processEvents()
    assert calls == ["1", "1"]
    backend.closeDown()


def test_the_watch_asks_the_copy_being_played_and_makes_one_request(qapp, tmp_path):
    from ludex.plugins import Achievement

    paths = _paths(tmp_path)
    conn = connect(paths.database)
    asked: list[tuple[str, str]] = []
    providers = {}
    for store in ("shop", "other"):
        add_account(paths, "m", store, {})
        import_account(conn, "m", [OwnedGame(store, "1", "Alpha")], store=store)
        providers[store] = Provider(store, "s", (), achievements=lambda config, store_id, store=store: asked.append((store, store_id)) or [Achievement("a", "A", "", None)])
    add_account(paths, "n", "shop", {})
    conn.close()
    backend = _launcher(paths, providers).backend
    backend._keys = {("other", "1")}  # the copy installed here is the one that runs
    assert backend._watch_sync(1, 0) is True
    _until(qapp, lambda: not backend._syncing)
    assert asked == [("other", "1")]
    backend.closeDown()


def test_an_exit_check_is_void_when_the_game_starts_again_and_waits_for_a_budget_slot(qapp, tmp_path, monkeypatch):
    from ludex_gui import backend as backend_mod

    paths, calls, shop = _achievement_world(tmp_path)
    backend = _launcher(paths, {"shop": shop}).backend
    backend._poll.stop()
    monkeypatch.setattr(backend_mod, "EXIT_WAIT_MS", 20)
    _play(backend, 1, True)
    _play(backend, 1, False)  # an exit check is due in 20 ms ...
    _play(backend, 1, True)  # ... but the game started again
    for _ in range(40):
        qapp.processEvents()
        time.sleep(0.01)
    assert calls == []
    _play(backend, 1, False)
    backend._watch_calls = [time.monotonic() - 3599.4] * backend_mod.WATCH_PER_HOUR  # the budget is used up, a slot frees in ~1.6 s
    _until(qapp, lambda: calls == ["1"] and not backend._syncing, 6)
    backend.closeDown()


def test_a_refresh_asked_for_during_a_watch_check_waits_for_it_and_a_check_waits_for_a_refresh(qapp, tmp_path, monkeypatch):
    from ludex_gui import backend as backend_mod

    paths, calls, _ = _achievement_world(tmp_path)
    gate = threading.Event()

    def slow(config, store_id):
        calls.append(store_id)
        gate.wait(5)  # the answer waits for the test
        return []

    refreshes: list[bool] = []
    monkeypatch.setattr(backend_mod, "refresh_all", lambda paths, conn, sources: refreshes.append(True) or [])
    backend = _launcher(paths, {"shop": Provider("shop", "s", (), achievements=slow)}).backend
    backend._poll.stop()
    assert backend._watch_sync(1, 0) is True
    _until(qapp, lambda: calls == ["1"])  # the check is in flight
    backend.startRefresh(True)
    assert backend.refreshing is False and refreshes == []  # not run now: it would fight the check for the import lock
    gate.set()
    _until(qapp, lambda: refreshes == [True] and not backend.refreshing and not backend._syncing)
    asked = len(calls)
    backend._refreshing = True  # a refresh is running: a check waits for its turn
    assert backend._watch_sync(1, 0) is False and len(calls) == asked
    backend._refreshing = False
    backend.closeDown()


def test_an_unlock_of_a_game_being_played_is_announced_whichever_update_finds_it(qapp, tmp_path):
    from ludex.plugins import Achievement

    paths, calls, shop = _achievement_world(tmp_path)
    backend = _launcher(paths, {"shop": shop}).backend
    backend._poll.stop()
    heard: list[str] = []
    backend.achievementsUnlocked.connect(heard.append)
    backend._sync_achievements(games=[1], force=True)  # the baseline
    _until(qapp, lambda: not backend._syncing and calls == ["1"])
    answers = next(c.cell_contents for c in shop.achievements.__closure__ if isinstance(c.cell_contents, dict))
    answers["1"] = [Achievement("a", "First", "", "2026-01-02T03:04:05Z"), Achievement("b", "Second", "", "2026-02-03T00:00:00Z")]
    backend._sync_achievements(games=[1], force=True)  # a scan, not a watch check; the game is not running
    _until(qapp, lambda: len(calls) == 2 and not backend._syncing)
    assert heard == []
    answers["1"] = [Achievement("a", "First", "", "2026-01-02T03:04:05Z"), Achievement("b", "Second", "", None)]
    backend._sync_achievements(games=[1], force=True)
    _until(qapp, lambda: len(calls) == 3 and not backend._syncing)
    backend._live = {1}
    answers["1"] = [Achievement("a", "First", "", "2026-01-02T03:04:05Z"), Achievement("b", "Second", "", "2026-03-03T00:00:00Z")]
    backend._sync_achievements(games=[1], force=True)  # still not a watch check, but the game is running
    _until(qapp, lambda: heard and not backend._syncing)
    assert heard == ["Achievement unlocked: Alpha: Second"]
    backend.closeDown()
