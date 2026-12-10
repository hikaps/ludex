from __future__ import annotations

import argparse
import csv
import io
import getpass
import glob
import json
import os
import shlex
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

from ludex import __version__
from ludex.account_setup import create_account, delete_account
from ludex.achievements import DEFAULT_LIMIT, SORTS, game_achievements, get_achievement_sync, library_achievements, set_achievement_sync, sync_achievements
from ludex.accounts import get_account, list_accounts, update_account
from ludex.provider_settings import describe, field_for, set_value
from ludex.errors import LudexError
from ludex.game_settings import default_download_dir, get_download_dir, get_prefix_root, get_settings, pick_copy, set_download_dir, set_prefix_root, update_settings
from ludex.plugin_manager import CHANNELS, add_plugin, list_plugins, remove_plugin, set_plugin_enabled, update_core, update_plugins
from ludex.runners import find_runners
from ludex.find import find_games, owned_keys
from ludex.installed import installed_keys
from ludex.executables import find_executables
from ludex.acquire import acquire_game, download_game, format_acquired, job_reporter
from ludex.jobs import Job, eta_seconds, list_jobs, progress, progress_line, stop_job
from ludex.running import stop_running_game
from ludex.playtime import Played, describe_played, epoch, play_stats
from ludex.actions import list_actions, run_action
from ludex.game_tabs import PAGE_LIMIT, fetch_game_tab, get_game_tab, list_game_tabs, page_data
from ludex.launch import install_game, launch_game, prepare_install, prepare_launch
from ludex.details import fetch_missing_details, games_without_details
from ludex.library import resolve_game, export_games, dismiss_review, get_game, list_games, list_genres, list_review, merge_games, run_import
from ludex.loader import load_providers
from ludex.plugin_commands import run_command
from ludex.plugin_views import fetch_view, get_view, list_views
from ludex.refresh import get_auto_refresh, set_auto_refresh
from ludex.metadata import cached_match, choose_match, clear_match, default_query, game_metadata, match_candidates, merge_matched, get_auto_details, get_auto_match, set_auto_details, set_auto_match
from ludex.paths import state_paths
from ludex.plugins import Provider, ViewTable
from ludex.storage import connect, writer_lock
from ludex.switches import SWITCHES, get_switch, set_switch


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ludex", description="Headless library of the games you own across stores.")
    parser.add_argument("--version", action="version", version=f"ludex {__version__}")
    parser.add_argument("--json", action="store_true", help="machine-readable output (before the subcommand)")
    commands = parser.add_subparsers(dest="command", metavar="command")

    commands.add_parser("providers", help="list available providers and their capabilities")

    account = commands.add_parser("account", help="manage store accounts")
    account_commands = account.add_subparsers(dest="account_command", metavar="action")
    add = account_commands.add_parser("add", help="add an account")
    add.add_argument("source")
    add.add_argument("name")
    add.add_argument("--set", dest="fields", action="append", default=[], metavar="KEY=VALUE", help="non-secret field value")
    change = account_commands.add_parser("set", help="change an account's settings (its games are kept; import again afterwards)")
    change.add_argument("name")
    change.add_argument("--set", dest="fields", action="append", default=[], metavar="KEY=VALUE", help="non-secret field value")
    change.add_argument("--secret", dest="secrets", action="append", default=[], metavar="KEY", help="read this secret field from the prompt or stdin")
    change.add_argument("--unset", dest="unset", action="append", default=[], metavar="KEY", help="remove an optional field")
    account_commands.add_parser("ls", help="list accounts")
    remove = account_commands.add_parser("rm", help="remove an account")
    remove.add_argument("name")

    plugin = commands.add_parser("plugin", help="manage plugins installed by ludex (one folder each in the state directory)")
    plugin_commands = plugin.add_subparsers(dest="plugin_command", metavar="action")
    plugin_add = plugin_commands.add_parser("add", help="install a plugin (a package name, URL or path; it runs with your permissions)")
    plugin_add.add_argument("spec")
    plugin_commands.add_parser("ls", help="list installed plugins")
    plugin_rm = plugin_commands.add_parser("rm", help="remove a plugin (its accounts and games stay until 'account rm')")
    plugin_rm.add_argument("name")
    for action, text in (("enable", "load a disabled plugin again"), ("disable", "keep a plugin installed but do not load it")):
        plugin_commands.add_parser(action, help=text).add_argument("name")
    plugin_up = plugin_commands.add_parser("update", help="reinstall plugins from the spec they were added with")
    plugin_up.add_argument("name", nargs="?", help="one plugin (default: all)")
    plugin_view = plugin_commands.add_parser("view", help="list the views plugins contribute, or print one (read-only)")
    plugin_view.add_argument("provider", nargs="?", help="a provider (default: all)")
    plugin_view.add_argument("view", nargs="?", help="print this view's table or details")

    update = commands.add_parser("update", help="update ludex itself using the installer's recorded requirements (uv tool or pipx installs)")
    update.add_argument("--channel", choices=CHANNELS, help="stable (PyPI) or beta (rolling release); default: the installed source. Switching needs a uv tool install")
    update.add_argument("--dry-run", action="store_true", help="show the command without running it")

    setup = commands.add_parser("setup", help="guided: add an account for a source and import it")
    setup.add_argument("source", nargs="?")
    setup.add_argument("--name", help="account name (default: the source name)")

    imp = commands.add_parser("import", help="import owned games from an account")
    imp.add_argument("account", nargs="?")
    imp.add_argument("--all", action="store_true", help="import every account")

    listing = commands.add_parser("ls", help="list or search games")
    listing.add_argument("query", nargs="?")
    listing.add_argument("--store")
    listing.add_argument("--account")
    listing.add_argument("--removed", action="store_true", help="include removed games")
    listing.add_argument("--genre", help="only games whose kept details name this genre (see 'ludex genres')")
    listing.add_argument("--installed", action="store_true", help="only games installed on this machine")
    listing.add_argument("--sort", choices=("title", "recent", "played"), default="title", help="title (default), most recently played first, or most played first; the last two show play time")
    listing.add_argument("--limit", type=int, default=50)
    listing.add_argument("--offset", type=int, default=0)

    commands.add_parser("genres", help="list the genres in the kept details of your games, with how many games each has")

    show = commands.add_parser("show", help="show one game")
    show.add_argument("game", help="game id or title")

    find = commands.add_parser("find", help="search the stores' catalogs (uses the network)")
    find.add_argument("query")

    launch = commands.add_parser("launch", help="start a game through its store's client")
    launch.add_argument("game", nargs="?", help="game id or title")
    launch.add_argument("--store", help="store to launch from when several can")
    launch.add_argument("--dry-run", action="store_true", help="show how the game would be started and do not start it")
    launch.add_argument("--status", action="store_true", help="list the games ludex started itself (of the game, when one is named) and whether they still run")
    launch.add_argument("--stop", action="store_true", help="stop the game ludex started, or one its store client runs")

    action = commands.add_parser("action", help="list or run the extra actions plugins offer for a game")
    action.add_argument("game", help="game id or title")
    action.add_argument("action", nargs="?", help="PLUGIN:ID of the action to run (omit to list them)")
    action.add_argument("--store", help="store whose copy to use when the action is offered for several")
    action.add_argument("--dry-run", action="store_true", help="show the command and do not start it")

    tab = commands.add_parser("tab", help="list the tabs plugins add to a game's page, or print one page of a tab (read-only)")
    tab.add_argument("game", help="game id or title")
    tab.add_argument("tab", nargs="?", help="PLUGIN:ID of the tab to print (omit to list them)")
    tab.add_argument("--store", help="store whose copy to use when the tab is offered for several")
    tab.add_argument("--query", default="", help="filter the rows (searchable tabs only)")
    tab.add_argument("--page", type=int, default=1, help=f"page number, {PAGE_LIMIT} rows each (default 1)")

    ach = commands.add_parser("achievements", help="show achievement progress for the library or one game from the local cache, or update it with --sync")
    ach.add_argument("game", nargs="?", help="game id or title (omit to list every game with achievements)")
    ach.add_argument("--sync", action="store_true", help="ask the stores for the achievements that may have changed (a named game is always asked)")
    ach.add_argument("--force", action="store_true", help="with --sync: ask for every game, not only those never asked or played since")
    ach.add_argument("--limit", type=int, help=f"with --sync: ask for at most this many games (default {DEFAULT_LIMIT})")
    ach.add_argument("--sort", choices=SORTS, default="completion", help="order of the list (default completion)")
    ach.add_argument("--incomplete", action="store_true", help="list only games with achievements still locked")

    install = commands.add_parser("install", help="ask the owning store's client to install a game you own")
    install.add_argument("game", nargs="?", help="game id or title")
    install.add_argument("--store", help="store to install from when several can")
    install.add_argument("--dry-run", action="store_true", help="show what would be run and do not start it")
    install.add_argument("--status", action="store_true", help="list installs ludex started (of the game, when one is named) and how far they are")
    install.add_argument("--stop", action="store_true", help="stop the game's running install")

    meta = commands.add_parser("metadata", help="show a game's description, genres and developer (asks the store's plugin once, then keeps the answer)")
    meta.add_argument("game", nargs="?", help="game id or title")
    meta.add_argument("--all", action="store_true", help="ask for the details of every game that has none yet (one request each, can take minutes; the plugins see each game's id or title)")
    meta.add_argument("--refresh", action="store_true", help="ask the plugin again instead of using the kept answer")
    meta.add_argument("--match", action="store_true", help="for a game no store describes, look it up by name in a game database plugin (also on with 'ludex config auto_match yes')")

    match = commands.add_parser("match", help="choose which database entry a game's title and details come from (lists the candidates; --use picks one)")
    match.add_argument("game", help="game id or title")
    match.add_argument("query", nargs="?", help="what to search for (default: the game's folder name without tags and version)")
    match.add_argument("--use", metavar="PLUGIN:ID", help="keep this candidate's title and details for the game")
    match.add_argument("--clear", action="store_true", help="forget the match and go back to the folder name")

    acquire = commands.add_parser("acquire", help="ask a provider to fetch a game into a directory")
    acquire.add_argument("store")
    acquire.add_argument("store_id")
    acquire.add_argument("--to", help="destination directory (default: the download_dir setting)")
    acquire.add_argument("--title", default="", help="game title, if the provider wants one")

    download = commands.add_parser("download", help="like acquire, in the background: a job you can check and stop")
    download.add_argument("store", nargs="?")
    download.add_argument("store_id", nargs="?")
    download.add_argument("--to", help="destination directory (default: the download_dir setting)")
    download.add_argument("--title", default="", help="game title, if the provider wants one")
    download.add_argument("--status", action="store_true", help="show downloads started by ludex")
    download.add_argument("--stop", action="store_true", help="stop the running download of STORE STORE_ID")

    commands.add_parser("runners", help="list detected Proton builds")

    config = commands.add_parser(
        "config",
        help="show or change global settings: prefix_dir (folder for default Wine prefixes), download_dir (where downloads go), "
        "steam_shortcuts and heroic_sideload (yes/no; no removes those games from the library), "
        "and <plugin>.<setting> for plugins that declare settings",
    )
    config.add_argument("key", nargs="?", help="setting to show or change")
    config.add_argument("value", nargs="?", help="new value: an absolute folder, yes/no, or text")
    config.add_argument("--reset", action="store_true", help="go back to the built-in value (removes a plugin setting)")
    config.add_argument("--secret", action="store_true", help="read a secret plugin setting from the prompt or stdin")

    game = commands.add_parser("game", help="per-game launch settings (runner, prefix, executable, environment)")
    game_commands = game.add_subparsers(dest="game_command", metavar="action")
    game_show = game_commands.add_parser("show", help="show a game's launch settings")
    game_show.add_argument("game", help="game id or title")
    game_show.add_argument("--store", help="store whose copy to use when several exist")
    game_exes = game_commands.add_parser("exes", help="list the files in a game's folder that could be its executable, best guess first")
    game_exes.add_argument("game", help="game id or title")
    game_exes.add_argument("--store", help="store whose copy to use when several exist")
    game_set = game_commands.add_parser("set", help="change a game's launch settings")
    game_set.add_argument("game", help="game id or title")
    game_set.add_argument("--store", help="store whose copy to use when several exist")
    game_set.add_argument("--runner", help="runner name from 'ludex runners', or the path of a Proton folder")
    game_set.add_argument("--prefix", help="absolute path of the Wine prefix folder")
    game_set.add_argument("--exe", help="executable, relative to the game folder or absolute")
    game_set.add_argument("--args", help="arguments passed to the game, one quoted string; write --args='-w' when it starts with a dash")
    game_set.add_argument("--env", action="append", default=[], metavar="NAME=VALUE", help="environment variable (repeatable)")
    game_set.add_argument("--unset-env", action="append", default=[], metavar="NAME", help="remove an environment variable (repeatable)")
    game_set.add_argument("--clear", action="store_true", help="reset all settings first")

    gui = commands.add_parser("gui", help="open the desktop window (needs ludex-gui)")
    gui.add_argument("--console", action="store_true", help="fullscreen and larger, for a controller on a TV or a handheld")
    gui.add_argument("--install-desktop", action="store_true", help="add Ludex and Ludex Console to the application menu instead of opening the window")
    gui.add_argument("--uninstall-desktop", action="store_true", help="remove them from the application menu again")

    review = commands.add_parser("review", help="list title matches that need a decision")
    review.add_argument("--dismiss", type=int, metavar="ID", help="keep this item's game separate and drop it from the list")

    export = commands.add_parser("export", help="write the library to stdout as JSON or CSV")
    export.add_argument("--format", choices=("json", "csv"), default="json")
    export.add_argument("--removed", action="store_true", help="include removed records")

    merge = commands.add_parser("merge", help="merge game DROP into game KEEP")
    merge.add_argument("keep", type=int)
    merge.add_argument("drop", type=int)
    dedupe = commands.add_parser("dedupe", help="merge games that are matched to the same game-database entry")
    dedupe.add_argument("--dry-run", action="store_true", help="list what would be merged and change nothing")
    return parser


def _emit_json(ok: bool, data: object | None = None, error: LudexError | None = None) -> None:
    if ok:
        payload: dict[str, Any] = {"ok": True, "data": data}
        target = sys.stdout
    else:
        assert error is not None
        payload = {"ok": False, "error": {"code": error.code, "message": error.message}}
        target = sys.stderr
    print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), file=target)


def _plugin(sources: dict[str, Provider], problems: dict[str, str], name: str) -> Provider:
    plugin = sources.get(name)
    if plugin is None:
        detail = f" ({problems[name]})" if name in problems else ""
        raise LudexError("unknown_source", f"unknown source {name}{detail}")
    return plugin


def _complete_path(text: str, state: int) -> str | None:
    matches = sorted(glob.glob(os.path.expanduser(text) + "*"))
    matches = [m + "/" if os.path.isdir(m) else m for m in matches]
    return matches[state] if state < len(matches) else None


def _input_path(prompt: str) -> str:
    try:
        import readline
    except ImportError:  # no readline: plain prompt
        return input(prompt)
    readline.set_completer(_complete_path)
    readline.set_completer_delims(" \t\n;")
    readline.parse_and_bind("bind ^I rl_complete" if "libedit" in (readline.__doc__ or "") else "tab: complete")
    try:
        return input(prompt)
    finally:
        readline.set_completer(None)


def _read_value(prompt: str, secret: bool, path: bool = False) -> str:
    if sys.stdin.isatty():
        value = getpass.getpass(prompt) if secret else _input_path(prompt) if path else input(prompt)
    else:
        value = sys.stdin.readline().rstrip("\r\n")
    return value


def _cmd_providers(args: argparse.Namespace) -> tuple[object, str]:
    sources, problems = load_providers()
    data = {
        "providers": [
            {
                "name": plugin.name,
                "help": plugin.help,
                "capabilities": list(plugin.capabilities),
                "commands": [{"name": c.name, "help": c.help} for c in plugin.commands],
                "fields": [{"name": f.name, "help": f.help, "secret": f.secret, "optional": f.optional, "kind": f.kind, "choices": list(f.choices)} for f in plugin.config_fields],
                "settings": [{"name": f.name, "help": f.help, "secret": f.secret, "optional": f.optional, "kind": f.kind, "choices": list(f.choices)} for f in plugin.settings],
            }
            for _, plugin in sorted(sources.items())
        ],
        "problems": dict(sorted(problems.items())),
    }
    lines = []
    for p in data["providers"]:
        lines.append(f"{p['name']}  [{', '.join(p['capabilities'])}]  {p['help']}")
        lines += [f"  ludex {p['name']} {c['name']}  {c['help']}" for c in p["commands"]]
    lines += [f"problem: {name}: {reason}" for name, reason in data["problems"].items()]
    return data, "\n".join(lines) if lines else "no providers available"


def _cmd_account_add(args: argparse.Namespace) -> tuple[object, str]:
    sources, problems = load_providers()
    plugin = _plugin(sources, problems, args.source)
    if plugin.fetch is None:
        raise LudexError("no_owned_capability", f"provider {plugin.name} cannot list owned games, so it has no accounts")
    fields = {f.name: f for f in plugin.config_fields}
    config: dict[str, str] = {}
    for item in args.fields:
        key, separator, value = item.partition("=")
        if not separator:
            raise LudexError("invalid_field", "--set expects KEY=VALUE")
        if key not in fields:
            raise LudexError("unknown_field", f"source {plugin.name} has no field {key}")
        if fields[key].secret:
            raise LudexError("secret_via_argv", f"field {key} is secret; enter it at the prompt or on stdin")
        if not value:
            raise LudexError("empty_value", f"field {key} must not be empty")
        config[key] = fields[key].clean(value)
    paths = state_paths()
    for field in plugin.config_fields:
        if field.name in config:
            continue
        hint = " [yes/no]" if field.kind == "yes_no" else f" [{'/'.join(field.choices)}]" if field.kind == "choice" else ""
        value = _read_value(f"{field.name} ({field.help}){hint}: ", field.secret, field.path)
        if not value and not field.optional:
            raise LudexError("empty_value", f"field {field.name} must not be empty")
        if value:
            config[field.name] = field.clean(value)
    create_account(paths, plugin, args.name, config)
    return {"account": args.name, "source": plugin.name}, f"added account {args.name} ({plugin.name})"


def _cmd_account_set(args: argparse.Namespace) -> tuple[object, str]:
    if not (args.fields or args.secrets or args.unset):
        raise LudexError("nothing_to_change", "give --set KEY=VALUE, --secret KEY or --unset KEY")
    sources, problems = load_providers()
    paths = state_paths()
    account = get_account(paths, args.name)
    plugin = _plugin(sources, problems, account.source)
    by_name = {f.name: f for f in plugin.config_fields}
    values: dict[str, str] = {}
    for item in args.fields:
        key, separator, value = item.partition("=")
        if not separator:
            raise LudexError("invalid_field", "--set expects KEY=VALUE")
        if key in by_name and by_name[key].secret:
            raise LudexError("secret_via_argv", f"field {key} is secret; use --secret {key}")
        values[key] = value
    for key in args.secrets:
        if key not in by_name:
            raise LudexError("unknown_field", f"source {plugin.name} has no field {key}")
        values[key] = _read_value(f"{key} ({by_name[key].help}): ", True)
    changed = update_account(paths, args.name, plugin.config_fields, values, args.unset)
    return {"account": args.name, "changed": changed}, f"changed {', '.join(changed)} on account {args.name}; run: ludex import {args.name}"


def _cmd_account_ls(args: argparse.Namespace) -> tuple[object, str]:
    accounts = [{"name": name, "source": source} for name, source in list_accounts(state_paths())]
    lines = [f"{a['name']}  {a['source']}" for a in accounts]
    return {"accounts": accounts}, "\n".join(lines) if lines else "no accounts"


def _cmd_account_rm(args: argparse.Namespace) -> tuple[object, str]:
    changed = delete_account(state_paths(), args.name)
    return {"account": args.name, "records_removed": changed}, f"removed account {args.name}; deleted {changed} records"


def _import_one(conn: Any, paths: Any, sources: dict[str, Provider], problems: dict[str, str], name: str) -> dict[str, Any]:
    account = get_account(paths, name)
    plugin = _plugin(sources, problems, account.source)
    summary = run_import(conn, account.name, plugin, account.config)
    merge_matched(conn)
    return {"account": account.name, "source": account.source, "ok": True, **summary.as_dict()}


def _cmd_import(args: argparse.Namespace) -> tuple[object, str, int]:
    paths = state_paths()
    with writer_lock(paths.import_lock):
        conn = connect(paths.database)
        try:
            sources, problems = load_providers()
            if not args.all:
                result = _import_one(conn, paths, sources, problems, args.account)
                return {k: v for k, v in result.items() if k != "ok"}, _import_line(result), 0
            results: list[dict[str, Any]] = []
            for name, source in list_accounts(paths):
                try:
                    results.append(_import_one(conn, paths, sources, problems, f"{source}:{name}"))
                except LudexError as exc:
                    results.append({"account": name, "source": source, "ok": False, "error": {"code": exc.code, "message": exc.message}})
        finally:
            conn.close()
    lines = [_import_line(r) if r["ok"] else f"{r['source']}:{r['account']}: error: {r['error']['message']}" for r in results]
    status = 1 if any(not r["ok"] for r in results) else 0
    return {"results": results}, "\n".join(lines) if lines else "no accounts", status


def _ask(prompt: str, default: str) -> str:
    print(prompt, end="", file=sys.stderr, flush=True)
    return _read_value("", False) or default


def _cmd_setup(args: argparse.Namespace) -> tuple[object, str]:
    sources, problems = load_providers()
    if not sources:
        raise LudexError("no_sources", "no source plugins are available")
    names = sorted(sources)
    source = args.source or _ask(f"source ({', '.join(names)}) [{names[0]}]: ", names[0])
    plugin = _plugin(sources, problems, source)
    name = args.name or _ask(f"account name [{source}]: ", source)
    if (name, source) in list_accounts(state_paths()):
        raise LudexError("account_exists", f"account {name} already exists for source {source}")
    print(f"{plugin.help}\nEnter skips optional fields.", file=sys.stderr)
    added = _cmd_account_add(argparse.Namespace(source=source, name=name, fields=[]))
    try:
        data, human, _ = _cmd_import(argparse.Namespace(account=f"{source}:{name}", all=False))
    except LudexError as exc:
        raise LudexError(exc.code, f"{exc.message}; account {name} was saved, fix the cause and run: ludex import {source}:{name}") from None
    return data, f"{added[1]}\n{human}"


def _import_line(result: dict[str, Any]) -> str:
    note = f" [{result['mode']}]" if result["mode"] else ""
    if not result["complete"]:
        note += " partial: nothing removed"
    return (
        f"{result['source']}:{result['account']}: {result['added']} added, {result['restored']} restored, "
        f"{result['removed']} removed, {result['total']} total{note}"
    )


def _cmd_ls(args: argparse.Namespace) -> tuple[object, str]:
    if args.limit < 1 or args.offset < 0:
        raise LudexError("invalid_paging", "--limit must be at least 1 and --offset must not be negative")
    paths = state_paths()
    only = None
    if args.installed:
        providers, _ = load_providers()
        only, problems = installed_keys(paths, providers)
        for ref, reason in sorted(problems.items()):
            print(f"warning: {ref}: {reason}", file=sys.stderr)
    conn = connect(paths.database)
    try:
        stats: dict[int, Played] = {}
        if args.sort != "title":
            providers, _ = load_providers()
            stats, problems = play_stats(paths, providers, conn)
            for ref, reason in sorted(problems.items()):
                print(f"warning: {ref}: {reason}", file=sys.stderr)
        order = {g: (p.minutes if args.sort == "played" else epoch(p.last_played) if p.last_played else -1) for g, p in stats.items()} if stats else None
        games = list_games(
            conn,
            only=only,
            order=order if args.sort != "title" else None,
            query=args.query,
            store=args.store,
            account=args.account,
            genre=args.genre,
            include_removed=args.removed,
            limit=args.limit,
            offset=args.offset,
        )
    finally:
        conn.close()
    if args.sort != "title":
        for g in games:
            p = stats.get(g["id"])
            g["played_minutes"], g["last_played"] = (p.minutes, p.last_played) if p else (0, None)
    id_width = max((len(str(g["id"])) for g in games), default=0)
    title_width = max((len(g["title"]) for g in games), default=0)
    lines = [
        f"{g['id']:>{id_width}}  {g['title']:<{title_width}}  [{', '.join(g['stores'])}]" + (" (removed)" if g["removed"] else "")
        + (f"  {describe_played(stats.get(g['id']))}" if args.sort != "title" else "")
        for g in games
    ]
    return {"games": games, "limit": args.limit, "offset": args.offset}, "\n".join(lines) if lines else "no games"


def _cmd_show(args: argparse.Namespace) -> tuple[object, str]:
    paths = state_paths()
    conn = connect(paths.database)
    try:
        game = get_game(conn, resolve_game(conn, args.game))
        stats, problems = play_stats(paths, load_providers()[0], conn)
        cached = game_achievements(conn, game["id"])
    finally:
        conn.close()
    for ref, reason in sorted(problems.items()):
        print(f"warning: {ref}: {reason}", file=sys.stderr)
    played = stats.get(game["id"])
    game["played_minutes"], game["last_played"] = (played.minutes, played.last_played) if played else (0, None)
    game["achievements"] = cached.progress.as_dict() if cached and cached.progress.total else None
    lines = [f"{game['id']}  {game['title']}  (added {game['created_at']})", f"  played: {describe_played(played)}"]
    if game["achievements"]:
        lines.append(f"  achievements: {cached.progress.unlocked}/{cached.progress.total}")
    for o in game["ownership"]:
        state = "removed" if o["removed"] else "owned"
        lines.append(
            f"  {o['store']}:{o['store_id']}  account={o['account']}  {o['title']}  "
            f"{state}  first_seen={o['first_seen']}  last_seen={o['last_seen']}"
        )
    return game, "\n".join(lines)


def _cmd_find(args: argparse.Namespace) -> tuple[object, str]:
    providers, _ = load_providers()
    conn = connect(state_paths().database)
    try:
        owned = owned_keys(conn)
    finally:
        conn.close()
    hits, problems = find_games(providers, args.query, owned)
    for name, reason in sorted(problems.items()):
        print(f"warning: {name}: {reason}", file=sys.stderr)
    lines = [
        f"[{h['store']}] {h['title']}  {h['price'] or '-'}  {h['url']}" + ("  (owned)" if h["owned"] else "") for h in hits
    ]
    return {"hits": hits, "problems": problems}, "\n".join(lines) if lines else "no results"


def _cmd_install(args: argparse.Namespace) -> tuple[object, str]:
    providers, _ = load_providers()
    paths = state_paths()
    config_for = lambda store, account: get_account(paths, f"{store}:{account}").config
    conn = connect(paths.database)
    try:
        if args.status:
            return _job_status(conn, "install", resolve_game(conn, args.game) if args.game else None)
        if not args.game:
            raise LudexError("missing_game", "name the game to install (or use --status)")
        game_id = resolve_game(conn, args.game)
        if args.stop:
            return _job_stop(conn, "install", game_id)
        if args.dry_run:
            plan = prepare_install(conn, providers, game_id, args.store, config_for)
            return {"id": game_id, "install": plan.target, "url": plan.url, "argv": list(plan.argv)}, f"would install {plan.target}: {plan.url or shlex.join(plan.argv)}"
        target, job = install_game(conn, providers, game_id, args.store, config_for, paths.root / "logs")
    finally:
        conn.close()
    if job is None:
        return {"id": game_id, "install": target}, f"asking the client to install {target}"
    return {"id": game_id, "install": target, "job": _job_data(job)}, f"installing {target} in the background (job {job.id}); 'ludex install --status' shows progress, '--stop' cancels; log: {job.log}"


def _job_data(job: Job) -> dict[str, object]:
    return {"id": job.id, "game_id": job.game_id, "target": job.target, "title": job.title, "state": job.state, "exit_code": job.exit_code,
            "started_at": job.started_at, "ended_at": job.ended_at, "log": str(job.log), "progress": progress_line(job) if job.state == "running" else "", "progress_detail": _progress_detail(job)}


def _progress_detail(job: Job) -> dict[str, object] | None:
    report = progress(job)
    if report is None or report.fraction is None:
        return None
    return {"done": report.done, "total": report.total, "fraction": report.fraction, "eta_seconds": eta_seconds(job, report)}


def _job_status(conn, kind: str, game_id: int | None) -> tuple[object, str]:
    jobs = list_jobs(conn, kind, game_id)
    # an install shows its progress; a game's own output is no progress, so it shows when it started
    running = progress_line if kind in {"install", "download"} else (lambda j: f"since {j.started_at}")
    lines = [
        f"#{j.id}  {j.state:<8} {j.title}  ({j.target})  " + (running(j) if j.state == "running" else f"exit {j.exit_code}" if j.exit_code not in (None, 0) else j.ended_at or "")
        for j in jobs
    ]
    return {"jobs": [_job_data(j) for j in jobs]}, "\n".join(lines) if lines else f"no {({'install': 'installs', 'download': 'downloads'}).get(kind, 'games')} started by ludex"


def _job_stop(conn, kind: str, game_id: int) -> tuple[object, str]:
    running = list_jobs(conn, kind, game_id, running=True)
    if not running:
        raise LudexError("job_not_running", f"no {'install of that game' if kind == 'install' else 'game started by ludex'} is running")
    job = stop_job(conn, running[0].id)
    what = f"the install of {job.title}" if kind == "install" else job.title
    return {"id": game_id, "job": _job_data(job)}, f"stopped {what} (job {job.id})" + ("; run it again to resume" if kind == "install" else "")


def _cmd_match(args: argparse.Namespace) -> tuple[object, str]:
    providers, _ = load_providers()
    conn = connect(state_paths().database)
    try:
        game_id = resolve_game(conn, args.game)
        if args.clear:
            cleared = clear_match(conn, game_id)
            return {"id": game_id, "cleared": cleared}, "match cleared" if cleared else "no match to clear"
        query = args.query or default_query(conn, game_id)
        hits, problems = match_candidates(providers, query)
        if not args.use:
            data = {"id": game_id, "query": query, "candidates": [{"plugin": p, "id": h.store_id, "title": h.title, "url": h.url} for p, h in hits], "problems": problems}
            lines = [f"{p}:{h.store_id}  {h.title}  {h.url}" for p, h in hits] or [f"no match for {query!r}"]
            lines += [f"{name}: {reason}" for name, reason in problems.items()]
            return data, "\n".join(lines)
        plugin, _, store_id = args.use.partition(":")
        hit = next((h for p, h in hits if p == plugin and h.store_id == store_id), None)
        if hit is None:
            raise LudexError("not_found", f"{args.use} is not among the candidates for {query!r}; list them first")
        choose_match(conn, providers, game_id, plugin, hit)
    finally:
        conn.close()
    return {"id": game_id, "matched": {"plugin": plugin, "id": hit.store_id, "title": hit.title, "url": hit.url}}, f"matched to {plugin}: {hit.title} ({hit.url})"


def _cmd_genres(args: argparse.Namespace) -> tuple[object, str]:
    conn = connect(state_paths().database)
    try:
        genres = [{"genre": genre, "games": games} for genre, games in list_genres(conn)]
        missing = len(games_without_details(conn))
    finally:
        conn.close()
    lines = [f"{g['games']:>5}  {g['genre']}" for g in genres]
    if missing:
        lines.append(f"{missing} games have no details yet; run: ludex metadata --all")
    return {"genres": genres, "games_without_details": missing}, "\n".join(lines) if lines else "no genres yet; run: ludex metadata --all"


def _cmd_metadata_all(args: argparse.Namespace) -> tuple[object, str]:
    providers, _ = load_providers()
    paths = state_paths()
    conn = connect(paths.database)
    try:
        summary = fetch_missing_details(
            paths, conn, providers, match=args.match or get_auto_match(conn),
            report=lambda done, total: print(f"details: {done}/{total}", end="\r" if done < total else "\n", file=sys.stderr, flush=True),
        )
    finally:
        conn.close()
    return summary.as_dict(), f"{summary.fetched} games now have details, {summary.unavailable} have none to give, {summary.failed} failed"


def _cmd_metadata(args: argparse.Namespace) -> tuple[object, str]:
    if args.all:
        if args.game or args.refresh:
            raise LudexError("invalid_arguments", "--all takes no game and no --refresh")
        return _cmd_metadata_all(args)
    if not args.game:
        raise LudexError("invalid_arguments", "give a game, or --all")
    providers, _ = load_providers()
    conn = connect(state_paths().database)
    try:
        game_id = resolve_game(conn, args.game)
        found = game_metadata(conn, providers, game_id, args.refresh, args.match or get_auto_match(conn))
        matched = next((m for o in get_game(conn, game_id)["ownership"] if (m := cached_match(conn, o["store"], str(o["store_id"])))), None)
    finally:
        conn.close()
    if found is None:
        return {"id": game_id, "metadata": None}, "no store has details for this game"
    lines = [found.description or "", f"genres: {', '.join(found.genres)}" if found.genres else "", f"by: {', '.join(found.developers)}" if found.developers else "", f"released: {found.released}" if found.released else "", f"matched to {matched['plugin']}: {matched['title']}" + (f" ({matched['url']})" if matched['url'] else "") if matched else ""]
    return {"id": game_id, "metadata": asdict(found), "matched": matched}, "\n".join(x for x in lines if x)


def _download_dir() -> Path:
    conn = connect(state_paths().database)
    try:
        return get_download_dir(conn, default_download_dir())
    finally:
        conn.close()


def _cmd_acquire(args: argparse.Namespace) -> tuple[object, str]:
    providers, _ = load_providers()
    destination = Path(args.to) if args.to else _download_dir()
    result = acquire_game(
        providers, args.store, args.store_id, args.title, destination, job_reporter(lambda message: print(message, file=sys.stderr))
    )
    data = {"directory": str(result.directory), "hints": dict(result.hints)}
    return data, format_acquired(result)


def _cmd_download(args: argparse.Namespace) -> tuple[object, str]:
    paths = state_paths()
    conn = connect(paths.database)
    try:
        if args.status:
            return _job_status(conn, "download", None)
        if not args.store or not args.store_id:
            raise LudexError("missing_game", "name the store and its id (or use --status)")
        target = f"{args.store}:{args.store_id}"
        if args.stop:
            running = [j for j in list_jobs(conn, "download", running=True, limit=100) if j.target == target]
            if not running:
                raise LudexError("job_not_running", f"no download of {target} is running")
            job = stop_job(conn, running[0].id)
            return {"job": _job_data(job)}, f"stopped the download of {job.title} (job {job.id})"
        providers, _ = load_providers()
        destination = Path(args.to) if args.to else get_download_dir(conn, default_download_dir())
        job = download_game(conn, providers, args.store, args.store_id, args.title, destination, paths.root / "logs")
    finally:
        conn.close()
    return {"job": _job_data(job)}, f"downloading {target} in the background (job {job.id}); 'ludex download --status' shows progress, '--stop {target}' cancels; log: {job.log}"


def _cmd_plugin_view(args: argparse.Namespace) -> tuple[object, str]:
    sources, _ = load_providers()
    if args.provider is not None and args.provider not in sources:
        raise LudexError("unknown_provider", "unknown provider")
    if args.view is None:
        found = [(key, view) for key, view in list_views(sources) if args.provider in (None, key)]
        data = {"views": [{"provider": key, "id": view.id, "title": view.title} for key, view in found]}
        return data, "\n".join(f"{key}.{view.id}  {view.title}" for key, view in found) or "No plugin views."
    view = get_view(sources, args.provider, args.view)
    snapshot = fetch_view(state_paths(), sources[args.provider], view)
    data = {"provider": args.provider, "id": view.id, "title": view.title}
    if isinstance(snapshot, ViewTable):
        data |= {
            "kind": "table",
            "columns": list(snapshot.columns),
            "rows": [{"id": r.id, "cells": list(r.cells), "actions": [{"label": a.label, "command": a.command} for a in r.actions]} for r in snapshot.rows],
        }
        lines = ["\t".join(snapshot.columns), *("\t".join(r.cells) for r in snapshot.rows)]
        if not snapshot.rows:
            lines.append("No results.")
    else:
        data |= {"kind": "detail", "fields": [list(f) for f in snapshot.fields]}
        lines = [f"{label}: {value}" for label, value in snapshot.fields] or ["No results."]
    return data, "\n".join(lines)


def _cmd_plugin_add(args: argparse.Namespace) -> tuple[object, str]:
    print("note: a plugin runs with your permissions; install only code you trust", file=sys.stderr)
    added = add_plugin(args.spec)
    return added, f"added plugin {added['name']} {added['version']} (providers: {', '.join(added['providers'])})"


def _cmd_plugin_ls(args: argparse.Namespace) -> tuple[object, str]:
    plugins = list_plugins()
    lines = [
        f"{p['name']} {p['version']}  providers: {', '.join(p['providers'])}" + ("" if p["enabled"] else "  (disabled)")
        + f"\n  from: {p['spec'] or 'unknown (update skips it)'}"
        for p in plugins
    ]
    return {"plugins": plugins}, "\n".join(lines) if lines else "no plugins installed by ludex"


def _cmd_plugin_rm(args: argparse.Namespace) -> tuple[object, str]:
    removed = remove_plugin(args.name)
    note = f"; accounts for {', '.join(removed['providers'])} stay until 'ludex account rm'" if removed["providers"] else ""
    return removed, f"removed plugin {removed['name']}{note}"


def _cmd_plugin_enable(args: argparse.Namespace) -> tuple[object, str]:
    done = set_plugin_enabled(args.name, args.plugin_command == "enable")
    return done, f"{'enabled' if done['enabled'] else 'disabled'} plugin {done['name']}"


def _cmd_plugin_update(args: argparse.Namespace) -> tuple[object, str, int]:
    results = update_plugins(args.name)
    lines = [
        f"{r['name']}: {r['from']} -> {r['to']}" if r["ok"] else f"{r['name']}: error: {r['error']['message']}"
        for r in results
    ]
    return {"results": results}, "\n".join(lines) if lines else "no plugins installed by ludex", int(any(not r["ok"] for r in results))


def _cmd_update(args: argparse.Namespace) -> tuple[object, str]:
    result = update_core(args.channel, args.dry_run)
    if args.dry_run:
        return result, "\n".join(f"would run: {shlex.join(command)}" for command in result["commands"])
    return result, f"updated ludex {result['from']} -> {result['to'] or 'unknown'} ({result['channel']})"


def _cmd_runners(args: argparse.Namespace) -> tuple[object, str]:
    runners = [{"name": r.name, "path": str(r.path), "origin": r.origin} for r in find_runners()]
    lines = [f"{r['name']}  ({r['origin']})  {r['path']}" for r in runners]
    return {"runners": runners}, "\n".join(lines) if lines else "no Proton builds found"


_YES_NO = {"yes": True, "on": True, "true": True, "no": False, "off": False, "false": False}


def _plugin_setting(sources: dict[str, Provider], key: str) -> tuple[Provider, str]:
    provider, _, name = key.partition(".")
    plugin = sources.get(provider)
    if plugin is None or not name or all(f.name != name for f in plugin.settings):
        raise LudexError("invalid_setting", f"unknown setting {key}; see 'ludex config'")
    return plugin, name


def _cmd_config(args: argparse.Namespace) -> tuple[object, str]:
    paths = state_paths()
    default = paths.root / "prefixes"
    default_downloads = default_download_dir()
    sources, _ = load_providers()
    key = args.key
    core = {"prefix_dir", "download_dir", "auto_details", "auto_match", "auto_refresh", "achievement_sync", *SWITCHES}
    changing = bool(args.value or args.reset or args.secret)
    if changing and not key:
        raise LudexError("invalid_setting", "name the setting to change")
    if sum(map(bool, (args.value, args.reset, args.secret))) > 1:
        raise LudexError("invalid_setting", "give a value, --secret or --reset, one at a time")
    if key is not None and key not in core:
        plugin, name = _plugin_setting(sources, key)
        field = field_for(plugin, name)
        if args.value and field.secret:
            raise LudexError("secret_via_argv", f"{key} is secret; use: ludex config {key} --secret")
        if args.secret and not field.secret:
            raise LudexError("invalid_setting", f"{key} is not a secret setting")
        if changing:
            value = None if args.reset else _read_value(f"{key} ({field.help}): ", True) if args.secret else args.value
            set_value(paths, plugin, name, value)
    else:
        if args.secret:
            raise LudexError("invalid_setting", f"{key} is not a secret setting")
        if args.reset and key in SWITCHES:
            raise LudexError("invalid_setting", f"{key} has no default to reset to; set yes or no")
        if args.value and (key in SWITCHES or key in {"auto_details", "auto_match", "auto_refresh", "achievement_sync"}) and args.value.lower() not in _YES_NO:
            raise LudexError("invalid_setting", f"{key} takes yes or no")
    with writer_lock(paths.import_lock):
        conn = connect(paths.database)
        try:
            if changing and key == "prefix_dir":
                set_prefix_root(conn, None if args.reset else args.value)
            elif changing and key == "download_dir":
                set_download_dir(conn, None if args.reset else args.value)
            elif changing and key == "auto_refresh":
                set_auto_refresh(conn, None if args.reset else _YES_NO[args.value.lower()])
            elif changing and key == "achievement_sync":
                set_achievement_sync(conn, None if args.reset else _YES_NO[args.value.lower()])
            elif changing and key == "auto_details":
                set_auto_details(conn, None if args.reset else _YES_NO[args.value.lower()])
            elif changing and key == "auto_match":
                set_auto_match(conn, None if args.reset else _YES_NO[args.value.lower()])
            elif changing and key in SWITCHES:
                set_switch(paths, conn, sources, key, _YES_NO[args.value.lower()])
            folder = get_prefix_root(conn, default)
            downloads = get_download_dir(conn, default_downloads)
            auto = get_auto_details(conn)
            refresh = get_auto_refresh(conn)
            match = get_auto_match(conn)
            achievement_sync = get_achievement_sync(conn)
        finally:
            conn.close()
    plugin_values = {name: describe(paths, plugin) for name, plugin in sorted(sources.items()) if plugin.settings}
    data: dict[str, Any] = {
        "prefix_dir": str(folder),
        "download_dir": str(downloads),
        "auto_details": auto,
        "auto_refresh": refresh,
        "auto_match": match,
        "achievement_sync": achievement_sync,
        **{k: get_switch(paths, k) for k in sorted(SWITCHES)},
        "plugins": plugin_values,
    }
    shown = {
        "prefix_dir": f"prefix_dir: {folder}" + (" (default)" if folder == default else ""),
        "download_dir": f"download_dir: {downloads}" + (" (default)" if downloads == default_downloads else ""),
    }
    shown.update({k: f"{k}: {'yes' if data[k] else 'no'}" for k in ("auto_details", "auto_match", "auto_refresh", "achievement_sync", *sorted(SWITCHES))})
    for name, values in plugin_values.items():
        shown.update({f"{name}.{k}": f"{name}.{k}: {v if v is not None else '(not set)'}" for k, v in values.items()})
    return data, "\n".join(shown.values() if key is None else [shown[key]])


def _settings_view(conn: Any, game_id: int, store: str | None) -> tuple[dict[str, Any], str]:
    copy = pick_copy(conn, game_id, store)
    data = {"id": game_id, "store": copy[0], "store_id": copy[1], **get_settings(conn, *copy).as_dict()}
    lines = [f"{copy[0]}:{copy[1]}"] + [
        f"  {key}: {data[key] if data[key] not in (None, [], {}) else '-'}" for key in ("runner", "prefix", "executable", "args", "env")
    ]
    return data, "\n".join(lines)


def _cmd_game_show(args: argparse.Namespace) -> tuple[object, str]:
    conn = connect(state_paths().database)
    try:
        return _settings_view(conn, resolve_game(conn, args.game), args.store)
    finally:
        conn.close()


def _cmd_game_exes(args: argparse.Namespace) -> tuple[object, str]:
    providers, _ = load_providers()
    paths = state_paths()
    conn = connect(paths.database)
    try:
        game_id = resolve_game(conn, args.game)
        store, store_id = pick_copy(conn, game_id, args.store)
        provider = providers.get(store)
        if provider is None or provider.game_folder is None:
            raise LudexError("no_game_folder", f"{store} does not keep games in a folder on this machine")
        row = conn.execute("SELECT account FROM ownership WHERE store = ? AND store_id = ? AND removed = 0 ORDER BY account", (store, store_id)).fetchone()
        folder = Path(provider.game_folder(get_account(paths, f"{store}:{row['account']}").config, store_id))
        title = get_game(conn, game_id)["title"]
    finally:
        conn.close()
    if not folder.is_dir():
        raise LudexError("no_game_folder", "the game's folder does not exist")
    found = find_executables(folder, title)
    return {"folder": str(folder), "executables": [str(p) for p in found]}, "\n".join(str(p) for p in found) or "no executable found in the game folder"


def _cmd_game_set(args: argparse.Namespace) -> tuple[object, str]:
    env: dict[str, str] = {}
    for item in args.env:
        name, sep, value = item.partition("=")
        if not sep:
            raise LudexError("invalid_setting", "--env needs NAME=VALUE")
        env[name] = value
    try:
        extra = shlex.split(args.args) if args.args is not None else None
    except ValueError:
        raise LudexError("invalid_setting", "--args has unbalanced quotes") from None
    paths = state_paths()
    with writer_lock(paths.import_lock):
        conn = connect(paths.database)
        try:
            game_id = resolve_game(conn, args.game)
            copy = pick_copy(conn, game_id, args.store)
            update_settings(
                conn, *copy, runner=args.runner, prefix=args.prefix, executable=args.exe, args=extra,
                env=env, unset_env=args.unset_env, clear=args.clear,
            )
            return _settings_view(conn, game_id, args.store)
        finally:
            conn.close()


def _cmd_launch(args: argparse.Namespace) -> tuple[object, str]:
    sources, _ = load_providers()
    paths = state_paths()
    conn = connect(paths.database)
    config_for = lambda store, account: get_account(paths, f"{store}:{account}").config
    try:
        if args.status:
            return _job_status(conn, "play", resolve_game(conn, args.game) if args.game else None)
        if not args.game:
            raise LudexError("missing_game", "name the game to launch (or use --status)")
        game_id = resolve_game(conn, args.game)
        if args.stop:
            try:
                return _job_stop(conn, "play", game_id)
            except LudexError as error:
                if error.code != "job_not_running":
                    raise
            stopped = stop_running_game(paths, sources, conn, game_id)  # a game its store's client runs
            return {"id": game_id, "stopped": stopped}, f"stopped the game ({len(stopped)} processes)"
        if args.dry_run:
            plan = prepare_launch(conn, sources, game_id, args.store, config_for, get_prefix_root(conn, paths.root / "prefixes"))
            data = {
                "id": game_id, "target": plan.target, "url": plan.url, "argv": list(plan.argv),
                "cwd": str(plan.cwd) if plan.cwd else None, "env": sorted(plan.env),  # names only: values may be secrets
            }
            how = plan.url or shlex.join(plan.argv)
            env = f"  [env: {', '.join(data['env'])}]" if data["env"] else ""
            return data, f"would start {plan.target}: {how}{env}"
        target, job = launch_game(conn, sources, game_id, args.store, config_for, get_prefix_root(conn, paths.root / "prefixes"), paths.root / "logs")
    finally:
        conn.close()
    if job is None:
        return {"id": game_id, "launched": target, "job": None}, f"launching {target}"
    return {"id": game_id, "launched": target, "job": _job_data(job)}, f"launching {target} (job {job.id}); 'ludex launch --status' shows whether it runs, '--stop' ends it; log: {job.log}"


def _cmd_action(args: argparse.Namespace) -> tuple[object, str]:
    sources, _ = load_providers()
    paths = state_paths()
    conn = connect(paths.database)
    try:
        game_id = resolve_game(conn, args.game)
        config_for = lambda store, account: get_account(paths, f"{store}:{account}").config
        prefix_root = get_prefix_root(conn, paths.root / "prefixes")
        if args.action is None:
            items = [{"action": f"{i.plugin}:{i.id}", "label": i.label, "store": i.store} for i in list_actions(conn, sources, game_id, config_for, prefix_root)]
            return {"id": game_id, "actions": items}, "\n".join(f"{i['action']}  {i['label']}" for i in items) or "no actions for this game"
        plugin, _, action_id = args.action.partition(":")
        info, argv, job = run_action(conn, sources, game_id, plugin, action_id, args.store, paths.root / "logs", args.dry_run, config_for, prefix_root)
    finally:
        conn.close()
    data = {"id": game_id, "action": f"{info.plugin}:{info.id}", "store": info.store, "argv": argv, "job": None if job is None else _job_data(job)}
    if job is None:
        return data, f"would run {info.label}: {shlex.join(argv)}"
    return data, f"started {info.label} (job {job.id}); log: {job.log}"


def _cmd_tab(args: argparse.Namespace) -> tuple[object, str]:
    sources, _ = load_providers()
    paths = state_paths()
    conn = connect(paths.database)
    try:
        game_id = resolve_game(conn, args.game)
        config_for = lambda store, account: get_account(paths, f"{store}:{account}").config
        tabs = list_game_tabs(conn, sources, game_id, config_for, get_prefix_root(conn, paths.root / "prefixes"))
    finally:
        conn.close()
    if args.tab is None:
        items = [{"tab": f"{t.plugin}:{t.id}", "title": t.title, "store": t.store, "searchable": t.searchable} for t in tabs]
        return {"id": game_id, "tabs": items}, "\n".join(f"{i['tab']}  {i['title']}" for i in items) or "no tabs for this game"
    if args.page < 1:
        raise LudexError("invalid_page", "page must be 1 or more")
    plugin, _, tab_id = args.tab.partition(":")
    info = get_game_tab(tabs, plugin, tab_id, args.store)
    page = fetch_game_tab(sources, info, args.query, (args.page - 1) * PAGE_LIMIT)
    data = {"id": game_id, "tab": f"{info.plugin}:{info.id}", "store": info.store, "page": args.page} | page_data(page)
    lines = []
    for block in page.blocks:
        if hasattr(block, "columns"):
            lines += ["\t".join(block.columns), *("\t".join(r.cells) for r in block.rows)]
        else:
            lines += [f"{label}: {value}" for label, value in block.fields]
    if page.more:
        lines.append(f"more: --page {args.page + 1}")
    return data, "\n".join(lines) or "No results."


def _cmd_achievements(args: argparse.Namespace) -> tuple[object, str]:
    if (args.force or args.limit is not None) and not args.sync:
        raise LudexError("invalid_arguments", "--force and --limit need --sync")
    paths = state_paths()
    conn = connect(paths.database)
    try:
        game_id = resolve_game(conn, args.game) if args.game is not None else None
        if game_id is not None:
            get_game(conn, game_id)  # a game that does not exist is an error, not an empty run
        if args.sync:
            result = sync_achievements(
                paths, conn, load_providers()[0], games=None if game_id is None else [game_id], force=args.force or game_id is not None,
                limit=DEFAULT_LIMIT if args.limit is None else args.limit,
                report=lambda done, total: print(f"achievements: {done}/{total}", end="\r" if done < total else "\n", file=sys.stderr, flush=True),
            )
            for ref, reason in sorted(result.problems.items()):
                print(f"warning: {ref}: {reason}", file=sys.stderr)
            lines = [f"{result.synced} synced ({result.unchanged} unchanged), {result.failed} failed, {result.skipped} skipped"]
            lines += [f"unlocked: {n.title}: {n.name}" for n in result.new]
            return result.as_dict(), "\n".join(lines)
        if game_id is None:
            rows = library_achievements(conn, args.sort, args.incomplete)
            lines = [f"{r.game_id}  {r.progress.unlocked}/{r.progress.total}  {r.progress.percent}%  {r.title}" for r in rows]
            if not rows and args.incomplete and library_achievements(conn):
                lines = ["every game with achievements is complete"]
            return {"games": [r.as_dict() for r in rows]}, "\n".join(lines) or "no achievements cached; run: ludex achievements --sync"
        found = game_achievements(conn, game_id)
    finally:
        conn.close()
    if found is None:
        return {"id": game_id, "achievements": None}, f"no achievements cached for this game; run: ludex achievements {game_id} --sync"
    head = (f"{found.progress.unlocked}/{found.progress.total} ({found.progress.percent}%)" if found.items else "no achievements") + f"  synced {found.synced_at}" + (f"  last attempt failed: {found.error}" if found.error else "")
    lines = [head] + [
        f"  {'[x]' if i.unlocked else '[ ]'} {(i.unlocked_at or '')[:10]:10}  {i.name}" + (f": {i.description}" if i.description else "") for i in found.items
    ]
    return {"id": game_id, **found.as_dict()}, "\n".join(lines)


def _cmd_gui(args: argparse.Namespace) -> tuple[object, str]:
    try:
        from ludex_gui.app import main as run_gui
    except ModuleNotFoundError as exc:
        if exc.name != "ludex_gui":
            raise
        raise LudexError("gui_missing", "install ludex-gui (it is not part of ludex-games; it brings Qt)") from None
    if args.install_desktop or args.uninstall_desktop:
        from ludex_gui.desktop import manage

        files = [str(path) for path in manage(args.install_desktop, os.environ, Path.home())]
        verb = "wrote" if args.install_desktop else "removed"
        return {"files": files}, "\n".join(f"{verb} {path}" for path in files) or "nothing to remove"
    run_gui(["--console"] if args.console else [])
    return {}, ""


def _cmd_review(args: argparse.Namespace) -> tuple[object, str]:
    paths = state_paths()
    with writer_lock(paths.import_lock):
        conn = connect(paths.database)
        try:
            if args.dismiss is not None:
                dismiss_review(conn, args.dismiss)
                return {"dismissed": args.dismiss}, f"dismissed review item {args.dismiss}"
            items = list_review(conn)
        finally:
            conn.close()
    lines = []
    for item in items:
        lines.append(f"{item['id']}  game {item['game_id']}: {item['title']} [{item['store']}] may be the same as:")
        lines += [f"    game {c['id']}: {c['title']}" for c in item["candidates"]]
    return {"items": items}, "\n".join(lines) if lines else "nothing to review"


def _cmd_merge(args: argparse.Namespace) -> tuple[object, str]:
    paths = state_paths()
    with writer_lock(paths.import_lock):
        conn = connect(paths.database)
        try:
            moved = merge_games(conn, args.keep, args.drop)
        finally:
            conn.close()
    return {"keep": args.keep, "drop": args.drop, "moved": moved}, f"merged game {args.drop} into {args.keep} ({moved} records)"


def _cmd_dedupe(args: argparse.Namespace) -> tuple[object, str]:
    paths = state_paths()
    with writer_lock(paths.import_lock):
        conn = connect(paths.database)
        try:
            pairs = merge_matched(conn, args.dry_run)
        finally:
            conn.close()
    merged = [{"keep": keep, "drop": drop} for keep, drop in pairs]
    verb = "would merge" if args.dry_run else "merged"
    return {"merged": merged, "dry_run": args.dry_run}, "\n".join(f"{verb} game {drop} into {keep}" for keep, drop in pairs) or "nothing to merge"


_CSV_FIELDS = ("game_id", "title", "store", "store_id", "account", "removed", "first_seen", "last_seen")


def _cmd_export(args: argparse.Namespace) -> tuple[object, str]:
    conn = connect(state_paths().database)
    try:
        games = export_games(conn, include_removed=args.removed)
    finally:
        conn.close()
    if args.format == "json":
        return {"games": games}, json.dumps(games, ensure_ascii=False, indent=2)
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(_CSV_FIELDS)
    for game in games:
        for o in game["ownership"]:
            writer.writerow([game["id"], o["title"], o["store"], o["store_id"], o["account"], int(o["removed"]), o["first_seen"], o["last_seen"]])
    return {"games": games}, out.getvalue().rstrip("\n")


_HANDLERS = {
    ("export", None): _cmd_export,
    ("review", None): _cmd_review,
    ("merge", None): _cmd_merge,
    ("dedupe", None): _cmd_dedupe,
    ("providers", None): _cmd_providers,
    ("setup", None): _cmd_setup,
    ("account", "add"): _cmd_account_add,
    ("account", "set"): _cmd_account_set,
    ("account", "ls"): _cmd_account_ls,
    ("account", "rm"): _cmd_account_rm,
    ("plugin", "add"): _cmd_plugin_add,
    ("plugin", "ls"): _cmd_plugin_ls,
    ("plugin", "view"): _cmd_plugin_view,
    ("plugin", "rm"): _cmd_plugin_rm,
    ("plugin", "enable"): _cmd_plugin_enable,
    ("plugin", "disable"): _cmd_plugin_enable,
    ("plugin", "update"): _cmd_plugin_update,
    ("update", None): _cmd_update,
    ("import", None): _cmd_import,
    ("ls", None): _cmd_ls,
    ("genres", None): _cmd_genres,
    ("show", None): _cmd_show,
    ("find", None): _cmd_find,
    ("install", None): _cmd_install,
    ("metadata", None): _cmd_metadata,
    ("match", None): _cmd_match,
    ("acquire", None): _cmd_acquire,
    ("download", None): _cmd_download,
    ("runners", None): _cmd_runners,
    ("config", None): _cmd_config,
    ("game", "show"): _cmd_game_show,
    ("game", "exes"): _cmd_game_exes,
    ("game", "set"): _cmd_game_set,
    ("launch", None): _cmd_launch,
    ("action", None): _cmd_action,
    ("tab", None): _cmd_tab,
    ("achievements", None): _cmd_achievements,
    ("gui", None): _cmd_gui,
}


def _run(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    handler = _HANDLERS[(args.command, getattr(args, "account_command", None) or getattr(args, "game_command", None) or getattr(args, "plugin_command", None))]
    return _execute(args.json, lambda: handler(args))


def _execute(as_json: bool, call: Any) -> int:
    status = 0
    try:
        outcome = call()
        data, human = outcome[0], outcome[1]
        if len(outcome) == 3:
            status = outcome[2]
    except LudexError as exc:
        error = exc
    except PermissionError as exc:
        error = LudexError("state_unavailable", str(exc))
    else:
        if as_json:
            _emit_json(True, data)
        else:
            if human:
                print(human)
        return status
    if as_json:
        _emit_json(False, error=error)
    else:
        print(f"error: {error.message}", file=sys.stderr)
    return 1


def _plugin_command(argv: list[str]) -> int | None:
    """Run ``ludex <provider> <command> ...`` when the first word names a provider with commands."""
    as_json = bool(argv) and argv[0] == "--json"
    words = argv[1:] if as_json else argv
    if not words or words[0].startswith("-") or words[0] in {key[0] for key in _HANDLERS}:
        return None
    providers, _ = load_providers()
    provider = providers.get(words[0])
    if provider is None or not provider.commands:
        return None

    def call() -> tuple[object, str]:
        commands = {c.name: c for c in provider.commands}
        if len(words) < 2 or words[1] not in commands:
            raise LudexError("unknown_command", f"{provider.name} commands: {', '.join(sorted(commands))}")
        command = commands[words[1]]
        result = run_command(state_paths(), providers, provider, command, words[2:])
        return result.data, result.text

    previous_umask = os.umask(0o077)
    try:
        return _execute(as_json, call)
    except SystemExit as exc:  # the plugin's own argparse: -h exits 0, usage errors 2
        return exc.code if isinstance(exc.code, int) else 2
    finally:
        os.umask(previous_umask)


def main(argv: list[str] | None = None) -> int:
    handled = _plugin_command(list(sys.argv[1:] if argv is None else argv))
    if handled is not None:
        return handled
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help(sys.stderr)
        return 2
    if args.command == "account" and args.account_command is None:
        parser.error("account requires an action: add, set, ls or rm")
    if args.command == "plugin" and args.plugin_command is None:
        parser.error("plugin requires an action: add, ls, view, rm, enable, disable or update")
    if args.command == "game" and args.game_command is None:
        parser.error("game requires an action: show or set")
    if args.command == "import" and not args.all and not args.account:
        parser.error("import requires an account name or --all")
    if args.command == "import" and args.all and args.account:
        parser.error("import takes an account name or --all, not both")
    previous_umask = os.umask(0o077)
    try:
        return _run(parser, args)
    finally:
        os.umask(previous_umask)
