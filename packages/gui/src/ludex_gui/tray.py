"""A desktop message for news the user would miss while the launcher is behind a game."""
from __future__ import annotations

from html import escape

from PySide6.QtCore import QObject, QTimer, Slot
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QSystemTrayIcon

SHOWN_MS = 8000


class Announcer(QObject):
    """Shows a message through a tray icon that exists only while the message does; silent without a tray."""

    def __init__(self, window: QObject, icon: QIcon, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._window, self._icon = window, icon
        self._tray: QSystemTrayIcon | None = None
        self._hider = QTimer(self)
        self._hider.setSingleShot(True)
        self._hider.timeout.connect(self._hide)

    @Slot(str)
    def announce(self, text: str) -> None:
        if self._window.isActive() or not QSystemTrayIcon.isSystemTrayAvailable():
            return  # the in-app notice already shows it, or nobody can see a tray message
        # The text is escaped: Plasma reads a notification body as markup (a legacy X11 tray would show the escapes).
        if self._tray is None:
            self._tray = QSystemTrayIcon(self._icon, self)
        self._tray.show()
        self._tray.showMessage("Ludex", escape(text, quote=False), self._icon, SHOWN_MS)
        self._hider.start(SHOWN_MS + 2000)  # restarted by each message, so a second one is not cut short

    def _hide(self) -> None:
        if self._tray is not None:
            self._tray.hide()
