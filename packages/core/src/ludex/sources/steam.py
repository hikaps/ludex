"""Steam ownership source with two modes chosen by the account config.

With an ``api_key`` the Web API ``IPlayerService/GetOwnedGames`` returns the whole library
(complete: missing games are marked removed). Without a key the local Steam folder is read:
installed games (manifests) plus licensed games from the client cache (``steam_cache``). That is
``complete=False``: nothing is ever removed. The local layout
(``steamapps/libraryfolders.vdf``, ``appmanifest_*.acf``, ``config/loginusers.vdf``) is from public
documentation of the Steam client, not verified against a live install.

Endpoint assumption: the response shape (``{"response": {"game_count": N, "games": [...]}}``) and
the private-profile behavior (an empty ``{"response": {}}``) come from the public Web API docs and
are not live-verified. An empty ``response`` is treated as a private profile and raises, because
it cannot be told apart from a failed fetch; only an explicit ``game_count: 0`` is an empty library.
"""
from __future__ import annotations

from urllib.parse import quote, urlsplit

import json
import os
import re
import signal
import threading
import time
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import vdf

from .. import __version__
from ..plugins import MAX_COVER_BYTES, Command, CommandContext, CommandResult, ConfigField, FetchResult, GameContext, GameLocation, GameTab, Metadata, OwnedGame, PlayRecord, Provider, SearchHit, SourceError, TabPage, TabRequest, ViewDetail, ViewRow, ViewTable
from .procs import command_lines
from .steam_cache import cached_games

DEFAULT_BASE_URL = "https://api.steampowered.com"
MAX_BODY_BYTES = 8 * 1024 * 1024
_STEAM_ID = re.compile(r"\d{17}")
_API_KEY = re.compile(r"[0-9A-Fa-f]{32}")
_STEAM_DIRS = (
    "~/.local/share/Steam",
    "~/.var/app/com.valvesoftware.Steam/.local/share/Steam",
    "~/.steam/steam",
)
_TOOLS = re.compile(r"(Proton|Steam Linux Runtime|Steamworks Common Redistributables)")
_MAX_VDF_BYTES = 1024 * 1024
_MAX_LOCALCONFIG_BYTES = 16 * 1024 * 1024  # holds a line per app and setting; far larger than a manifest
_STEAM_ID_BASE = 76561197960265728  # SteamID64 minus this is the account id that names the userdata folder


def _bad_response() -> SourceError:
    return SourceError("steam_bad_response", "Steam returned an unexpected response")


def _read_body(response: httpx.Response) -> bytes:
    chunks: list[bytes] = []
    size = 0
    for chunk in response.iter_bytes():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            raise _bad_response()
        chunks.append(chunk)
    return b"".join(chunks)


def _request(client: httpx.Client, base_url: str, params: dict[str, str], path: str = "IPlayerService/GetOwnedGames/v0001/", also: tuple[int, ...] = (), headers: dict[str, str] | None = None) -> bytes:
    url = f"{base_url.rstrip('/')}/{path}"
    try:
        with client.stream("GET", url, params=params, headers=headers) as response:
            status = response.status_code
            if status == 403 and 403 in also:  # Steam answers a private profile with 403 and says so in the body
                body = _read_body(response)
                if b"not public" in body.lower():
                    return body
            if status in (401, 403):
                raise SourceError("steam_auth_failed", "Steam rejected the API key or SteamID")
            if status == 429:
                raise SourceError("steam_rate_limited", "Steam rate limit reached; try again later")
            if status != 200 and status not in also:
                raise SourceError("steam_unavailable", "Steam is unavailable")
            return _read_body(response)
    except httpx.HTTPError:
        raise SourceError("steam_unavailable", "Steam is unavailable") from None


def _parse(body: bytes) -> list[OwnedGame]:
    try:
        payload = json.loads(body)
    except ValueError:
        raise _bad_response() from None
    if not isinstance(payload, dict) or not isinstance(payload.get("response"), dict):
        raise _bad_response()
    data: dict[str, Any] = payload["response"]
    count = data.get("game_count")
    games = data.get("games")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool)):
        raise _bad_response()
    if games is None:
        if count is None:
            raise SourceError(
                "profile_private",
                "Steam returned no game list; set Game details to public in your Steam privacy settings",
            )
        if count != 0:
            raise _bad_response()
        return []
    if not isinstance(games, list) or (count is not None and count != len(games)):
        raise _bad_response()
    owned: list[OwnedGame] = []
    for entry in games:
        if not isinstance(entry, dict):
            raise _bad_response()
        appid = entry.get("appid")
        if not isinstance(appid, int) or isinstance(appid, bool) or appid <= 0:
            raise _bad_response()
        name = entry.get("name")
        title = name.strip() if isinstance(name, str) else ""
        owned.append(OwnedGame("steam", str(appid), title or f"Steam app {appid}", entry))
    return owned


def fetch_owned(
    config: Mapping[str, str],
    *,
    client: httpx.Client | None = None,
    base_url: str = DEFAULT_BASE_URL,
) -> list[OwnedGame]:
    steam_id = config.get("steam_id")
    api_key = config.get("api_key")
    if (
        not isinstance(steam_id, str)
        or not isinstance(api_key, str)
        or not _STEAM_ID.fullmatch(steam_id)
        or not _API_KEY.fullmatch(api_key)
    ):
        raise SourceError("invalid_config", "steam_id must be 17 digits and api_key 32 hex characters")
    params = {
        "key": api_key,
        "steamid": steam_id,
        "include_appinfo": "1",
        "include_played_free_games": "1",
        "format": "json",
    }
    if client is not None:
        return _parse(_request(client, base_url, params))
    with httpx.Client(
        timeout=httpx.Timeout(connect=10.0, read=30.0, write=10.0, pool=10.0),
        follow_redirects=False,
        trust_env=False,
        headers={"User-Agent": f"ludex/{__version__}"},
    ) as own:
        return _parse(_request(own, base_url, params))


_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]+")


def _line(value: object) -> str:
    return _CONTROL.sub(" ", value).strip() if isinstance(value, str) else ""


def _achievements(config: Mapping[str, str], app_id: str, client: httpx.Client | None, base_url: str) -> list[dict[str, Any]]:
    """The player's achievements for one app, unlocked newest first and then locked in Steam's order."""
    api_key = config.get("api_key")
    steam_id = config.get("steam_id")
    if not steam_id:
        try:
            steam_id = _detect_steam_id(_steam_dir(config))
        except SourceError:
            steam_id = None
    if not (isinstance(api_key, str) and _API_KEY.fullmatch(api_key) and isinstance(steam_id, str) and _STEAM_ID.fullmatch(steam_id)):
        raise SourceError("invalid_config", "steam_id must be 17 digits and api_key 32 hex characters")
    params = {"appid": app_id, "steamid": steam_id, "l": "english", "format": "json"}
    headers = {"x-webapi-key": api_key}  # a header keeps the key out of URLs that clients may log
    path = "ISteamUserStats/GetPlayerAchievements/v1/"
    if client is not None:
        body = _request(client, base_url, params, path, (400, 403), headers)
    else:
        with httpx.Client(
            timeout=httpx.Timeout(connect=10.0, read=30.0, write=10.0, pool=10.0),
            follow_redirects=False,
            trust_env=False,
            headers={"User-Agent": f"ludex/{__version__}"},
        ) as own:
            body = _request(own, base_url, params, path, (400, 403), headers)
    try:
        stats = json.loads(body)["playerstats"]
    except (ValueError, KeyError, TypeError):
        raise _bad_response() from None
    if not isinstance(stats, dict):
        raise _bad_response()
    entries = stats.get("achievements")
    if entries is None:
        error = str(stats.get("error", "")).lower()
        if "not public" in error:
            raise SourceError("profile_private", "Steam returned no achievements; set Game details to public in your Steam privacy settings")
        if stats.get("success") is False and "no stats" not in error:
            raise SourceError("steam_unavailable", "Steam is unavailable")
        return []  # a game without achievements
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise _bad_response()
    found = []
    for index, entry in enumerate(entries):
        unlocked = entry.get("achieved") == 1
        stamp = entry.get("unlocktime")
        when = int(stamp) if unlocked and isinstance(stamp, int) and not isinstance(stamp, bool) and stamp > 0 else 0
        name = _line(entry.get("name")) or _line(entry.get("apiname")) or f"Achievement {index + 1}"
        found.append({"id": str(index), "name": name, "description": _line(entry.get("description")), "unlocked": unlocked, "when": when})
    found.sort(key=lambda e: (not e["unlocked"], -e["when"]))
    return found


def _when(entry: dict[str, Any]) -> str:
    if not entry["unlocked"]:
        return "Locked"
    if not entry["when"]:
        return "Unlocked"
    try:
        return datetime.fromtimestamp(entry["when"], timezone.utc).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return "Unlocked"


def achievements_tab(config: Mapping[str, str], app_id: str, *, client: httpx.Client | None = None, base_url: str = DEFAULT_BASE_URL) -> GameTab:
    """The Achievements tab of one app: one Web API call (made on first use and kept), then paged and searched locally."""
    cache: list[list[dict[str, Any]]] = []
    lock = threading.Lock()

    def page(request: TabRequest) -> TabPage:
        with lock:  # a second request during the first load waits for it instead of calling Steam again
            if not cache:
                cache.append(_achievements(config, app_id, client, base_url))
            everything = cache[0]
        if not everything:
            return TabPage((ViewDetail((("Achievements", "This game has no achievements."),)),), False, 0)
        needle = request.query.casefold()
        shown = [e for e in everything if not needle or needle in e["name"].casefold() or needle in e["description"].casefold()]
        chunk = shown[request.offset:request.offset + request.limit]
        unlocked = sum(1 for e in everything if e["unlocked"])
        rows = tuple(ViewRow(e["id"], (e["name"], e["description"] or "-", _when(e))) for e in chunk)
        return TabPage(
            (ViewDetail((("Unlocked", f"{unlocked} of {len(everything)}"),)), ViewTable(("Achievement", "Description", "Unlocked"), rows)),
            request.offset + len(chunk) < len(shown),
            len(shown),
        )

    return GameTab("achievements", "Achievements", page, searchable=True)


def _load_vdf(path: Path, limit: int = _MAX_VDF_BYTES) -> dict[str, Any]:
    try:
        if path.stat().st_size > limit:
            return {}
        with path.open(encoding="utf-8", errors="replace") as handle:
            return vdf.load(handle)
    except (OSError, SyntaxError, ValueError):
        return {}


def _steam_dir(config: Mapping[str, str]) -> Path:
    explicit = config.get("steam_dir")
    for candidate in (explicit,) if explicit else _STEAM_DIRS:
        path = Path(candidate).expanduser()
        if (path / "steamapps").is_dir():
            return path
    raise SourceError("steam_not_found", "Steam folder not found; set steam_dir to your Steam directory")


def _detect_steam_id(steam_dir: Path) -> str | None:
    users = _load_vdf(steam_dir / "config" / "loginusers.vdf").get("users")
    if not isinstance(users, dict):
        return None
    ids = [key for key in users if _STEAM_ID.fullmatch(key)]
    recent = [key for key in ids if isinstance(users[key], dict) and users[key].get("MostRecent") == "1"]
    pick = recent or ids
    return pick[0] if len(pick) == 1 else None


def _libraries(steam_dir: Path) -> list[Path]:
    libraries = [steam_dir]
    folders = _load_vdf(steam_dir / "steamapps" / "libraryfolders.vdf").get("libraryfolders")
    if isinstance(folders, dict):
        libraries += [Path(v["path"]) for v in folders.values() if isinstance(v, dict) and isinstance(v.get("path"), str)]
    return libraries


def installed(config: Mapping[str, str]) -> set[str]:
    """App ids whose manifest says fully installed (StateFlags bit 4; a missing flag counts as installed)."""
    found: set[str] = set()
    for library in _libraries(_steam_dir(config)):
        for manifest in (library / "steamapps").glob("appmanifest_*.acf"):
            state = _load_vdf(manifest).get("AppState")
            if not isinstance(state, dict) or not str(state.get("appid", "")).isdigit() or int(state["appid"]) <= 0:
                continue
            flags = str(state.get("StateFlags", "4"))
            if flags.isdigit() and int(flags) & 4:
                found.add(str(int(state["appid"])))
    return found


def _child(node: object, name: str) -> dict[str, Any]:
    """``node[name]`` ignoring the key's case (Steam has written both ``Steam`` and ``steam``); ``{}`` when absent."""
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str) and key.lower() == name and isinstance(value, dict):
                return value
    return {}


def playtime(config: Mapping[str, str]) -> dict[str, PlayRecord]:
    """What Steam recorded per app in the account's ``localconfig.vdf`` (``Playtime`` minutes, ``LastPlayed`` unix time).

    Steam writes the file itself, also for games started outside ludex. The user folder is the account's SteamID64
    (config or detected), else the only folder under ``userdata``; with several and no id nothing can be chosen.
    """
    steam_dir = _steam_dir(config)
    steam_id = config.get("steam_id") or _detect_steam_id(steam_dir)
    if steam_id and _STEAM_ID.fullmatch(steam_id):
        folder = steam_dir / "userdata" / str(int(steam_id) - _STEAM_ID_BASE)
    else:
        users = [p for p in (steam_dir / "userdata").glob("*") if p.is_dir() and p.name.isdigit() and p.name != "0"]
        if len(users) != 1:
            raise SourceError("steam_user_unknown", "cannot tell which Steam user to read play time for; set steam_id")
        folder = users[0]
    path = folder / "config" / "localconfig.vdf"
    if not path.is_file():
        raise SourceError("steam_no_localconfig", "Steam has no local play time for this user yet")
    apps = _child(_child(_child(_child(_load_vdf(path, _MAX_LOCALCONFIG_BYTES), "userlocalconfigstore"), "software"), "valve"), "steam")
    apps = _child(apps, "apps")
    found: dict[str, PlayRecord] = {}
    for app_id, entry in apps.items():
        if not isinstance(entry, dict) or not str(app_id).isdigit():
            continue
        minutes, last = str(entry.get("Playtime", "0")), str(entry.get("LastPlayed", "0"))
        if not minutes.isdigit() or not last.isdigit():
            continue
        when = datetime.fromtimestamp(int(last), timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z") if 0 < int(last) < 4102444800 else None
        if int(minutes) or when:
            found[str(int(app_id))] = PlayRecord(int(minutes), when)
    return found


def _local(steam_dir: Path) -> list[OwnedGame]:
    libraries = _libraries(steam_dir)
    games: dict[str, OwnedGame] = {
        str(app_id): OwnedGame("steam", str(app_id), name, {"installed": False})
        for app_id, name in cached_games(steam_dir).items()
        if not _TOOLS.match(name)
    }
    for library in libraries:
        for manifest in sorted((library / "steamapps").glob("appmanifest_*.acf")):
            state = _load_vdf(manifest).get("AppState")
            if not isinstance(state, dict) or not str(state.get("appid", "")).isdigit() or int(state["appid"]) <= 0:
                continue
            appid = str(int(state["appid"]))
            name = state.get("name")
            title = name.strip() if isinstance(name, str) else ""
            if _TOOLS.match(title):
                continue
            # ponytail: local refresh overwrites raw_json with this stub; API-only fields return on the next API import
            games[appid] = OwnedGame("steam", appid, title or f"Steam app {appid}", {"installed": True})
    return list(games.values())


STORE_SEARCH_URL = "https://store.steampowered.com/api/storesearch/"


def search(query: str, *, url: str = STORE_SEARCH_URL, client: httpx.Client | None = None) -> list[SearchHit]:
    """Steam store catalog search (public endpoint, no key). Prices are US storefront prices."""
    own = client is None
    client = client or httpx.Client(timeout=10.0, headers={"User-Agent": f"ludex/{__version__}"})
    try:
        with client.stream("GET", url, params={"term": query, "l": "english", "cc": "us"}) as response:
            if response.status_code == 429:
                raise SourceError("steam_rate_limited", "Steam rate limit reached; try again later")
            if response.status_code != 200:
                raise SourceError("steam_unavailable", "Steam is unavailable")
            body = _read_body(response)
    except httpx.HTTPError:
        raise SourceError("steam_unavailable", "Steam is unavailable") from None
    finally:
        if own:
            client.close()
    try:
        items = json.loads(body)["items"]
    except (ValueError, KeyError, TypeError):
        raise _bad_response() from None
    if not isinstance(items, list):
        raise _bad_response()
    hits: list[SearchHit] = []
    for item in items:
        if not isinstance(item, dict) or item.get("type") != "app" or not isinstance(item.get("name"), str):
            continue
        app_id = item.get("id")
        if not isinstance(app_id, int) or isinstance(app_id, bool) or app_id <= 0:
            continue
        price = item.get("price")
        label = None
        if isinstance(price, dict) and isinstance(price.get("final"), int) and isinstance(price.get("currency"), str):
            label = f"{price['final'] / 100:.2f} {price['currency']}"
        hits.append(SearchHit("steam", str(app_id), item["name"], f"https://store.steampowered.com/app/{app_id}", label))
    return hits


APP_DETAILS_URL = "https://store.steampowered.com/api/appdetails"


def metadata(store_id: str, *, url: str = APP_DETAILS_URL, client: httpx.Client | None = None) -> Metadata | None:
    """Steam store details for one app (public endpoint, no key); ``None`` when Steam has no entry."""
    own = client is None
    client = client or httpx.Client(timeout=10.0, headers={"User-Agent": f"ludex/{__version__}"})
    try:
        with client.stream("GET", url, params={"appids": store_id, "l": "english"}) as response:
            if response.status_code == 429:
                raise SourceError("steam_rate_limited", "Steam rate limit reached; try again later")
            if response.status_code != 200:
                raise SourceError("steam_unavailable", "Steam is unavailable")
            body = _read_body(response)
    except httpx.HTTPError:
        raise SourceError("steam_unavailable", "Steam is unavailable") from None
    finally:
        if own:
            client.close()
    try:
        entry = json.loads(body)[store_id]
    except (ValueError, KeyError, TypeError):
        raise _bad_response() from None
    if not isinstance(entry, dict):
        raise _bad_response()
    data = entry.get("data")
    if not entry.get("success") or not isinstance(data, dict):
        return None

    def names(value: object, key: str | None = None) -> tuple[str, ...]:
        items = value if isinstance(value, list) else []
        return tuple(x if key is None else x.get(key) for x in items if isinstance(x, str if key is None else dict) and isinstance(x if key is None else x.get(key), str))

    description = data.get("short_description")
    released = data.get("release_date")
    return Metadata(
        description if isinstance(description, str) and description else None,
        names(data.get("genres"), "description"),
        names(data.get("developers")),
        released.get("date") if isinstance(released, dict) and isinstance(released.get("date"), str) and released["date"] else None,
    )


COVER_BASE_URL = "https://cdn.cloudflare.steamstatic.com/steam/apps"
_COVER_FILES = ("library_600x900.jpg", "header.jpg")  # portrait art, else the store banner


_RAW = {"Accept-Encoding": "identity"}  # an image is already compressed; never let a response inflate past the cap


def _image(client: httpx.Client, url: str) -> bytes | None:
    """One image, at most ``MAX_COVER_BYTES``; ``None`` when Steam has no such file."""
    with client.stream("GET", url, headers=_RAW) as response:
        if response.status_code in (403, 404):
            return None
        if response.status_code != 200:
            raise SourceError("steam_unavailable", "Steam is unavailable")
        body = bytearray()
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            raise _bad_response()
        for chunk in response.iter_raw():
            body += chunk
            if len(body) > MAX_COVER_BYTES:
                raise _bad_response()
        return bytes(body)


def _store_header(client: httpx.Client, store_id: str, url: str) -> str | None:
    """The banner link in the store entry. Newer apps keep their art under a hashed path that only the entry names."""
    with client.stream("GET", url, params={"appids": store_id, "filters": "basic"}) as response:
        if response.status_code != 200:
            return None
        body = _read_body(response)
    try:
        link = json.loads(body)[store_id]["data"]["header_image"]
    except (ValueError, KeyError, TypeError):
        return None
    parts = urlsplit(link) if isinstance(link, str) else None
    # only Steam's own image hosts, over https
    return link if parts and parts.scheme == "https" and (parts.hostname or "").endswith(".steamstatic.com") else None


def cover(store_id: str, *, base_url: str = COVER_BASE_URL, details_url: str = APP_DETAILS_URL, client: httpx.Client | None = None) -> bytes | None:
    """Steam's public library art for one app (no key); ``None`` when Steam has no image for it."""
    if not store_id.isascii() or not store_id.isdigit():
        return None
    own = client is None
    client = client or httpx.Client(timeout=10.0, headers={"User-Agent": f"ludex/{__version__}"})
    try:
        for name in _COVER_FILES:
            found = _image(client, f"{base_url}/{store_id}/{name}")
            if found is not None:
                return found
        link = _store_header(client, store_id, details_url)
        return _image(client, link) if link else None
    except httpx.HTTPError:
        raise SourceError("steam_unavailable", "Steam is unavailable") from None
    finally:
        if own:
            client.close()


def fetch(config: Mapping[str, str]) -> FetchResult:
    if config.get("api_key"):
        steam_id = config.get("steam_id")
        if not steam_id:
            try:
                steam_id = _detect_steam_id(_steam_dir(config))
            except SourceError:
                steam_id = None
        return FetchResult(fetch_owned({**config, "steam_id": steam_id or ""}), True, "api")
    return FetchResult(_local(_steam_dir(config)), False, "local")


def running(config: Mapping[str, str]) -> set[str]:
    """The app ids Steam is running: every game runs under ``reaper SteamLaunch AppId=<id> -- ...``."""
    found: set[str] = set()
    for argv in command_lines():
        if "SteamLaunch" in argv:
            found.update(arg[6:] for arg in argv if arg.startswith("AppId=") and arg[6:].isdigit())
    return found


def game_location(config: Mapping[str, str], store_id: str) -> GameLocation:
    """The game's folder under its library's ``steamapps/common`` (the manifest's ``installdir``) and the Proton prefix Steam keeps in ``compatdata`` (present once the game has run through Proton)."""
    if not (store_id.isascii() and store_id.isdigit() and len(store_id) <= 12):
        raise SourceError("not_launchable", "this Steam game id is not valid")
    app_id = str(int(store_id))
    fallback: GameLocation | None = None
    for library in _libraries(_steam_dir(config)):
        steamapps = library / "steamapps"
        state = _load_vdf(steamapps / f"appmanifest_{app_id}.acf").get("AppState")
        name = state.get("installdir") if isinstance(state, dict) else None
        if isinstance(name, str) and name and name not in (".", "..") and "/" not in name and "\\" not in name:
            folder, prefix = steamapps / "common" / name, steamapps / "compatdata" / app_id / "pfx"
            found = GameLocation(folder if folder.is_dir() else None, prefix if prefix.is_dir() else None)
            if found.folder is not None:
                return found
            fallback = fallback or found  # a stale manifest in one library must not hide a live install in another
    if fallback is None:
        raise SourceError("not_launchable", "Steam has no install record for this game")
    return fallback


def game_tabs(store: str, store_id: str, context: GameContext, config: Mapping[str, str]) -> list[GameTab]:
    """Steam's own games get an Achievements tab when the account has a Web API key."""
    if store != "steam" or not (store_id.isascii() and store_id.isdigit() and len(store_id) <= 12) or not config.get("api_key"):
        return []
    return [achievements_tab(config, str(int(store_id)))]


_PID_FILE = "~/.steam/steam.pid"
_STOP_WAIT_S = 15.0


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        return Path(f"/proc/{pid}/stat").read_text(errors="replace").rpartition(")")[2].split()[:1] != ["Z"]  # a zombie has exited
    except OSError:
        return False


def restart_client(context: CommandContext, args: Sequence[str]) -> CommandResult:
    """Stop the running Steam client so the next launch starts it fresh.

    A long-running client can stop acting on ``steam://`` requests (they are accepted and ignored) while its
    window keeps working; only a new client handles them again. The pid comes from Steam's own pid file and
    must still be a process named ``steam``. It is asked to quit (SIGTERM) and killed if it has not after 15 s.
    """
    if args:
        raise SourceError("usage", "restart-client takes no arguments")
    try:
        pid = int(Path(_PID_FILE).expanduser().read_text().strip())
        name = Path(f"/proc/{pid}/comm").read_text().strip()
    except (OSError, ValueError):
        return CommandResult({"stopped": False}, "Steam is not running")
    if pid <= 1 or name != "steam":
        return CommandResult({"stopped": False}, "Steam is not running")
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + _STOP_WAIT_S
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    killed = _alive(pid)
    if killed:
        os.kill(pid, signal.SIGKILL)
    return CommandResult({"stopped": True, "killed": killed}, "Steam stopped; the next launch starts it again" + (" (it had to be killed)" if killed else ""))


PLUGIN = Provider(
    name="steam",
    help="Steam library: Web API with a key (full, needs public game details), otherwise the local Steam folder (installed and cached licensed games)",
    config_fields=(
        ConfigField("api_key", "Steam Web API key; blank to read the local Steam folder only", secret=True, optional=True),
        ConfigField("steam_id", "SteamID64; blank to detect from the local Steam folder", optional=True),
        ConfigField("steam_dir", "Steam folder; blank to auto-detect", optional=True),
    ),
    fetch=fetch,
    installed=installed,
    playtime=playtime,
    running=running,
    search=search,
    metadata=metadata,
    cover=cover,
    match=search,
    install_url=lambda store_id: f"steam://install/{quote(store_id, safe='')}",
    launch_url=lambda store_id: f"steam://rungameid/{quote(store_id, safe='')}",
    game_location=game_location,
    game_tabs=game_tabs,
    commands=(Command("restart-client", "stop the running Steam client; use it when launches are ignored (the next launch starts Steam again)", restart_client),),
)
