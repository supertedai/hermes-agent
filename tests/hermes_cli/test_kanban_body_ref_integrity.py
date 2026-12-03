"""PR #34 round 3: the four control points the owner asked to have measured.

Each group proves one property and says which one in its name:

1. ``test_repeated_specify_*``      — repeated ``specify`` is idempotent.
2. ``test_concurrent_revision_*``   — two real connections never share a seq,
                                      and a lost race loses no revision.
3. ``test_partial_block_*``         — one edited sentence inside one requirement
                                      block is detected *per block* and named.
4. ``test_reference_*``             — can the stored sha256/blocks reference
                                      itself be moved?

The regression boundary for all four is ``99cacb079e`` (the head before this
round); ``evidens/t_42a251f7/regresjon-99cacb079e.txt`` records which of these
fail there and with what error.

Group 4 is the one that produced a real finding: with the schema as it stood,
``INSERT OR REPLACE`` replaced an existing revision row in place — the old
body and its hash gone, the new hash recomputed for the new content, so the
change read as intact. REPLACE is DELETE+INSERT and SQLite only fires DELETE
triggers for the implicit delete when ``PRAGMA recursive_triggers`` is ON,
which defaults to OFF and is per-connection. The ``BEFORE INSERT`` guard in
``kanban_db.SCHEMA_SQL`` closes it; ``test_reference_insert_or_replace_*`` is
the measurement.
"""

from __future__ import annotations

import argparse
import json as jsonlib
import sqlite3
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from hermes_cli import kanban as kanban_cli
from hermes_cli import kanban_body_revision as body_rev
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_specify as spec

FIVE_SECTIONS = """# CI-klassifisering PR #33

## Baseline maa vaere sammenlignbar
- samme base-sha
- samme runner-image
- samme cache-tilstand
- samme timeout
- samme miljoevariabler

## Tre mulige utfall
Groenn, roed eller uavklart.

## Klassifisering per check
| check | utfall |
|---|---|
| unit | roed |

## Arbeidsflate (arvet defekt)
Worktreet peker paa feil base.

## Styringsprinsipp
Testomfang, commit og kontrolltype er eierens ord.
"""

# What the specifier writes back: four generated sections, none of the owner's.
LLM_BODY = """**Goal**
Klassifiser CI-kjoeringen.

**Approach**
- Les loggen
- Klassifiser

**Acceptance criteria**
- [ ] Alt er klassifisert
"""

TARGET_BLOCK = "## Klassifisering per check"


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


def _triage_with_body(conn, body=FIVE_SECTIONS, title="CI-klassifisering"):
    return kb.create_task(conn, title=title, body=body, triage=True)


def _fake_aux_response(content: str):
    resp = MagicMock()
    resp.choices = [MagicMock()]
    resp.choices[0].message.content = content
    return resp


def _patch_aux_client(content: str):
    return patch(
        "agent.auxiliary_client.call_llm",
        MagicMock(return_value=_fake_aux_response(content)),
    )


def _run_cli(*argv: str) -> int:
    root = argparse.ArgumentParser()
    subp = root.add_subparsers(dest="cmd")
    kanban_cli.build_parser(subp)
    ns = root.parse_args(["kanban", *argv])
    return kanban_cli.kanban_command(ns)


def _force_status(task_id: str, status: str) -> None:
    """Put a task back in a column. No API does this; the test does it directly."""
    with kb.connect() as conn:
        conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, task_id))
        conn.commit()


def _raw_insert(conn: sqlite3.Connection, task_id: str, seq: int, body: str,
                sha256: str | None = None, reason: str = "race",
                blocks: str | None = None) -> None:
    """Plain INSERT, bypassing the kernel — the shape a forger would use."""
    conn.execute(
        "INSERT INTO task_body_revisions "
        "(task_id, seq, body, sha256, blocks, actor, reason, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
        (
            task_id,
            seq,
            body,
            sha256 if sha256 is not None else body_rev.body_sha256(body),
            blocks if blocks is not None
            else jsonlib.dumps(body_rev.block_hashes(body), sort_keys=True),
            "test",
            reason,
        ),
    )


# ---------------------------------------------------------------------------
# 1. Repeated `specify`
# ---------------------------------------------------------------------------


def test_repeated_specify_three_times_mints_exactly_one_revision(kanban_home, capsys):
    """Three calls in a row: block hashes identical, revision count stable.

    Call 1 is the real transition (one revision: the appended version). Calls
    2 and 3 find the task out of triage and refuse *with a reason*, before the
    auxiliary model is even consulted — no second revision and no block drift.
    """
    with kb.connect() as conn:
        tid = _triage_with_body(conn)
    before = body_rev.block_hashes(FIVE_SECTIONS)
    reply = jsonlib.dumps({"title": "CI", "body": LLM_BODY})

    with _patch_aux_client(reply) as llm:
        rc1 = _run_cli("specify", tid, "--author", "morten")
        with kb.connect() as conn:
            after_first = kb.list_body_revisions(conn, tid)
        rc2 = _run_cli("specify", tid, "--author", "morten")
        rc3 = _run_cli("specify", tid, "--author", "morten")

    assert (rc1, rc2, rc3) == (0, 1, 1)
    assert llm.call_count == 1, "calls 2 and 3 must not re-ask the model"

    with kb.connect() as conn:
        task = kb.get_task(conn, tid)
        revisions = kb.list_body_revisions(conn, tid)

    assert [r.seq for r in revisions] == [r.seq for r in after_first] == [1, 2]
    after = body_rev.block_hashes(task.body)
    for key, sha in before.items():
        assert after.get(key) == sha, f"block {key!r} drifted on a repeated specify"

    err = capsys.readouterr().err
    assert err.count("not in triage") == 2


def test_repeated_specify_after_retriage_writes_no_revision_and_no_second_copy(
    kanban_home,
):
    """A re-triaged task specified with the same reply is a no-op.

    This is the case that is not covered by the status gate. Composition must
    not append the same proposal twice, and the kernel must not mint a
    revision for a body it already has.
    """
    with kb.connect() as conn:
        tid = _triage_with_body(conn)

    reply = jsonlib.dumps({"title": "CI", "body": LLM_BODY})
    fixed_stamp = patch("hermes_cli.kanban_specify.time.strftime", lambda *a: "2026-12-03")
    with _patch_aux_client(reply), fixed_stamp:
        first = spec.specify_task(tid, author="morten")
    assert first.ok is True and first.appended is True

    with kb.connect() as conn:
        body_after_first = kb.get_task(conn, tid).body
        revisions_after_first = kb.list_body_revisions(conn, tid)

    _force_status(tid, "triage")

    with _patch_aux_client(reply), fixed_stamp:
        second = spec.specify_task(tid, author="morten")

    assert second.ok is True
    assert second.appended is False, "the same spec must not be appended twice"

    with kb.connect() as conn:
        task = kb.get_task(conn, tid)
        revisions = kb.list_body_revisions(conn, tid)

    assert task.body == body_after_first
    assert task.body.count(body_rev.SPEC_HEADING) == 1
    assert [r.seq for r in revisions] == [r.seq for r in revisions_after_first]


def test_repeated_specify_with_the_identical_body_is_a_kernel_noop(kanban_home):
    """At the kernel level an unchanged body is 0 revisions — not 1.

    ``specify_triage_task`` is called with the body the task already has; the
    transition still happens, the history does not grow.
    """
    with kb.connect() as conn:
        tid = _triage_with_body(conn)
        body = kb.get_task(conn, tid).body

    _force_status(tid, "triage")

    with kb.connect() as conn:
        ok = kb.specify_triage_task(conn, tid, body=body, author="morten")
        revisions = kb.list_body_revisions(conn, tid)

    assert ok is True
    assert [r.seq for r in revisions] == [1]
    assert revisions[0].sha256 == body_rev.body_sha256(body)


# ---------------------------------------------------------------------------
# 2. Concurrent revisions on two real connections
# ---------------------------------------------------------------------------


def test_concurrent_revision_two_connections_share_one_seq_and_lose_nothing(kanban_home):
    """A real barrier between ``MAX(seq)`` and ``INSERT`` on two connections.

    Both connections read the same seat *before* either writes (the barrier is
    what makes that true, and it is a real one — not a ``before_commit`` hook
    on a single connection). Exactly one row may claim the seat; the loser must
    fail loudly, and the retry must land the body it was carrying. Nothing is
    lost, and no seq appears twice.
    """
    with kb.connect() as conn:
        tid = _triage_with_body(conn, body="## Krav\n- ett\n")
        seat = kb.list_body_revisions(conn, tid)[-1].seq

    db_file = str(kb.kanban_db_path())
    barrier = threading.Barrier(2)
    a_done = threading.Event()
    outcome: dict[str, str] = {}

    def writer(name: str, first: bool) -> None:
        # sqlite3 connections are not shareable across threads: each writer
        # owns its own connection, which is the whole point of the test.
        conn = sqlite3.connect(db_file, timeout=30, isolation_level=None)
        try:
            mine = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM task_body_revisions WHERE task_id = ?",
                (tid,),
            ).fetchone()[0]
            barrier.wait(timeout=20)          # both reads happened
            if not first:
                a_done.wait(timeout=20)       # deterministic: A writes first
            conn.execute("BEGIN IMMEDIATE")
            _raw_insert(conn, tid, mine + 1, "## Krav\n- ett\n", reason=f"race_{name}")
            conn.commit()
            outcome[name] = "inserted"
        except BaseException as exc:          # barrier timeout, lock, UNIQUE
            try:
                conn.execute("ROLLBACK")
            except sqlite3.DatabaseError:
                pass
            outcome[name] = f"refused: {exc}"
        finally:
            if first:
                a_done.set()
            conn.close()

    ta = threading.Thread(target=writer, args=("a", True))
    tb = threading.Thread(target=writer, args=("b", False))
    ta.start(); tb.start()
    ta.join(timeout=30); tb.join(timeout=30)

    assert not ta.is_alive() and not tb.is_alive(), "a writer hung on the barrier"
    assert outcome["a"] == "inserted"
    # The loser must fail loudly. Two mechanisms can produce that: the UNIQUE
    # constraint (the documented backstop) or the append-only INSERT guard that
    # pre-empts it with a clearer message. Either is a refusal; neither is a
    # silent second row at the same seq.
    assert outcome["b"].startswith("refused:"), outcome
    assert ("append-only" in outcome["b"]
            or "UNIQUE constraint failed" in outcome["b"]), outcome

    with kb.connect() as conn:
        dupes = conn.execute(
            "SELECT seq, COUNT(*) FROM task_body_revisions WHERE task_id = ? "
            "GROUP BY seq HAVING COUNT(*) > 1",
            (tid,),
        ).fetchall()
        revisions = kb.list_body_revisions(conn, tid)
    assert dupes == []
    assert [r.seq for r in revisions] == [seat, seat + 1]
    assert revisions[-1].reason == "race_a"

    # The loser retries through the supported API; its body lands, nothing lost.
    with kb.connect() as conn:
        retry_seq = kb.record_body_revision(
            conn, tid, "## Krav\n- ett\n\n## Fra B\n- B\n", actor="b", reason="race_b"
        )
        revisions = kb.list_body_revisions(conn, tid)
    assert retry_seq == seat + 2
    assert [r.seq for r in revisions] == [seat, seat + 1, seat + 2]
    assert any("Fra B" in r.body for r in revisions)


def test_concurrent_revision_two_threads_through_the_api_never_share_a_seq(kanban_home):
    """Ten appends from two threads over separate connections: ten distinct seqs."""
    with kb.connect() as conn:
        tid = kb.create_task(conn, title="race", body="start", triage=True)

    seqs: list[int] = []
    lock = threading.Lock()

    def work(name: str) -> None:
        for i in range(5):
            with kb.connect() as conn:
                seq = kb.record_body_revision(
                    conn, tid, f"v-{name}-{i}", actor=name, reason="threaded"
                )
            with lock:
                seqs.append(seq)

    threads = [threading.Thread(target=work, args=(n,)) for n in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    assert not any(t.is_alive() for t in threads), "an appender hung"
    assert len(seqs) == 10
    assert len(set(seqs)) == 10, f"seq reused: {sorted(seqs)}"

    with kb.connect() as conn:
        revisions = kb.list_body_revisions(conn, tid)
    assert [r.seq for r in revisions] == list(range(1, 12))
    assert len({r.body for r in revisions}) == 11


# ---------------------------------------------------------------------------
# 3. A partial change inside one requirement block
# ---------------------------------------------------------------------------


def _shorter(body: str) -> str:
    return body.replace("| unit | roed |\n", "")


def _longer(body: str) -> str:
    return body.replace("| unit | roed |\n", "| unit | roed |\n| e2e | groenn |\n")


def _reworded(body: str) -> str:
    """Same meaning, different words: content hash, not semantics."""
    return body.replace("| unit | roed |", "| enhetstest | feilet |")


@pytest.mark.parametrize(
    "edit, label",
    [
        (_shorter, "shorter"),
        (_longer, "longer"),
        (_reworded, "reworded_same_meaning"),
    ],
    ids=["shorter", "longer", "reworded_same_meaning"],
)
def test_partial_block_edit_is_detected_per_block_and_named(kanban_home, edit, label):
    """One sentence inside one block: exactly that block is named, nothing else.

    A heading count would pass every one of these three edits; only the
    per-block hash notices. The reworded case is deliberate: a hash is content,
    not meaning, so an identical-meaning rewrite is still a change.
    """
    proposed = edit(FIVE_SECTIONS)
    assert proposed != FIVE_SECTIONS
    assert proposed.count("##") == FIVE_SECTIONS.count("##")

    diff = body_rev.compare_bodies(FIVE_SECTIONS, proposed)
    assert diff.loses_content is True, label
    assert diff.changed == (TARGET_BLOCK,), f"{label}: {diff.changed!r}"
    assert TARGET_BLOCK in diff.summary()
    assert "1 block(s) changed" in diff.summary()
    other = set(body_rev.block_hashes(FIVE_SECTIONS)) - {TARGET_BLOCK}
    assert set(diff.preserved) == other
    assert not diff.removed and not diff.added

    with kb.connect() as conn:
        tid = _triage_with_body(conn)

    with kb.connect() as conn, pytest.raises(body_rev.BodyContentLoss) as excinfo:
        kb.specify_triage_task(conn, tid, body=proposed, author="specifier")
    assert excinfo.value.diff.changed == (TARGET_BLOCK,)

    with kb.connect() as conn:
        task = kb.get_task(conn, tid)
        revisions = kb.list_body_revisions(conn, tid)
    assert task.status == "triage"
    assert task.body == FIVE_SECTIONS
    assert [r.seq for r in revisions] == [1]


# ---------------------------------------------------------------------------
# 4. Reference integrity: can the stored sha256/blocks itself be moved?
# ---------------------------------------------------------------------------


def test_reference_update_of_stored_hash_and_blocks_is_refused(kanban_home):
    """The obvious in-place move: UPDATE the hash columns. Refused, row intact."""
    with kb.connect() as conn:
        tid = _triage_with_body(conn)
    original_hash = body_rev.body_sha256(FIVE_SECTIONS)

    with kb.connect() as conn:
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute(
                "UPDATE task_body_revisions SET sha256 = 'forged', blocks = '{}' "
                "WHERE task_id = ? AND seq = 1",
                (tid,),
            )
        conn.rollback()

    with kb.connect() as conn:
        revision = kb.get_body_revision(conn, tid, 1)
    assert revision.sha256 == original_hash
    assert revision.blocks == body_rev.block_hashes(FIVE_SECTIONS)


def test_reference_insert_or_replace_cannot_move_a_stored_reference(kanban_home):
    """The measured hole: ``INSERT OR REPLACE`` rewrote revision 1 in place.

    REPLACE is DELETE+INSERT; SQLite fires DELETE triggers for that implicit
    delete only with ``recursive_triggers=ON`` (default OFF, per connection).
    So the row was replaced, its body and hash gone, and the new hash matched
    the new content — the change read as intact. Both spellings are tried here:
    keyed by ``(task_id, seq)`` and keyed by the row's ``id``.
    """
    with kb.connect() as conn:
        tid = _triage_with_body(conn)
    forged = "## Krav\n- ingenting av det eieren skrev\n"

    with kb.connect() as conn:
        params = (tid, forged, body_rev.body_sha256(forged))
        for sql in (
            "INSERT OR REPLACE INTO task_body_revisions "
            "(task_id, seq, body, sha256, blocks, actor, reason, created_at) "
            "VALUES (?, 1, ?, ?, '{}', 'mallory', 'edited', 2)",
            "INSERT OR REPLACE INTO task_body_revisions "
            "(id, task_id, seq, body, sha256, blocks, actor, reason, created_at) "
            "VALUES (1, ?, 1, ?, ?, '{}', 'mallory', 'edited', 2)",
        ):
            with pytest.raises(sqlite3.DatabaseError) as excinfo:
                conn.execute(sql, params)
            conn.rollback()
            assert "append-only" in str(excinfo.value)

    with kb.connect() as conn:
        revisions = kb.list_body_revisions(conn, tid)
    assert [r.seq for r in revisions] == [1]
    assert revisions[0].body == FIVE_SECTIONS
    assert revisions[0].sha256 == body_rev.body_sha256(FIVE_SECTIONS)


def test_reference_confirm_body_replace_keeps_the_old_reference_as_its_own_revision(
    kanban_home,
):
    """The confirmed path appends; it never rewrites the reference it replaces.

    New body and new hash are written in one transaction, but the old row keeps
    its id, its body and its hash, and it is still revision 1 afterwards.
    """
    with kb.connect() as conn:
        tid = _triage_with_body(conn)
        before = kb.get_body_revision(conn, tid, 1)

    with kb.connect() as conn:
        ok = kb.specify_triage_task(
            conn, tid, body=LLM_BODY, author="morten", confirm_body_replace=True
        )
    assert ok is True

    with kb.connect() as conn:
        revisions = kb.list_body_revisions(conn, tid)

    assert [r.seq for r in revisions] == [1, 2]
    assert revisions[0].id == before.id
    assert revisions[0].body == FIVE_SECTIONS
    assert revisions[0].sha256 == before.sha256
    assert revisions[0].blocks == before.blocks
    assert revisions[1].sha256 == body_rev.body_sha256(LLM_BODY)
    assert revisions[1].reason == "specified_replace"


def test_reference_record_body_revision_cannot_diverge_live_body_from_history(
    kanban_home,
):
    """A supported body write always lands in both places, in one transaction.

    ``record_body_revision`` used to append a history row without writing
    ``tasks.body``, so the stored reference could point at a version that was
    never the task's body. After it returns, the live body *is* the newest
    revision — and the audit says so.
    """
    with kb.connect() as conn:
        tid = _triage_with_body(conn)

    with kb.connect() as conn:
        seq = kb.record_body_revision(
            conn, tid, FIVE_SECTIONS + "\n## Ekstra\n- lagt til\n", actor="morten"
        )

    with kb.connect() as conn:
        task = kb.get_task(conn, tid)
        revision = kb.get_body_revision(conn, tid, seq)

    assert revision is not None
    assert task.body == revision.body
    assert body_rev.block_hashes(task.body)["## Baseline maa vaere sammenlignbar"] == \
        body_rev.block_hashes(FIVE_SECTIONS)["## Baseline maa vaere sammenlignbar"]


def test_reference_record_body_revision_cannot_bypass_the_guard(kanban_home):
    """The history API is not a side door around ``BodyContentLoss``."""
    with kb.connect() as conn:
        tid = _triage_with_body(conn)

    with kb.connect() as conn, pytest.raises(body_rev.BodyContentLoss):
        kb.record_body_revision(conn, tid, "## Krav\n- kast alt\n", actor="mallory")

    with kb.connect() as conn:
        task = kb.get_task(conn, tid)
        revisions = kb.list_body_revisions(conn, tid)
    assert task.body == FIVE_SECTIONS
    assert [r.seq for r in revisions] == [1]


def test_reference_diverged_live_body_is_snapshotted_by_the_next_transition(
    kanban_home,
):
    """A body that reached the task without a revision is not silently dropped.

    Divergence can only arise from a write outside the kernel (pre-feature
    task, import, raw SQL). Before this round the next transition kept only the
    *new* body, so the diverged version vanished and the trail read as if it had
    never existed. It is now snapshotted as ``preserved_diverged``.
    """
    with kb.connect() as conn:
        tid = _triage_with_body(conn)

    diverged = "## Krav\n- skrevet utenfor kjernen\n"
    with kb.connect() as conn:
        conn.execute("UPDATE tasks SET body = ? WHERE id = ?", (diverged, tid))
        conn.commit()

    _force_status(tid, "triage")
    with kb.connect() as conn:
        ok = kb.specify_triage_task(
            conn, tid, body=LLM_BODY, author="morten", confirm_body_replace=True
        )
    assert ok is True

    with kb.connect() as conn:
        revisions = kb.list_body_revisions(conn, tid)

    assert [r.seq for r in revisions] == [1, 2, 3]
    assert revisions[1].body == diverged
    assert revisions[1].reason == "preserved_diverged"
    assert revisions[2].body == LLM_BODY


# ---------------------------------------------------------------------------
# 4b. Tamper evidence: what the schema cannot prevent, the audit reports
# ---------------------------------------------------------------------------


def test_audit_reports_an_intact_history_after_a_confirmed_replace(kanban_home):
    """A legitimate confirmed replace leaves nothing for the audit to report."""
    with kb.connect() as conn:
        tid = _triage_with_body(conn)

    with kb.connect() as conn:
        kb.specify_triage_task(
            conn, tid, body=LLM_BODY, author="morten", confirm_body_replace=True
        )

    with kb.connect() as conn:
        audit = kb.audit_body_revisions(conn, tid)

    assert audit.intact is True
    assert audit.revisions == 2
    assert audit.seq_gaps == ()
    assert audit.hash_mismatches == ()
    assert audit.block_mismatches == ()
    assert audit.live_body_matches_latest is True


def test_audit_flags_a_live_body_that_differs_from_the_newest_revision(kanban_home):
    """Divergence is its own flag, not a forged hash.

    A pre-feature task starts here honestly, which is why the audit reports it
    instead of refusing to run: the difference between "old board" and "someone
    edited around the kernel" is the operator's call, made on evidence.
    """
    with kb.connect() as conn:
        tid = _triage_with_body(conn)
    with kb.connect() as conn:
        conn.execute("UPDATE tasks SET body = '## Krav\n- utenfor\n' WHERE id = ?", (tid,))
        conn.commit()

    with kb.connect() as conn:
        audit = kb.audit_body_revisions(conn, tid)

    assert audit.intact is False
    assert audit.live_body_matches_latest is False
    assert audit.hash_mismatches == ()
    assert any("live body differs" in p for p in audit.problems)


def test_reference_forged_plain_insert_is_visible_to_the_audit(kanban_home):
    """A forged row cannot be prevented in SQLite — it can be made visible.

    SQLite has no sha256 function, so a ``BEFORE INSERT`` trigger cannot check
    that ``sha256`` matches ``body``. A plain INSERT with a fresh seq is
    therefore accepted; the audit recomputes every hash and reports the row.
    Reported as tamper-evidence, never raised: an auditor must be able to
    inspect a damaged history.
    """
    with kb.connect() as conn:
        tid = _triage_with_body(conn)
        assert kb.audit_body_revisions(conn, tid).intact is True

    with kb.connect() as conn:
        _raw_insert(conn, tid, 2, "## Krav\n- forfalsket\n", sha256="0" * 64,
                    blocks='{"## Krav": "0"}', reason="forged")
        conn.commit()

    with kb.connect() as conn:
        audit = kb.audit_body_revisions(conn, tid)

    assert audit.intact is False
    assert audit.hash_mismatches == (2,)
    assert audit.block_mismatches == (2,)
    assert audit.revisions == 2
