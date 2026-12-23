"""Every claim/spawn names WHO made it — measured, not inferred (card t_1c8aeed0).

The failure these tests lock down was measured on the fleet: ``task_events``
held ``claimed {"lock": "Hermes:2194017"}`` and ``spawned {"pid": 2194157}``,
both naming the worker and neither naming the process that started it. A start
outside the dispatcher's own bookkeeping was therefore unattributable after the
fact — the claiming process was gone by the time anyone read the board.

What is asserted here:

* the ``claimed`` and ``spawned`` payloads carry a caller record that was read
  from ``/proc`` at write time (pid = the writing process, a systemd unit, an
  argv fingerprint), never a guessed label;
* an unlabelled call says ``unmeasured`` instead of inventing a surface;
* a label passed at the surface (``cli`` / ``gateway`` / ``daemon`` / a tick)
  is the one recorded;
* the record never stores raw argv — only an existing-path subset and a hash;
* a missing ``/proc`` degrades to ``read: false`` with a reason, and the event
  is still written;
* a block on a never-claimed task synthesises a zero-duration run and emits NO
  ``claimed``/``spawned`` event — the shape that made one historical "worker
  start" look like a start when no worker was ever started.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from hermes_cli import kanban_caller as kcaller
from hermes_cli import kanban_db as kb

# This fork base keeps the dispatcher inside kanban_db (the upstream tree splits
# it into hermes_cli/kanban_db_dispatch.py). The instrument is the same in both
# layouts; only the module that hosts ``_set_worker_pid`` differs.
kbd = kb


@pytest.fixture
def kanban_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


def _event(conn, task_id: str, kind: str):
    row = conn.execute(
        "SELECT payload FROM task_events WHERE task_id = ? AND kind = ? ORDER BY id DESC LIMIT 1",
        (task_id, kind),
    ).fetchone()
    assert row is not None, f"no {kind} event for {task_id}"
    return json.loads(row["payload"])


# ---------------------------------------------------------------------------
# The measured record itself
# ---------------------------------------------------------------------------


def test_identify_reads_this_process_from_proc() -> None:
    """The record names the process that wrote it — a measurement, not a guess."""
    rec = kcaller.identify("test-surface")
    assert rec["read"] is True
    assert rec["source"] == "test-surface"
    assert rec["pid"] == os.getpid()
    assert rec["name"]  # /proc/<pid>/comm
    assert isinstance(rec["start"], int)
    assert isinstance(rec["chain"], list)
    # The parent chain is what names the real initiator one level up.
    assert rec["chain"], "expected at least one ancestor on a normal Linux host"


def test_identify_without_label_says_unmeasured() -> None:
    rec = kcaller.identify()
    assert rec["source"] == kcaller.SOURCE_UNMEASURED
    assert rec["read"] is True


def test_identify_degrades_with_a_reason_instead_of_blank_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(kcaller, "_read", lambda path: None)
    rec = kcaller.identify("test-surface")
    assert rec["read"] is False
    assert rec["reason"], "a degraded read must say why, in clear text"
    assert "chain" not in rec


def test_argv_is_never_stored_raw() -> None:
    """Only argv entries that resolve to an existing path survive, plus a hash."""
    secret = "--token=sk-should-never-be-logged"
    paths = kcaller._paths_from_argv(
        ["/usr/bin/python3", secret, "not-a-path-at-all", "/etc/hostname"], None,
    )
    assert "/etc/hostname" in paths
    assert all("token" not in entry for entry in paths)
    assert secret not in json.dumps(paths)


def test_identify_record_has_no_raw_command_line_field() -> None:
    rec = kcaller.identify("test-surface")
    assert "argv" not in rec
    assert "cmdline" not in rec
    assert set(rec["argv_paths"]) == {p for p in rec["argv_paths"]}
    assert rec["argv_sha256"] is None or len(rec["argv_sha256"]) == 16


def test_describe_is_readable_and_names_unmeasured_when_absent() -> None:
    assert kcaller.describe(None) == kcaller.SOURCE_UNMEASURED
    line = kcaller.describe(kcaller.identify("test-surface"))
    assert f":{os.getpid()}" in line


def test_a_short_chain_says_why_it_stops() -> None:
    """A truncated ancestry is a measurement — it must not read as 'no parent'."""
    rec = kcaller.identify("test-surface")
    if len(rec["chain"]) >= kcaller.CHAIN_DEPTH:
        assert "chain_stop" not in rec
    else:
        assert rec.get("chain_stop"), "a chain shorter than the depth must give a reason"


# ---------------------------------------------------------------------------
# claim_task / claim_review_task
# ---------------------------------------------------------------------------


def test_claim_records_the_caller_in_the_event(kanban_home: Path) -> None:
    with kb.connect() as conn:
        tid = kb.create_task(conn, title="attributed", assignee="alice")
        assert kb.claim_task(conn, tid, caller="cli") is not None
        payload = _event(conn, tid, "claimed")
    caller = payload["caller"]
    assert caller["read"] is True
    assert caller["source"] == "cli"
    assert caller["pid"] == os.getpid()
    assert caller["chain"], "the ancestor chain is the part that names a supervisor"


def test_claim_without_a_label_records_unmeasured_not_a_default_actor(kanban_home: Path) -> None:
    with kb.connect() as conn:
        tid = kb.create_task(conn, title="unlabelled", assignee="alice")
        assert kb.claim_task(conn, tid) is not None
        payload = _event(conn, tid, "claimed")
    assert payload["caller"]["source"] == kcaller.SOURCE_UNMEASURED
    assert payload["caller"]["read"] is True


def test_review_claim_records_caller_beside_source_status(kanban_home: Path) -> None:
    with kb.connect() as conn:
        tid = kb.create_task(conn, title="reviewable", assignee="reviewer")
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET status = 'review' WHERE id = ?", (tid,))
        assert kb.claim_review_task(conn, tid, caller="gateway") is not None
        payload = _event(conn, tid, "claimed")
    assert payload["source_status"] == "review"
    assert payload["caller"]["source"] == "gateway"
    assert payload["caller"]["pid"] == os.getpid()


# ---------------------------------------------------------------------------
# spawned event
# ---------------------------------------------------------------------------


def test_spawned_event_records_the_spawning_process(kanban_home: Path) -> None:
    with kb.connect() as conn:
        tid = kb.create_task(conn, title="spawned", assignee="alice")
        assert kb.claim_task(conn, tid, caller="cli") is not None
        kbd._set_worker_pid(conn, tid, os.getpid(), caller="daemon")
        payload = _event(conn, tid, "spawned")
    assert payload["pid"] == os.getpid()
    assert payload["caller"]["read"] is True
    assert payload["caller"]["source"] == "daemon"
    assert payload["caller"]["pid"] == os.getpid()


def test_dispatch_tick_threads_the_surface_label_into_both_events(
    kanban_home: Path, all_assignees_spawnable,
) -> None:
    """The label a surface passes reaches the rows, not just the call."""
    spawned: list[str] = []

    def fake_spawn(task, workspace, board=None):
        spawned.append(task.id)
        return os.getpid()

    with kb.connect() as conn:
        tid = kb.create_task(conn, title="tick-spawned", assignee="alice")
        res = kbd.dispatch_once(conn, spawn_fn=fake_spawn, caller="test-styrer")
        assert [row[0] for row in res.spawned] == [tid]
        claimed = _event(conn, tid, "claimed")
        spawn_evt = _event(conn, tid, "spawned")
    assert spawned == [tid]
    assert claimed["caller"]["source"] == "test-styrer"
    assert spawn_evt["caller"]["source"] == "test-styrer"
    # Both rows name the SAME process: the tick that claimed is the tick that spawned.
    assert claimed["caller"]["pid"] == spawn_evt["caller"]["pid"] == os.getpid()


# ---------------------------------------------------------------------------
# The shape that looked like a start but was not one
# ---------------------------------------------------------------------------


def test_block_on_a_never_claimed_task_emits_no_claim_and_no_spawn(kanban_home: Path) -> None:
    """A pre-check block synthesises a zero-duration run — and no start record.

    This is the measured shape behind one historical "worker start outside the
    dispatcher" (t_c0385c4f, run 9986): a ``task_runs`` row exists while the
    card carries no ``claimed``/``spawned`` event, because the row was
    synthesised by ``block_task`` for a task that was never claimed. The
    instrument must not turn that into an attribution question: there is no
    caller to name, and the run's ``started_at == ended_at`` says so.
    """
    with kb.connect() as conn:
        tid = kb.create_task(conn, title="pre-check", assignee="alice")
        assert kb.block_task(conn, tid, reason="pre-check: code task in scratch", kind="needs_input")
        kinds = [r["kind"] for r in conn.execute(
            "SELECT kind FROM task_events WHERE task_id = ?", (tid,),
        )]
        assert "claimed" not in kinds
        assert "spawned" not in kinds
        runs = conn.execute(
            "SELECT started_at, ended_at, outcome FROM task_runs WHERE task_id = ?", (tid,),
        ).fetchall()
    assert len(runs) == 1
    assert runs[0]["outcome"] == "blocked"
    assert runs[0]["started_at"] == runs[0]["ended_at"]
