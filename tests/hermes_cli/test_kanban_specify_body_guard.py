"""Body preservation and content-hash guard for ``hermes kanban specify``.

The defect this file pins down (measured 2026-12-03, board
``energy-flow-cosmology``): the triage→todo transition *replaced* the task body
with an LLM rewrite. Five named requirement sections and a measured table
disappeared with no diff, no warning and no way back:

    before  5 587 chars, 5/5 named sections, status triage
    after   2 775 chars, 0/5 named sections, status ready

Marker counting would not have caught the sharper form of the same defect — a
heading that survives while the requirement under it is rewritten — so these
tests assert sha256 per requirement block, not heading presence.
"""

from __future__ import annotations

import argparse
import json as jsonlib
import sqlite3
import time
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


# ---------------------------------------------------------------------------
# The test that failed before the fix: a change *under* a preserved heading
# ---------------------------------------------------------------------------


def test_specify_refuses_a_change_under_a_preserved_heading(kanban_home):
    # Same five headings, one extra sentence inside "## Baseline ..." — a marker
    # count would pass this body; only the block hash notices.
    tampered = FIVE_SECTIONS.replace(
        "- samme timeout",
        "- samme timeout\n- samme nettverk (lagt til av modellen)",
    )
    assert tampered.count("##") == FIVE_SECTIONS.count("##")

    with kb.connect() as conn:
        tid = _triage_with_body(conn)

    with kb.connect() as conn, pytest.raises(body_rev.BodyContentLoss) as excinfo:
        kb.specify_triage_task(conn, tid, body=tampered, author="specifier")

    loss = excinfo.value
    assert "## Baseline maa vaere sammenlignbar" in loss.diff.changed
    assert "## Tre mulige utfall" in loss.diff.preserved
    assert loss.diff.old_sha256 != loss.diff.new_sha256
    assert "samme nettverk" in loss.diff.render()

    with kb.connect() as conn:
        task = kb.get_task(conn, tid)
        revisions = kb.list_body_revisions(conn, tid)
    # Nothing was written: the transition did not happen.
    assert task.status == "triage"
    assert task.body == FIVE_SECTIONS
    assert len(revisions) == 1  # only the version recorded at creation


def test_specify_refusal_keeps_every_block_hash(kanban_home):
    with kb.connect() as conn:
        tid = _triage_with_body(conn)
    before = body_rev.block_hashes(FIVE_SECTIONS)

    with kb.connect() as conn, pytest.raises(body_rev.BodyContentLoss):
        kb.specify_triage_task(conn, tid, body=LLM_BODY, author="specifier")

    with kb.connect() as conn:
        task = kb.get_task(conn, tid)
    assert body_rev.block_hashes(task.body) == before


# ---------------------------------------------------------------------------
# specify_task: the spec is composed beside the owner's body, not on top of it
# ---------------------------------------------------------------------------


def test_specify_task_appends_the_spec_beside_the_original_body(kanban_home):
    with kb.connect() as conn:
        tid = _triage_with_body(conn)
    before = body_rev.block_hashes(FIVE_SECTIONS)

    reply = jsonlib.dumps({"title": "Klassifiser CI-kjoeringene", "body": LLM_BODY})
    patcher = _patch_aux_client(reply)
    with patcher:
        outcome = spec.specify_task(tid, author="specifier")

    assert outcome.ok is True
    assert outcome.appended is True
    assert outcome.new_title == "Klassifiser CI-kjoeringene"

    with kb.connect() as conn:
        task = kb.get_task(conn, tid)
    after = body_rev.block_hashes(task.body)
    # Every requirement block survives with an identical hash...
    for key, sha in before.items():
        assert after.get(key) == sha, f"block {key!r} was not preserved"
    # ...and the generated spec is present below it.
    assert "**Goal**" in task.body
    assert task.body.startswith(FIVE_SECTIONS.rstrip())
    assert body_rev.SPEC_HEADING in task.body
    assert task.status in {"todo", "ready"}


def test_specify_task_keeps_a_preserving_reply_as_is(kanban_home):
    """A reply that already keeps every block is used verbatim — no duplicate."""
    with kb.connect() as conn:
        tid = _triage_with_body(conn)

    preserving = FIVE_SECTIONS + "\n\n## Nye krav\n- klassifiser hver check\n"
    reply = jsonlib.dumps({"title": "CI", "body": preserving})
    with _patch_aux_client(reply):
        outcome = spec.specify_task(tid, author="specifier")

    assert outcome.ok is True
    assert outcome.appended is False
    with kb.connect() as conn:
        task = kb.get_task(conn, tid)
    assert task.body == preserving
    assert task.body.count("## Baseline maa vaere sammenlignbar") == 1


def test_specify_task_still_specifies_a_oneliner(kanban_home):
    """A body with no structure is what specify is for — replacing it is fine."""
    with kb.connect() as conn:
        tid = kb.create_task(conn, title="rough idea", body="gjor noe", triage=True)
    reply = jsonlib.dumps({"title": "Konkret", "body": LLM_BODY})
    with _patch_aux_client(reply):
        outcome = spec.specify_task(tid, author="specifier")
    assert outcome.ok is True
    assert outcome.appended is False
    with kb.connect() as conn:
        task = kb.get_task(conn, tid)
    assert task.body == LLM_BODY
    # The one-liner is still readable back from the revisions table.
    revisions = kb.list_body_revisions(conn, tid)
    assert revisions[0].body == "gjor noe"
    assert revisions[-1].body == LLM_BODY


# ---------------------------------------------------------------------------
# Explicit confirmation is the only way to replace a requirement block
# ---------------------------------------------------------------------------


def test_confirm_body_replace_allows_the_replacement_and_keeps_history(kanban_home):
    with kb.connect() as conn:
        tid = _triage_with_body(conn)

    with kb.connect() as conn:
        ok = kb.specify_triage_task(
            conn, tid, body=LLM_BODY, author="morten", confirm_body_replace=True
        )
    assert ok is True

    with kb.connect() as conn:
        task = kb.get_task(conn, tid)
        revisions = kb.list_body_revisions(conn, tid)
    assert task.body == LLM_BODY
    assert [r.seq for r in revisions] == [1, 2]
    assert revisions[0].body == FIVE_SECTIONS          # old body readable back
    assert revisions[0].sha256 == body_rev.body_sha256(FIVE_SECTIONS)
    assert revisions[1].reason == "specified_replace"
    assert revisions[1].sha256 == body_rev.body_sha256(LLM_BODY)
    assert revisions[1].actor == "morten"

    with kb.connect() as conn:
        events = [e for e in kb.list_events(conn, tid) if e.kind == "specified"]
    assert events and events[-1].payload.get("body_replace_confirmed") is True


def test_cli_requires_the_replace_flag_to_lose_a_block(kanban_home, capsys):
    with kb.connect() as conn:
        tid = _triage_with_body(conn)

    tampered = FIVE_SECTIONS.replace("- samme timeout", "- samme timeout\n- ekstra")
    reply = jsonlib.dumps({"title": "CI", "body": tampered})

    # Without --replace-body: the spec is appended, nothing is lost.
    with _patch_aux_client(reply):
        rc = _run_cli("specify", tid, "--author", "morten")
    assert rc == 0
    with kb.connect() as conn:
        task = kb.get_task(conn, tid)
    assert body_rev.block_hashes(task.body).get("## Baseline maa vaere sammenlignbar") == \
        body_rev.block_hashes(FIVE_SECTIONS)["## Baseline maa vaere sammenlignbar"]

    # Reset to triage for the confirmed path.
    with kb.connect() as conn:
        conn.execute("UPDATE tasks SET status = 'triage' WHERE id = ?", (tid,))
        conn.commit()

    with _patch_aux_client(reply):
        rc = _run_cli("specify", tid, "--author", "morten", "--replace-body")
    assert rc == 0
    with kb.connect() as conn:
        task = kb.get_task(conn, tid)
        revisions = kb.list_body_revisions(conn, tid)
    assert task.body == tampered
    assert any(r.body == FIVE_SECTIONS for r in revisions)


def test_cli_prints_the_diff_when_the_guard_refuses(kanban_home, capsys):
    """A refusal surfaces on stderr *with* the diff against the previous body."""
    with kb.connect() as conn:
        tid = _triage_with_body(conn)

    loss = body_rev.BodyContentLoss(body_rev.compare_bodies(FIVE_SECTIONS, LLM_BODY))

    reply = jsonlib.dumps({"title": "X", "body": LLM_BODY})
    with _patch_aux_client(reply), patch(
        "hermes_cli.kanban_db.specify_triage_task", side_effect=loss
    ):
        rc = _run_cli("specify", tid, "--author", "morten")

    assert rc == 1
    err = capsys.readouterr().err
    assert "body guard" in err
    assert "--- body (previous)" in err
    assert "## Styringsprinsipp" in err
    with kb.connect() as conn:
        assert kb.get_task(conn, tid).status == "triage"


def test_decompose_without_fanout_keeps_the_owner_body_too(kanban_home):
    """`decompose` falls back to specify for one task; it must share the guard."""
    from hermes_cli import kanban_decompose as decomp

    with kb.connect() as conn:
        tid = _triage_with_body(conn)

    reply = jsonlib.dumps({"fanout": False, "title": "CI", "body": LLM_BODY})
    with _patch_aux_client(reply):
        outcome = decomp.decompose_task(tid, author="decomposer")

    assert outcome.ok is True
    with kb.connect() as conn:
        task = kb.get_task(conn, tid)
    for key, sha in body_rev.block_hashes(FIVE_SECTIONS).items():
        assert body_rev.block_hashes(task.body).get(key) == sha
    assert "**Goal**" in task.body


# ---------------------------------------------------------------------------
# Revisions: append-only, hashed, readable back
# ---------------------------------------------------------------------------


def test_every_body_version_is_stored_with_hash_and_actor(kanban_home):
    with kb.connect() as conn:
        tid = kb.create_task(
            conn, title="t", body=FIVE_SECTIONS, triage=True, created_by="morten"
        )
        kb.specify_triage_task(conn, tid, body=LLM_BODY, author="specifier",
                               confirm_body_replace=True)
        kb.record_body_revision(conn, tid, "## Tredje\n- versjon", actor="morten",
                                reason="edited")

    with kb.connect() as conn:
        revisions = kb.list_body_revisions(conn, tid)
        first = kb.get_body_revision(conn, tid, 1)
        missing = kb.get_body_revision(conn, tid, 99)
    assert [r.seq for r in revisions] == [1, 2, 3]
    assert revisions[0].actor == "morten" and revisions[0].reason == "created"
    for revision in revisions:
        assert revision.sha256 == body_rev.body_sha256(revision.body)
        assert revision.blocks == body_rev.block_hashes(revision.body)
        assert revision.created_at > 0
    assert first is not None and first.body == FIVE_SECTIONS
    assert missing is None


def test_init_db_adds_the_revisions_table_to_an_existing_board(kanban_home):
    """Real boards predate this table — the upgrade must add it, not require a reset."""
    with kb.connect() as conn:
        conn.execute("DROP TABLE task_body_revisions")
        conn.commit()
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_body_revisions'"
        ).fetchone() is None
    # init_db always re-runs the schema pass (connect() caches per process).
    kb.init_db()
    with kb.connect() as conn:
        table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_body_revisions'"
        ).fetchone()
        trigger = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='trigger' "
            "AND name='task_body_revisions_no_update'"
        ).fetchone()
    assert table is not None and trigger is not None


def test_legacy_task_without_revision_rows_keeps_its_body_readable(kanban_home):
    """A task created before this feature has no revision row; specify must not lose that body."""
    legacy_id = "t_legacy0001"
    with kb.connect() as conn:
        conn.execute(
            "INSERT INTO tasks (id, title, body, status, created_at, workspace_kind) "
            "VALUES (?, ?, ?, 'triage', ?, 'scratch')",
            (legacy_id, "gammel sak", FIVE_SECTIONS, int(time.time())),
        )
        conn.commit()
        assert kb.list_body_revisions(conn, legacy_id) == []
        ok = kb.specify_triage_task(
            conn, legacy_id, body=LLM_BODY, author="morten", confirm_body_replace=True
        )
    assert ok is True

    with kb.connect() as conn:
        revisions = kb.list_body_revisions(conn, legacy_id)
    assert [r.seq for r in revisions] == [1, 2]
    assert revisions[0].body == FIVE_SECTIONS
    assert revisions[0].reason == "preserved_pre_change"
    assert revisions[1].body == LLM_BODY


def test_revisions_refuse_update_and_refuse_delete_while_the_task_exists(kanban_home):
    with kb.connect() as conn:
        tid = _triage_with_body(conn)

    with kb.connect() as conn:
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute(
                "UPDATE task_body_revisions SET body = 'x' WHERE task_id = ?", (tid,)
            )
        conn.rollback()

    with kb.connect() as conn:
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute(
                "DELETE FROM task_body_revisions WHERE task_id = ?", (tid,)
            )
        conn.rollback()

    # The deliberate hard delete of an ARCHIVED task still takes its history
    # with it — the trigger only guards the task's lifetime.
    with kb.connect() as conn:
        kb.archive_task(conn, tid)
        assert kb.delete_archived_task(conn, tid) is True
    with kb.connect() as conn:
        assert kb.list_body_revisions(conn, tid) == []


# ---------------------------------------------------------------------------
# Block hashing itself — the sharp edge the owner asked for
# ---------------------------------------------------------------------------


def test_block_hashes_see_a_change_under_an_unchanged_heading():
    old = "## Krav\n- ett\n- to\n"
    new = "## Krav\n- ett\n- to\n- tre\n"
    diff = body_rev.compare_bodies(old, new)
    assert diff.changed == ("## Krav",)
    assert diff.loses_content is True
    assert diff.old_sha256 != diff.new_sha256


def test_added_blocks_alone_do_not_count_as_content_loss():
    old = "## Krav\n- ett\n"
    new = "## Krav\n- ett\n\n## Nytt\n- to\n"
    diff = body_rev.compare_bodies(old, new)
    assert diff.preserved == ("## Krav",)
    assert diff.added == ("## Nytt",)
    assert diff.loses_content is False


def test_whitespace_normalisation_does_not_fake_a_change():
    old = "## Krav  \r\n- ett\r\n\r\n"
    new = "## Krav\n- ett\n"
    assert body_rev.body_sha256(old) == body_rev.body_sha256(new)
    assert body_rev.compare_bodies(old, new).loses_content is False


def test_repeated_heading_in_an_appended_spec_cannot_shadow_the_original():
    old = "## Krav\n- ett\n"
    extended = body_rev.append_beside(old, "## Krav\n- nytt krav\n")
    diff = body_rev.compare_bodies(old, extended)
    assert diff.loses_content is False
    assert diff.preserved == ("## Krav",)
    assert "[2] ## Krav" in diff.added


# ---------------------------------------------------------------------------
# Collision safety: a literal ``## Krav #2`` heading must not share a key with
# the disambiguated second ``## Krav`` (review round 1, 2026-12-03)
# ---------------------------------------------------------------------------


def test_requirement_block_keys_never_collide_with_a_literal_numbered_heading():
    # A repeated heading is disambiguated *out-of-band* (``[2] …`` prefix), so
    # the literal ``## Krav #2`` block and the second ``## Krav`` block are two
    # distinct keys. The old ``" #2"`` suffix mapped both to ``## Krav #2`` and
    # ``block_hashes`` silently dropped one of them.
    old = "## Krav\n- eiers krav 1\n\n## Krav\n- eiers krav 2\n\n## Krav #2\n- eiers krav 3"
    keys = [b.key for b in body_rev.requirement_blocks(old)]
    assert keys == ["## Krav", "[2] ## Krav", "## Krav #2"]
    assert len(keys) == len(set(keys)) == 3
    assert len(body_rev.block_hashes(old)) == 3


def test_compare_bodies_detects_a_dropped_block_under_numbered_headings():
    old = "## Krav\n- eiers krav 1\n\n## Krav\n- eiers krav 2\n\n## Krav #2\n- eiers krav 3"
    new = "## Krav\n- eiers krav 1\n\n## Krav #2\n- eiers krav 3"  # drops «eiers krav 2»

    diff = body_rev.compare_bodies(old, new)
    assert diff.loses_content is True
    assert "[2] ## Krav" in diff.removed
    assert "## Krav" in diff.preserved
    assert "## Krav #2" in diff.preserved


def test_specify_refuses_a_dropped_block_even_when_headings_look_numbered(kanban_home):
    old = "## Krav\n- eiers krav 1\n\n## Krav\n- eiers krav 2\n\n## Krav #2\n- eiers krav 3"
    new = "## Krav\n- eiers krav 1\n\n## Krav #2\n- eiers krav 3"

    with kb.connect() as conn:
        tid = _triage_with_body(conn, body=old)

    with kb.connect() as conn, pytest.raises(body_rev.BodyContentLoss) as excinfo:
        kb.specify_triage_task(conn, tid, body=new, author="specifier")

    assert "[2] ## Krav" in excinfo.value.diff.removed

    with kb.connect() as conn:
        task = kb.get_task(conn, tid)
    # Nothing was written: the drop was refused, the body and status are intact.
    assert task.status == "triage"
    assert task.body == old
