"""Contract for providers (entry-point group ``ludex.providers``).

Plugin-wide settings: ``Provider.settings`` (a tuple of ``ConfigField``, names ``[a-z][a-z0-9_]*``,
distinct from ``config_fields``) are values the user sets once for the whole plugin, in the
Settings tab or with ``ludex config <plugin>.<name> VALUE`` (secret ones are prompted for and never
printed). A field has a ``kind``: ``"text"`` (default), ``"yes_no"`` (a switch; the plugin receives
``"yes"`` or ``"no"``, and a value that was never set is simply absent, which the Settings tab
shows as off) or ``"choice"`` (one of ``choices``, a dropdown). The core validates values before
storing them; ``secret`` and ``path`` apply to ``"text"`` only. Kinds work in ``config_fields`` too.
They are merged under the account fields in the config mapping every plugin function
receives, and a plugin command reads them from ``ctx.settings``. ``search`` and ``install_url``
take no config, so settings do not reach them.

A plugin is a ``Provider`` instance exported from an entry point. Users install one with
``ludex plugin add`` (see ``ludex.plugin_manager``) or any Python installer; do not declare ludex
as a dependency. A provider declares the
capabilities it has by filling the matching field; at least one is required and the core only
calls what is declared (``Provider.capabilities`` lists them):

- ``owned``: ``fetch``, below.
- ``launch``: ``launch_url``, below.
- ``install``: ``install_url``, below.
- ``installed``: ``installed``, below.
- ``search``: ``search``, below.
- ``metadata``: ``metadata``, below.
- ``playtime``: ``playtime``, below.
- ``running``: ``running``, below.
- ``actions``: ``actions``, below.
- ``acquire``: ``acquire``, below.
- ``commands``: ``commands``, below.
- ``views``: ``views``, below.
- ``cover``: ``cover``, below.
- ``cover_by_title``: ``cover_by_title``, below.
- ``game_tabs``: ``game_tabs``, below.
- ``achievements``: ``achievements``, below.

An owned-only provider needs nothing else. ``API_VERSION`` changes only when an existing field
changes meaning; adding a capability field is compatible and does not change it. A provider whose
``api_version`` differs from the core's is skipped with a reported reason.

Owned: ``fetch`` receives the account's configuration (``ConfigField`` names mapped to strings)
and returns a ``FetchResult``. Only providers with this capability can have accounts.

Completeness contract: ``FetchResult.complete`` is True only when the plugin is sure ``games`` is
every game the account owns on that store; only then may the core mark owned games missing from
the result as removed. A source that can only see part of the library (for example local files)
returns ``complete=False``, and the core adds and updates games but removes nothing. A plugin that
cannot tell whether a result is partial (a private profile, a truncated page, a rate limit) MUST
raise ``SourceError`` instead of returning it.

Installed (optional): ``installed(config)`` returns the store ids of the account's games that are
installed on this machine right now (an iterable of strings). It is read live, never stored, and
must not touch the network. Raise ``SourceError`` when the answer cannot be determined.

Search (optional): ``search(query)`` returns ``SearchHit`` records for a store's catalog (any
game, owned or not). This is the only capability besides ``fetch`` that may use the network; the
same rules apply: bounded responses, verified TLS, ``https`` links only (a hit with another link is
skipped and reported, unless the provider has ``acquire``: then the hit is kept and its link is not
used), and errors that are
``SourceError`` with fixed, secret-free messages. The core adds the "owned" marker and merges
results across providers; a failing provider is reported and skipped.

Metadata (optional): ``metadata(store_id)`` returns a ``Metadata`` record (description, genres,
developers, release date) for one game, or ``None`` when the store does not know it. The core calls
it only when the user asks (``ludex metadata``, the GUI match dialog) and caches the answer in the
library database. It may use the network under the same rules as ``search``. Several providers
may offer it; the core uses the first one that owns a copy of the game.

Cover art (optional): ``cover(store_id)`` returns the bytes of the game's cover image (PNG, JPEG or
WebP, portrait preferred, at most ``MAX_COVER_BYTES``) or ``None`` when the store has none. The
plugin does the network request under the same rules as ``search`` (bounded response, verified TLS,
``https`` only, fixed secret-free ``SourceError`` messages); the core never fetches images. A
graphical frontend asks for it through ``ludex.artwork`` only for games on screen, after the user
allowed contacting the stores (``auto_details``); the core checks the size and the file signature,
never decodes the image, and keeps the file in the state folder. Plugins that offer ``cover`` and
``match`` serve games a title match attached (their ``store_id`` is the match's).

Cover art by title (optional): ``cover_by_title(title)`` returns the same kind of bytes for a game
that no store supplies a cover for (a Heroic or local game), found by its cleaned title. It is asked
only after every ``cover`` of the game's own copies had none, and only when the user has filled in
all the plugin's required ``settings`` (for example an API key): configuring the plugin is the
consent to send titles to its service. Return a cover only for a game whose title equals ``title``
(case and punctuation aside), never for a merely similar one: wrong art is worse than none. Same
network rules and same ``settings`` keyword as ``cover``; the core keeps the answer per title.

Match (optional): ``match(title)`` returns ``SearchHit`` records for catalog games with a similar
title, best first, so the core can attach a proper title and details to a game whose own store
supplies none (a folder of local games). Same network rules as ``search``. A provider that offers
``match`` should also offer ``metadata``; the core accepts only a hit whose title equals the
cleaned folder name (case and punctuation aside), asks the same provider for its ``metadata``, and
does so only when the user has turned ``auto_match`` on, since it sends the title to that service.

Settings in ``search``, ``metadata``, ``match``, ``cover`` and ``cover_by_title``: when one of these functions declares a
parameter named ``settings``, the core passes the plugin's ``Provider.settings`` values (a mapping
of strings, read at call time) as that keyword argument; functions without it are called as before.

Launching (optional): ``launch_url(store_id)`` returns the URL that makes the store's own client
start the game (for example ``steam://rungameid/<id>``). The core opens it with ``xdg-open``; the
plugin never spawns processes. The URL must percent-encode ``store_id`` and carry no credentials.

Launching without a client (optional): ``launch_command(config, store_id)`` takes the owning
account's configuration and returns an argument list that starts the game directly (no shell;
``argv[0]`` an absolute path, which also becomes the working directory's folder). The core starts
it detached from the terminal as a ``play`` job (``ludex.jobs``): output goes to a log under the state
directory, and ``ludex launch --status`` and ``--stop`` report on and end it. Raise ``SourceError`` when no
single command can be determined. A provider may declare ``launch_url`` or ``launch_command``;
both count as the ``launch`` capability, and ``launch_url`` wins when both are present.

Game folder (optional): ``game_folder(config, store_id)`` returns the folder a game lives in. With
it, the user can attach launch settings (``ludex game set``: executable, arguments, environment,
and a Proton runner): the core then runs the configured executable itself, through ``umu-run``
when a runner is set, and uses ``launch_command`` only when no executable or runner is set.
Settings arguments and environment also apply to ``launch_command``. Declaring ``game_folder``
counts as the ``launch`` capability.

Installing (optional): ``install_url(store_id)`` returns the URL that makes the store's own client
offer to install a game the account owns (for example ``steam://install/<id>``). Same rules as
``launch_url``. This is for the owner's official store client only; the core does not download or
unpack anything itself.

Installing without a client URL (optional): ``install_command(config, store_id)`` takes the owning
account's configuration and returns an argument list (no shell; ``argv[0]`` an absolute path) that
installs the game with the store's own tool, for example Legendary. The core starts it detached with its
output in a log file under the state directory as an ``install`` job (``ludex.jobs``). Raise
``SourceError`` when no command can be built. ``install_url`` wins when both are present; both count as the ``install``
capability. ludex ships no downloader: this only drives the owner's official tool.

Play time (optional): ``playtime(config)`` returns a mapping of store id to ``PlayRecord`` (minutes
played, and when it was last played as an ISO 8601 UTC string or ``None``) for what the store's own
client has recorded on this machine, for example from its local files. It is read live like
``installed``: no network, never stored. Raise ``SourceError`` when the answer cannot be determined. A
provider that declares it is trusted for its games: the core then does not add the sessions it timed
itself, so nothing counts twice; a provider without it falls back to the core's own timing of the
games it started (``launch_command``).

Running (optional): ``running(config)`` returns the store ids of the games the store's own client has
running on this machine now (for example by looking at the processes). It is read live, about every two
seconds while a launcher is open: keep it cheap, local and free of network. Raise ``SourceError`` when
it cannot be determined; the core then shows nothing running for that store. Games the core started
itself are ``play`` jobs and do not need it.

Stopping a client-owned game (optional): ``running_pids(config)`` returns, for each store id the client has
running, the pids of that game's processes (a mapping of ``str`` to a sequence of ``int``). With it, the core can
stop such a game (``ludex launch --stop``, the launcher's Stop): it signals those pids and their descendants,
SIGTERM first and SIGKILL after 10 seconds, only while a pid still belongs to the process it was read as. The
plugin never signals or spawns anything itself. Name the processes of the game, never the store client's
own. It is read live and only when the user stops a game, with the same rules as ``running`` (local, no
network, ``SourceError`` when it cannot be determined, which the core reports as the game not being stoppable).
It is not a capability of its own.

Launch environment (optional): ``launch_env(config, store_id)`` returns environment variables (for example
``LD_PRELOAD``) for a game the core starts itself: through ``launch_command`` or a configured executable or
runner (a ``play`` job). The user's per-game ``env`` (``ludex game set``) wins over these, and the core's own
``WINEPREFIX``/``PROTONPATH`` win over both. It does not apply to games a store client starts from a
``launch_url``, and a container such as umu's may filter variables. At most 32 variables: names
``[A-Za-z_][A-Za-z0-9_]*``, string values of at most 4096 characters without NUL. A function that raises or
returns anything else (not a mapping, or values the process cannot encode) is ignored for that launch. The core does not log
the values, but a game's captured output (the job log) may show them, for example a loader error naming ``LD_PRELOAD``. It declares ``settings`` as
``search`` does. It is not a capability of its own.

Actions (optional): ``actions(store, store_id)`` returns the ``GameAction``s the plugin offers for one owned
copy of a game, whichever plugin owns the copy (a split-screen launcher offers one for Steam and Heroic
games). A ``GameAction`` has an ``id`` (lowercase, ``[a-z][a-z0-9-]*``, unique within the plugin), a
one-line ``label`` and an ``argv``: an absolute executable path and its arguments, run without a shell.
Declare a ``settings`` parameter to receive the plugin's settings (as for ``search``). It runs when a game
is shown, so keep it cheap, local and free of network. Return an empty sequence when nothing applies;
an action or a call that is invalid or raises is skipped, never shown. The core runs the chosen action
as a background job of kind ``action`` (see ``ludex.jobs``), with output in the job log, and never adds
the game's credentials to it. The user starts it by hand: it is not run during import or refresh.

Game context (optional): declare a ``context`` parameter on ``actions`` to receive a ``GameContext`` for the copy:
its ``title``, the ``folder`` the game is installed in, the Wine ``prefix`` it runs in (each ``None`` when unknown)
and the user's launch options (``executable``, ``args``, ``env``, ``runner``; see ``ludex game set``). The folder
and prefix come from the owning store's plugin through ``game_location(config, store_id)``, which returns a
``GameLocation`` (either field may be ``None``) or raises ``SourceError``; a store plugin that declares only
``game_folder`` supplies the folder. A prefix the user set wins; otherwise the store's own; otherwise, when a
Proton runner is set, the one ludex creates for the game. ``game_location`` is read live, never stored, and is
not a capability by itself.

Acquiring (optional): ``acquire(request, report)`` gets a ``AcquireRequest`` (store id, title, and a
``destination`` directory the core created) and does the whole job itself: download, unpack, or
drive an official client. It calls ``report(message, done=None, total=None)`` with short progress lines
(``done`` and ``total`` are optional non-negative numbers in any one unit, bytes or files; with both
the core shows a percentage and a time estimate, otherwise only the message) and returns an
``AcquireResult``: the game's ``directory``, which MUST lie inside ``destination`` (the core checks
this and rejects anything else), and string ``hints`` (for example ``{"executable": "game.sh"}``).
The core ships no implementation and takes no position on where a plugin gets its files; the
plugin's author is responsible for what it fetches and for the rights to it. Same rules as
``search``: bounded responses, verified TLS, fixed secret-free ``SourceError`` messages, nothing
written outside ``destination``.

Commands (optional): ``commands`` is a sequence of ``Command(name, help, run)``. Each becomes
``ludex <provider> <name> [args...]`` (names are lowercase letters, digits and ``-``; a provider
named like a built-in command cannot have commands, because the built-in wins). ``run(context,
args)`` receives a ``CommandContext`` (an open library connection and the loaded providers) and
the raw argument strings after the command name; it parses them itself (``argparse`` is fine;
``-h`` and usage errors work as usual) and returns a ``CommandResult(data, text)``: ``data`` is
printed as JSON under ``--json`` and ``text`` otherwise. Act on the library through the functions
in ``ludex.library`` (``list_games``, ``get_game``, ``resolve_game``, ``run_import``, ...), not raw
SQL. The core holds the writer lock for the whole run, so commands are serialized with imports.

Services: a command may start a long-running background process with
``ludex.services.start_service(ctx.conn, provider, name, argv, cwd=..., settle=...)``, and later
``stop_service`` / ``service_status``. ludex runs it as a ``service`` job: detached, in its own session,
with output in a private log under the state directory, and visible on the GUI Jobs page. Stopping ends
its whole process group. One service of a given name runs at a time.
Raise ``LudexError`` with a fixed, secret-free message for expected failures; any other exception
is reported as ``command_failed`` without its text. Commands alone do not add tabs; see Views.

Views (optional): ``views`` is a tuple of ``View(id, title, fetch)``; ids are lowercase letters, digits
and ``-``, unique within the provider, and ``title`` is a single line. A frontend lists them as
navigation entries (a GUI sidebar page, ``ludex plugin view``) identified by ``(provider name, view id)``.
``fetch(settings)`` receives the plugin-wide settings (read at call time, never account settings) and
returns either a ``ViewTable(columns, rows)`` or a ``ViewDetail(fields)``. A ``ViewRow`` has a string
``id`` (unique in the table), one string cell per column and optional ``ViewAction(label, command,
args)`` records. An action names one of this provider's ``commands``; the frontend shows the label,
asks the user to confirm, and only then runs the command with ``args`` (no shell). Fetching never
runs an action. Everything is plain text (no markup, no links the frontend opens); ``fetch`` may
block, so frontends call it off their UI thread, and the same rules as ``search`` apply: bounded
responses, verified TLS, fixed secret-free ``LudexError`` messages (any other exception is reported
as ``view_failed`` without its text). Actions run like commands and must not prompt or print.

Game tabs (optional): ``game_tabs(store, store_id, context)`` returns the ``GameTab``s the plugin adds to
one owned copy's game page, whichever plugin owns the copy (as ``actions``); ``context`` is that copy's
``GameContext``. Declare ``settings`` to receive the plugin's settings, and ``config`` to receive the owning
account's configuration, passed only to the plugin of the copy's own store (``store`` equals the plugin's
name) and ``{}`` otherwise. Like ``actions`` it runs when a game is shown: keep it cheap, local and free of
network, and return an empty sequence when nothing applies (at most 5 tabs per copy; a tab or a call that
is invalid or raises is skipped). A ``GameTab`` has an ``id`` (lowercase letters, digits and ``-``, unique
within the plugin), a one-line ``title``, ``searchable`` (the frontend then offers a search box) and
``fetch(request)``. Frontends show the tabs as buttons on the game page, in plugin-name order, each opening a full-width page, and
call ``fetch`` only when the user opens a tab, off their UI thread. ``fetch`` gets a ``TabRequest(query,
offset, limit)``: ``query`` is ``""`` unless the tab is searchable, ``offset`` counts rows already shown
and ``limit`` is the most rows the page may hold (50). It returns a ``TabPage(blocks, more, total)``: up
to 5 blocks, each a ``ViewTable`` or ``ViewDetail`` validated as in views (row actions name this plugin's
``commands``), with at most ``limit`` table rows altogether and at most 20 fields per detail; ``more``
says a next page exists (a page with more must be full: exactly ``limit`` table rows, as the next offset is one page on) and ``total`` (or ``None``) is the number of matching rows across all pages. The
same rules as ``search`` apply: bounded responses, verified TLS, fixed secret-free ``LudexError``
messages (any other exception is reported as ``tab_failed`` without its text).

Achievements (optional): ``achievements(config, store_id)`` returns the player's ``Achievement``s for one game of the
plugin's own store: the whole list, never a part. ``config`` is the owning account's configuration (as ``fetch``); declare
``settings`` to also receive the plugin's settings. An ``Achievement`` has a stable per-game ``id`` (it must not change
when the store reorders or updates the game), a ``name``, a ``description`` (may be empty), ``unlocked_at`` (a UTC time
like ``2026-01-02T03:04:05Z`` when unlocked, a fraction dropped, ``""`` when unlocked at an unknown time, ``None`` when locked) and ``hidden``. An empty sequence means the game has
none. The core caches the answer in the database and replaces a game's cached list only with a complete, valid answer, so
raise ``SourceError`` (fixed, secret-free message) whenever the list could be partial. A list with more than 10000 entries, a
repeated or blank ``id`` (kept exactly as given) or an invalid field is rejected whole. Progress is kept per account. ``achievements`` may use the network, like ``fetch``: bounded
responses, verified TLS, one call per game and no retry loops. A ``SourceError`` whose code ends in ``_rate_limited`` or
``_auth_failed``, or is ``invalid_config`` or ``profile_private``, stops the core's run for that account; any other code only
skips that game this time. The core compares successive answers to report new unlocks, so ``unlocked_at`` must not be
invented for a locked item.

Errors raised by ``fetch`` must carry a fixed, secret-free message: never include API keys,
tokens, or URLs with query strings.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .errors import LudexError

API_VERSION = 3
MAX_COVER_BYTES = 4 * 1024 * 1024
GROUP = "ludex.providers"


class SourceError(LudexError):
    """A source plugin could not complete a fetch."""


@dataclass(frozen=True, slots=True)
class OwnedGame:
    store: str
    store_id: str
    title: str
    extra: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ConfigField:
    name: str
    help: str
    secret: bool = False
    optional: bool = False
    path: bool = False  # value is a filesystem path; interactive prompts offer tab completion
    kind: str = "text"  # "text", "yes_no" (stored "yes"/"no") or "choice" (one of ``choices``)
    choices: tuple[str, ...] = ()

    def clean(self, value: str) -> str:
        """The value as it is stored; raises ``LudexError`` when this kind does not accept it."""
        if self.kind == "yes_no":
            word = value.strip().lower()
            if word in ("yes", "on", "true", "1"):
                return "yes"
            if word in ("no", "off", "false", "0"):
                return "no"
            raise LudexError("invalid_value", f"{self.name} takes yes or no")
        if self.kind == "choice" and value not in self.choices:
            raise LudexError("invalid_value", f"{self.name} must be one of: {', '.join(self.choices)}")
        return value


@dataclass(frozen=True, slots=True)
class SearchHit:
    store: str
    store_id: str
    title: str
    url: str
    price: str | None = None


@dataclass(frozen=True, slots=True)
class Metadata:
    description: str | None = None
    genres: tuple[str, ...] = ()
    developers: tuple[str, ...] = ()
    released: str | None = None  # as the source prints it


class Report(Protocol):
    def __call__(self, message: str, done: float | None = None, total: float | None = None) -> None: ...


@dataclass(frozen=True, slots=True)
class AcquireRequest:
    store_id: str
    title: str
    destination: Path


@dataclass(frozen=True, slots=True)
class AcquireResult:
    directory: Path
    hints: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CommandContext:
    conn: sqlite3.Connection
    providers: Mapping[str, Provider]
    settings: Mapping[str, str] = field(default_factory=dict)  # this plugin's ``Provider.settings`` values


@dataclass(frozen=True, slots=True)
class CommandResult:
    data: object
    text: str = ""


@dataclass(frozen=True, slots=True)
class Command:
    name: str
    help: str
    run: Callable[[CommandContext, Sequence[str]], CommandResult]


@dataclass(frozen=True, slots=True)
class ViewAction:
    label: str
    command: str  # one of the provider's ``commands``
    args: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ViewRow:
    id: str
    cells: tuple[str, ...]
    actions: tuple[ViewAction, ...] = ()


@dataclass(frozen=True, slots=True)
class ViewTable:
    columns: tuple[str, ...]
    rows: tuple[ViewRow, ...] = ()


@dataclass(frozen=True, slots=True)
class ViewDetail:
    fields: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class View:
    id: str
    title: str
    fetch: Callable[[Mapping[str, str]], ViewTable | ViewDetail]


@dataclass(frozen=True, slots=True)
class TabRequest:
    query: str = ""
    offset: int = 0
    limit: int = 50


@dataclass(frozen=True, slots=True)
class TabPage:
    blocks: tuple[ViewTable | ViewDetail, ...] = ()
    more: bool = False  # another page follows
    total: int | None = None  # matching rows across all pages, when known


@dataclass(frozen=True, slots=True)
class GameTab:
    id: str
    title: str
    fetch: Callable[[TabRequest], TabPage]
    searchable: bool = False


@dataclass(frozen=True, slots=True)
class Achievement:
    id: str
    name: str
    description: str = ""
    unlocked_at: str | None = None  # UTC like 2026-01-02T03:04:05Z; "" = unlocked at an unknown time; None = locked
    hidden: bool = False


@dataclass(frozen=True, slots=True)
class GameAction:
    id: str
    label: str
    argv: Sequence[str]  # absolute executable first; run without a shell


@dataclass(frozen=True, slots=True)
class GameLocation:
    folder: Path | None = None  # where the store installed the game
    prefix: Path | None = None  # the Wine prefix the store's own client runs it in


@dataclass(frozen=True, slots=True)
class GameContext:
    title: str
    folder: Path | None = None
    prefix: Path | None = None
    executable: str | None = None
    args: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)
    runner: str | None = None


@dataclass(frozen=True, slots=True)
class PlayRecord:
    minutes: int
    last_played: str | None = None  # ISO 8601 UTC, for example 2026-11-08T19:38:29Z


@dataclass(frozen=True, slots=True)
class FetchResult:
    games: Iterable[OwnedGame]
    complete: bool
    mode: str


@dataclass(frozen=True, slots=True)
class Provider:
    name: str
    help: str
    config_fields: tuple[ConfigField, ...]
    fetch: Callable[[Mapping[str, str]], FetchResult] | None = None
    api_version: int = API_VERSION
    launch_url: Callable[[str], str] | None = None
    launch_command: Callable[[Mapping[str, str], str], Sequence[str]] | None = None
    game_folder: Callable[[Mapping[str, str], str], Path] | None = None
    install_url: Callable[[str], str] | None = None
    acquire: Callable[[AcquireRequest, Report], AcquireResult] | None = None
    installed: Callable[[Mapping[str, str]], Iterable[str]] | None = None
    search: Callable[[str], Sequence[SearchHit]] | None = None
    metadata: Callable[[str], Metadata | None] | None = None
    commands: Sequence[Command] = ()
    settings: tuple[ConfigField, ...] = ()
    match: Callable[..., Sequence[SearchHit]] | None = None
    install_command: Callable[[Mapping[str, str], str], Sequence[str]] | None = None
    playtime: Callable[[Mapping[str, str]], Mapping[str, PlayRecord]] | None = None
    running: Callable[[Mapping[str, str]], Iterable[str]] | None = None
    views: tuple[View, ...] = ()
    cover: Callable[..., bytes | None] | None = None
    actions: Callable[..., Sequence[GameAction]] | None = None
    cover_by_title: Callable[..., bytes | None] | None = None
    game_location: Callable[[Mapping[str, str], str], GameLocation] | None = None
    game_tabs: Callable[..., Sequence[GameTab]] | None = None
    launch_env: Callable[..., Mapping[str, str]] | None = None
    running_pids: Callable[[Mapping[str, str]], Mapping[str, Sequence[int]]] | None = None
    achievements: Callable[..., Sequence[Achievement]] | None = None

    @property
    def capabilities(self) -> tuple[str, ...]:
        found = (("owned", self.fetch), ("installed", self.installed), ("search", self.search), ("metadata", self.metadata), ("match", self.match), ("launch", self.launch_url or self.launch_command or self.game_folder), ("install", self.install_url or self.install_command), ("playtime", self.playtime), ("running", self.running), ("acquire", self.acquire), ("commands", self.commands or None), ("views", self.views or None), ("cover", self.cover), ("actions", self.actions), ("cover_by_title", self.cover_by_title), ("game_tabs", self.game_tabs), ("achievements", self.achievements))
        return tuple(name for name, value in found if value is not None)


def _view_label(value: object) -> bool:
    """A nonblank single-line string without control characters (the shape of titles and labels)."""
    return isinstance(value, str) and bool(value.strip()) and not any(ord(c) < 32 or 127 <= ord(c) < 160 for c in value)
