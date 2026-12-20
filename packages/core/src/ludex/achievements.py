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
from fractions import Fraction
from datetime import datetime, timedelta, timezone

from .accounts import get_account
from .errors import LudexError
from .paths import StatePaths
from .playtime import epoch, play_stats
from .plugins import Achievement, Provider
from .storage import utc_now, writer_lock

MAX_ITEMS = 10_000  # Steam has games with 5000
MAX_ID = 200
MAX_NAME = 200
MAX_DESCRIPTION = 1000
RETRY_AFTER = timedelta(hours=6)
DEFAULT_LIMIT = 25
SORTS = ("completion", "unlocked", "title")

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_UTC = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z")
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
    account: str
    synced_at: str  # ISO 8601 UTC of the last attempt
    error: str | None  # the code of the last attempt's failure, when it failed (the items are from before)
    progress: Progress
    items: tuple[AchievementRow, ...]  # unlocked newest first, then locked in the store's order

    def as_dict(self) -> dict[str, object]:
        return {"store": self.store, "store_id": self.store_id, "account": self.account, "synced_at": self.synced_at, "error": self.error, **self.progress.as_dict(), "achievements": [i.as_dict() for i in self.items]}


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


def get_achievement_sync(conn: sqlite3.Connection) -> bool:
    """Whether the GUI updates achievements when it starts (default yes)."""
    row = conn.execute("SELECT value FROM meta WHERE key = 'achievement_sync'").fetchone()
    return row is None or row["value"] != "0"


def set_achievement_sync(conn: sqlite3.Connection, on: bool | None) -> None:
    """Turn it on or off; ``None`` goes back to the default (on)."""
    with conn:
        if on is None or on:
            conn.execute("DELETE FROM meta WHERE key = 'achievement_sync'")
        else:
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('achievement_sync', '0')")


def achievement_summary(conn: sqlite3.Connection) -> dict[int, Progress]:
    """Progress per game with achievements, from each game's best copy (an account's own progress); games without any are left out."""
    best: dict[int, tuple[int, int]] = {}
    for row in conn.execute(
        "SELECT o.game_id, s.unlocked, s.total FROM ownership o JOIN achievement_sync s "
        "ON s.store = o.store AND s.store_id = o.store_id AND s.account = o.account WHERE o.removed = 0 AND s.total > 0"
    ).fetchall():
        mine = (row["unlocked"], row["total"])
        best[row["game_id"]] = max(best[row["game_id"]], mine) if row["game_id"] in best else mine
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
        "completion": lambda g: (-Fraction(g.progress.unlocked, g.progress.total), -g.progress.unlocked, g.title.casefold(), g.game_id),
        "unlocked": lambda g: (-g.progress.unlocked, g.title.casefold(), g.game_id),
        "title": lambda g: (g.title.casefold(), g.game_id),
    }
    return sorted(found, key=keys[sort])


def game_achievements(conn: sqlite3.Connection, game_id: int) -> GameAchievements | None:
    """The cached achievements of a game's best copy, or ``None`` when none of its copies was ever asked."""
    rows = conn.execute(
        "SELECT s.store, s.store_id, s.account, s.synced_at, s.error, s.total, s.unlocked FROM ownership o JOIN achievement_sync s "
        "ON s.store = o.store AND s.store_id = o.store_id AND s.account = o.account WHERE o.game_id = ? AND o.removed = 0",
        (game_id,),
    ).fetchall()
    if not rows:
        return None
    best = max(rows, key=lambda r: (r["unlocked"], r["total"], r["synced_at"]))
    items = [
        AchievementRow(r["ach_id"], r["name"], r["description"], r["unlocked_at"], bool(r["hidden"]))
        for r in conn.execute(
            "SELECT ach_id, name, description, unlocked_at, hidden FROM achievements WHERE store = ? AND store_id = ? AND account = ? ORDER BY position",
            (best["store"], best["store_id"], best["account"]),
        ).fetchall()
    ]
    unlocked = sorted((i for i in items if i.unlocked), key=lambda i: i.unlocked_at or "", reverse=True)  # times are stored as sortable UTC text
    locked = [i for i in items if not i.unlocked]
    progress = Progress(len(unlocked), len(items))  # from the items read, so a write between the two queries cannot split them
    return GameAchievements(best["store"], best["store_id"], best["account"], best["synced_at"], best["error"], progress, tuple(unlocked + locked))


def _clean(value: object, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = _CONTROL.sub(" ", value).strip()
    return text if len(text) <= limit and _encodable(text) else None


def _encodable(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _utc(value: object) -> str | None | bool:
    """``None`` for locked, ``""`` for an unknown time, the normalized ``YYYY-MM-DDTHH:MM:SSZ`` text, or ``False`` when invalid."""
    if value is None or value == "":
        return value
    if not isinstance(value, str) or not _UTC.fullmatch(value):
        return False
    try:
        when = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        return False
    return when.isoformat(timespec="seconds").replace("+00:00", "Z")


def _validate(answer: object) -> list[Achievement] | None:
    """The cleaned list, or ``None`` when the answer breaks the contract (it is then rejected whole). Ids are kept exactly as given."""
    if isinstance(answer, (str, bytes)) or not isinstance(answer, Sequence) or len(answer) > MAX_ITEMS:
        return None
    seen: set[str] = set()
    found: list[Achievement] = []
    for item in answer:
        if not isinstance(item, Achievement):
            return None
        ident, name, description = item.id, _clean(item.name, MAX_NAME), _clean(item.description, MAX_DESCRIPTION)
        when = _utc(item.unlocked_at)
        if not (isinstance(ident, str) and ident.strip() and len(ident) <= MAX_ID and _encodable(ident)) or ident in seen:
            return None
        if not name or description is None or when is False or not isinstance(item.hidden, bool):
            return None
        seen.add(ident)
        found.append(Achievement(ident, name, description, when, item.hidden))
    return found


def _is_stop(code: str) -> bool:
    return code in _STOP_CODES or code.endswith("_rate_limited") or code.endswith("_auth_failed")


def _attempt_time(synced_at: str) -> datetime | None:
    try:
        return datetime.fromtimestamp(epoch(synced_at), timezone.utc)
    except ValueError:
        return None


def _candidates(conn: sqlite3.Connection, sources: Mapping[str, Provider], games: Sequence[int] | None) -> list[tuple[int, str, str, str, str]]:
    """``(game_id, title, store, store_id, account)`` of each owned copy (one per account) whose store can report achievements."""
    query = "SELECT o.game_id, g.title, o.store, o.store_id, o.account FROM ownership o JOIN games g ON g.id = o.game_id WHERE o.removed = 0"
    args: list[object] = []
    if games is not None:
        query += f" AND o.game_id IN ({','.join('?' * len(games))})"
        args.extend(games)
    found = []
    for row in conn.execute(query + " ORDER BY o.id", args).fetchall():
        provider = sources.get(row["store"])
        if provider is not None and provider.achievements is not None:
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
    copy: tuple[str, str] | None = None,
    max_requests: int | None = None,
    report: Callable[[int, int], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> SyncResult:
    """Ask the plugins for the achievements that may have changed (network inside the plugins); the writer lock is held per copy.

    ``games`` limits the run to those game ids; ``force`` makes every copy eligible; ``limit`` caps the copies
    asked (played-since first, then never asked, then old failures, then the oldest). ``report(done, total)``
    runs after each copy asked. A stop-class error (rate limit, auth, bad config, private profile) ends the run
    for that account without using up the limit, and any other failure only skips that copy.
    ``copy`` limits the run to the copies with that ``(store, store_id)``; ``max_requests`` caps the calls made to
    plugins, stop-class answers included (so a caller can promise one request).
    ponytail: sequential on purpose, so a plugin's own rate limit holds.
    """
    if limit < 1:
        raise LudexError("invalid_limit", "limit must be at least 1")
    candidates = _candidates(conn, sources, games)
    if copy is not None:
        candidates = [c for c in candidates if (c[2], c[3]) == copy]
    state = {(r["store"], r["store_id"], r["account"]): r for r in conn.execute("SELECT store, store_id, account, synced_at, error FROM achievement_sync").fetchall()}
    played = {}
    if any(c[2:] in state for c in candidates):
        try:
            played = play_stats(paths, sources, conn)[0]
        except Exception:  # without play times, the other rules still apply
            played = {}
    now = datetime.now(timezone.utc)
    wanted: list[tuple[tuple[int, str], tuple[int, str, str, str, str]]] = []
    for candidate in candidates:
        game_id, _title, store, store_id, account = candidate
        row = state.get((store, store_id, account))
        when = _attempt_time(row["synced_at"]) if row is not None else None
        last = played.get(game_id)
        if row is None:
            rank = 1
        elif last is not None and last.last_played and when is not None and epoch(last.last_played) > when.timestamp():
            rank = 0
        elif row["error"] is not None and (when is None or now - when > RETRY_AFTER):
            rank = 2
        elif force:
            rank = 3
        else:
            continue
        wanted.append(((rank, row["synced_at"] if row is not None else ""), candidate))
    wanted.sort(key=lambda w: w[0])
    total = min(limit, len(wanted))
    synced = unchanged = failed = attempts = 0
    new: list[NewUnlock] = []
    problems: dict[str, str] = {}
    blocked: set[str] = set()
    requests = 0
    for _, (game_id, title, store, store_id, account) in wanted:
        if attempts >= limit or (max_requests is not None and requests >= max_requests):
            break
        ref = f"{store}:{account}"
        if ref in blocked:
            continue
        if should_stop is not None and should_stop():
            return SyncResult(synced, unchanged, failed, len(candidates) - attempts, True, tuple(new), problems)
        attempts += 1
        requests += 1
        before = state.get((store, store_id, account))
        outcome = _sync_copy(paths, conn, sources[store], game_id, title, store, store_id, account, before["synced_at"] if before is not None else None)
        if outcome[0] == "stop":
            blocked.add(ref)
            attempts -= 1  # nothing was learned about this copy; the limit goes to the other accounts
            problems[ref] = outcome[1]
        elif outcome[0] == "failed":
            failed += 1
            problems.setdefault(ref, outcome[1])
        elif outcome[0] == "superseded":
            unchanged += 1  # another run stored a newer answer meanwhile
        else:
            synced += 1
            unchanged += outcome[0] == "same"
            new.extend(outcome[2])
        if report is not None:
            report(attempts, total)
    return SyncResult(synced, unchanged, failed, len(candidates) - attempts, False, tuple(new), problems)


def _sync_copy(paths, conn, provider, game_id, title, store, store_id, account, seen_at):
    """``("stop" | "failed" | "superseded", reason)`` or ``("same" | "changed", "", new unlocks)``."""
    try:
        config = get_account(paths, f"{store}:{account}").config
        answer = provider.achievements(config, store_id)
        items = _validate(list(answer) if isinstance(answer, Sequence) and not isinstance(answer, (str, bytes)) else answer)
    except LudexError as exc:
        code, message = exc.code, exc.message
    except Exception:  # a broken plugin must not stop the rest
        code, message = "failed", "the plugin failed"
    else:
        if items is not None:
            return _store(paths, conn, game_id, title, store, store_id, account, seen_at, items)
        code, message = "invalid", "the plugin returned invalid achievements"
    if _is_stop(code):
        return ("stop", message)
    with writer_lock(paths.import_lock):
        if _current(conn, store, store_id, account) != seen_at:
            return ("superseded", "")
        conn.execute(
            "INSERT INTO achievement_sync(store, store_id, account, synced_at, total, unlocked, error) VALUES (?, ?, ?, ?, 0, 0, ?) "
            "ON CONFLICT(store, store_id, account) DO UPDATE SET synced_at = excluded.synced_at, error = excluded.error",
            (store, store_id, account, utc_now(), code),
        )
    return ("failed", message)


def _current(conn, store, store_id, account):
    row = conn.execute("SELECT synced_at FROM achievement_sync WHERE store = ? AND store_id = ? AND account = ?", (store, store_id, account)).fetchone()
    return row["synced_at"] if row is not None else None


def _store(paths, conn, game_id, title, store, store_id, account, seen_at, items: list[Achievement]):
    with writer_lock(paths.import_lock):
        if _current(conn, store, store_id, account) != seen_at:
            return ("superseded", "")  # a run that overlapped this one already stored its answer; keep the newer one
        key = (store, store_id, account)
        old = {r["ach_id"]: (r["unlocked_at"], r["position"], r["name"], r["description"], r["hidden"]) for r in conn.execute("SELECT ach_id, position, name, description, unlocked_at, hidden FROM achievements WHERE store = ? AND store_id = ? AND account = ?", key).fetchall()}
        now_rows = {a.id: (a.unlocked_at, i, a.name, a.description, int(a.hidden)) for i, a in enumerate(items)}
        new = tuple(
            NewUnlock(game_id, title, store, a.name, a.unlocked_at or "")
            for a in items
            if a.unlocked_at is not None and a.id in old and old[a.id][0] is None
        )
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DELETE FROM achievements WHERE store = ? AND store_id = ? AND account = ?", key)
            conn.executemany(
                "INSERT INTO achievements(store, store_id, account, ach_id, position, name, description, hidden, unlocked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(*key, a.id, i, a.name, a.description, int(a.hidden), a.unlocked_at) for i, a in enumerate(items)],
            )
            conn.execute(
                "INSERT INTO achievement_sync(store, store_id, account, synced_at, total, unlocked, error) VALUES (?, ?, ?, ?, ?, ?, NULL) "
                "ON CONFLICT(store, store_id, account) DO UPDATE SET synced_at = excluded.synced_at, total = excluded.total, unlocked = excluded.unlocked, error = NULL",
                (*key, utc_now(), len(items), sum(1 for a in items if a.unlocked_at is not None)),
            )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    return ("same" if old == now_rows else "changed", "", new)
