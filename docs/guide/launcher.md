# Launcher (GUI)

`ludex-gui` is a Qt Quick launcher over the same library. It is a separate install because it brings Qt:

```sh
uv tool install ludex-games --with "ludex-gui[gamepad]"   # drop [gamepad] for mouse and keyboard only
ludex gui
```

## Pages

- **Library**: a cover-art grid (covers are fetched only for games on screen while `auto_details` is on), search, sort, store and genre filters. **Review matches** settles title matches an import was not sure about: join the game to a candidate, or keep them apart.
- **Installed**: games installed on this machine.
- **Search**: the stores' catalogs.
- **Game page**: Play or Install, with a store chooser for a game you own in several stores (otherwise the copy that is installed, else the first store alphabetically). The button shows Running or Installing while the game's job runs, so it cannot be started twice. **More** lists plugin actions. When a plugin offers tabs for the game (for example a store plugin's own pages), a button per tab appears under the Play row; it opens the tab as a full-width page with paging and, where supported, search, and Back or Esc (B on a controller) returns to the game. A game whose store reports achievements also has an **Achievements** button: progress, unlocked ones with their dates and locked ones dimmed, from the library database (so it opens at once and works offline), with a **Refresh** button that asks the store now. Cards show a `12/40` badge, the library can sort by *Achievements* (most complete first) and filter *Incomplete achievements*, and the Now playing screen shows progress. When the launcher starts and after each refresh it updates achievements for games never asked, played since, or whose last try failed over 6 hours ago, in the background (at most 25 copies; an account whose store refuses, for example a private Steam profile asked through the Web API, shows one notice) (turn off in Settings or with `ludex config achievement_sync no`). While a game runs, the launcher also asks its store about that game every 5 minutes and once after it quits (12 checks an hour at most, one request each for the copy being played); a new unlock appears in the status bar and, if the launcher is not in front and the desktop has a system tray, as a desktop message. The first check of a game never announces. Launch options, title matching and the details are here, and a matched game shows an *Open* button linking its database entry.
- **Jobs**: installs, downloads, actions and games ludex started, with progress; stop one from here.
- **Settings**: accounts, plugins, and each plugin's settings.
- **Plugin pages**: a sidebar page for every view a plugin contributes.

The launcher imports every account when it starts unless `auto_refresh` is off.

## Controller

With the `gamepad` extra a controller drives the launcher, only while its window has focus:

| Input | Action |
|---|---|
| D-pad, left stick | move |
| A | select |
| B | back |
| X | play or install |
| LB, RB | switch pages |
| Y | jump to search |
| Start | menu with Quit and the mode switch |

On a text field, A opens an on-screen keyboard (Shift, 123 for symbols, Left/Right to move the cursor, Delete, Clear; Done submits, B closes it). Keyboard equivalents: `Ctrl+P`, `Ctrl+PgUp`, `Ctrl+PgDown`.

`ludex update` keeps the `gamepad` extra if it is in the installer's record. If an older updater removed it, reinstall with the extra: `ludex-gui[gamepad]` on stable, or `ludex-gui[gamepad] @ <the beta GUI archive URL>` on beta, as in [Install](../index.md#install).

## Console mode

```sh
ludex gui --console        # or: ludex-gui --console
```

Fullscreen and 25% larger, in a living-room layout for a TV or a handheld: a tab row instead of the sidebar, big covers, Play focused on a game, button hints in the status bar (`QT_SCALE_FACTOR` overrides the size). The Start menu, the sidebar and `F11` switch between desktop and console mode; the launcher restarts in the other mode.

While a game runs (one ludex started, or one a store client runs), console mode shows a **Now playing** screen: the title, how long this launcher has seen it running, **Back to game** (raises the game's own window, even one the game minimized itself: through KWin on KDE, or `wmctrl` / `xdotool` for X11 and XWayland windows; where neither can, it minimizes the launcher instead) and **Stop game** (asks first, then ends the game; the store client keeps running). With a controller, holding **Start + Select** for one second brings the launcher back in front of the game on that screen, even while the game has the focus; the game keeps running. In desktop mode, or when no game runs, the same hold brings a minimized or covered launcher back to the front as it was (maximized stays maximized). It needs the launcher running: a closed launcher does not hear the controller. It is not an overlay: the launcher is a window of its own, and whether the compositor lets it come in front of a fullscreen game depends on it.

## Application menu

```sh
ludex gui --install-desktop      # adds "Ludex" and "Ludex Console" with an icon
ludex gui --uninstall-desktop
```

Handy for adding them to Steam as non-Steam games.
