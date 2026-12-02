from __future__ import annotations

import json

import httpx
import pytest

from ludex.plugins import SourceError, Provider
from ludex.sources.steam import MAX_BODY_BYTES, PLUGIN, fetch_owned

KEY = "0123456789abcdef0123456789ABCDEF"
CONFIG = {"steam_id": "76561198000000000", "api_key": KEY}


def run(handler, config=CONFIG):
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        return fetch_owned(config, client=client)


def respond(status=200, payload=None, content=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if content is not None:
            return httpx.Response(status, content=content)
        return httpx.Response(status, json=payload)

    return handler


def assert_failure(handler, code):
    with pytest.raises(SourceError) as info:
        run(handler)
    assert info.value.code == code
    text = f"{info.value.code} {info.value.message}"
    assert KEY not in text
    assert "api.steampowered.com" not in text


def test_success_mapping():
    games = [
        {"appid": 10, "name": "  Counter-Strike "},
        {"appid": 20},
        {"appid": 30, "name": ""},
    ]
    result = run(respond(payload={"response": {"game_count": 3, "games": games}}))
    assert [(g.store, g.store_id, g.title) for g in result] == [
        ("steam", "10", "Counter-Strike"),
        ("steam", "20", "Steam app 20"),
        ("steam", "30", "Steam app 30"),
    ]
    assert result[0].extra == games[0]


def test_games_without_count_accepted():
    assert len(run(respond(payload={"response": {"games": [{"appid": 1}]}}))) == 1


def test_request_params():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"response": {"game_count": 0}})

    run(handler)
    request = seen[0]
    assert request.url.path == "/IPlayerService/GetOwnedGames/v0001/"
    assert request.url.params["key"] == KEY
    assert request.url.params["steamid"] == CONFIG["steam_id"]
    assert request.url.params["include_appinfo"] == "1"
    assert request.url.params["include_played_free_games"] == "1"
    assert "authorization" not in request.headers


def test_private_profile():
    assert_failure(respond(payload={"response": {}}), "profile_private")


def test_empty_library():
    assert run(respond(payload={"response": {"game_count": 0}})) == []


def test_game_count_mismatch():
    payload = {"response": {"game_count": 2, "games": [{"appid": 1}]}}
    assert_failure(respond(payload=payload), "steam_bad_response")


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "steam_auth_failed"),
        (403, "steam_auth_failed"),
        (429, "steam_rate_limited"),
        (500, "steam_unavailable"),
        (302, "steam_unavailable"),
    ],
)
def test_http_status(status, code):
    assert_failure(respond(status=status, payload={}), code)


def test_timeout():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout(f"timed out {request.url}", request=request)

    assert_failure(handler, "steam_unavailable")


@pytest.mark.parametrize(
    "content",
    [
        b"not json",
        json.dumps([1]).encode(),
        json.dumps({"response": []}).encode(),
        json.dumps({"response": {"game_count": "2", "games": []}}).encode(),
        json.dumps({"response": {"games": {"appid": 1}}}).encode(),
        json.dumps({"response": {"games": [1]}}).encode(),
        json.dumps({"response": {"games": [{"appid": "1"}]}}).encode(),
        json.dumps({"response": {"games": [{"appid": True}]}}).encode(),
        json.dumps({"response": {"games": [{"appid": 0}]}}).encode(),
        json.dumps({"response": {"games": [{"name": "x"}]}}).encode(),
        b" " * (MAX_BODY_BYTES + 1),
    ],
)
def test_bad_response(content):
    assert_failure(respond(content=content), "steam_bad_response")


@pytest.mark.parametrize(
    "config",
    [
        {},
        {"steam_id": CONFIG["steam_id"]},
        {"api_key": KEY},
        {"steam_id": "123", "api_key": KEY},
        {"steam_id": CONFIG["steam_id"], "api_key": "short"},
        {"steam_id": CONFIG["steam_id"], "api_key": "g" * 32},
    ],
)
def test_invalid_config(config):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request expected")

    with pytest.raises(SourceError) as info:
        run(handler, config)
    assert info.value.code == "invalid_config"
    assert "short" not in info.value.message


def test_plugin_definition():
    assert isinstance(PLUGIN, Provider)
    assert PLUGIN.name == "steam"
    assert [f.name for f in PLUGIN.config_fields if f.secret] == ["api_key"]


def _steam_tree(tmp_path):
    steam, lib2 = tmp_path / "Steam", tmp_path / "lib2"
    for root in (steam, lib2):
        (root / "steamapps").mkdir(parents=True)
    (steam / "config").mkdir()
    (steam / "steamapps" / "libraryfolders.vdf").write_text(
        f'"libraryfolders"\n{{\n"0"\n{{\n"path" "{steam}"\n}}\n"1"\n{{\n"path" "{lib2}"\n}}\n}}\n'
    )

    def manifest(root, appid, name):
        (root / "steamapps" / f"appmanifest_{appid}.acf").write_text(f'"AppState"\n{{\n"appid" "{appid}"\n"name" "{name}"\n}}\n')

    manifest(steam, 10, "Counter-Strike")
    manifest(lib2, 20, "Team Fortress Classic")
    manifest(steam, 1493710, "Proton Experimental")
    (steam / "steamapps" / "appmanifest_99.acf").write_text("not vdf {{{")
    (steam / "config" / "loginusers.vdf").write_text(
        '"users"\n{\n"76561198000000001"\n{\n"MostRecent" "0"\n}\n"76561198000000002"\n{\n"MostRecent" "1"\n}\n}\n'
    )
    return steam


def test_local_mode_reads_installed_games_and_is_incomplete(tmp_path):
    steam = _steam_tree(tmp_path)
    result = PLUGIN.fetch({"steam_dir": str(steam)})
    assert (result.complete, result.mode) == (False, "local")
    assert sorted((g.store_id, g.title) for g in result.games) == [("10", "Counter-Strike"), ("20", "Team Fortress Classic")]


def test_local_mode_without_steam_folder_raises(tmp_path):
    with pytest.raises(SourceError) as info:
        PLUGIN.fetch({"steam_dir": str(tmp_path / "missing")})
    assert info.value.code == "steam_not_found"


def test_api_mode_is_complete_and_detects_steam_id(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr("ludex.sources.steam.fetch_owned", lambda config: seen.update(config) or [])
    result = PLUGIN.fetch({"api_key": "a" * 32, "steam_dir": str(_steam_tree(tmp_path))})
    assert (result.complete, result.mode) == (True, "api")
    assert seen["steam_id"] == "76561198000000002"


def test_api_mode_explicit_steam_id_skips_detection(monkeypatch):
    seen = {}
    monkeypatch.setattr("ludex.sources.steam.fetch_owned", lambda config: seen.update(config) or [])
    PLUGIN.fetch({"api_key": "a" * 32, "steam_id": "76561198000000009"})
    assert seen["steam_id"] == "76561198000000009"


def test_game_location_finds_the_folder_in_its_own_library_and_the_proton_prefix(tmp_path):
    steam, lib2 = tmp_path / "Steam", tmp_path / "lib2"
    for root in (steam, lib2):
        (root / "steamapps").mkdir(parents=True)
    (steam / "steamapps" / "libraryfolders.vdf").write_text(f'"libraryfolders"\n{{\n"1"\n{{\n"path" "{lib2}"\n}}\n}}\n')
    (lib2 / "steamapps" / "appmanifest_20.acf").write_text('"AppState"\n{\n"appid" "20"\n"installdir" "Team Fortress"\n}\n')
    (lib2 / "steamapps" / "common" / "Team Fortress").mkdir(parents=True)
    (lib2 / "steamapps" / "compatdata" / "20" / "pfx").mkdir(parents=True)
    (steam / "steamapps" / "appmanifest_30.acf").write_text('"AppState"\n{\n"appid" "30"\n"installdir" "../escape"\n}\n')
    config = {"steam_dir": str(steam)}
    location = PLUGIN.game_location(config, "20")
    assert (location.folder, location.prefix) == (lib2 / "steamapps" / "common" / "Team Fortress", lib2 / "steamapps" / "compatdata" / "20" / "pfx")
    (lib2 / "steamapps" / "compatdata" / "20" / "pfx").rmdir()
    assert PLUGIN.game_location(config, "20").prefix is None  # the game never ran through Proton
    for store_id in ("30", "99", "x"):  # an installdir that climbs out, no manifest, a bad id
        with pytest.raises(SourceError):
            PLUGIN.game_location(config, store_id)


def test_game_location_skips_a_stale_manifest_for_a_live_install_in_another_library(tmp_path):
    steam, lib2 = tmp_path / "Steam", tmp_path / "lib2"
    for root in (steam, lib2):
        (root / "steamapps").mkdir(parents=True)
    (steam / "steamapps" / "libraryfolders.vdf").write_text(f'"libraryfolders"\n{{\n"1"\n{{\n"path" "{lib2}"\n}}\n}}\n')
    for root in (steam, lib2):
        (root / "steamapps" / "appmanifest_20.acf").write_text('"AppState"\n{\n"appid" "20"\n"installdir" "TF"\n}\n')
    (lib2 / "steamapps" / "common" / "TF").mkdir(parents=True)
    assert PLUGIN.game_location({"steam_dir": str(steam)}, "20").folder == lib2 / "steamapps" / "common" / "TF"
    for bad in ("²", "9" * 40):
        with pytest.raises(SourceError):
            PLUGIN.game_location({"steam_dir": str(steam)}, bad)


def _stats(entries, **extra):
    return {"playerstats": {"steamID": "1", "gameName": "G", "achievements": entries, "success": True, **extra}}


def _tab(handler, config=CONFIG):
    from ludex.sources.steam import achievements_tab

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return achievements_tab(config, "220", client=client)


def _page(tab, query="", offset=0, limit=50):
    from ludex.plugins import TabRequest

    return tab.fetch(TabRequest(query, offset, limit))


def test_only_steam_copies_of_an_account_with_a_key_get_an_achievements_tab():
    from ludex.sources.steam import game_tabs

    assert game_tabs("steam", "220", None, {"steam_id": "1"}) == []
    assert game_tabs("heroic", "220", None, CONFIG) == []
    assert game_tabs("steam", "abc", None, CONFIG) == []
    [tab] = game_tabs("steam", "220", None, CONFIG)
    assert (tab.id, tab.title, tab.searchable) == ("achievements", "Achievements", True)
    assert "game_tabs" in PLUGIN.capabilities


def test_achievements_list_unlocked_newest_first_then_locked_with_a_summary():
    requests = []
    entries = [
        {"apiname": "A", "achieved": 0, "name": "Locked one", "description": "Not yet"},
        {"apiname": "B", "achieved": 1, "unlocktime": 1_700_000_000, "name": "Old", "description": ""},
        {"apiname": "C", "achieved": 1, "unlocktime": 1_710_000_000, "name": "New", "description": "Newest"},
    ]

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json=_stats(entries))

    tab = _tab(handler)
    page = _page(tab)
    detail, table = page.blocks
    assert detail.fields == (("Unlocked", "2 of 3"),)
    assert [r.cells for r in table.rows] == [("New", "Newest", "2024-03-09"), ("Old", "-", "2023-11-14"), ("Locked one", "Not yet", "Locked")]
    assert page.more is False and page.total == 3
    request = requests[0]
    assert request.headers["x-webapi-key"] == KEY and KEY not in str(request.url)
    assert request.url.path.endswith("/ISteamUserStats/GetPlayerAchievements/v1/")
    assert request.url.params["appid"] == "220" and request.url.params["l"] == "english"
    _page(tab, "new")
    _page(tab, offset=1)
    assert len(requests) == 1  # one call, then paged and searched locally


def test_achievements_page_and_search_locally():
    entries = [{"apiname": f"a{i}", "achieved": 1, "unlocktime": 1_700_000_000 + i, "name": f"Name {i}", "description": f"About {i}"} for i in range(120)]
    tab = _tab(lambda request: httpx.Response(200, json=_stats(entries)))
    first = _page(tab)
    assert len(first.blocks[1].rows) == 50 and first.more and first.total == 120
    last = _page(tab, offset=100)
    assert len(last.blocks[1].rows) == 20 and not last.more
    found = _page(tab, "ABOUT 11")
    assert found.total == 11 and [r.cells[0] for r in found.blocks[1].rows][0] == "Name 119"


def test_a_game_without_achievements_says_so():
    for status, payload in (
        (400, {"playerstats": {"error": "Requested app has no stats", "success": False}}),
        (200, {"playerstats": {"steamID": "1", "success": True}}),
        (200, _stats([])),
    ):
        page = _page(_tab(respond(status, payload)))
        assert page.blocks[0].fields == (("Achievements", "This game has no achievements."),) and page.total == 0


@pytest.mark.parametrize(
    "status, payload, code",
    [
        (200, {"playerstats": {"error": "Profile is not public", "success": False}}, "profile_private"),
        (200, {"playerstats": {"error": "boom", "success": False}}, "steam_unavailable"),
        (403, {}, "steam_auth_failed"),
        (403, {"playerstats": {"error": "Profile is not public", "success": False}}, "profile_private"),
        (429, {}, "steam_rate_limited"),
        (500, {}, "steam_unavailable"),
        (200, ["not", "a", "dict"], "steam_bad_response"),
        (200, {"playerstats": {"achievements": "nope"}}, "steam_bad_response"),
    ],
)
def test_achievement_failures_are_stable_codes_that_never_leak_the_key(status, payload, code):
    with pytest.raises(SourceError) as info:
        _page(_tab(respond(status, payload)))
    assert info.value.code == code
    text = f"{info.value.code} {info.value.message}"
    assert KEY not in text and "api.steampowered.com" not in text


def test_an_oversize_achievement_body_is_refused():
    with pytest.raises(SourceError) as info:
        _page(_tab(respond(content=b"x" * (MAX_BODY_BYTES + 1))))
    assert info.value.code == "steam_bad_response"


def _client(tmp_path, monkeypatch, comm="steam"):
    import subprocess, sys
    import ludex.sources.steam as steam_mod

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    pidfile = tmp_path / "steam.pid"
    pidfile.write_text(f"{child.pid}\n")
    monkeypatch.setattr(steam_mod, "_PID_FILE", str(pidfile))
    real = steam_mod.Path

    class _Path(type(real())):
        def read_text(self, *a, **k):
            return comm + "\n" if str(self).endswith("/comm") else super().read_text(*a, **k)

    monkeypatch.setattr(steam_mod, "Path", _Path)
    return child


def test_restart_client_stops_the_client_named_by_the_pid_file(tmp_path, monkeypatch):
    child = _client(tmp_path, monkeypatch)
    try:
        result = PLUGIN.commands[0].run(None, [])
        assert child.wait(timeout=5) is not None
        assert result.data == {"stopped": True, "killed": False}
    finally:
        child.kill()


def test_restart_client_leaves_a_process_that_is_not_steam_alone(tmp_path, monkeypatch):
    child = _client(tmp_path, monkeypatch, comm="python")
    try:
        result = PLUGIN.commands[0].run(None, [])
        assert result.data == {"stopped": False} and child.poll() is None
    finally:
        child.kill()


def test_restart_client_without_a_running_steam_does_nothing(tmp_path, monkeypatch):
    import ludex.sources.steam as steam_mod

    monkeypatch.setattr(steam_mod, "_PID_FILE", str(tmp_path / "missing.pid"))
    assert PLUGIN.commands[0].run(None, []).data == {"stopped": False}
    with pytest.raises(SourceError):
        PLUGIN.commands[0].run(None, ["now"])
