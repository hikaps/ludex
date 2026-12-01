from __future__ import annotations

import pytest

from ludex.errors import LudexError
from ludex.game_tabs import MAX_QUERY, PAGE_LIMIT, fetch_game_tab, get_game_tab, list_game_tabs, page_data
from ludex.library import import_account
from ludex.loader import load_providers
from ludex.plugins import Command, CommandResult, GameTab, OwnedGame, Provider, TabPage, ViewAction, ViewDetail, ViewRow, ViewTable
from ludex.storage import connect


def plugin(name="couch", tabs=None, **kw):
    return Provider(name, "t", (), game_tabs=tabs, **kw)


def empty(request):
    return TabPage()


@pytest.fixture
def conn(tmp_path):
    conn = connect(tmp_path / "db.sqlite3")
    import_account(conn, "s", [OwnedGame("steam", "220", "HL2")], store="steam")
    import_account(conn, "h", [OwnedGame("heroic", "abc", "HL2")], store="heroic")
    import_account(conn, "l", [OwnedGame("local", "x", "Other")], store="local")
    return conn


def test_tabs_are_ordered_by_plugin_then_declaration_and_name_the_store_only_when_ambiguous(conn):
    sources = {
        "zed": plugin("zed", lambda s, i, c: [GameTab("b", "B", empty), GameTab("a", "A", empty)] if s == "steam" else []),
        "amp": plugin("amp", lambda s, i, c: [GameTab("t", "T", empty)]),
    }
    assert [(t.plugin, t.id, t.title) for t in list_game_tabs(conn, sources, 1)] == [
        ("amp", "t", "T (heroic)"), ("amp", "t", "T (steam)"), ("zed", "b", "B"), ("zed", "a", "A"),
    ]
    assert list_game_tabs(conn, {"zed": sources["zed"]}, 2) == []


def test_invalid_tabs_and_broken_plugins_are_skipped_not_raised(conn):
    def boom(store, store_id, context):
        raise RuntimeError("secret")

    many = [GameTab(f"t{i}", f"T{i}", empty) for i in range(7)]
    sources = {
        "boom": plugin("boom", boom),
        "junk": plugin("junk", lambda s, i, c: ["nope", GameTab("Bad", "x", empty), GameTab("ok", " ", empty), GameTab("ok2", "x", "notcallable")]),
        "dupe": plugin("dupe", lambda s, i, c: [GameTab("one", "First", empty), GameTab("one", "Second", empty)] if s == "steam" else []),
        "many": plugin("many", lambda s, i, c: many if s == "steam" else []),
    }
    got = [(t.plugin, t.id, t.title) for t in list_game_tabs(conn, sources, 1)]
    assert ("dupe", "one", "First") in got and ("dupe", "one", "Second") not in got
    assert [t for p, t, _ in got if p == "many"] == ["t0", "t1", "t2", "t3", "t4"]
    assert not [p for p, _, _ in got if p in ("boom", "junk")]


def test_config_goes_only_to_a_plugin_for_its_own_stores_copy_and_only_when_declared(conn):
    seen = []

    def with_config(store, store_id, context, config):
        seen.append((store, dict(config)))
        return []

    def without(store, store_id, context):
        seen.append(("plain", store))
        return []

    sources = {"steam": plugin("steam", with_config), "plain": plugin("plain", without)}
    list_game_tabs(conn, sources, 1, config_for=lambda store, account: {"account": account})
    assert ("steam", {"account": "s"}) in seen and ("heroic", {}) in seen
    assert ("plain", "steam") in seen and ("plain", "heroic") in seen


def test_settings_are_bound_for_game_tabs(tmp_path, monkeypatch):
    from ludex.plugins import ConfigField

    class Entry:
        name = "demo"
        error = None

        def __init__(self, value):
            self.value = value

        def load(self):
            return self.value

    monkeypatch.setenv("LUDEX_HOME", str(tmp_path))
    got = []

    def tabs(store, store_id, context, settings):
        got.append(dict(settings))
        return []

    loaded, problems = load_providers([Entry(plugin("demo", tabs, settings=(ConfigField("region", "r", optional=True),)))])
    assert problems == {}
    assert loaded["demo"].game_tabs("steam", "1", None) == [] and got == [{}]  # called without passing settings: the loader supplied them


def _fetch_with(page, searchable=True, commands=()):
    seen = []

    def fetch(request):
        seen.append(request)
        return page(request) if callable(page) else page

    provider = plugin("couch", commands=commands)
    from ludex.game_tabs import TabInfo

    return {"couch": provider}, TabInfo("couch", "t", "T", "steam", "1", searchable, fetch), seen


def test_the_query_is_only_passed_to_searchable_tabs_and_is_capped_and_the_offset_is_forwarded():
    sources, tab, seen = _fetch_with(TabPage())
    fetch_game_tab(sources, tab, "  " + "x" * 500 + "  ", 50)
    assert seen[0].query == "x" * MAX_QUERY and seen[0].offset == 50 and seen[0].limit == PAGE_LIMIT
    sources, tab, seen = _fetch_with(TabPage(), searchable=False)
    fetch_game_tab(sources, tab, "hello", -5)
    assert seen[0].query == "" and seen[0].offset == 0


def _rows(n):
    return ViewTable(("A",), tuple(ViewRow(str(i), ("x",)) for i in range(n)))


@pytest.mark.parametrize(
    "page",
    [
        TabPage((_rows(PAGE_LIMIT + 1),)),
        TabPage((ViewDetail(),) * 6),
        TabPage((ViewDetail(tuple((f"k{i}", "v") for i in range(21))),)),
        TabPage((), more="yes"),
        TabPage((), total=-1),
        TabPage((), total=True),
        TabPage(["not a tuple"]),
        TabPage(("not a block",)),
        "not a page",
        TabPage((ViewTable(("A",), (ViewRow("1", ("x",), (ViewAction("Go", "missing"),)),)),)),
    ],
)
def test_invalid_pages_are_rejected(page):
    sources, tab, _ = _fetch_with(page)
    with pytest.raises(LudexError) as info:
        fetch_game_tab(sources, tab)
    assert info.value.code == "invalid_tab_result"


def test_a_valid_page_with_a_row_action_round_trips_to_plain_data():
    commands = (Command("mark", "m", lambda c, a: CommandResult(None)),)
    page = TabPage((ViewDetail((("k", "v"),)), ViewTable(("A",), (ViewRow("1", ("x",), (ViewAction("Go", "mark", ("1",)),)),))), False, 9)
    sources, tab, _ = _fetch_with(page, commands=commands)
    assert page_data(fetch_game_tab(sources, tab)) == {
        "blocks": [
            {"kind": "detail", "fields": [["k", "v"]]},
            {"kind": "table", "columns": ["A"], "rows": [{"id": "1", "cells": ["x"], "actions": [{"label": "Go", "command": "mark", "args": ["1"]}]}]},
        ],
        "more": False,
        "total": 9,
    }


def test_failures_are_stable_codes_and_plugin_errors_pass_through():
    def boom(request):
        raise RuntimeError("secret token")

    sources, tab, _ = _fetch_with(boom)
    with pytest.raises(LudexError) as info:
        fetch_game_tab(sources, tab)
    assert info.value.code == "tab_failed" and "secret" not in info.value.message

    def refused(request):
        raise LudexError("x", "y")

    sources, tab, _ = _fetch_with(refused)
    with pytest.raises(LudexError) as info:
        fetch_game_tab(sources, tab)
    assert (info.value.code, info.value.message) == ("x", "y")


def test_get_game_tab_names_unknown_and_ambiguous_tabs(conn):
    tabs = list_game_tabs(conn, {"couch": plugin(tabs=lambda s, i, c: [GameTab("t", "T", empty)])}, 1)
    with pytest.raises(LudexError) as info:
        get_game_tab(tabs, "couch", "nope")
    assert info.value.code == "unknown_tab"
    with pytest.raises(LudexError) as info:
        get_game_tab(tabs, "couch", "t")
    assert info.value.code == "tab_ambiguous"
    assert get_game_tab(tabs, "couch", "t", store="heroic").store == "heroic"


def test_a_page_that_says_more_must_be_full_so_clients_can_step_by_a_page():
    sources, tab, _ = _fetch_with(TabPage((_rows(10),), more=True))
    with pytest.raises(LudexError) as info:
        fetch_game_tab(sources, tab)
    assert info.value.code == "invalid_tab_result"
    sources, tab, _ = _fetch_with(TabPage((_rows(PAGE_LIMIT),), more=True))
    assert fetch_game_tab(sources, tab).more is True


def test_an_endless_tab_list_is_cut_off_instead_of_hanging_the_game_page(conn):
    import itertools

    endless = lambda s, i, c: (GameTab(f"t{n}", "T", empty) for n in itertools.count())
    tabs = list_game_tabs(conn, {"loop": plugin("loop", endless)}, 1)
    assert len([t for t in tabs if t.store == "steam"]) == 5
