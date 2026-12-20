# Changelog

All notable changes to ludex are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Each release is a single merged pull request.

## [Unreleased]

### Fixed

- **gui:** in a confirm dialog (such as Stop game), the D-pad now moves between Yes and Cancel; before, it could not leave Cancel, so a controller could not confirm.
- **gui:** two QML warnings in the launcher's log: a layout loop on plugin pages ("Detected recursive rearrange") and a deprecated signal parameter in the window's minimize/restore handling.

## [0.69.1] - 2026-12-19

### Fixed

- **achievements:** a game may list up to 10000 achievements (before: 1000, so Steam games such as PAYDAY 2 failed with "invalid achievements" on every sync).

### Changed

- **gui:** holding Start + Select brings the launcher back in front in desktop mode too, and when no game runs (before: only over a running game in console mode).

## [0.69.0] - 2026-12-10

### Changed

- **steam:** achievements are read from the Steam client's own cache on this machine (`appcache/stats`), so they need no Web API key and no network, and show once Steam has written them and ludex next syncs the game. A Web API key is asked only for a game without a local cache. With several Steam users on the machine and no `steam_id` in the account, the sync stops with a notice that names the setting.

## [0.68.1] - 2026-12-10

### Fixed

- **gui:** an account refresh asked for while an achievement check of a running game was running no longer fails with "refresh skipped": the refresh waits for the check, and new checks wait for a refresh. A new unlock of a game being played is announced on the desktop whichever update found it (before, only the check of the running game did).

## [0.68.0] - 2026-12-10

### Added

- **gui:** unlock notices while you play. A game the launcher sees running is asked about its achievements every 5 minutes, and once 30 seconds after it quits (at most 12 checks an hour, one store request each, for the copy being played; a check held up by the hourly limit waits for a free slot). A new unlock shows in the status bar (on the Now playing screen in console mode) and, when the launcher is behind the game and the desktop has a tray, as a desktop message. The first check of a game never announces. The `achievement_sync` setting now covers this too.
- **plugins, cli:** a provider can contribute `achievements(config, store_id)`: the player's `Achievement`s for one game. ludex keeps them in its database (schema 6), replaces a game's list only with a complete, valid answer, and asks only for games never asked, played since the last try, or whose last try failed over 6 hours ago (25 per run by default). `ludex achievements [GAME] [--sync] [--force] [--limit N] [--sort completion|unlocked|title] [--incomplete]` shows progress for the library or one game from that cache and updates it; `ludex show` prints a game's progress. `API_VERSION` stays 3. The bundled `steam` plugin supports it with a Web API key.
- **gui:** achievements. Game cards show a `12/40` badge; the library sorts by completion and can show only games with incomplete achievements; the game page has a native Achievements tab (progress, dates, locked ones dimmed) read from the cache, with a Refresh button; the Now playing screen shows progress. When ludex starts, and after each library refresh, it updates achievements for games never asked, played since, or whose last try failed over 6 hours ago (25 copies at most; a rate-limit or bad-key answer ends an account's turn without counting; quiet apart from one notice for problems or new unlocks). Turn it off with the Settings switch or `ludex config achievement_sync no`. It replaces the removed Steam Achievements tab.
- **gui:** console mode shows a Now playing screen while a game runs, with Back to game (raises the game's window through KWin, or `wmctrl` / `xdotool` on X11) and Stop game (confirmed). Holding Start + Select on the controller brings the launcher back in front of the running game, even while the game has the focus.
- **plugins, cli, gui:** a provider can contribute `running_pids(config)`: the pids of each running game. `ludex launch --stop` and the launcher's Stop then end a game its store's client runs (SIGTERM, then SIGKILL after 10 seconds); the bundled Steam and Heroic plugins provide it.
- **plugins:** a provider can contribute `launch_env(config, store_id)`: environment variables (for example `LD_PRELOAD`) for games ludex starts itself. The user's per-game `env` wins over them; invalid or failing results are ignored. It does not apply to games a store client starts.

### Removed

- **steam:** the plugin's Achievements game tab (`ludex tab GAME steam:achievements`), replaced by `ludex achievements GAME`, which reads the cache.

### Fixed

- **gui:** with controller support installed the launcher ignored SIGTERM (SDL turned it into a quit event Qt never reads), so stopping it, for example `systemctl stop`, hung until the service manager killed it with SIGABRT and a core dump.

## [0.67.0] - 2026-12-01

### Added

- **plugins, cli, gui:** a provider can contribute `game_tabs(store, store_id, context)`: tabs for a game, fetched only when opened, one page of up to 50 rows at a time, optionally searchable, and with row actions that run the plugin's commands. The game page shows a button per tab and opens it as a full-width page (Back, Esc or the controller's B returns to the game); `ludex tab GAME [PLUGIN:ID] [--query Q] [--page N]` is the CLI equivalent. `API_VERSION` stays 3. The bundled `steam` plugin uses it for an **Achievements** tab when the account has a Web API key (it needs public game details).
- **plugins:** an `actions` function that declares a `context` parameter receives a `GameContext`: the game's installed `folder`, its Wine `prefix` and the user's launch options. Store plugins supply them through the new optional `game_location(config, store_id)`, which `steam` (library folder and Proton prefix), `epic` and `heroic` now implement; a prefix set with `ludex game set` wins. `API_VERSION` stays 3.

### Fixed

- **update:** use the installer's recorded requirements instead of rebuilding from a guessed package list, preserving controller support, other extras and add-ons.

### Changed

- **BREAKING, update:** `ludex update` no longer updates plain-pip installs (`install_spec_unknown`; upgrade them with pip). Stable/beta switching works only for uv tool installs whose recorded requirements can be replayed; for pipx or other uv installs it stops with `channel_switch_unsupported` and changes nothing, so reinstall with the target sources yourself.

## [0.66.0] - 2026-11-24

### Added

- **gui:** a game a store client was asked to start (Steam, Heroic) shows Starting until it is seen running, for up to 90 seconds, instead of falling back to Play after 4 seconds while a slow game was still starting. A Cancel button beside Play stops the waiting; after the limit the launcher says the game did not start.
- **plugins, artwork:** a provider can contribute `cover_by_title(title)`: a cover for a game no store has one for (a Heroic or local game), found by its cleaned title. It is asked after the game's own copies had none, and only once all the plugin's required settings are filled in (that is the consent to send titles); the answer is kept per title and a miss is remembered for a week per plugin. `API_VERSION` stays 3. The bundled `steamgriddb` plugin uses it: with your own SteamGridDB key (`ludex config steamgriddb.api_key --secret`) a game gets a portrait grid when SteamGridDB has a game of exactly that name, and never art of a similar title.

### Fixed

- **gui:** the Launch options dialog scrolls when the window is shorter than it (console mode is scaled up), so Cancel and Save are no longer squeezed over the environment box; with a controller, Up and Down now leave the environment box (a multi-line field) instead of trapping the focus in it, and the focused field scrolls into view.
- **gui:** walking up a long page with the controller (Settings in console mode) no longer leaves its heading scrolled out of sight under the tab bar: the page scrolls to its top, and leaves room for a section's title above the control.

## [0.65.0] - 2026-11-23

### Added

- **docs:** a Plugin SDK section (overview, a tested quick start, every capability, commands and views, packaging and offline testing) and user guides (library and command line, launching and jobs, details and matching, the launcher with controller and console mode).
- **gui:** a game matched to a database entry shows an "Open ..." button on its page that opens the entry's page in the browser: the active hyperlink credit the database's terms ask for, which only the terminal UI showed.
- **plugins, cli, gui:** a plugin can offer extra actions for a game with the optional `actions(store, store_id)` (API version unchanged), for example a split-screen launcher. Each `GameAction` has an id, a label and an `argv` (absolute executable, no shell). The game page lists them under a "More" button next to Play, `ludex action GAME` lists them and `ludex action GAME PLUGIN:ID [--store S] [--dry-run]` runs one as a background `action` job with its output in the job log. An `actions` function that declares `settings` receives the plugin's settings, as `search` does.

### Removed

- **BREAKING: tui, packaging:** the terminal UI is gone: `ludex tui` is no longer a command and the `ludex-tui` distribution is no longer built, bundled or published (the 0.64.0 release stays on PyPI and works only with its own 0.64.0 core). `ludex-games` now bundles `ludex-core` and `ludex-cli`. Use the CLI or `ludex gui` (`ludex-gui`) instead. The `auto_details` and `auto_refresh` settings stay: the GUI uses them. `ludex-tui` remains a reserved name that `ludex plugin add` refuses.

### Fixed

- **docs:** the README no longer describes the removed terminal UI's keys (Search `i`, Jobs `x`) and says the GUI launcher exists.
- **docs:** the site description in `mkdocs.yml` is quoted: its colon made the file invalid YAML, so the docs site failed to build.

## [0.64.0] - 2026-11-23

### Added

- **core, cli:** `ludex dedupe` (with `--dry-run`) joins every group of games matched to one game-database entry, or matched to the Steam entry of a game you own: it catches matches made before games joined on a shared match. It also runs after every import and refresh.
- **gui, plugins:** games a store client runs show as "Running" on their card and page, whoever started them. A provider declares the optional `running(config)` (API version unchanged); Steam (the `reaper SteamLaunch AppId=` process) and Heroic sideloads (a process running the game's program) do. Heroic is a heuristic: Heroic keeps no record of what runs.
- **core:** a game matched to a database entry that another game is matched to, or owns as a store copy (a Steam match is the Steam app), is now the same game: its copies join. This also covers a match you choose by hand.
- **gui:** the ludex icon is shown beside the name in the sidebar and in the console tab row.
- **gui:** a game owned in several stores shows a store chooser next to Play (or Install) on its page; without a choice a click uses the store with an installed copy, else the first alphabetically. "Review matches" on the library page settles the title matches an import was not sure about (join the game to a candidate, or keep them apart), as `ludex review` and `ludex merge` do.
- **core:** `ludex.launch.usable_stores(conn, sources, game_id, verb)` lists the stores a game can be launched or installed from.

### Changed

- **gui:** after a game that showed as "Running" quits, the launcher raises itself and takes the focus back (it stayed behind the store client or was left unfocused, so the pad did nothing).
- **gui:** the status-bar message fades after 10 seconds (it stays while a refresh or download is running), and click or B on the pad dismisses it.
- **docs, packaging:** the tagline is now "Every game you own, in one local library" (README, docs home, site description, PyPI summaries and keywords). The README has a Launcher (GUI) section (controller, console mode, store chooser, match review) instead of one long bullet; the introduction and docs home mention the GUI.

### Fixed

- **steam:** cover art for newer Steam apps and demos (for example Fart Together Demo) that have no image at the classic path: when the usual files are missing, the banner the app's store entry names (under Steam's own image hosts, over https) is used.
- **gui:** the controller can navigate Settings in console mode: a page you switch to takes the focus (it stayed on a hidden control of the previous page, so the D-pad went nowhere), and Up and Down walk the form's controls in reading order instead of skipping the text fields and menus that sit left of a button below them.
- **gui:** the Library and Installed tabs are separate pages with their own search text, store, genre and sort (they shared one, so a search typed in one showed in the other).
- **gui:** a controller can walk a dialog that opens with no control focused (the match dialog, among others): the first D-pad press lands on its first control, and Up and Down leave a one-line text field instead of getting stuck in it, so the results can be reached and picked.
- **gui:** console mode can refresh the library: the Start menu has "Refresh library" (the Refresh button of the library page is hidden in console mode).
- **gui:** the "refreshing accounts…" message no longer stays in the status bar after a start-up refresh that found nothing new.
- **gui:** a controller that Steam shows twice (the real pad and its virtual copy) presses a button once instead of twice, and unplugging a pad releases whatever it was holding.
- **gui:** console mode says so in the status bar when controller support is not installed (`ludex-gui[gamepad]`) instead of silently ignoring the pad.

## [0.63.0] - 2026-11-21

### Added

- **gui:** a game controller drives the launcher when `ludex-gui[gamepad]` is installed (SDL2 through PySDL2): D-pad or left stick move focus, A selects, B goes back, X plays or installs, LB and RB switch between pages; `Ctrl+P`, `Ctrl+PgUp` and `Ctrl+PgDown` do the same on a keyboard. It acts only while the launcher window has focus, so a running game's input never reaches ludex. Every control can now be reached and activated from the keyboard (Return on buttons, chips and toggles, lists of matches, search results and plugin view rows, with a visible focus ring), and the page scrolls to the focused control.
- **gui:** `ludex gui --console` (and `ludex-gui --console`) opens the launcher fullscreen and 25% larger (unless `QT_SCALE_FACTOR` is set) in a living-room layout: a tab row replaces the sidebar, covers are bigger, a game page starts on Play, and the status bar lists the controller buttons for the current screen; on the controller Y jumps to the search field and Start opens a menu to resume or quit.
- **gui:** `ludex gui --install-desktop` (or `ludex-gui --install-desktop`) adds Ludex and Ludex Console to the application menu with an icon, in `$XDG_DATA_HOME` (default `~/.local/share`); `--uninstall-desktop` removes them. The window now has the icon and, on Wayland, the application id `ludex` that matches the menu entry.
- **gui:** an on-screen keyboard for the controller: A on a text field (search, Settings, account forms, launch options) opens it; Shift, a symbols layer, cursor keys, Delete, Clear and Done (which submits the field like Return); B closes it. Secret fields show dots in its preview.
- **gui:** switch between the desktop and the console layout without restarting by hand: "Console mode" at the bottom of the sidebar, "Switch to desktop/console mode" in the Start menu, or `F11`. The launcher restarts in the other mode (the console scale is only applied in console mode).
- **gui:** Settings can update a managed plugin (reinstalled from the source it was added with, after a trust confirmation) and remove one (after a confirmation). Both take effect after a restart.

### Fixed

- **gui:** the Play button on a game card no longer flickers while the pointer is on it (the hover moved from under the button to the button and back). The card and the game page now follow the game's job: Play shows "Running…" or "Installing…" and is disabled while it runs (and "Starting…" for a few seconds when a store client was asked to start it), so a click, the controller or `Ctrl+P` no longer starts the game two or three times.
- **gui:** the Search and Settings labels in the sidebar sit centred in their rows like the others; their glyphs come from a taller fallback font, which pushed the label to the top.
- **update:** `ludex update` no longer removes `ludex-gui` (or other `--with` extras it knew of): it reinstalls the GUI next to ludex-games. The rolling beta release now carries `ludex-gui.tar.gz` for this (and for `uv tool install <beta>/ludex.tar.gz --with <beta>/ludex-gui.tar.gz`). The stable channel reinstalls from PyPI (the old `stable` release URL did not exist), and any version without `.dev` counts as stable. The JSON result now lists `commands` instead of `command`.

## [0.62.0] - 2026-11-20

Also includes 0.61.0 below, which was never published to PyPI.

### Added

- **gui:** `ludex-gui` is a new distribution: a Qt Quick game launcher (`ludex gui`, or the `ludex-gui` command on its own) in the style of Heroic or Hydra. A dark window with a sidebar, a cover-art grid library, a game page with a hero banner and a Play or Install button, Search, Jobs and Settings (which can also add a plugin after a trust confirmation), a Launch options dialog and a title-match chooser on each game page, account setup and removal in Settings, and one sidebar page per plugin view (row actions run only after a separate confirmation). It uses only the core API and is not part of `ludex-games`, because it brings Qt (PySide6): install it next to `ludex-games`. Without it `ludex gui` reports `gui_missing`
- **genres:** filter and browse by genre from the kept details of your games. `ludex ls --genre`, `ludex genres`, and `ludex metadata --all` (asks for the details of every game that has none, one request each) in the CLI; `f` cycles the genre filter and `d` fetches missing details in the TUI; a genre box and a Fetch details button in the GUI library. Core: `list_games(genre=)`, `ludex.library.list_genres`, and `ludex.details` (`fetch_missing_details`, `games_without_details`). Games a plugin has no details for are asked again on the next run.
- **plugins:** a provider can contribute `cover(store_id)`, the bytes of a game's cover image; `ludex.artwork` (`cached_cover`, `fetch_cover`) asks the plugins, checks the size (4 MiB) and file signature, and keeps the file under the state folder, remembering "no cover" for a week. The Steam provider serves Steam's portrait art (else the store banner); the RAWG provider serves its image, including for games matched by title. The GUI fetches covers only for games on screen and only while `auto_details` is on. `cached_match` also returns the match's `id`. A plugin that offers `cover` needs `ludex-core>=0.62.0`; `API_VERSION` stays 3

### Changed

- **accounts:** `ludex.account_setup` (`create_account`, `delete_account`) holds what `ludex account add` and `ludex account rm` do, so the GUI shares it with the CLI
- **game settings:** `ludex.game_settings` gains `format_arguments`, `parse_arguments`, `format_environment` and `parse_environment`, shared by the TUI and GUI launch-settings forms
- **packaging:** the workspace has a fifth member, `ludex-gui`, versioned in lockstep and published last by `pypi.yml` from the new `pypi-gui` environment, so a missing PyPI publisher cannot hold back the tag or the other projects. Beta builds and the `ludex-games` bundle do not include it

## [0.61.0] - 2026-11-19

### Added

- **plugins:** a provider can contribute `views`: a table or a detail panel with optional confirmed row actions that run its own commands (`View`, `ViewTable`, `ViewRow`, `ViewAction`, `ViewDetail` in `ludex.plugins`). The TUI shows each as a tab, fetched on first visit and again with `r`; an action opens a chooser and runs only after you press Run. `ludex plugin view [PROVIDER [VIEW]]` lists views or prints one (`--json` too). `ludex.plugin_views` (`list_views`, `get_view`, `fetch_view`, `run_view_action`) is the frontend-neutral API a future GUI drawer would use. `API_VERSION` stays 3; a plugin that declares views needs `ludex-core>=0.61.0`

## [0.60.0] - 2026-11-19

Also includes 0.55.0 to 0.59.1 below, which were never published to PyPI.

### Added

- **jobs:** `ludex download STORE ID [--to DIR]` runs a plugin's `acquire` in the background as a `download` job (survives closing the TUI); `--status` shows its latest progress line and `--stop STORE ID` cancels it. The TUI has a Jobs tab listing installs, downloads and games ludex started (`x` stops one); `i` on a Search hit starts a download job
- **plugins:** `acquire`'s `report(message, done=None, total=None)` takes optional numbers; with both, a download shows a percentage and time estimate in the Jobs tab, `ludex download --status` and `--json` (`progress_detail`). Old plugins need no change (`API_VERSION` stays 3)
- **plugins:** `ludex.services` (`start_service`, `stop_service`, `service_status`): a plugin command can run a long-running background process as a game-less `service` job with a private log and a process-group stop
- **tui:** the game settings form (`e`) lists executables found in the game folder, best guess first; `ludex game exes GAME` prints the same candidates

### Changed

- **packaging:** one repository now publishes four lockstep distributions: `ludex-core` (import `ludex`: library, plugin API, bundled providers), `ludex-cli`, `ludex-tui` and `ludex-games`, which bundles all three, installs the same `ludex` command and keeps the rolling beta URL. Plugins keep importing `ludex`; `API_VERSION` and the database are unchanged. Nothing changes for `uv tool install ludex-games` users. `python -m ludex` is now `python -m ludex_cli`; `ludex.cli`, `ludex.tui` and `ludex.tui_settings` are now `ludex_cli.cli`, `ludex_tui.app` and `ludex_tui.settings`. `ludex-cli` alone reports `tui_missing` for `ludex tui`; `ludex-tui` alone provides a `ludex-tui` command
- **downloads:** a background download runs a private core worker instead of `ludex acquire`, so it works without the CLI installed
- **plugins:** a plugin may require `ludex-core`; the copy it installs into its own folder is ignored in favor of the running one, so built-in providers do not register twice
- **update:** `ludex update` on a standalone `ludex-cli` says it needs `ludex-games`
- **tui:** the library refreshes itself: every account is imported in the background when the TUI starts and whenever you press `r`. A toast reports new, restored and removed games and names an account that failed. Turn the startup import off in Settings or with `ludex config auto_refresh no`

### Fixed

- **jobs:** a job being stopped could be recorded as `lost` instead of `stopped` when another reader (the TUI's job poll) noticed the process had ended at the same moment
- **find:** a search hit without an `https://` link was dropped even from a plugin that downloads through `acquire`; now only hits ludex would open need https, and skipped hits are reported
- **services:** an older running service is found even after 1000 newer runs; `stop_service` returns `False` when the service ends just before it is stopped; provider names no longer allow `_`; a service that exits at startup is reported as soon as it ends

## [0.59.1] - 2026-11-17

### Fixed

- **services:** an older running service is found even after 1000 newer service runs (the lookup used to filter after a limit); `stop_service` returns `False` when the service ends just before it is stopped, instead of raising; provider names no longer allow `_`, so two services can never share a log file; a service that exits at startup is reported as soon as it ends rather than after the full wait. The one-at-a-time check is documented as needing the writer lock (plugin commands hold it)

## [0.59.0] - 2026-11-17

### Added

- **plugins:** `ludex.services` (`start_service`, `stop_service`, `service_status`): a plugin command can run a long-running background process as a game-less `service` job, with a private log, liveness by pid and start time, and a process-group stop. It shows in the TUI Jobs tab. No daemon and no schema change; `API_VERSION` is unchanged

## [0.58.1] - 2026-11-15

### Fixed

- **find:** a search hit without an `https://` link was dropped silently, even from a plugin that downloads through `acquire` and never opens the link. Now only hits ludex would open need https; an `acquire` plugin's hits are kept (the link is not shown or used). Skipped hits are reported ("N results skipped (link is not https)")

## [0.58.0] - 2026-11-15

### Changed

- **tui:** the library refreshes itself: every account is imported (in the background) when the TUI starts and whenever you press `r`, which used to re-read only local state. A toast reports new, restored and removed games and names an account that failed; the same safe removal rules apply as for `ludex import`. Turn the startup import off in Settings or with `ludex config auto_refresh no` (for example when offline); `r` still works

## [0.57.0] - 2026-11-15

### Added

- **tui:** the game settings form (`e`) has a "Pick one found in the game folder" list above the Executable field: `.exe`, `.sh`, `.AppImage` and `.x86_64` files up to three folders deep, best guess first (nearer the top, name shares a word with the title, bigger), leaving out installers, uninstallers, redistributables and crash handlers
- **cli:** `ludex game exes GAME` prints the same candidates

## [0.56.0] - 2026-11-15

### Added

- **plugins:** `acquire`'s `report(message, done=None, total=None)` takes optional numbers (any one unit). With both, a download shows a percentage and a time estimate in the Jobs tab (bar in the detail card), in `ludex download --status` and in `--json` (`progress_detail`); without them only the message shows, as before. Old plugins need no change (`API_VERSION` stays 3)

## [0.55.0] - 2026-11-15

### Added

- **jobs:** `ludex download STORE ID [--to DIR]` runs a plugin's `acquire` in the background as a `download` job (survives closing the TUI); `--status` shows its latest progress line and `--stop STORE ID` cancels it
- **tui:** a Jobs tab lists installs, downloads and games ludex started (running first, with a running count on the tab); `x` stops the selected one. `i` on a Search hit now starts a download job instead of a session-bound worker

## [0.54.0] - 2026-11-10

### Added

- **tui:** `i` on a Search hit of a plugin that downloads games asks for a folder and downloads there, instead of asking the desktop to open the hit's link (which failed with "the system could not open ... client")
- **config:** `download_dir` setting (default `~/Games`); `ludex acquire` uses it when `--to` is omitted

### Fixed

- **update:** `ludex update` on a uv tool install failed with "Executable already exists"; it now passes `--force`

## [0.53.0] - 2026-11-09

### Added

- **playtime:** Play time and last played for each game, from Steam's and Heroic's own records and from the games ludex started itself: `ludex show`, `ludex ls --sort played|recent`, the TUI Detail pane and `o`. New optional plugin capability `playtime`

## [0.52.0] - 2026-11-09

### Added

- **jobs:** Games ludex starts itself run as tracked jobs: `launch --status` and `--stop`, `x` stops one in the TUI, and a failed start is reported with its log (a game's output was discarded before)

### Changed

- **jobs:** A job's end time is when its process ended, not when ludex next looked. `launch_game` returns `(target, job)`

## [0.51.0] - 2026-10-28

### Added

- **jobs:** Track, report on and stop installs ([#60](https://github.com/hikaps/ludex/pull/60))

### Changed

- **packaging:** The package is published as `ludex-games` because PyPI rejects `ludex` as too close to an existing project. The `ludex` command and the `ludex` import package are unchanged. Installs made before this change use the old package name, and `ludex update` on them cannot migrate: uninstall once (`uv tool uninstall ludex` or `pipx uninstall ludex`) and install again from the release URL.

## [0.50.0] - 2026-10-28

### Added

- **epic:** Install a game through Legendary ([#59](https://github.com/hikaps/ludex/pull/59))

## [0.49.0] - 2026-10-28

### Added

- **tui:** Fuzzy filter ([#58](https://github.com/hikaps/ludex/pull/58))

## [0.48.1] - 2026-10-28

### Fixed

- **local:** Refuse relative and over-broad paths ([#57](https://github.com/hikaps/ludex/pull/57))

## [0.48.0] - 2026-10-27

### Added

- **metadata:** Choose a game's match by hand ([#56](https://github.com/hikaps/ludex/pull/56))

## [0.47.0] - 2026-10-27

### Added

- **local:** Exclude folders from a local account ([#55](https://github.com/hikaps/ludex/pull/55))

Older releases: see the [merged pull requests](https://github.com/hikaps/ludex/pulls?q=is%3Apr+is%3Amerged) and `git log`.
