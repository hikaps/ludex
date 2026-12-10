"""The open game's achievements as a QML-facing controller: read from the library database, refreshed on request."""
from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from ludex.achievements import game_achievements, sync_achievements
from ludex.library import get_game
from ludex.paths import StatePaths
from ludex.plugins import Provider
from ludex.storage import connect

from .views import plain
from .work import run_async


def _when(unlocked_at: str | None) -> str:
    if unlocked_at is None:
        return "Locked"
    return unlocked_at[:10] if unlocked_at else "Unlocked"


class AchievementsController(QObject):
    changed = Signal()
    notice = Signal(str, bool)
    updated = Signal()  # the library's figures changed (a refresh stored an answer)

    def __init__(self, paths: StatePaths, conn: sqlite3.Connection, providers: Mapping[str, Provider], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._paths, self._conn, self._providers = paths, conn, providers
        self._game_id = -1
        self._available = False
        self._items: list[dict[str, Any]] = []
        self._unlocked = self._total = 0
        self._synced = ""
        self._error = ""  # why the last Refresh here failed
        self._cached_error = ""  # why the last try of any kind failed, from the database
        self._background = False  # the startup update is running: its writes would race a refresh
        self._busy = False
        self._generation = 0  # bumps when the page moves to another game: an older refresh no longer shows

    # --- what QML shows -------------------------------------------------------------------------------------

    def _get_progress(self) -> str:
        return f"{self._unlocked}/{self._total}" if self._total else ""

    def _get_percent(self) -> int:
        return self._unlocked * 100 // self._total if self._total else 0

    def _get_text(self) -> str:
        if self._busy or self._background:
            return "Asking the store…"
        if self._error:
            return self._error
        if self._cached_error:
            return f"The last try failed ({self._cached_error}); showing what was fetched before."
        if not self._synced:
            return "Not fetched yet. Press Refresh to ask the store."
        if not self._items:
            return "This game has no achievements."
        return ""

    def _get_status(self) -> str:
        return f"Updated {self._synced.replace('T', ' ').rstrip('Z')} UTC" if self._synced else ""

    available = Property(bool, lambda self: self._available, notify=changed)
    progress = Property(str, _get_progress, notify=changed)
    percent = Property(int, _get_percent, notify=changed)
    items = Property("QVariantList", lambda self: self._items, notify=changed)
    busy = Property(bool, lambda self: self._busy or self._background, notify=changed)
    text = Property(str, _get_text, notify=changed)
    status = Property(str, _get_status, notify=changed)
    error = Property(bool, lambda self: bool(self._error or self._cached_error), notify=changed)

    # --- loading --------------------------------------------------------------------------------------------

    def show(self, game_id: int) -> None:
        """Point at a game (the one the page opened) and read what is cached for it."""
        if game_id != self._game_id:
            self._generation += 1
            self._error = ""  # a refresh still running keeps the tab busy until it ends
        self._game_id = game_id
        self._read()

    def _read(self) -> None:
        found = game_achievements(self._conn, self._game_id)
        live = [o for o in get_game(self._conn, self._game_id)["ownership"] if not o["removed"]]
        self._available = found is not None or any(getattr(self._providers.get(o["store"]), "achievements", None) for o in live)
        if found is None:
            self._items, self._unlocked, self._total, self._synced = [], 0, 0, ""
        else:
            self._items = [{"name": i.name, "description": i.description, "unlocked": i.unlocked, "when": _when(i.unlocked_at), "hidden": i.hidden} for i in found.items]
            self._unlocked, self._total, self._synced = found.progress.unlocked, found.progress.total, found.synced_at
        self._cached_error = found.error or "" if found is not None else ""
        self.changed.emit()

    def set_background(self, on: bool) -> None:
        self._background = on
        self.changed.emit()

    def reread(self) -> None:
        """The cache changed under the open game (a background update): show it."""
        if self._game_id >= 0:
            self._read()

    # --- refreshing -----------------------------------------------------------------------------------------

    @Slot()
    def refresh(self) -> None:
        """Ask the stores about this game now (the user clicked for it)."""
        if self._busy or self._background or self._game_id < 0:
            return
        self._busy, self._error = True, ""
        self.changed.emit()
        self._generation += 1
        generation, game_id = self._generation, self._game_id
        paths, providers = self._paths, self._providers

        def work() -> Any:
            conn = connect(paths.database)
            try:
                return sync_achievements(paths, conn, providers, games=[game_id], force=True)
            finally:
                conn.close()

        run_async(work, lambda result, error: self._refreshed(generation, result, error))

    def _refreshed(self, generation: int, result: Any, error: str | None) -> None:
        self._busy = False
        new = getattr(result, "new", ())
        if new:
            names = ", ".join(u.name for u in new[:3])
            self.notice.emit(f"{len(new)} achievement{'s' if len(new) > 1 else ''} unlocked: {names}" + ("…" if len(new) > 3 else ""), False)
        if generation != self._generation:  # the page moved to another game; only the library's figures changed
            self.changed.emit()
            self.updated.emit()
            return
        if error is not None:
            self._error = plain(error)
        elif result.problems:
            self._error = plain(next(iter(result.problems.values())))
        elif result.failed:
            self._error = "The store did not answer; try again later."
        self._read()
        self.updated.emit()
