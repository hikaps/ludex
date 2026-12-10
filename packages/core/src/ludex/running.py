"""Which games are running now, for the stores whose provider can tell.

Read live from the provider's ``running`` (see ``ludex.plugins``), never stored. A game runs when one of
its owned copies does; a provider that fails or cannot tell is skipped (a game it would have named
shows as not running). Games ludex started itself are ``play`` jobs (``ludex.jobs``), not this, except
that ``stop_running_game`` ends a client-owned game through the provider's ``running_pids``.
"""
from __future__ import annotations

import os
import signal
import sqlite3
import subprocess
import time
from collections.abc import Mapping

from .accounts import get_account, list_accounts
from .errors import LudexError
from .jobs import _token, list_jobs
from .paths import StatePaths
from .plugins import Provider

TERM_WAIT = 10  # seconds a stopped game gets to exit after SIGTERM
KILL_WAIT = 3


def running_games(paths: StatePaths, providers: Mapping[str, Provider], conn: sqlite3.Connection) -> set[int]:
    """The ids of the games with a copy that its store's client has running."""
    live: set[tuple[str, str]] = set()
    for name, source in list_accounts(paths):
        provider = providers.get(source)
        if provider is None or provider.running is None:
            continue
        try:
            live.update((source, str(store_id)) for store_id in provider.running(get_account(paths, f"{source}:{name}").config))
        except Exception:  # a client that cannot be read is simply not seen running
            continue
    if not live:
        return set()
    return {row["game_id"] for row in conn.execute("SELECT game_id, store, store_id FROM ownership WHERE removed = 0") if (row["store"], row["store_id"]) in live}


def _descendants(roots: set[int]) -> set[int]:
    """``roots`` and every process below them."""
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return set(roots)
    children: dict[int, list[int]] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            children.setdefault(int(parts[1]), []).append(int(parts[0]))
    found, pending = set(), list(roots)
    while pending:
        pid = pending.pop()
        if pid not in found:
            found.add(pid)
            pending.extend(children.get(pid, ()))
    return found


def _wait_gone(procs: dict[int, str], seconds: float) -> dict[int, str]:
    """The processes of ``procs`` still the same process after ``seconds`` at most."""
    deadline = time.monotonic() + seconds
    left = {pid: token for pid, token in procs.items() if _token(pid) == token}
    while left and time.monotonic() < deadline:
        time.sleep(0.2)
        left = {pid: token for pid, token in left.items() if _token(pid) == token}
    return left


def _client_roots(paths: StatePaths, providers: Mapping[str, Provider], conn: sqlite3.Connection, game_id: int) -> set[int]:
    """The pids the providers' ``running_pids`` name for the game's owned copies."""
    wanted = {(row["store"], row["store_id"]) for row in conn.execute("SELECT store, store_id FROM ownership WHERE game_id = ? AND removed = 0", (game_id,))}
    if not wanted:
        raise LudexError("game_not_found", f"no game {game_id}")
    roots: set[int] = set()
    for name, source in list_accounts(paths):
        provider = providers.get(source)
        if provider is None or provider.running_pids is None:
            continue
        try:
            found = provider.running_pids(get_account(paths, f"{source}:{name}").config)
            for store_id, pids in found.items():
                if (source, str(store_id)) in wanted:
                    roots.update(pid for pid in pids if isinstance(pid, int) and not isinstance(pid, bool) and pid > 1 and pid != os.getpid())
        except Exception:  # a client that cannot be read names nothing
            continue
    return roots


def game_pids(paths: StatePaths, providers: Mapping[str, Provider], conn: sqlite3.Connection, game_id: int) -> set[int]:
    """Every process of a running game: the pids its store's client names and ludex's own running play job,
    with everything below them. Empty when nothing is known to run it."""
    try:
        roots = _client_roots(paths, providers, conn, game_id)
    except LudexError:
        roots = set()
    roots.update(job.pid for job in list_jobs(conn, "play", game_id, running=True) if job.pid > 1 and job.pid != os.getpid())
    return _descendants(roots) if roots else set()


def stop_running_game(paths: StatePaths, providers: Mapping[str, Provider], conn: sqlite3.Connection, game_id: int) -> list[int]:
    """End a game its store's client runs: SIGTERM to the processes the provider's ``running_pids`` names and
    those below them, SIGKILL after 10 seconds. A pid is only signalled while it is still the process it was
    read as. Returns the pids it signalled; ``not_running`` when no provider names one, ``stop_failed`` when a
    process cannot be signalled or survives SIGKILL."""
    roots = _client_roots(paths, providers, conn, game_id)
    procs = {pid: token for pid in _descendants(roots) if (token := _token(pid)) is not None}
    if not procs:
        raise LudexError("not_running", "no process of that game's store client is running it")
    signalled = sorted(procs)
    for sig, wait in ((signal.SIGTERM, TERM_WAIT), (signal.SIGKILL, KILL_WAIT)):
        for pid, token in procs.items():
            if _token(pid) != token:
                continue
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                pass
            except PermissionError:
                raise LudexError("stop_failed", "the game could not be stopped") from None
        procs_left = _wait_gone(procs, wait)
        if not procs_left:
            return signalled
        procs = procs_left
    raise LudexError("stop_failed", "the game did not stop")
