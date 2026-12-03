"""Audited unlink + dependency-epoch guards (t_35246ebb).

Contract under test (decision t_6eb59285, measured incident 2026-12-02):

* An ``unlinked`` event carries ``actor`` and ``reason``; an unlink without a
  reason is refused (``reason_required``).
* Removing an edge from a non-terminal parent drops a live gate and needs
  ``force=True`` + reason (``force_required``).
* ``deps_epoch`` is a monotonic version of the child's edge set. EVERY write
  to ``task_links`` bumps it — including direct SQL that bypasses
  ``link_tasks``/``unlink_tasks`` — because the bump lives in SQLite triggers,
  not in Python.
* ``claim_task``/``promote_task`` validate parents and the epoch in the SAME
  transaction as the write, and the write is conditioned on the validated
  epoch. A graph/status move inside that window is refused with the dedicated
  code ``stale_dependency_check`` — never a generic failure, and never a
  started run.

Each test is written against the public kernel API; the seed for the "fails
before the fix" claim is in the card's evidence file, where this whole module
is run against the pre-fix commit.
"""

from __future__ import annotations

import threading

import pytest

from hermes_cli import kanban_db as kb


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    kb.init_db()
    return home


def _events(conn, task_id, kind):
    return [e for e in kb.list_events(conn, task_id) if e.kind == kind]


def _ready_child(conn):
    """Parent done + child ready. Returns ``(parent_id, child_id)``."""
    parent = kb.create_task(conn, title="parent-done")
    kb.complete_task(conn, parent)
    child = kb.create_task(conn, title="child", parents=[parent])
    assert kb.get_task(conn, child).status == "ready"
    return parent, child


# ---------------------------------------------------------------------------
# (a) unlinked carries actor + reason
# ---------------------------------------------------------------------------


def test_unlinked_event_carries_actor_and_reason(kanban_home):
    with kb.connect() as conn:
        parent, child = _ready_child(conn)
        removed = kb.unlink_tasks(
            conn, parent, child,
            reason="superseded: dependency is now covered by the delivery port",
            actor="faber",
        )
        assert removed is True

        evs = _events(conn, child, "unlinked")
        assert len(evs) == 1
        payload = evs[0].payload or {}
        assert payload["parent"] == parent
        assert payload["child"] == child
        assert payload["actor"] == "faber"
        assert payload["reason"].startswith("superseded")
        # A reader must be able to reconstruct the anomaly line from the
        # event alone — no join against live, mutable state.
        assert payload["parent_status"] == "done"
        assert payload["force"] is False
        assert payload["deps_epoch_before"] is not None
        assert payload["deps_epoch_after"] == payload["deps_epoch_before"] + 1


def test_actor_defaults_to_profile_and_session(kanban_home, monkeypatch):
    monkeypatch.setenv("HERMES_PROFILE", "faber")
    monkeypatch.setenv("HERMES_SESSION_ID", "sess-42")
    with kb.connect() as conn:
        parent, child = _ready_child(conn)
        kb.unlink_tasks(conn, parent, child, reason="test actor default")
        payload = _events(conn, child, "unlinked")[0].payload or {}
        assert payload["actor"] == "faber@session:sess-42"


# ---------------------------------------------------------------------------
# (b) unlink without a reason is refused
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("reason", [None, "", "   "])
def test_unlink_without_reason_is_rejected(kanban_home, reason):
    with kb.connect() as conn:
        parent, child = _ready_child(conn)
        before = kb.dependency_epoch(conn, child)
        with pytest.raises(kb.UnlinkReasonRequired) as excinfo:
            kb.unlink_tasks(conn, parent, child, reason=reason)
        assert excinfo.value.code == "reason_required"
        # Refused means refused: the edge and the epoch are untouched, and no
        # unlinked event was written.
        assert kb.parent_ids(conn, child) == [parent]
        assert kb.dependency_epoch(conn, child) == before
        assert _events(conn, child, "unlinked") == []


# ---------------------------------------------------------------------------
# (c) non-terminal parent needs force + reason
# ---------------------------------------------------------------------------


def test_unlink_non_terminal_parent_requires_force(kanban_home):
    with kb.connect() as conn:
        parent = kb.create_task(conn, title="parent-still-running")
        child = kb.create_task(conn, title="child", parents=[parent])
        assert kb.get_task(conn, child).status == "todo"

        with pytest.raises(kb.UnlinkForceRequired) as excinfo:
            kb.unlink_tasks(conn, parent, child, reason="wanted to skip it")
        assert excinfo.value.code == "force_required"
        assert kb.parent_ids(conn, child) == [parent]

        removed = kb.unlink_tasks(
            conn, parent, child,
            reason="escalated: parent is stuck, work re-scoped by operator",
            actor="morten",
            force=True,
        )
        assert removed is True
        payload = _events(conn, child, "unlinked")[0].payload or {}
        assert payload["force"] is True
        assert payload["parent_status"] == "ready"  # never claimed: still non-terminal
        assert payload["actor"] == "morten"


# ---------------------------------------------------------------------------
# (d) deps_epoch is monotonic for every graph writer, including direct SQL
# ---------------------------------------------------------------------------


def test_deps_epoch_bumps_on_every_graph_write_including_direct_sql(kanban_home):
    with kb.connect() as conn:
        parent = kb.create_task(conn, title="parent")
        kb.complete_task(conn, parent)
        child = kb.create_task(conn, title="child", parents=[parent])
        first = kb.dependency_epoch(conn, child)
        assert first == 1, "creating the edge must bump the epoch once"

        other = kb.create_task(conn, title="other-parent")
        kb.complete_task(conn, other)

        # 1. through the API
        kb.link_tasks(conn, other, child)
        api_epoch = kb.dependency_epoch(conn, child)
        assert api_epoch == first + 1

        # 2. re-inserting the SAME edge is a no-op for both graph and epoch
        kb.link_tasks(conn, other, child)
        assert kb.dependency_epoch(conn, child) == api_epoch

        # 3. direct SQL insert — bypasses link_tasks entirely
        third = kb.create_task(conn, title="third-parent")
        kb.complete_task(conn, third)
        with kb.write_txn(conn):
            conn.execute(
                "INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)",
                (third, child),
            )
        direct_insert_epoch = kb.dependency_epoch(conn, child)
        assert direct_insert_epoch == api_epoch + 1, (
            "a direct task_links INSERT must still bump deps_epoch "
            "(the bump lives in a trigger, not in link_tasks)"
        )

        # 4. direct SQL delete
        with kb.write_txn(conn):
            conn.execute(
                "DELETE FROM task_links WHERE parent_id = ? AND child_id = ?",
                (third, child),
            )
        direct_delete_epoch = kb.dependency_epoch(conn, child)
        assert direct_delete_epoch == direct_insert_epoch + 1

        # 5. audited unlink through the API
        kb.unlink_tasks(conn, other, child, reason="covered elsewhere")
        assert kb.dependency_epoch(conn, child) == direct_delete_epoch + 1


def test_deps_epoch_is_per_child(kanban_home):
    with kb.connect() as conn:
        a = kb.create_task(conn, title="a")
        b = kb.create_task(conn, title="b")
        child = kb.create_task(conn, title="child", parents=[a])
        assert kb.dependency_epoch(conn, b) == 0
        kb.link_tasks(conn, b, child)
        assert kb.dependency_epoch(conn, b) == 0
        assert kb.dependency_epoch(conn, child) == 2


def test_direct_update_of_a_link_also_bumps_the_epoch(kanban_home):
    """Re-pointing an edge at another parent is a graph change.

    ``UPDATE task_links`` leaves the row count unchanged, so a purely
    INSERT/DELETE trigger pair would miss it and a stale claim could still run.
    """
    with kb.connect() as conn:
        old_parent = kb.create_task(conn, title="old-parent")
        new_parent = kb.create_task(conn, title="new-parent")
        kb.complete_task(conn, old_parent)
        kb.complete_task(conn, new_parent)
        child = kb.create_task(conn, title="child", parents=[old_parent])
        epoch = kb.dependency_epoch(conn, child)

        with kb.write_txn(conn):
            conn.execute(
                "UPDATE task_links SET parent_id = ? "
                "WHERE parent_id = ? AND child_id = ?",
                (new_parent, old_parent, child),
            )
        assert kb.parent_ids(conn, child) == [new_parent]
        assert kb.dependency_epoch(conn, child) == epoch + 1, (
            "a direct UPDATE of task_links must bump deps_epoch"
        )

        info: dict = {}
        claimed = kb.claim_task(
            conn, child, claimer="worker:test",
            expected_deps_epoch=epoch, reject_info=info,
        )
        assert claimed is None
        assert info["code"] == "stale_dependency_check"


def test_triggers_are_reinstalled_on_initialisation(kanban_home):
    """A board whose triggers were lost must get them back on init.

    The epoch invariant is only as good as the triggers being installed on
    *every* initialisation path, not just the one that first added the column.
    """
    with kb.connect() as conn:
        conn.execute("DROP TRIGGER task_links_epoch_insert")
        conn.execute("DROP TRIGGER task_links_epoch_delete")
        conn.execute("DROP TRIGGER task_links_epoch_update")
        conn.commit()

    kb.init_db()

    with kb.connect() as conn:
        names = {
            r["name"]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger'"
            )
        }
        assert {
            "task_links_epoch_insert",
            "task_links_epoch_delete",
            "task_links_epoch_update",
        } <= names
        parent = kb.create_task(conn, title="p")
        child = kb.create_task(conn, title="c")
        before = kb.dependency_epoch(conn, child)
        kb.link_tasks(conn, parent, child)
        assert kb.dependency_epoch(conn, child) == before + 1


# ---------------------------------------------------------------------------
# (e) claim pins the epoch and reports stale_dependency_check
# ---------------------------------------------------------------------------


def test_claim_records_validated_epoch_in_claimed_event(kanban_home):
    with kb.connect() as conn:
        parent, child = _ready_child(conn)
        epoch = kb.dependency_epoch(conn, child)
        task = kb.claim_task(conn, child, claimer="worker:test", expected_deps_epoch=epoch)
        assert task is not None and task.status == "running"
        payload = _events(conn, child, "claimed")[-1].payload or {}
        assert payload["deps_epoch"] == epoch


def test_claim_with_stale_expected_epoch_is_refused_with_own_code(kanban_home):
    with kb.connect() as conn:
        parent, child = _ready_child(conn)
        epoch = kb.dependency_epoch(conn, child)
        info: dict = {}
        task = kb.claim_task(
            conn, child,
            claimer="worker:test",
            expected_deps_epoch=epoch - 1 if epoch else epoch + 1,
            reject_info=info,
        )
        assert task is None
        assert info["code"] == "stale_dependency_check"
        assert kb.get_task(conn, child).status == "ready"
        assert kb.get_task(conn, child).current_run_id is None
        payload = _events(conn, child, "claim_rejected")[-1].payload or {}
        assert payload["reason"] == "stale_dependency_check"
        assert payload["stage"] == "before_validation"


def test_incident_replay_edge_removed_between_listing_and_claim(kanban_home):
    """The measured 2026-12-02 shape: dispatch lists the card, an edge is
    removed four seconds later, then the claim runs.

    With the epoch pinned at listing time the claim is refused instead of
    starting a worker against a gate that no longer exists.
    """
    with kb.connect() as conn:
        blocking = kb.create_task(conn, title="blocked-parent")
        child = kb.create_task(conn, title="child", parents=[blocking])
        # The dispatcher's listing read: what the tick decided on.
        listed_epoch = kb.dependency_epoch(conn, child)
        listed_status = kb.get_task(conn, child).status

        # Four seconds later: the edge is removed (audited, forced).
        kb.unlink_tasks(
            conn, blocking, child,
            reason="operator decided the blocked parent no longer gates this",
            actor="faber",
            force=True,
        )
        assert kb.get_task(conn, child).status == "ready"  # recompute promoted it
        info: dict = {}
        claimed = kb.claim_task(
            conn, child,
            claimer="dispatcher:test",
            expected_deps_epoch=listed_epoch,
            reject_info=info,
        )
        assert claimed is None, (
            "the claim must not run a card whose dependency set moved after "
            "the dispatcher decided it was spawnable"
        )
        assert info["code"] == "stale_dependency_check"
        assert kb.get_task(conn, child).status == "ready"
        assert listed_status == "todo"


# ---------------------------------------------------------------------------
# (f) TOCTOU: mutation between validation and the guarded write
# ---------------------------------------------------------------------------


def test_toctou_claim_rejects_when_edge_removed_inside_window(kanban_home):
    """Barrier between validation and CAS: the edge vanishes. Refused."""
    with kb.connect() as conn:
        parent, child = _ready_child(conn)
        info: dict = {}

        def _hook(c):
            # Direct SQL on purpose: this is the "any path can move the graph"
            # case, and it must still be caught by the epoch guard.
            c.execute(
                "DELETE FROM task_links WHERE parent_id = ? AND child_id = ?",
                (parent, child),
            )

        claimed = kb.claim_task(
            conn, child,
            claimer="worker:test",
            reject_info=info,
            before_commit=_hook,
        )
        assert claimed is None
        assert info["code"] == "stale_dependency_check"
        assert info["stage"] == "after_validation"
        task = kb.get_task(conn, child)
        assert task.status != "running"
        assert task.current_run_id is None


def test_toctou_claim_rejects_when_parent_leaves_terminal_state(kanban_home):
    """Barrier between validation and CAS: parent goes done -> running."""
    with kb.connect() as conn:
        parent, child = _ready_child(conn)
        info: dict = {}

        def _hook(c):
            c.execute(
                "UPDATE tasks SET status = 'running' WHERE id = ?", (parent,)
            )

        claimed = kb.claim_task(
            conn, child,
            claimer="worker:test",
            reject_info=info,
            before_commit=_hook,
        )
        assert claimed is None
        assert info["code"] == "stale_dependency_check"
        assert kb.get_task(conn, child).status != "running"


def test_toctou_promote_rejects_when_edge_removed_inside_window(kanban_home):
    with kb.connect() as conn:
        blocking = kb.create_task(conn, title="still-blocking")
        child = kb.create_task(conn, title="child", parents=[blocking])
        assert kb.get_task(conn, child).status == "todo"

        def _hook(c):
            c.execute(
                "DELETE FROM task_links WHERE parent_id = ? AND child_id = ?",
                (blocking, child),
            )

        ok, reason = kb.promote_task(
            conn, child,
            actor="test",
            reason="manual promote",
            force=True,
            before_commit=_hook,
        )
        assert ok is False
        assert reason is not None and reason.startswith("stale_dependency_check")
        assert kb.get_task(conn, child).status == "todo"
        payload = _events(conn, child, "promote_rejected")[-1].payload or {}
        assert payload["reason"] == "stale_dependency_check"
        assert payload["stage"] == "after_validation"


def test_toctou_promote_rejects_when_parent_stops_being_done(kanban_home):
    """Race 2 as a window: the parent is done during validation, non-terminal
    at write time. The child must not be promoted."""
    with kb.connect() as conn:
        parent = kb.create_task(conn, title="parent-done")
        kb.complete_task(conn, parent)
        child = kb.create_task(conn, title="child", parents=[parent])
        # Recreate the pre-dispatch state (the parent's run is reclaimed and
        # the child is still queued) without going through recompute.
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET status = 'todo' WHERE id = ?", (child,))

        def _hook(c):
            c.execute(
                "UPDATE tasks SET status = 'running' WHERE id = ?", (parent,)
            )

        ok, reason = kb.promote_task(
            conn, child,
            actor="test",
            reason="manual promote",
            before_commit=_hook,
        )
        assert ok is False
        assert reason is not None and reason.startswith("stale_dependency_check")
        assert kb.get_task(conn, child).status == "todo"


def test_promote_with_stale_expected_epoch_is_refused(kanban_home):
    with kb.connect() as conn:
        blocking = kb.create_task(conn, title="blocking")
        child = kb.create_task(conn, title="child", parents=[blocking])
        epoch = kb.dependency_epoch(conn, child)
        ok, reason = kb.promote_task(
            conn, child,
            actor="test",
            reason="manual promote",
            force=True,
            expected_deps_epoch=epoch + 7,
        )
        assert ok is False
        assert reason is not None and reason.startswith("stale_dependency_check")
        assert kb.get_task(conn, child).status == "todo"


def test_promote_dry_run_honours_the_expected_epoch(kanban_home):
    with kb.connect() as conn:
        blocking = kb.create_task(conn, title="blocking")
        child = kb.create_task(conn, title="child", parents=[blocking])
        epoch = kb.dependency_epoch(conn, child)
        ok, reason = kb.promote_task(
            conn, child,
            actor="test",
            reason="advisory check",
            force=True,
            dry_run=True,
            expected_deps_epoch=epoch + 1,
        )
        assert ok is False
        assert reason is not None and reason.startswith("stale_dependency_check")


def test_forced_promote_rejects_a_blocker_that_appears_inside_the_window(kanban_home):
    """``force`` approves the blockers the caller saw — not a new one.

    Parent A is done (nothing to approve) and is promoted over. Inside the
    window A goes back to ``running``; that blocker was never approved, so the
    promotion must be refused.
    """
    with kb.connect() as conn:
        parent = kb.create_task(conn, title="parent-done")
        kb.complete_task(conn, parent)
        child = kb.create_task(conn, title="child", parents=[parent])
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET status = 'todo' WHERE id = ?", (child,))

        def _hook(c):
            c.execute("UPDATE tasks SET status = 'running' WHERE id = ?", (parent,))

        ok, reason = kb.promote_task(
            conn, child,
            actor="test", reason="forced promote", force=True,
            before_commit=_hook,
        )
        assert ok is False
        assert reason is not None and reason.startswith("stale_dependency_check")
        assert kb.get_task(conn, child).status == "todo"


def test_forced_promote_allows_the_blockers_the_caller_saw(kanban_home):
    """The ordinary ``force`` contract survives: an already-known unsatisfied
    parent is overridden, not re-reported as a stale check."""
    with kb.connect() as conn:
        blocking = kb.create_task(conn, title="blocking")
        child = kb.create_task(conn, title="child", parents=[blocking])
        assert kb.get_task(conn, child).status == "todo"
        ok, reason = kb.promote_task(
            conn, child, actor="test", reason="operator override", force=True,
        )
        assert ok is True, reason
        assert kb.get_task(conn, child).status == "ready"



def test_migration_seeds_the_epoch_from_the_existing_edge_set(kanban_home):
    """A legacy board starts with epochs that describe its existing edges.

    Simulated by dropping the epoch triggers and the column (which is exactly
    what a pre-fix board looks like), then re-initialising.
    """
    with kb.connect() as conn:
        a = kb.create_task(conn, title="a")
        b = kb.create_task(conn, title="b")
        child = kb.create_task(conn, title="child", parents=[a, b])
        for trig in (
            "task_links_epoch_insert",
            "task_links_epoch_delete",
            "task_links_epoch_update",
            "tasks_delete_cascade_links",
        ):
            conn.execute(f"DROP TRIGGER IF EXISTS {trig}")
        conn.execute("ALTER TABLE tasks DROP COLUMN deps_epoch")
        conn.commit()

    kb.init_db()

    with kb.connect() as conn:
        assert kb.dependency_epoch(conn, child) == 2, (
            "the migration must seed deps_epoch from the existing edge set"
        )
        with kb.write_txn(conn):
            conn.execute(
                "DELETE FROM task_links WHERE parent_id = ? AND child_id = ?",
                (a, child),
            )
        assert kb.dependency_epoch(conn, child) == 3


# ---------------------------------------------------------------------------
# Orphan edges, cascades and rejection codes
# ---------------------------------------------------------------------------

def test_orphan_edge_can_be_cleaned_up_without_force(kanban_home):
    """An edge whose parent row is gone is not a live gate.

    The parent can never become terminal because it no longer exists, so
    demanding ``force`` would make cleanup impossible without an override.
    """
    with kb.connect() as conn:
        parent = kb.create_task(conn, title="parent-that-gets-deleted")
        child = kb.create_task(conn, title="child", parents=[parent])
        with kb.write_txn(conn):
            conn.execute("DELETE FROM tasks WHERE id = ?", (parent,))
        # The cascade trigger removes the edge with the parent; recreate the
        # orphan shape directly to prove unlink tolerates it.
        with kb.write_txn(conn):
            conn.execute(
                "INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)",
                (parent, child),
            )
        assert kb.unlink_tasks(
            conn, parent, child, reason="cleanup orphaned edge", actor="faber",
        ) is True
        payload = _events(conn, child, "unlinked")[-1].payload or {}
        assert payload["parent_missing"] is True
        assert payload["force"] is False


def test_deleting_a_task_cascades_its_links_and_bumps_the_child_epoch(kanban_home):
    """A direct ``DELETE FROM tasks`` must not leave an edge that silently
    stops gating the child."""
    with kb.connect() as conn:
        parent = kb.create_task(conn, title="parent")
        child = kb.create_task(conn, title="child", parents=[parent])
        epoch = kb.dependency_epoch(conn, child)
        with kb.write_txn(conn):
            conn.execute("DELETE FROM tasks WHERE id = ?", (parent,))
        assert kb.parent_ids(conn, child) == []
        assert kb.dependency_epoch(conn, child) == epoch + 1


def test_claim_on_missing_task_reports_the_code(kanban_home):
    with kb.connect() as conn:
        info: dict = {}
        assert kb.claim_task(conn, "t_does_not_exist", reject_info=info) is None
        assert info.get("code") == "no_such_task"


def test_claim_reports_task_status_change_as_not_ready(kanban_home):
    """A status flip inside the window is refused, and named for what it is —
    ``stale_dependency_check`` is reserved for the dependency state moving."""
    with kb.connect() as conn:
        parent, child = _ready_child(conn)
        info: dict = {}

        def _hook(c):
            c.execute("UPDATE tasks SET status = 'blocked' WHERE id = ?", (child,))

        assert kb.claim_task(
            conn, child, claimer="worker:test",
            reject_info=info, before_commit=_hook,
        ) is None
        assert info["code"] == "not_ready"
        assert info["status"] == "blocked"


# ---------------------------------------------------------------------------
# Race 3: two ticks that both see the card as ready → one claim
# ---------------------------------------------------------------------------
def test_two_simultaneous_claims_produce_exactly_one_run(kanban_home):
    with kb.connect() as conn:
        parent, child = _ready_child(conn)

    results: list = []
    barrier = threading.Barrier(2)

    def _claim(claimer: str) -> None:
        with kb.connect() as c:
            barrier.wait(timeout=10)
            info: dict = {}
            task = kb.claim_task(
                c, child, claimer=claimer, reject_info=info, ttl_seconds=60
            )
            results.append((claimer, task, info))

    threads = [
        threading.Thread(target=_claim, args=(f"tick-{i}",)) for i in range(2)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
        assert not t.is_alive()

    winners = [r for r in results if r[1] is not None]
    losers = [r for r in results if r[1] is None]
    assert len(winners) == 1, f"exactly one claim may win, got {results}"
    assert len(losers) == 1

    with kb.connect() as conn:
        assert len(_events(conn, child, "claimed")) == 1
        runs = conn.execute(
            "SELECT COUNT(*) FROM task_runs WHERE task_id = ?", (child,)
        ).fetchone()[0]
        assert runs == 1
        assert kb.get_task(conn, child).status == "running"


# ---------------------------------------------------------------------------
# recompute_ready keeps its contract, now epoch-guarded
# ---------------------------------------------------------------------------


def test_recompute_promotes_after_forced_unlink_and_records_epoch(kanban_home):
    """Removing the last blocking edge still promotes the child immediately
    (#22459) — the epoch guard must not turn that into a silent no-op."""
    with kb.connect() as conn:
        done_parent = kb.create_task(conn, title="done-parent")
        kb.complete_task(conn, done_parent)
        blocking = kb.create_task(conn, title="blocking-parent")
        child = kb.create_task(conn, title="child", parents=[done_parent, blocking])
        assert kb.get_task(conn, child).status == "todo"

        kb.unlink_tasks(
            conn, blocking, child,
            reason="blocking parent re-scoped",
            force=True,
        )
        assert kb.get_task(conn, child).status == "ready"
        payload = _events(conn, child, "promoted")[-1].payload or {}
        assert payload["deps_epoch"] == kb.dependency_epoch(conn, child)
