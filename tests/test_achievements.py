from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from ludex import storage
from ludex.accounts import add_account
from ludex.achievements import (
    MAX_ITEMS,
    achievement_summary,
    game_achievements,
    library_achievements,
    sync_achievements,
)
from ludex.errors import LudexError
from ludex.library import import_account
from ludex.paths import StatePaths
from ludex.plugins import Achievement, OwnedGame, PlayRecord, Provider, SourceError
from ludex.storage import connect

STAMP = "2026-01-02T03:04:05Z"


def _paths(tmp_path) -> StatePaths:
    root = tmp_path / "home"
    root.mkdir(mode=0o700, parents=True)
    return StatePaths(root, root / "library.sqlite3", root / "accounts.json", root / "import.lock")


def _library(tmp_path, stores=("shop",), games=(("1", "Hades"), ("2", "Doom"), ("3", "Portal"))):
    paths = _paths(tmp_path)
    conn = connect(paths.database)
    for store in stores:
        add_account(paths, "m", store, {})
        import_account(conn, "m", [OwnedGame(store, i, t) for i, t in games], store=store)
    return paths, conn


class Shop:
    """A store whose answers a test sets per game; ``calls`` records what was asked."""

    def __init__(self, name="shop", played: dict[str, str] | None = None):
        self.name = name
        self.answers: dict[str, object] = {}
        self.calls: list[str] = []
        self.played = played or {}

    def ask(self, config, store_id):
        self.calls.append(store_id)
        answer = self.answers.get(store_id, [])
        if isinstance(answer, Exception):
            raise answer
        return answer

    @property
    def provider(self) -> Provider:
        playtime = (lambda config: {i: PlayRecord(60, when) for i, when in self.played.items()}) if self.played else None
        return Provider(self.name, "s", (), achievements=self.ask, playtime=playtime)


class _Exploding(list):
    def __iter__(self):
        raise RuntimeError("boom while reading the answer")

    def __len__(self):
        return 1


def _items(*unlocked: bool | str) -> list[Achievement]:
    return [Achievement(f"a{i}", f"Name {i}", f"About {i}", (STAMP if u is True else u) or None) for i, u in enumerate(unlocked)]


def _sync(paths, conn, shop, **kwargs):
    return sync_achievements(paths, conn, {shop.name: shop.provider}, **kwargs)


def test_first_sync_stores_the_list_and_reports_no_unlocks(tmp_path):
    paths, conn = _library(tmp_path)
    shop = Shop()
    shop.answers = {"1": _items(True, False, "2026-03-01T00:00:00Z"), "2": []}
    result = _sync(paths, conn, shop)
    assert (result.synced, result.failed, result.new) == (3, 0, ())
    found = game_achievements(conn, 1)
    assert (found.progress.unlocked, found.progress.total, found.error) == (2, 3, None)
    assert [i.id for i in found.items] == ["a2", "a0", "a1"]  # unlocked newest first, then locked
    assert achievement_summary(conn) == {1: found.progress}  # a game without achievements has no summary
    assert game_achievements(conn, 2).progress.total == 0


def test_a_resync_reports_exactly_the_items_that_were_locked_and_are_now_unlocked(tmp_path):
    paths, conn = _library(tmp_path, games=(("1", "Hades"),))
    shop = Shop()
    shop.answers = {"1": _items(True, False, False)}
    _sync(paths, conn, shop)
    shop.answers = {"1": _items(True, STAMP, False) + [Achievement("new", "Added unlocked", "", STAMP)]}  # an item the store added is not an unlock
    result = _sync(paths, conn, shop, force=True)
    assert [(n.game_id, n.title, n.name, n.unlocked_at) for n in result.new] == [(1, "Hades", "Name 1", STAMP)]
    assert result.unchanged == 0
    assert _sync(paths, conn, shop, force=True).unchanged == 1 and _sync(paths, conn, shop, force=True).new == ()


@pytest.mark.parametrize(
    "bad",
    [
        SourceError("shop_unavailable", "down"),
        RuntimeError("boom"),
        [Achievement("a0", "X"), Achievement("a0", "Y")],  # repeated id
        [Achievement("a0", "")],  # blank name
        [Achievement("a0", "X", unlocked_at="yesterday")],
        [Achievement("a0", "X", "d" * 1001)],
        ["not an Achievement"],
        [Achievement(f"a{i}", "X") for i in range(MAX_ITEMS + 1)],
        "ab",
        [Achievement("a0", "bad \ud800 text")],  # a lone surrogate cannot be stored
        [Achievement("a0", "X", unlocked_at="2026-01-02")],  # not a full UTC time
        [Achievement("a0", "X", unlocked_at="2026-01-02T03:04:05")],  # no Z
        _Exploding(),
    ],
)
def test_a_failed_or_invalid_answer_keeps_the_cached_list(tmp_path, bad):
    paths, conn = _library(tmp_path, games=(("1", "Hades"),))
    shop = Shop()
    shop.answers = {"1": _items(True, False)}
    _sync(paths, conn, shop)
    before = game_achievements(conn, 1).items
    shop.answers = {"1": bad}
    result = _sync(paths, conn, shop, force=True)
    assert (result.synced, result.failed) == (0, 1)
    found = game_achievements(conn, 1)
    assert found.items == before and (found.progress.unlocked, found.progress.total) == (1, 2)
    assert found.error in {"shop_unavailable", "failed", "invalid"}
    shop.answers = {"1": _items(True, True)}
    assert _sync(paths, conn, shop, force=True).synced == 1 and game_achievements(conn, 1).error is None


def test_a_rate_limit_or_private_profile_stops_that_account_and_is_reported_without_a_retry_mark(tmp_path):
    for error in (SourceError("shop_rate_limited", "slow down"), SourceError("shop_auth_failed", "bad key"), SourceError("profile_private", "make it public"), SourceError("invalid_config", "no key")):
        paths, conn = _library(tmp_path / error.code)
        shop = Shop()
        shop.answers = {"1": error}
        result = _sync(paths, conn, shop)
        assert shop.calls == ["1"] and result.synced == 0 and result.problems == {"shop:m": error.message}
        assert conn.execute("SELECT COUNT(*) FROM achievement_sync").fetchone()[0] == 0  # nothing marked: the next run asks again


def test_a_failing_plugin_never_hides_the_secret_text_or_stops_the_run(tmp_path):
    paths, conn = _library(tmp_path)
    shop = Shop()
    shop.answers = {"1": RuntimeError("token=SECRET"), "2": _items(True), "3": SourceError("shop_unavailable", "down")}
    result = _sync(paths, conn, shop)
    assert (result.synced, result.failed) == (1, 2) and "SECRET" not in str(result.as_dict())


def test_the_run_picks_played_since_then_never_asked_then_old_failures_and_honours_the_limit(tmp_path):
    paths, conn = _library(tmp_path, games=(("1", "Hades"), ("2", "Doom"), ("3", "Portal"), ("4", "Quiet")))
    shop = Shop()
    for i in "1234":
        shop.answers[i] = _items(True)
    _sync(paths, conn, shop)
    assert _sync(paths, conn, shop).synced == 0 and _sync(paths, conn, shop).skipped == 4  # up to date
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(timespec="seconds").replace("+00:00", "Z")
    played = Shop(played={"2": future, "4": "2000-01-01T00:00:00Z"})
    played.answers = shop.answers
    shop.calls.clear()
    assert _sync(paths, conn, played).synced == 1 and played.calls == ["2"]  # only the game played since its sync
    shop.answers["3"] = SourceError("shop_unavailable", "down")
    _sync(paths, conn, shop, games=[3], force=True)
    old = (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat(timespec="seconds").replace("+00:00", "Z")
    shop.calls.clear()
    assert _sync(paths, conn, shop).synced == 0 and shop.calls == []  # a fresh failure waits
    conn.execute("UPDATE achievement_sync SET synced_at = ? WHERE store_id = '3'", (old,))
    shop.answers["3"] = _items(True, True)
    assert _sync(paths, conn, shop).synced == 1 and shop.calls == ["3"]
    shop.calls.clear()
    result = _sync(paths, conn, shop, force=True, limit=2)
    assert len(shop.calls) == 2 and result.synced == 2 and result.skipped == 2


def test_never_asked_games_come_before_the_limit_cuts_and_unknown_stores_are_ignored(tmp_path):
    paths, conn = _library(tmp_path)
    import_account(conn, "m", [OwnedGame("other", "9", "Elsewhere")], store="other")
    shop = Shop()
    shop.answers = {"1": _items(True), "2": _items(True), "3": _items(True)}
    result = _sync(paths, conn, shop, limit=2)
    assert (result.synced, result.skipped, shop.calls) == (2, 1, ["1", "2"])  # "other" has no achievements capability
    assert _sync(paths, conn, shop, limit=2).synced == 1 and shop.calls[-1] == "3"
    with pytest.raises(LudexError) as info:
        _sync(paths, conn, shop, limit=0)
    assert info.value.code == "invalid_limit"


def test_a_sync_can_be_stopped_and_reports_progress(tmp_path):
    paths, conn = _library(tmp_path)
    shop = Shop()
    seen: list[tuple[int, int]] = []
    result = _sync(paths, conn, shop, report=lambda done, total: seen.append((done, total)), should_stop=lambda: len(shop.calls) >= 1)
    assert result.stopped and shop.calls == ["1"] and seen == [(1, 3)] and result.skipped == 2


def test_removed_copies_are_not_asked(tmp_path):
    paths, conn = _library(tmp_path)
    import_account(conn, "m", [OwnedGame("shop", "1", "Hades")], store="shop")  # Doom and Portal are removed
    shop = Shop()
    _sync(paths, conn, shop)
    assert shop.calls == ["1"]


def test_a_merged_game_shows_its_best_copy_once(tmp_path):
    paths = _paths(tmp_path)
    conn = connect(paths.database)
    for store in ("shop", "club"):
        add_account(paths, store, store, {})
        import_account(conn, store, [OwnedGame(store, "1", "Hades")], store=store)
    shop, club = Shop("shop"), Shop("club")
    shop.answers = {"1": _items(True, False, False)}
    club.answers = {"1": _items(True, True, False, False)}
    sync_achievements(paths, conn, {"shop": shop.provider, "club": club.provider})
    assert conn.execute("SELECT COUNT(*) FROM games").fetchone()[0] == 1  # the same title in two stores is one game
    [(game_id, progress)] = achievement_summary(conn).items()
    assert (progress.unlocked, progress.total, progress.percent) == (2, 4, 50)
    assert game_achievements(conn, game_id).store == "club"
    assert [g.title for g in library_achievements(conn)] == ["Hades"]


def test_the_library_view_sorts_and_filters(tmp_path):
    paths, conn = _library(tmp_path)
    shop = Shop()
    shop.answers = {"1": _items(True, False), "2": _items(True, True, True), "3": _items(True, True, False, False)}
    _sync(paths, conn, shop)
    names = lambda **kw: [g.title for g in library_achievements(conn, **kw)]
    assert names() == ["Doom", "Portal", "Hades"] and names(sort="unlocked") == ["Doom", "Portal", "Hades"] and names(sort="title") == ["Doom", "Hades", "Portal"]
    assert names(incomplete=True) == ["Portal", "Hades"]
    with pytest.raises(LudexError) as info:
        library_achievements(conn, "luck")
    assert info.value.code == "invalid_sort"


def test_a_version_5_database_gains_the_achievement_tables(tmp_path):
    database = tmp_path / "old.sqlite3"
    raw = sqlite3.connect(database, isolation_level=None)
    for statement in storage._SCHEMA_V1 + storage._SCHEMA_V2 + storage._SCHEMA_V3 + storage._SCHEMA_V4 + storage._SCHEMA_V5:
        raw.execute(statement)
    raw.execute("INSERT INTO meta(key, value) VALUES ('schema_version', '5')")
    raw.close()
    conn = connect(database)
    assert conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0] == str(storage.SCHEMA_VERSION)
    assert conn.execute("SELECT COUNT(*) FROM achievements").fetchone()[0] == 0 and achievement_summary(conn) == {}


def test_a_bad_answer_never_stops_the_copies_after_it(tmp_path):
    paths, conn = _library(tmp_path)
    shop = Shop()
    shop.answers = {"1": _Exploding(), "2": [Achievement("a", "bad \ud800")], "3": _items(True)}
    result = _sync(paths, conn, shop)
    assert (result.synced, result.failed) == (1, 2) and game_achievements(conn, 3).progress.total == 1


def test_ids_are_kept_exactly_and_times_are_normalized(tmp_path):
    paths, conn = _library(tmp_path, games=(("1", "Hades"),))
    shop = Shop()
    shop.answers = {"1": [
        Achievement("A", "Upper", unlocked_at="2026-01-02T03:04:05.500Z"),
        Achievement(" A", "Spaced", unlocked_at="2026-01-02T03:04:05Z"),
        Achievement("b", "Locked"),
    ]}
    assert _sync(paths, conn, shop).failed == 0
    found = game_achievements(conn, 1)
    assert [(i.id, i.unlocked_at) for i in found.items] == [("A", STAMP), (" A", STAMP), ("b", None)]  # both ids kept, fractions dropped


def test_a_stop_error_ends_only_that_account_and_does_not_use_up_the_limit(tmp_path):
    paths = _paths(tmp_path)
    conn = connect(paths.database)
    for account, ids in (("private", ("1", "2", "3")), ("fine", ("7",))):
        add_account(paths, account, "shop", {})
        import_account(conn, account, [OwnedGame("shop", i, f"Game {i}") for i in ids], store="shop")
    asked: list[tuple[str, str]] = []

    def ask(config, store_id):
        asked.append(("", store_id))
        if store_id in {"1", "2", "3"}:
            raise SourceError("profile_private", "make it public")
        return _items(True)

    provider = Provider("shop", "s", (), achievements=ask)
    result = sync_achievements(paths, conn, {"shop": provider}, limit=1)
    assert [store_id for _, store_id in asked] == ["1", "7"]  # the blocked account is tried once, the limit goes on to the next
    assert result.synced == 1 and result.problems == {"shop:private": "make it public"}
    assert game_achievements(conn, 4).progress.total == 1 and game_achievements(conn, 1) is None


def test_two_accounts_owning_one_game_keep_their_own_progress(tmp_path):
    paths = _paths(tmp_path)
    conn = connect(paths.database)
    for account in ("a", "b"):
        add_account(paths, account, "shop", {"who": account})
        import_account(conn, account, [OwnedGame("shop", "1", "Hades")], store="shop")
    answers = {"a": _items(True, False), "b": _items(False, False)}
    provider = Provider("shop", "s", (), achievements=lambda config, store_id: answers[config["who"]])
    result = sync_achievements(paths, conn, {"shop": provider})
    assert result.synced == 2 and result.new == ()
    assert conn.execute("SELECT COUNT(*) FROM achievement_sync").fetchone()[0] == 2
    assert achievement_summary(conn)[1].unlocked == 1  # the better account's figure
    answers["b"] = _items(True, False)
    again = sync_achievements(paths, conn, {"shop": provider}, force=True)
    assert [n.name for n in again.new] == ["Name 0"]  # b's own unlock, not a's


def test_a_forced_limited_run_still_prefers_played_since_over_never_asked(tmp_path):
    paths, conn = _library(tmp_path, games=(("1", "Hades"), ("2", "Doom")))
    shop = Shop()
    shop.answers = {"1": _items(True), "2": _items(True)}
    _sync(paths, conn, shop, games=[1])  # game 2 was never asked
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(timespec="seconds").replace("+00:00", "Z")
    played = Shop(played={"1": future})
    played.answers = shop.answers
    _sync(paths, conn, played, force=True, limit=1)
    assert played.calls == ["1"]


def test_a_stale_response_never_overwrites_a_newer_one(tmp_path):
    paths, conn = _library(tmp_path, games=(("1", "Hades"),))
    shop = Shop()
    shop.answers = {"1": _items(False, False)}
    _sync(paths, conn, shop)
    state = {"nested": False}
    stale = _items(False, False)
    newer = _items(True, False)

    def ask(config, store_id):
        if not state["nested"]:
            state["nested"] = True  # while this (older) answer is in flight, another run stores a newer one
            shop.answers = {"1": newer}
            sync_achievements(paths, conn, {"shop": shop.provider}, force=True)
        return stale

    import time

    time.sleep(1.1)  # synced_at has one-second resolution
    result = sync_achievements(paths, conn, {"shop": Provider("shop", "s", (), achievements=ask)}, force=True)
    assert result.synced == 0 and result.new == ()
    assert game_achievements(conn, 1).progress.unlocked == 1


def test_completion_sorts_by_the_exact_ratio_not_the_rounded_percent(tmp_path):
    paths, conn = _library(tmp_path, games=(("1", "Many"), ("2", "Few")))
    shop = Shop()
    shop.answers = {"1": [Achievement(f"a{i}", "X", unlocked_at=STAMP if i < 66 else None) for i in range(100)], "2": _items(True, True, False)}
    _sync(paths, conn, shop)
    assert [g.title for g in library_achievements(conn)] == ["Few", "Many"]  # 2/3 beats 66/100 though both show 66%
    assert [g.title for g in library_achievements(conn, "unlocked")] == ["Many", "Few"]


def test_a_run_can_target_one_copy_and_cap_the_requests_made(tmp_path):
    paths, conn = _library(tmp_path, stores=("shop", "other"), games=(("1", "Hades"),))
    shop, other = Shop("shop"), Shop("other")
    sources = {"shop": shop.provider, "other": other.provider}
    sync_achievements(paths, conn, sources, copy=("other", "1"), force=True)
    assert shop.calls == [] and other.calls == ["1"]
    shop.answers["1"] = SourceError("profile_private", "private")
    other.calls.clear()
    result = sync_achievements(paths, conn, sources, force=True, max_requests=1)
    assert shop.calls == ["1"] and other.calls == [] and "shop:m" in result.problems  # a refused answer used the request too


def test_a_game_with_thousands_of_achievements_is_kept_whole(tmp_path):
    paths, conn = _library(tmp_path, games=(("1", "Bold New World"),))
    shop = Shop()
    shop.answers["1"] = [Achievement(f"a{i}", f"Name {i}", unlocked_at=STAMP if i < 3 else None) for i in range(5000)]  # as Steam lists one
    assert _sync(paths, conn, shop).synced == 1
    assert (achievement_summary(conn)[1].unlocked, achievement_summary(conn)[1].total) == (3, 5000)
