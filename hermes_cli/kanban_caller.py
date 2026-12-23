"""Who started this worker: the caller's identity, MEASURED when the claim/spawn is written.

## Why the event needs it (measured 2026-10-10, card t_1c8aeed0)

``task_events`` carried ``claimed {"lock": "Hermes:2194017", ...}`` and
``spawned {"pid": 2194157, ...}``. Both name the *worker* — the process that was
started — and neither names the process that STARTED it. So a worker that
appears outside the dispatcher's own bookkeeping leaves a row that proves a
start happened and nothing about who asked for it. The claiming process is gone
by the time a human reads the board, and ``/proc`` is the only place that ever
knew.

## What is measured, and when

The record is read from ``/proc`` inside the same call that writes the event, so
it is a measurement of a live process and not a reconstruction. Nothing is
inferred from environment variables, and the ordering is deliberate: the direct
caller (``self``) is always recorded, and up to ``CHAIN_DEPTH`` ancestors above
it — because the interesting attribution is usually one level up: the CLI that
claimed is a child of whichever supervisor asked it to.

An unreadable ``/proc`` (no Linux, no permission, a vanished pid) is reported as
``read: false`` with a reason in clear text — never as a blank field that looks
like an answer.

## Never raw argv

A command line can carry a token, a prompt or a message. This mirrors the rule
of ``hermes-opus/sporavsender.py``, which solved the same problem for the host's
gate hooks, and the same fields are kept there and here so two records of one
call can be correlated:

* ``pid``, ``name`` (``/proc/<pid>/comm``), ``start`` (start-time tick: a
  recycled pid is then distinguishable from the one we measured)
* ``systemd`` — the service/scope name from the process's own cgroup
* ``argv_sha256`` — a truncated fingerprint of argv, so two records from the
  same command match without the command being stored
* ``argv_paths`` — at most ``MAX_PATHS`` argv entries, and only those that
  RESOLVE TO AN EXISTING file or directory at write time. That filter is the
  safeguard, not a formatting choice: an argument that is not a path in this
  environment is content, and content does not belong in the event log.

## What this module never does

It writes nothing itself, raises nothing, and never decides whether a claim or
spawn is allowed. It returns fields; persistence and policy stay where they were.

## Where it is hooked, and where that moves

This base keeps the kanban kernel in one file: the spawn event is written by
``kanban_db._set_worker_pid``. The upstream tree splits the dispatcher out, so
the same call sits in ``hermes_cli/kanban_db_dispatch.py`` there — when a kernel
sync lands, that function needs the identical two lines (``identify(caller)``
and the ``caller`` key in the ``spawned`` payload). Nothing else moves: the
record is produced here, in one module, and cannot drift between the two.
"""
from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path
from typing import Any, Optional

#: Truncation limits: short enough that one event row stays readable, long
#: enough to name the process.
MAX_NAME_CHARS = 32
MAX_PATH_CHARS = 160
MAX_SYSTEMD_CHARS = 120
MAX_PATHS = 4
#: How many ancestors above the claiming process are recorded. Three is
#: measured, not round: CLI <- supervisor <- systemd-run probe is the deepest
#: chain the kanban dispatch paths actually produce on the fleet.
CHAIN_DEPTH = 3

#: Surface labels a caller may pass explicitly (``cli``/``gateway``/``daemon``
#: are set where the code IS that surface). ``unmeasured`` is the honest value
#: when nothing labels the call — the process chain still names it.
SOURCE_UNMEASURED = "unmeasured"


def _read(path: str) -> Optional[str]:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 — a missing /proc entry is a datum, not an error
        return None


def _start_tick(stat_text: Optional[str]) -> Optional[int]:
    """Field 22 (start time, clock ticks since boot) from ``/proc/<pid>/stat``.

    ``comm`` (field 2) may contain both spaces and parentheses, so the split has
    to happen AFTER the last ``)``; otherwise a process whose name contains a
    paren shifts every field and the tick we record belongs to a neighbour.
    """
    if not stat_text:
        return None
    try:
        tail = stat_text.rsplit(")", 1)[1].split()
        return int(tail[19])
    except Exception:  # noqa: BLE001
        return None


def _cgroup_unit(text: Optional[str]) -> Optional[str]:
    """The systemd unit from the process's cgroup — the name the operator sees.

    cgroup v2 writes ``/system.slice/<unit>.service``; a user session lives
    under ``/user.slice/...``. We keep the LAST segment: that is the named unit,
    not the hierarchy.
    """
    if not text:
        return None
    for line in reversed(text.splitlines()):
        line = line.strip()
        if "::" not in line:
            continue
        path = line.split("::", 1)[1]
        parts = [part for part in path.split("/") if part]
        if parts:
            return parts[-1][:MAX_SYSTEMD_CHARS]
    return None


def _paths_from_argv(argv: list[str], cwd: Optional[str]) -> list[str]:
    """The argv entries that ARE paths and existed when the record was written.

    Rule, not judgement: an argument is kept only when it resolves to an
    existing file or directory. Then it is a name, not content.
    """
    out: list[str] = []
    base = Path(cwd) if cwd else None
    for arg in argv:
        if not arg or arg.startswith("-") or len(arg) > MAX_PATH_CHARS:
            continue
        candidate = Path(arg)
        if not candidate.is_absolute():
            if base is None:
                continue
            candidate = base / arg
        try:
            if candidate.exists():
                out.append(str(candidate))
        except Exception:  # noqa: BLE001
            continue
        if len(out) >= MAX_PATHS:
            break
    return out


def _node(pid: int) -> dict:
    """One process identity. ``read`` is False (with a reason) when /proc said no."""
    root = Path(f"/proc/{int(pid)}")
    stat_text = _read(str(root / "stat"))
    if stat_text is None:
        return {"pid": int(pid), "read": False, "reason": f"/proc/{pid}/stat could not be read"}
    node: dict[str, Any] = {"pid": int(pid), "read": True, "start": _start_tick(stat_text)}
    name = (_read(str(root / "comm")) or "").strip()
    if name:
        node["name"] = name[:MAX_NAME_CHARS]
    try:
        cwd: Optional[str] = os.readlink(f"/proc/{pid}/cwd")
    except Exception:  # noqa: BLE001
        cwd = None
    node["cwd"] = cwd[:MAX_PATH_CHARS] if cwd else None
    try:
        raw: Optional[bytes] = (root / "cmdline").read_bytes()
    except Exception:  # noqa: BLE001
        raw = None
    if raw:
        argv = [part for part in raw.decode("utf-8", "replace").split("\0") if part]
        node["argv_count"] = len(argv)
        node["argv_sha256"] = hashlib.sha256(
            "\0".join(argv).encode("utf-8", "replace")
        ).hexdigest()[:16]
        node["argv_paths"] = _paths_from_argv(argv, cwd)
    else:
        node["argv_count"] = None
        node["argv_sha256"] = None
        node["argv_paths"] = []
    node["systemd"] = _cgroup_unit(_read(str(root / "cgroup")))
    return node


def _parent_pid(pid: int) -> Optional[int]:
    """Field 4 (ppid) from ``/proc/<pid>/stat``; None when unreadable."""
    stat_text = _read(f"/proc/{int(pid)}/stat")
    if not stat_text:
        return None
    try:
        tail = stat_text.rsplit(")", 1)[1].split()
        return int(tail[1])
    except Exception:  # noqa: BLE001
        return None


def identify(source: Optional[str] = None, *, pid: Optional[int] = None,
             depth: int = CHAIN_DEPTH) -> dict:
    """The caller record persisted beside a claim/spawn.

    ``source`` is the surface that made the call, and only when the code can
    say so from where it stands (``cli``, ``gateway``, ``daemon``) — otherwise
    it stays ``unmeasured`` and the measured process chain carries the answer.
    ``pid`` defaults to this process; tests pass it explicitly.
    """
    if pid is None:
        pid = os.getpid()
    record: dict[str, Any] = {
        "source": (source or SOURCE_UNMEASURED)[:MAX_NAME_CHARS],
        "read": sys.platform.startswith("linux"),
    }
    if not record["read"]:
        record["reason"] = f"platform is {sys.platform}, not linux"
        return record
    me = _node(int(pid))
    record.update(me)
    if not me.get("read"):
        record["read"] = False
        record["reason"] = me.get("reason") or f"/proc/{pid} could not be read"
        return record
    chain: list[dict] = []
    stop: Optional[str] = None
    ancestor = _parent_pid(int(pid))
    while ancestor and len(chain) < max(0, int(depth)):
        node = _node(ancestor)
        chain.append(node)
        # Stop climbing once /proc says no: a pid we cannot read may be reused.
        if not node.get("read"):
            stop = f"/proc/{ancestor} could not be read"
            break
        ancestor = _parent_pid(ancestor)
    if stop is None and not ancestor and chain:
        # A short chain is a measurement too: say WHY it stops, so nobody reads
        # "no ancestors" into a process that was simply reparented (ppid 0).
        stop = "parent pid is 0" if ancestor == 0 else "no further ancestors"
    record["chain"] = chain
    if stop:
        record["chain_stop"] = stop
    return record


def describe(record: Optional[dict]) -> str:
    """One-line human summary — used by CLI output, never by the event writer.

    Deliberately says ``unmeasured`` for a record written before this
    instrument existed: an absent caller is absence, not a default actor.
    """
    if not isinstance(record, dict):
        return SOURCE_UNMEASURED
    if not record.get("read"):
        return f"{SOURCE_UNMEASURED} ({record.get('reason') or 'no /proc'})"
    parts = [f"{record.get('name') or '?'}:{record.get('pid')}"]
    if record.get("systemd"):
        parts.append(str(record["systemd"]))
    for node in record.get("chain") or []:
        if not node.get("read"):
            break
        label = f"{node.get('name') or '?'}:{node.get('pid')}"
        if node.get("systemd"):
            label += f" ({node['systemd']})"
        parts.append(label)
    return " <- ".join(parts)
