"""The tabs plugins add to a game's page (``Provider.game_tabs``): listed per game, fetched one page at a time."""
from __future__ import annotations

import inspect
from itertools import islice
import re
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from .actions import _context_for, _copies
from .errors import LudexError
from .library import get_game
from .plugin_views import _valid_detail, _valid_table
from .plugins import GameContext, GameTab, Provider, TabPage, TabRequest, ViewDetail, ViewTable, _view_label

_ID = re.compile(r"[a-z][a-z0-9-]*")
_MAX_PER_COPY = 5
MAX_BLOCKS = 5
MAX_DETAIL_FIELDS = 20
PAGE_LIMIT = 50
MAX_QUERY = 200


@dataclass(frozen=True, slots=True)
class TabInfo:
    plugin: str
    id: str
    title: str
    store: str
    store_id: str
    searchable: bool
    fetch: Callable[[TabRequest], TabPage] = field(compare=False, repr=False)


def _valid(tab: object) -> bool:
    return (
        isinstance(tab, GameTab) and isinstance(tab.id, str) and _ID.fullmatch(tab.id) is not None
        and _view_label(tab.title) and isinstance(tab.searchable, bool) and callable(tab.fetch)
    )


def _wants(provider: Provider, name: str) -> bool:
    try:
        return name in inspect.signature(provider.game_tabs).parameters
    except (TypeError, ValueError):
        return False


def _offered(
    sources: Mapping[str, Provider], store: str, store_id: str, context: Callable[[], GameContext],
    config: Callable[[], Mapping[str, str]],
) -> list[tuple[str, GameTab]]:
    found: list[tuple[str, GameTab]] = []
    for name, provider in sorted(sources.items()):
        if provider.game_tabs is None:
            continue
        try:
            extra = {"config": config() if name == store else {}} if _wants(provider, "config") else {}
            tabs = list(islice(provider.game_tabs(store, store_id, context(), **extra), _MAX_PER_COPY))
        except (Exception, SystemExit):  # a broken plugin adds nothing; it must not break the game page
            continue
        seen: set[str] = set()
        for tab in tabs:
            if _valid(tab) and tab.id not in seen:
                seen.add(tab.id)
                found.append((name, tab))
    return found


def list_game_tabs(
    conn: sqlite3.Connection, sources: Mapping[str, Provider], game_id: int,
    config_for: Callable[[str, str], Mapping[str, str]] | None = None, prefix_root: Path | None = None,
) -> list[TabInfo]:
    """The tabs the loaded plugins add for the game's owned copies, ordered by plugin, then as the plugin declared them.

    ``config_for(store, account)`` and ``prefix_root`` work as in ``list_actions``; a plugin that declares ``config`` gets the configuration of the account that owns the copy.
    """
    items: dict[tuple[str, str, str, str], TabInfo] = {}
    order: dict[tuple[str, str, str, str], int] = {}
    game = get_game(conn, game_id)
    for copy in _copies(conn, game_id):
        context = _context_for(conn, sources, game, copy, config_for, prefix_root)

        def config(copy=copy) -> Mapping[str, str]:
            return dict(config_for(copy["store"], copy["account"])) if config_for is not None else {}

        for plugin, tab in _offered(sources, copy["store"], str(copy["store_id"]), context, config):
            key = (plugin, tab.id, copy["store"], str(copy["store_id"]))
            if key not in items:
                order[key] = len(order)
                items[key] = TabInfo(plugin, tab.id, tab.title, copy["store"], str(copy["store_id"]), tab.searchable, tab.fetch)
    stores: dict[tuple[str, str], set[str]] = {}
    for item in items.values():
        stores.setdefault((item.plugin, item.id), set()).add(item.store)
    return [
        replace(item, title=f"{item.title} ({item.store})") if len(stores[(item.plugin, item.id)]) > 1 else item
        for key, item in sorted(items.items(), key=lambda kv: (kv[0][0], order[kv[0]]))
    ]


def get_game_tab(tabs: Sequence[TabInfo], plugin: str, tab_id: str, store: str | None = None) -> TabInfo:
    """The one tab ``plugin:tab_id``; ``store`` picks among copies when several stores offer it."""
    found = [t for t in tabs if t.plugin == plugin and t.id == tab_id and (store is None or t.store == store)]
    if not found:
        raise LudexError("unknown_tab", "this game has no such tab")
    if len(found) > 1:
        raise LudexError("tab_ambiguous", "several copies offer this tab; name the store")
    return found[0]


def _valid_page(page: object, provider: Provider, limit: int) -> bool:
    if not isinstance(page, TabPage) or not isinstance(page.blocks, tuple) or len(page.blocks) > MAX_BLOCKS:
        return False
    if not isinstance(page.more, bool):
        return False
    if page.total is not None and not (isinstance(page.total, int) and not isinstance(page.total, bool) and page.total >= 0):
        return False
    commands = frozenset(c.name for c in provider.commands)
    rows = 0
    for block in page.blocks:
        if isinstance(block, ViewTable):
            if not _valid_table(block, commands):
                return False
            rows += len(block.rows)
        elif isinstance(block, ViewDetail):
            if not _valid_detail(block) or len(block.fields) > MAX_DETAIL_FIELDS:
                return False
        else:
            return False
    return rows <= limit and (not page.more or rows == limit)  # clients step by a whole page


def fetch_game_tab(sources: Mapping[str, Provider], tab: TabInfo, query: str = "", offset: int = 0) -> TabPage:
    """Ask the plugin for one page of ``tab`` and validate it; ``query`` is only passed to searchable tabs."""
    provider = sources.get(tab.plugin)
    if provider is None:
        raise LudexError("unknown_provider", "unknown provider")
    request = TabRequest(query.strip()[:MAX_QUERY] if tab.searchable else "", max(0, int(offset)), PAGE_LIMIT)
    try:
        page = tab.fetch(request)
    except LudexError:
        raise
    except (Exception, SystemExit):
        raise LudexError("tab_failed", "plugin tab failed") from None
    if not _valid_page(page, provider, request.limit):
        raise LudexError("invalid_tab_result", "plugin tab returned invalid data")
    return page


def page_data(page: TabPage) -> dict:
    """A fetched page as plain data (what ``--json`` prints and the GUI shows)."""
    blocks = []
    for block in page.blocks:
        if isinstance(block, ViewTable):
            rows = [{"id": r.id, "cells": list(r.cells), "actions": [{"label": a.label, "command": a.command, "args": list(a.args)} for a in r.actions]} for r in block.rows]
            blocks.append({"kind": "table", "columns": list(block.columns), "rows": rows})
        else:
            blocks.append({"kind": "detail", "fields": [list(f) for f in block.fields]})
    return {"blocks": blocks, "more": page.more, "total": page.total}
