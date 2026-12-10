"""Achievements: asked of a store plugin, kept in the library database, summarized for the frontends.

A plugin that declares ``achievements`` (see ``ludex.plugins``) answers per game. The core stores each
answer per store copy and replaces a copy's list only with a complete, valid answer, so a failed or partial
fetch never loses what is cached. Achievements only change while a game is played, so a run asks only
for copies never synced, played since their last sync, or whose last attempt failed more than 6 hours ago
(``force`` asks for all). A copy's first answer never counts as an unlock: only an item that was locked in
the cache and is unlocked now is new. A game's summary is taken from its best copy (the most unlocked).
"""
from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .accounts import get_account
from .errors import LudexError
from .paths import StatePaths
from .playtime import epoch, play_stats
from .plugins import Achievement, Provider
from .storage import utc_now, writer_lock

MAX_ITEMS = 1000
MAX_ID = 200
MAX_NAME = 200
MAX_DESCRIPTION = 1000
RETRY_AFTER = timedelta(hours=6)
DEFAULT_LIMIT = 25
SORTS = ("completion", "unlocked", "title")

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_STOP_CODES = {"invalid_config", "profile_private"}


@dataclass(frozen=True, slots=True)
class Progress:
    unlocked: int
    total: int

    @property
    def percent(self) -> int:
        return self.unlocked * 100 // self.total if self.total else 0

    def as_dict(self) -> dict[str, int]:
        return {"unlocked": self.unlocked, "total": self.total, "percent": self.percent}


@dataclass(frozen=True, slots=True)
class GameProgress:
    game_id: int
    title: str
    progress: Progress

    def as_dict(self) -> dict[str, object]:
        return {"id": self.game_id, "title": self.title, **self.progress.as_dict()}


@dataclass(frozen=True, slots=True)
class AchievementRow:
    id: str
    name: str
    description: str
    unlocked_at: str | None  # ISO 8601 UTC; "" unlocked at an unknown time; None locked
    hidden: bool

    @property
    def unlocked(self) -> bool:
        return self.unlocked_at is not None

    def as_dict(self) -> dict[str, object]:
        return {"id": self.id, "name": self.name, "description": self.description, "unlocked": self.unlocked, "unlocked_at": self.unlocked_at or None, "hidden": self.hidden}


@dataclass(frozen=True, slots=True)
class GameAchievements:
    store: str
    store_id: str
    synced_at: str  # ISO 8601 UTC of the last attempt
    error: str | None  # the code of the last attempt's failure, when it failed (the items are from before)
    progress: Progress
    items: tuple[AchievementRow, ...]  # unlocked newest first, then locked in the store's order

    def as_dict(self) -> dict[str, object]:
        return {"store": self.store, "store_id": self.store_id, "synced_at": self.synced_at, "error": self.error, **self.progress.as_dict(), "achievements": [i.as_dict() for i in self.items]}


@dataclass(frozen=True, slots=True)
class NewUnlock:
    game_id: int
    title: str
    store: str
    name: str
    unlocked_at: str

    def as_dict(self) -> dict[str, object]:
        return {"game_id": self.game_id, "title": self.title, "store": self.store, "name": self.name, "unlocked_at": self.unlocked_at or None}


@dataclass(frozen=True, slots=True)
class SyncResult:
    synced: int = 0  # copies whose list was replaced
    unchanged: int = 0  # of those, how many were identical to the cache
    failed: int = 0  # a plugin failed or answered invalidly; the cache is kept
    skipped: int = 0  # up to date, or beyond the limit
    stopped: bool = False  # the caller asked to stop; run again to continue
    new: tuple[NewUnlock, ...] = ()
    problems: Mapping[str, str] = field(default_factory=dict)  # account ref -> reason

    def as_dict(self) -> dict[str, object]:
        return {
            "synced": self.synced, "unchanged": self.unchanged, "failed": self.failed, "skipped": self.skipped,
            "stopped": self.stopped, "new": [n.as_dict() for n in self.new], "problems": dict(self.problems),
        }


def _best(candidates: Sequence[tuple[int, int]]) -> tuple[int, int]:
    return max(candidates, key=lambda c: (c[0], c[1]))


def achievement_summary(conn: sqlite3.Connection) -> dict[int, Progress]:
    """Progress per game with achievements, from each game's best copy; games without any are left out."""
    best: dict[int, tuple[int, int]] = {}
    for row in conn.execute(
        "SELECT o.game_id, s.unlocked, s.total FROM ownership o JOIN achievement_sync s "
        "ON s.store = o.store AND s.store_id = o.store_id WHERE o.removed = 0 AND s.total > 0"
    ).fetchall():
        mine = (row["unlocked"], row["total"])
        best[row["game_id"]] = _best((best[row["game_id"]], mine)) if row["game_id"] in best else mine
    return {game_id: Progress(unlocked, total) for game_id, (unlocked, total) in best.items()}


def library_achievements(conn: sqlite3.Connection, sort: str = "completion", incomplete: bool = False) -> list[GameProgress]:
    """Every game with achievements and its progress. ``sort``: ``completion`` (highest first), ``unlocked`` (most first) or ``title``."""
    if sort not in SORTS:
        raise LudexError("invalid_sort", f"sort must be one of: {', '.join(SORTS)}")
    titles = {row["id"]: row["title"] for row in conn.execute("SELECT id, title FROM games").fetchall()}
    found = [GameProgress(g, titles.get(g, ""), p) for g, p in achievement_summary(conn).items()]
    if incomplete:
        found = [g for g in found if g.progress.unlocked < g.progress.total]
    keys: dict[str, Callable[[GameProgress], tuple]] = {
        "completion": lambda g: (-g.progress.percent, -g.progress.unlocked, g.title.casefold(), g.game_id),
        "unlocked": lambda g: (-g.progress.unlocked, g.title.casefold(), g.game_id),
        "title": lambda g: (g.title.casefold(), g.game_id),
    }
    return sorted(found, key=keys[sort])


def game_achievements(conn: sqlite3.Connection, game_id: int) -> GameAchievements | None:
    """The cached achievements of a game's best copy, or ``None`` when none of its copies was ever asked."""
    rows = conn.execute(
        "SELECT s.store, s.store_id, s.synced_at, s.error, s.total, s.unlocked FROM ownership o JOIN achievement_sync s "
        "ON s.store = o.store AND s.store_id = o.store_id WHERE o.game_id = ? AND o.removed = 0",
        (game_id,),
    ).fetchall()
    if not rows:
        return None
    best = max(rows, key=lambda r: (r["unlocked"], r["total"], r["synced_at"]))
    items = [
        AchievementRow(r["ach_id"], r["name"], r["description"], r["unlocked_at"], bool(r["hidden"]))
        for r in conn.execute(
            "SELECT ach_id, name, description, unlocked_at, hidden FROM achievements WHERE store = ? AND store_id = ? ORDER BY position",
            (best["store"], best["store_id"]),
        ).fetchall()
    ]
    unlocked = sorted((i for i in items if i.unlocked), key=lambda i: i.unlocked_at or "", reverse=True)
    locked = [i for i in items if not i.unlocked]
    return GameAchievements(best["store"], best["store_id"], best["synced_at"], best["error"], Progress(best["unlocked"], best["total"]), tuple(unlocked + locked))


def _clean(value: object, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = _CONTROL.sub(" ", value).strip()
    return text if len(text) <= limit else None


def _valid_time(value: object) -> bool:
    if value is None or value == "":
        return True
    if not isinstance(value, str):
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def _validate(answer: object) -> list[Achievement] | None:
    """The cleaned list, or ``None`` when the answer breaks the contract (it is then rejected whole)."""
    if isinstance(answer, (str, bytes)) or not isinstance(answer, Sequence) or len(answer) > MAX_ITEMS:
        return None
    seen: set[str] = set()
    found: list[Achievement] = []
    for item in answer:
        if not isinstance(item, Achievement):
            return None
        ident, name, description = _clean(item.id, MAX_ID), _clean(item.name, MAX_NAME), _clean(item.description, MAX_DESCRIPTION)
        if not ident or not name or description is None or ident in seen or not isinstance(item.hidden, bool) or not _valid_time(item.unlocked_at):
            return None
        seen.add(ident)
        found.append(Achievement(ident, name, description, item.unlocked_at, item.hidden))
    return found


def _is_stop(code: str) -> bool:
    return code in _STOP_CODES or code.endswith("_rate_limited") or code.endswith("_auth_failed")


def _attempt_time(synced_at: str) -> datetime | None:
    try:
        return datetime.fromtimestamp(epoch(synced_at), timezone.utc)
    except ValueError:
        return None


def _candidates(conn: sqlite3.Connection, sources: Mapping[str, Provider], games: Sequence[int] | None) -> list[tuple[int, str, str, str, str]]:
    """``(game_id, title, store, store_id, account)`` of each owned copy whose store can report achievements, one per copy."""
    query = "SELECT o.game_id, g.title, o.store, o.store_id, o.account FROM ownership o JOIN games g ON g.id = o.game_id WHERE o.removed = 0"
    args: list[object] = []
    if games is not None:
        query += f" AND o.game_id IN ({','.join('?' * len(games))})"
        args.extend(games)
    seen: set[tuple[str, str]] = set()
    found = []
    for row in conn.execute(query + " ORDER BY o.id", args).fetchall():
        provider = sources.get(row["store"])
        key = (row["store"], row["store_id"])
        if provider is None or provider.achievements is None or key in seen:
            continue
        seen.add(key)
        found.append((row["game_id"], row["title"], row["store"], row["store_id"], row["account"]))
    return found


def sync_achievements(
    paths: StatePaths,
    conn: sqlite3.Connection,
    sources: Mapping[str, Provider],
    *,
    games: Sequence[int] | None = None,
    force: bool = False,
    limit: int = DEFAULT_LIMIT,
    report: Callable[[int, int], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> SyncResult:
    """Ask the plugins for the achievements that may have changed (network inside the plugins); the writer lock is held per copy.

    ``games`` limits the run to those game ids; ``force`` asks for every copy; ``limit`` caps the copies asked
    (played-since first, then never asked, then the oldest). ``report(done, total)`` runs after each copy.
    A stop-class error (rate limit, auth, bad config, private profile) ends the run for that account, and any
    other failure only skips that copy. ponytail: sequential on purpose, so a plugin's own rate limit holds.
    """
    if limit < 1:
        raise LudexError("invalid_limit", "limit must be at least 1")
    candidates = _candidates(conn, sources, games)
    state = {(r["store"], r["store_id"]): r for r in conn.execute("SELECT store, store_id, synced_at, error FROM achievement_sync").fetchall()}
    played = {}
    if not force and any(c[2:4] in state for c in candidates):
        try:
            played = play_stats(paths, sources, conn)[0]
        except Exception:  # without play times, the other rules still apply
            played = {}
    now = datetime.now(timezone.utc)
    wanted: list[tuple[tuple[int, str], tuple[int, str, str, str, str]]] = []
    for candidate in candidates:
        game_id, _title, store, store_id, _account = candidate
        row = state.get((store, store_id))
        when = _attempt_time(row["synced_at"]) if row is not None else None
        if row is None:
            rank = 1
        elif force:
            rank = 3
        elif (last := played.get(game_id)) is not None and last.last_played and when is not None and epoch(last.last_played) > when.timestamp():
            rank = 0
        elif row["error"] is not None and (when is None or now - when > RETRY_AFTER):
            rank = 2
        else:
            continue
        wanted.append(((rank, row["synced_at"] if row is not None else ""), candidate))
    wanted.sort(key=lambda w: w[0])
    chosen = [c for _, c in wanted[:limit]]
    skipped = len(candidates) - len(chosen)
    synced = unchanged = failed = 0
    new: list[NewUnlock] = []
    problems: dict[str, str] = {}
    blocked: set[str] = set()
    for done, (game_id, title, store, store_id, account) in enumerate(chosen, 1):
        if should_stop is not None and should_stop():
            return SyncResult(synced, unchanged, failed, skipped + len(chosen) - done + 1, True, tuple(new), problems)
        ref = f"{store}:{account}"
        if ref in blocked:
            skipped += 1
        else:
            outcome = _sync_copy(paths, conn, sources[store], game_id, title, store, store_id, ref)
            if outcome[0] == "stop":
                blocked.add(ref)
                problems[ref] = outcome[1]
                skipped += 1
            elif outcome[0] == "failed":
                failed += 1
                problems.setdefault(ref, outcome[1])
            else:
                synced += 1
                if outcome[0] == "same":
                    unchanged += 1
                new.extend(outcome[2])
        if report is not None:
            report(done, len(chosen))
    return SyncResult(synced, unchanged, failed, skipped, False, tuple(new), problems)


def _sync_copy(paths, conn, provider, game_id, title, store, store_id, ref):
    """``("stop", reason)``, ``("failed", reason)``, or ``("same" | "changed", "", new unlocks)``."""
    try:
        config = get_account(paths, ref).config
        answer = provider.achievements(config, store_id)
    except LudexError as exc:
        code, message = exc.code, exc.message
    except Exception:  # a broken plugin must not stop the rest
        code, message = "failed", "the plugin failed"
    else:
        items = _validate(answer)
        if items is not None:
            return _store(paths, conn, game_id, title, store, store_id, items)
        code, message = "invalid", "the plugin returned invalid achievements"
    if _is_stop(code):
        return ("stop", message)
    with writer_lock(paths.import_lock):
        conn.execute(
            "INSERT INTO achievement_sync(store, store_id, synced_at, total, unlocked, error) VALUES (?, ?, ?, 0, 0, ?) "
            "ON CONFLICT(store, store_id) DO UPDATE SET synced_at = excluded.synced_at, error = excluded.error",
            (store, store_id, utc_now(), code),
        )
    return ("failed", message)


def _store(paths, conn, game_id, title, store, store_id, items: list[Achievement]):
    with writer_lock(paths.import_lock):
        old = {r["ach_id"]: (r["unlocked_at"], r["position"], r["name"], r["description"], r["hidden"]) for r in conn.execute("SELECT ach_id, position, name, description, unlocked_at, hidden FROM achievements WHERE store = ? AND store_id = ?", (store, store_id)).fetchall()}
        now_rows = {a.id: (a.unlocked_at, i, a.name, a.description, int(a.hidden)) for i, a in enumerate(items)}
        new = tuple(
            NewUnlock(game_id, title, store, a.name, a.unlocked_at or "")
            for a in items
            if a.unlocked_at is not None and a.id in old and old[a.id][0] is None
        )
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DELETE FROM achievements WHERE store = ? AND store_id = ?", (store, store_id))
            conn.executemany(
                "INSERT INTO achievements(store, store_id, ach_id, position, name, description, hidden, unlocked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [(store, store_id, a.id, i, a.name, a.description, int(a.hidden), a.unlocked_at) for i, a in enumerate(items)],
            )
            conn.execute(
                "INSERT INTO achievement_sync(store, store_id, synced_at, total, unlocked, error) VALUES (?, ?, ?, ?, ?, NULL) "
                "ON CONFLICT(store, store_id) DO UPDATE SET synced_at = excluded.synced_at, total = excluded.total, unlocked = excluded.unlocked, error = NULL",
                (store, store_id, utc_now(), len(items), sum(1 for a in items if a.unlocked_at is not None)),
            )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    return ("same" if old == now_rows else "changed", "", new)
