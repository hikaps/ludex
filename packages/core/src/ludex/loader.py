"""Discovery of providers through Python entry points."""
from __future__ import annotations

import functools
import inspect
import re
import sys
from collections import Counter
from collections.abc import Iterable
from dataclasses import replace
from importlib.metadata import EntryPoint, entry_points as _entry_points

from .paths import plugins_dir, state_paths
from .plugins import API_VERSION, GROUP, Command, ConfigField, Provider, View, _view_label
from .provider_settings import get_values

_NAME = re.compile(r"[a-z][a-z0-9-]{0,31}\Z")

# Ludex's own distributions. A managed plugin may declare ludex-core as a dependency, which installs
# a second copy of the built-in providers into the plugin folder; those copies must not register twice.
RESERVED_PROJECTS = frozenset({"ludex", "ludex-games", "ludex-core", "ludex-cli", "ludex-tui"})


def is_reserved_project(name: str) -> bool:
    return re.sub(r"[-_.]+", "-", name).lower() in RESERVED_PROJECTS


def _inside_plugins(dist, root) -> bool:
    try:
        return dist.locate_file("").resolve().is_relative_to(root)
    except (OSError, ValueError):
        return False


def installed_provider_entries() -> list[EntryPoint]:
    """Every ``ludex.providers`` entry point on ``sys.path``, minus ludex's own distributions inside the managed plugin folders."""
    root = plugins_dir().resolve()
    entries = []
    for entry in _entry_points(group=GROUP):
        dist = getattr(entry, "dist", None)
        if dist is None or not (is_reserved_project(dist.name) and _inside_plugins(dist, root)):
            entries.append(entry)
    return entries


def _valid_commands(commands) -> bool:
    try:
        names = [c.name for c in commands]
        return len(set(names)) == len(names) and all(
            isinstance(c, Command) and re.fullmatch(r"[a-z][a-z0-9-]*", c.name) and callable(c.run) for c in commands
        )
    except TypeError:
        return False


def _valid_views(views) -> bool:
    try:
        ids = [v.id for v in views]
        return isinstance(views, tuple) and len(set(ids)) == len(ids) and all(
            isinstance(v, View) and isinstance(v.id, str) and _NAME.fullmatch(v.id) and _view_label(v.title) and callable(v.fetch)
            for v in views
        )
    except (TypeError, AttributeError):
        return False


def _add_managed_plugins() -> None:
    """Put each ``<state>/plugins/<name>`` folder at the end of ``sys.path`` (ludex's own libraries win)."""
    root = plugins_dir()
    try:
        folders = sorted(
            p for p in root.iterdir()
            if p.is_dir() and not p.is_symlink() and not p.name.startswith(".") and not (p / ".disabled").exists()
        )
    except OSError:
        return
    for folder in folders:
        if str(folder) not in sys.path:
            sys.path.append(str(folder))


def _valid_field(f: object) -> bool:
    if not isinstance(f, ConfigField):
        return False
    if f.kind == "choice":
        ok = isinstance(f.choices, tuple) and bool(f.choices) and all(isinstance(c, str) and c for c in f.choices) and len(set(f.choices)) == len(f.choices)
    else:
        ok = f.kind in ("text", "yes_no") and f.choices == ()
    return ok and (f.kind == "text" or not (f.secret or f.path))


def _valid_settings(plugin: Provider) -> bool:
    try:
        if not all(_valid_field(f) for f in (*plugin.settings, *plugin.config_fields)):
            return False
    except TypeError:
        return False
    names = [f.name for f in plugin.settings]
    return (
        len(set(names)) == len(names)
        and all(re.fullmatch(r"[a-z][a-z0-9_]*", n) for n in names)
        and not set(names) & {f.name for f in plugin.config_fields}
    )


def _with_settings(function, name: str):
    @functools.wraps(function)  # keeps the signature visible, so the core still sees which optional parameters it declares
    def call(*args, **kwargs):
        return function(*args, settings=get_values(state_paths(), name), **kwargs)

    return call


def _bind_settings(provider: Provider) -> Provider:
    """Give ``search``/``metadata``/``match``/``cover``/``cover_by_title``/``actions``/``game_tabs``/``launch_env``/``achievements`` functions that declare ``settings`` the plugin's settings, read per call."""
    bound = {}
    for attr in ("search", "metadata", "match", "cover", "cover_by_title", "actions", "game_tabs", "launch_env", "achievements"):
        function = getattr(provider, attr)
        try:
            wants = function is not None and "settings" in inspect.signature(function).parameters
        except (TypeError, ValueError):
            wants = False
        if wants:
            bound[attr] = _with_settings(function, provider.name)
    return replace(provider, **bound) if bound else provider


def load_providers(
    entry_points: Iterable[EntryPoint] | None = None,
) -> tuple[dict[str, Provider], dict[str, str]]:
    """Return ``(loaded, problems)`` for the ``ludex.providers`` entry-point group.

    ``loaded`` maps plugin name to its validated ``Provider``; ``problems`` maps the
    names of skipped plugins to a short reason that never includes plugin-supplied text.
    Names registered more than once are rejected without importing any of them.
    """
    if entry_points is None:
        _add_managed_plugins()
    candidates = sorted(
        installed_provider_entries() if entry_points is None else entry_points,
        key=lambda item: item.name,
    )
    counts = Counter(entry.name for entry in candidates)
    loaded: dict[str, Provider] = {}
    problems: dict[str, str] = {}
    for entry in candidates:
        name = entry.name
        if name in problems or name in loaded:
            continue
        if _NAME.fullmatch(name) is None:
            problems[ascii(name[:40])] = "invalid extension name"
        elif counts[name] > 1:
            problems[name] = "registered more than once"
        else:
            try:
                value = entry.load()
            except (Exception, SystemExit) as exc:
                problems[name] = f"failed to import ({type(exc).__name__})"
                continue
            if type(value) is not Provider:
                problems[name] = "must be a Provider"
            elif type(getattr(value, "api_version", None)) is not int or value.api_version != API_VERSION:
                problems[name] = f"unsupported api_version (ludex requires {API_VERSION})"
            elif not value.capabilities:
                problems[name] = "declares no capability"
            elif not _valid_commands(value.commands):
                problems[name] = "has an invalid command (need unique lowercase names and a callable run)"
            elif not _valid_views(value.views):
                problems[name] = "has an invalid view (need unique lowercase ids, titles and a callable fetch)"
            elif not _valid_settings(value):
                problems[name] = "has invalid settings (need unique lowercase names that are not account fields)"
            else:
                loaded[name] = _bind_settings(value)
    return loaded, problems
