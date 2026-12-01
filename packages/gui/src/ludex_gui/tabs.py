"""One plugin tab of the open game as a QML-facing controller: fetched on first view, paged and searched, with confirmed row actions."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from ludex.game_tabs import PAGE_LIMIT, TabInfo, fetch_game_tab, page_data
from ludex.paths import StatePaths
from ludex.plugin_views import run_view_action
from ludex.plugins import Provider, TabPage, ViewTable

from .views import plain
from .work import run_async


class TabController(QObject):
    changed = Signal()
    notice = Signal(str, bool)

    def __init__(self, paths: StatePaths, providers: Mapping[str, Provider], info: TabInfo, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._paths, self._providers, self._info = paths, providers, info
        self._page: TabPage | None = None
        self._query = ""
        self._offset = 0
        self._wanted = 0
        self._error = ""
        self._busy = ""  # "loading" or "running"
        self._loaded = False
        self._generation = 0  # bumps on every fetch start and every page: an older answer or confirmation is refused
        self._retired = False

    # --- what QML shows -------------------------------------------------------------------------------------

    def _get_blocks(self) -> list[dict[str, Any]]:
        return page_data(self._page)["blocks"] if self._page is not None else []

    def _rows(self) -> int:
        return sum(len(b.rows) for b in self._page.blocks if isinstance(b, ViewTable)) if self._page is not None else 0

    def _get_range(self) -> str:
        """"Showing 1–50 of 120"; empty when there are no rows or only one page without a total."""
        rows = self._rows()
        if self._page is None or rows == 0:
            return ""
        total = self._page.total
        first, last = self._offset + 1, self._offset + rows
        if total is None:
            return f"Showing {first}–{last}"
        return f"Showing {first}–{last} of {total}"

    def _get_text(self) -> str:
        if self._busy == "loading":
            return "Loading…"
        if self._busy == "running":
            return "Running action…"
        if self._error:
            return f"{self._error}. Press Refresh to retry."
        if self._page is not None and self._rows() == 0 and not any(not isinstance(b, ViewTable) for b in self._page.blocks):
            return "No results."
        if self._page is not None and self._rows() == 0 and self._query:
            return "Nothing matches."
        return ""

    title = Property(str, lambda self: self._info.title, constant=True)
    searchable = Property(bool, lambda self: self._info.searchable, constant=True)
    busy = Property(str, lambda self: self._busy, notify=changed)
    error = Property(str, lambda self: self._error, notify=changed)
    loaded = Property(bool, lambda self: self._loaded, notify=changed)
    generation = Property(int, lambda self: self._generation, notify=changed)
    blocks = Property("QVariantList", _get_blocks, notify=changed)
    rangeText = Property(str, _get_range, notify=changed)
    text = Property(str, _get_text, notify=changed)
    canPrevious = Property(bool, lambda self: self._offset > 0 and not self._busy, notify=changed)
    canNext = Property(bool, lambda self: self._page is not None and self._page.more and not self._busy, notify=changed)

    def retire(self) -> None:
        """The game page moved on: answers still in flight are dropped."""
        self._retired = True
        self._generation += 1

    # --- fetching -------------------------------------------------------------------------------------------

    @Slot()
    def ensureLoaded(self) -> None:
        if not self._loaded and not self._busy:
            self.load()

    @Slot()
    def load(self) -> None:
        self._fetch(self._wanted)

    @Slot(str)
    def search(self, query: str) -> None:
        if self._info.searchable and self._busy != "running" and query.strip() != self._query:
            self._query = query.strip()
            self._fetch(0)

    @Slot()
    def nextPage(self) -> None:
        if self._page is not None and self._page.more:
            self._fetch(self._offset + PAGE_LIMIT)

    @Slot()
    def previousPage(self) -> None:
        if self._offset > 0:
            self._fetch(max(0, self._offset - PAGE_LIMIT))

    def _fetch(self, offset: int) -> None:
        """Start a fetch; a newer one replaces a running one, whose answer is then ignored."""
        self._wanted = offset  # Refresh retries what was asked for, even when it failed
        self._generation += 1
        generation = self._generation
        self._page, self._error, self._busy, self._loaded = None, "", "loading", False
        self.changed.emit()
        providers, info, query = self._providers, self._info, self._query
        run_async(lambda: fetch_game_tab(providers, info, query, offset), lambda result, error: self._fetched(generation, offset, result, error))

    def _fetched(self, generation: int, offset: int, page: TabPage | None, error: str | None) -> None:
        if generation != self._generation:
            return
        self._generation += 1  # a confirmation dialog opened on an older page can no longer run
        self._busy, self._loaded, self._error = "", True, error or ""
        if page is not None:
            self._page, self._offset = page, offset
        self.changed.emit()

    # --- actions --------------------------------------------------------------------------------------------

    def _pick(self, block: int, row: int, action: int):
        if self._busy or self._page is None or not 0 <= block < len(self._page.blocks):
            return None
        table = self._page.blocks[block]
        if not isinstance(table, ViewTable) or not 0 <= row < len(table.rows):
            return None
        chosen = table.rows[row]
        return (chosen, chosen.actions[action]) if 0 <= action < len(chosen.actions) else None

    @Slot(int, int, int, result=str)
    def confirmText(self, block: int, row: int, action: int) -> str:
        """The question to ask before running; empty when the row or action does not exist."""
        picked = self._pick(block, row, action)
        if picked is None:
            return ""
        shown = picked[0].cells[0] if picked[0].cells and picked[0].cells[0].strip() else picked[0].id
        return f"{picked[1].label}: {shown}?\nRuns {self._info.plugin} {picked[1].command}."

    @Slot(int, int, int, int, result=bool)
    def runAction(self, generation: int, block: int, row: int, action: int) -> bool:
        """Run the confirmed action; refused (False) when the page moved on since the user saw it."""
        picked = self._pick(block, row, action)
        if picked is None or generation != self._generation:
            return False
        self._busy = "running"
        self.changed.emit()
        chosen, plugin, paths, providers = picked[1], self._info.plugin, self._paths, self._providers
        run_async(lambda: run_view_action(paths, providers, plugin, chosen).text, self._action_done)
        return True

    def _action_done(self, text: str | None, error: str | None) -> None:
        if self._retired:
            return
        self._busy = ""
        if error is not None:
            self.notice.emit(plain(error), True)
            self.changed.emit()
            return
        self.notice.emit(plain(text or "Action completed."), False)
        self.load()
