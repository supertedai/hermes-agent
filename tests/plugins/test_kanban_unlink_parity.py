"""CLI ↔ HTTP parity for the audited unlink contract (t_35246ebb).

The decision (t_6eb59285) requires the same answer on both surfaces. Parity
is asserted on the machine-readable *code* (``reason_required``,
``force_required``, ``no_such_link``), not on prose: that is the field a
caller or a script can branch on.

The CLI is driven through ``kanban_command`` (the same entry ``hermes kanban``
and the gateway ``/kanban`` slash use), so the test covers the real argparse
surface including the new ``--reason``/``--force``/``--actor``/``--json``
flags.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import kanban as kc
from hermes_cli import kanban_db as kb


def _load_plugin_router():
    repo_root = Path(__file__).resolve().parents[2]
    plugin_file = repo_root / "plugins" / "kanban" / "dashboard" / "plugin_api.py"
    spec = importlib.util.spec_from_file_location(
        "hermes_dashboard_plugin_kanban_unlink_parity", plugin_file,
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod.router


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


@pytest.fixture
def client(kanban_home):
    app = FastAPI()
    app.include_router(_load_plugin_router(), prefix="/api/plugins/kanban")
    return TestClient(app)


def _cli(argv, capsys):
    """Run ``hermes kanban <argv>`` through the real parser; return (rc, json)."""
    wrap = argparse.ArgumentParser(add_help=False)
    subs = wrap.add_subparsers(dest="_top")
    kc.build_parser(subs)
    args = wrap.parse_args(["kanban", *argv])
    rc = kc.kanban_command(args)
    out, err = capsys.readouterr()
    payload = None
    for line in reversed(out.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                payload = None
            break
    return rc, payload, out + err


def _http_delete(client, parent, child, **params):
    resp = client.delete(
        "/api/plugins/kanban/links",
        params={"parent_id": parent, "child_id": child, **params},
    )
    body = resp.json()
    detail = body.get("detail") if isinstance(body, dict) else None
    code = detail.get("code") if isinstance(detail, dict) else body.get("code")
    return resp.status_code, code, body


def _seed_ready_pair(conn):
    parent = kb.create_task(conn, title="parent-done")
    kb.complete_task(conn, parent)
    child = kb.create_task(conn, title="child", parents=[parent])
    return parent, child


def _seed_running_pair(conn):
    parent = kb.create_task(conn, title="parent-running")
    child = kb.create_task(conn, title="child", parents=[parent])
    return parent, child


# ---------------------------------------------------------------------------
# (a) missing reason — same refusal code on both surfaces
# ---------------------------------------------------------------------------


def test_parity_missing_reason(client, kanban_home, capsys):
    with kb.connect() as conn:
        parent, child = _seed_ready_pair(conn)

    rc, cli_payload, cli_text = _cli(
        ["unlink", parent, child, "--json"], capsys,
    )
    assert rc == 2, cli_text
    assert cli_payload is not None, cli_text
    assert cli_payload["ok"] is False

    status, http_code, http_body = _http_delete(client, parent, child)
    assert status == 400, http_body

    assert cli_payload["code"] == "reason_required"
    assert cli_payload["code"] == http_code
    # Same key set on both surfaces, so one client can consume either.
    assert set(cli_payload) == set(http_body["detail"]), (cli_payload, http_body)

    # Neither surface touched the graph.
    with kb.connect() as conn:
        assert kb.parent_ids(conn, child) == [parent]
        assert not [e for e in kb.list_events(conn, child) if e.kind == "unlinked"]


# ---------------------------------------------------------------------------
# (b) non-terminal parent without force — same refusal code on both surfaces
# ---------------------------------------------------------------------------


def test_parity_non_terminal_parent_without_force(client, kanban_home, capsys):
    with kb.connect() as conn:
        parent, child = _seed_running_pair(conn)

    rc, cli_payload, cli_text = _cli(
        ["unlink", parent, child, "--reason", "trying to skip the gate", "--json"],
        capsys,
    )
    assert rc == 2, cli_text
    assert cli_payload is not None, cli_text

    status, http_code, http_body = _http_delete(
        client, parent, child, reason="trying to skip the gate",
    )
    assert status == 400, http_body

    assert cli_payload["code"] == "force_required"
    assert cli_payload["code"] == http_code

    with kb.connect() as conn:
        assert kb.parent_ids(conn, child) == [parent]


# ---------------------------------------------------------------------------
# (c) force + reason — allowed on both surfaces, audited identically
# ---------------------------------------------------------------------------


def test_parity_force_with_reason_is_allowed_and_audited(client, kanban_home, capsys):
    with kb.connect() as conn:
        parent, child = _seed_running_pair(conn)

    rc, cli_payload, cli_text = _cli(
        [
            "unlink", parent, child,
            "--reason", "parent re-scoped by operator",
            "--actor", "morten",
            "--force", "--json",
        ],
        capsys,
    )
    assert rc == 0, cli_text
    assert cli_payload is not None
    assert cli_payload["ok"] is True
    assert cli_payload["code"] == "unlinked"
    assert cli_payload["force"] is True

    # Re-link, then do the same through HTTP with the same actor/reason.
    with kb.connect() as conn:
        kb.link_tasks(conn, parent, child, actor="morten", reason="parity re-link")
    status, http_code, http_body = _http_delete(
        client, parent, child,
        reason="parent re-scoped by operator",
        actor="morten",
        force=True,
    )
    assert status == 200, http_body
    assert http_body["ok"] is True
    assert http_body["code"] == cli_payload["code"]

    with kb.connect() as conn:
        unlinked = [e for e in kb.list_events(conn, child) if e.kind == "unlinked"]
        assert len(unlinked) == 2
        for ev in unlinked:
            p = ev.payload or {}
            assert p["actor"] == "morten"
            assert p["reason"] == "parent re-scoped by operator"
            assert p["force"] is True
            assert p["parent_status"] == "ready"


# ---------------------------------------------------------------------------
# (d) no such link — same code, distinct transport status
# ---------------------------------------------------------------------------


def test_parity_no_such_link(client, kanban_home, capsys):
    with kb.connect() as conn:
        parent, child = _seed_ready_pair(conn)
        kb.unlink_tasks(conn, parent, child, reason="first removal")

    rc, cli_payload, cli_text = _cli(
        ["unlink", parent, child, "--reason", "again", "--json"], capsys,
    )
    assert rc == 1, cli_text
    assert cli_payload is not None and cli_payload["code"] == "no_such_link"

    status, http_code, http_body = _http_delete(
        client, parent, child, reason="again",
    )
    assert status == 404, http_body
    assert http_code == cli_payload["code"]
