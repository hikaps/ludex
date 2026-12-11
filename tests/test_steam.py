from __future__ import annotations

import json

import httpx
import pytest

from ludex.plugins import SourceError, Provider
from ludex.sources.steam import MAX_BODY_BYTES, PLUGIN, fetch_owned

KEY = "0123456789abcdef0123456789ABCDEF"
CONFIG = {"steam_id": "76561198000000000", "api_key": KEY, "steam_dir": "/nonexistent/steam"}  # no Steam folder: the Web API tests never read the real one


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


def _ach(handler, config=CONFIG, store_id="220"):
    from ludex.sources.steam import achievements

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        return achievements(config, store_id, client=client)


def test_steam_declares_the_achievements_capability_and_no_tabs():
    assert "achievements" in PLUGIN.capabilities and "game_tabs" not in PLUGIN.capabilities


def test_achievements_use_apiname_ids_iso_times_and_keep_steams_order():
    requests = []
    entries = [
        {"apiname": "A", "achieved": 0, "name": "Locked one", "description": "Not yet", "unlocktime": 0},
        {"apiname": "B", "achieved": 1, "unlocktime": 1_700_000_000, "name": "Old", "description": ""},
        {"apiname": "C", "achieved": 1, "unlocktime": 0, "name": "", "description": "Unknown time"},
    ]

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json=_stats(entries))

    found = _ach(handler)
    assert [(a.id, a.name, a.description, a.unlocked_at) for a in found] == [
        ("A", "Locked one", "Not yet", None),
        ("B", "Old", "", "2023-11-14T22:13:20Z"),
        ("C", "C", "Unknown time", ""),
    ]
    [request] = requests
    assert request.headers["x-webapi-key"] == KEY and KEY not in str(request.url)
    assert request.url.path.endswith("/ISteamUserStats/GetPlayerAchievements/v1/")
    assert request.url.params["appid"] == "220" and request.url.params["l"] == "english"


def test_a_game_without_achievements_is_an_empty_list():
    for status, payload in (
        (400, {"playerstats": {"error": "Requested app has no stats", "success": False}}),
        (200, {"playerstats": {"steamID": "1", "success": True}}),
        (200, _stats([])),
    ):
        assert _ach(respond(status, payload)) == []


def test_an_entry_without_an_apiname_rejects_the_whole_answer():
    with pytest.raises(SourceError) as info:
        _ach(respond(200, _stats([{"apiname": "A", "achieved": 1}, {"achieved": 0, "name": "No id"}])))
    assert info.value.code == "steam_bad_response"


@pytest.mark.parametrize(
    "config, store_id, code",
    [({"steam_id": "1"}, "220", "invalid_config"), ({"api_key": "short", "steam_id": "76561198000000000"}, "220", "invalid_config"), (CONFIG, "abc", "steam_bad_app")],
)
def test_achievements_refuse_a_bad_config_or_app_before_any_request(config, store_id, code):
    def handler(request):
        raise AssertionError("no request expected")

    with pytest.raises(SourceError) as info:
        _ach(handler, config, store_id)
    assert info.value.code == code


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
        (200, {"playerstats": {}}, "steam_bad_response"),
        (200, {"playerstats": {"achievements": [], "success": False}}, "steam_bad_response"),
        (200, {"playerstats": {"achievements": [{"apiname": "A", "name": "No state"}], "success": True}}, "steam_bad_response"),
        (200, {"playerstats": {"achievements": [{"apiname": "A", "achieved": 2}], "success": True}}, "steam_bad_response"),
    ],
)
def test_achievement_failures_are_stable_codes_that_never_leak_the_key(status, payload, code):
    with pytest.raises(SourceError) as info:
        _ach(respond(status, payload))
    assert info.value.code == code
    text = f"{info.value.code} {info.value.message}"
    assert KEY not in text and "api.steampowered.com" not in text


def test_an_oversize_achievement_body_is_refused():
    with pytest.raises(SourceError) as info:
        _ach(respond(content=b"x" * (MAX_BODY_BYTES + 1)))
    assert info.value.code == "steam_bad_response"


def _steam_stats(tmp_path, app="440", account=91259273, mine=None, schema=None, raw=None):
    """A Steam folder with the client's stats cache for one app (binary VDF, as Steam writes it)."""
    import vdf

    (tmp_path / "steamapps").mkdir(exist_ok=True)
    stats = tmp_path / "appcache" / "stats"
    stats.mkdir(parents=True, exist_ok=True)
    (stats / f"UserGameStats_{account}_{app}.bin").write_bytes(raw if raw is not None else vdf.binary_dumps({"cache": mine}))
    (stats / f"UserGameStatsSchema_{app}.bin").write_bytes(vdf.binary_dumps({app: {"stats": schema}}))
    return {"steam_dir": str(tmp_path), "steam_id": str(76561197960265728 + account)}


def _bits(*names):
    return {"type": "ACHIEVEMENTS", "bits": {str(i): {"name": n, "display": {"name": {"english": f"Name {n}", "token": "T"}, "desc": {"english": f"Does {n}"}, **({"hidden": "1"} if n == "HID" else {})}} for i, n in enumerate(names)}}


def _no_request(request):
    raise AssertionError("the local cache needs no request")


def test_the_steam_clients_own_stats_cache_answers_without_a_key_or_a_request(tmp_path):
    config = _steam_stats(
        tmp_path,
        schema={"1": {"type": "INT", "name": "KILLS"}, "8": _bits("A", "B", "C"), "9": _bits("HID", "E")},
        mine={"crc": 1, "8": {"data": 0b101, "AchievementTimes": {"0": 1436938077, "2": 1437127179}}, "9": {"data": -2147483647}},  # stat 9: bit 0 and bit 31 set, no times
    )
    found = _ach(_no_request, config, "440")
    assert [(a.id, a.unlocked_at) for a in found] == [("A", "2015-07-15T05:27:57Z"), ("B", None), ("C", "2015-07-17T09:59:39Z"), ("HID", ""), ("E", None)]
    assert found[0].name == "Name A" and found[0].description == "Does A" and [a.hidden for a in found] == [False, False, False, True, False]


def test_a_time_alone_or_a_bit_alone_marks_an_achievement_unlocked_and_another_users_file_is_not_read(tmp_path):
    config = _steam_stats(tmp_path, schema={"2": _bits("A", "B")}, mine={"2": {"data": 0b10, "AchievementTimes": {"0": 1436938077}}})
    assert [a.unlocked_at is not None for a in _ach(_no_request, config, "440")] == [True, True]
    other = dict(config, steam_id=str(76561197960265728 + 5))  # a file exists for another account only
    assert _ach(_no_request, other, "440") == []


def test_without_a_cache_a_key_asks_steam_and_without_a_key_there_is_nothing_to_show_yet(tmp_path):
    config = _steam_stats(tmp_path, schema={"2": _bits("A")}, mine={"2": {"data": 1}})
    (tmp_path / "appcache" / "stats" / "UserGameStats_91259273_440.bin").unlink()  # Steam has not written this game's file
    assert _ach(_no_request, config, "440") == []
    asked = []

    def web(request):
        asked.append(request.url.path)
        return httpx.Response(200, json=_stats([{"apiname": "W", "achieved": 0, "name": "Web", "description": ""}]))

    keyed = dict(config, api_key="A" * 32)
    assert [a.id for a in _ach(web, keyed, "440")] == ["W"] and len(asked) == 1


def test_a_cache_that_is_there_wins_over_a_key(tmp_path):
    config = dict(_steam_stats(tmp_path, schema={"2": _bits("A")}, mine={"2": {"data": 1}}), api_key="A" * 32)
    assert [a.id for a in _ach(_no_request, config, "440")] == ["A"]


@pytest.mark.parametrize("mine", [
    {"2": {"data": "1"}},  # an unlock state of the wrong type is not read as locked
    {"2": {"data": 1, "AchievementTimes": "x"}},
    {"2": 5},
])
def test_a_cache_that_is_there_but_not_as_expected_is_never_taken_for_an_empty_or_locked_list(tmp_path, mine):
    config = _steam_stats(tmp_path, schema={"2": _bits("A")}, mine=mine)
    with pytest.raises(SourceError) as error:
        _ach(_no_request, config, "440")
    assert error.value.code == "steam_cache_unreadable"  # so a refresh keeps what was stored
    asked = []

    def web(request):
        asked.append(1)
        return httpx.Response(200, json=_stats([{"apiname": "W", "achieved": 1, "unlocktime": 5, "name": "Web", "description": ""}]))

    assert [a.id for a in _ach(web, dict(config, api_key="A" * 32), "440")] == ["W"] and asked  # a key asks Steam instead


def test_a_half_written_or_unexpected_cache_is_unreadable_not_empty(tmp_path):
    config = _steam_stats(tmp_path, schema={"2": _bits("A")}, mine={"2": {"data": 1}})
    cache = tmp_path / "appcache" / "stats"
    for raw in (b"\x00cache\x00\x02crc\x00\x01", b"\x00cache\x00\x07x\x00\x01\x02", b"not vdf at all"):  # cut off in the middle of a value, or no VDF
        (cache / "UserGameStats_91259273_440.bin").write_bytes(raw)
        with pytest.raises(SourceError) as error:
            _ach(_no_request, config, "440")
        assert error.value.code == "steam_cache_unreadable"
    for schema in (
        {"2": {"type": "ACHIEVEMENTS", "bits": {"40": {"name": "X"}}}},  # a bit a stat cannot hold
        {"2": _bits("A"), "3": {"type": 4, "bits": {"0": {"name": "Y"}}}},  # a bank of a kind this does not know
        {"\u00b2": _bits("A"), "2": {"type": "ACHIEVEMENTS", "bits": {"\u00b2": {"name": "X"}}}},  # keys that are not plain digits
    ):
        wide = _steam_stats(tmp_path, schema=schema, mine={"2": {"data": 1}})
        with pytest.raises(SourceError) as error:
            _ach(_no_request, wide, "440")
        assert error.value.code == "steam_cache_unreadable"


def test_a_configured_steam_id_that_is_no_id_never_picks_another_users_file(tmp_path):
    config = _steam_stats(tmp_path, schema={"2": _bits("A")}, mine={"2": {"data": 1}})
    (tmp_path / "userdata" / "91259273").mkdir(parents=True)  # the only user on this machine
    (tmp_path / "userdata" / "\u00b2").mkdir()  # not an account folder
    assert [a.id for a in _ach(_no_request, dict(config, steam_id=""), "440")] == ["A"]  # no id set: the only user
    with pytest.raises(SourceError) as error:
        _ach(_no_request, dict(config, steam_id="1234"), "440")
    assert error.value.code == "invalid_config"


def test_a_translation_is_used_when_the_english_text_is_blank(tmp_path):
    schema = {"2": {"type": "ACHIEVEMENTS", "bits": {"0": {"name": "A", "display": {"name": {"english": " \n", "token": "T", "french": "Terminer"}}}}}}
    config = _steam_stats(tmp_path, schema=schema, mine={"2": {"data": 0}})
    assert _ach(_no_request, config, "440")[0].name == "Terminer"


def test_the_only_user_found_for_the_cache_is_the_one_asked_about_at_steam(tmp_path):
    config = _steam_stats(tmp_path, schema={"2": _bits("A")}, mine={"2": {"data": 1}})
    (tmp_path / "userdata" / "91259273").mkdir(parents=True)
    (tmp_path / "appcache" / "stats" / "UserGameStats_91259273_440.bin").unlink()
    seen = []

    def web(request):
        seen.append(request.url.params["steamid"])
        return httpx.Response(200, json=_stats([]))

    _ach(web, dict(config, steam_id="", api_key="A" * 32), "440")
    assert seen == [str(76561197960265728 + 91259273)]
