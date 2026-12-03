"""Mål migreringen mot en KOPI av det levende brettet (t_35246ebb).

Leser den levende kanban.db read-only, tar en sikkerhetskopi til en
temp-katalog, og åpner kopien med denne grenens kjerne. Skriver ingenting
tilbake til det levende brettet — originalfilen åpnes med ``mode=ro``.

Sjekker:
  1. hvilken tilstand det levende brettet faktisk står i (kolonne, triggere),
  2. at migreringen på kopien kompletterer trigger-settet (insert/delete/
     update + kaskade ved task-sletting) uten tap av rader,
  3. at epoken øker på en ekte kant i kopien — også via direkte SQL,
  4. hvilke historiske ``unlinked``-hendelser brettet bærer (de uten
     actor/reason kan ikke re-attribueres; leveransepakken må føre dem som
     avvik uten attribusjon).

Kjøres::

    python evidens/t_35246ebb/maal_live_brett_migrering.py

Merk: kjernen nekter alle kanban-skrivinger fra ``delegate_task``-barn
(``_assert_not_delegated_child_mutation``). Kjør derfor scriptet utenfor et
slikt kontekstflagg når det skal måles — det skriver bare til kopien::

    env -u HERMES_DELEGATED_CHILD_CONTEXT python evidens/.../maal_live_brett_migrering.py
"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from pathlib import Path

LIVE = Path("/opt/hermes-tavle/kanban/boards/energy-flow-cosmology/kanban.db")
EPOCH_TRIGGERS = {
    "task_links_epoch_insert",
    "task_links_epoch_delete",
    "task_links_epoch_update",
    "tasks_delete_cascade_links",
}


def _state(conn: sqlite3.Connection) -> dict:
    conn.row_factory = sqlite3.Row
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(tasks)")}
    triggers = {
        r["name"]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
    }
    return {
        "deps_epoch": "deps_epoch" in cols,
        "epoch_triggers": sorted(triggers & EPOCH_TRIGGERS),
        "tasks": conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],
        "links": conn.execute("SELECT COUNT(*) FROM task_links").fetchone()[0],
        "events": conn.execute("SELECT COUNT(*) FROM task_events").fetchone()[0],
        "unlinked_events": conn.execute(
            "SELECT COUNT(*) FROM task_events WHERE kind = 'unlinked'"
        ).fetchone()[0],
    }


def main() -> int:
    if not LIVE.exists():
        print(f"mangler levende brett: {LIVE}", file=sys.stderr)
        return 1

    live = sqlite3.connect(f"file:{LIVE}?mode=ro", uri=True)
    live_state = _state(live)
    print(f"levende brett (read-only): {live_state}")

    tmp = Path(tempfile.mkdtemp(prefix="t_35246ebb_live_"))
    copy = tmp / "kanban.db"
    with sqlite3.connect(copy) as dst:
        live.backup(dst)
    live.close()

    # Isoler HERMES_HOME slik at kjernen ikke rører den ekte profilen.
    os.environ["HERMES_HOME"] = str(tmp / ".hermes")
    Path(os.environ["HERMES_HOME"]).mkdir(parents=True, exist_ok=True)

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from hermes_cli import kanban_db as kb

    conn = kb.connect(copy)
    after = _state(conn)
    print(f"kopi etter migrering:     {after}")

    for key in ("tasks", "links", "events", "unlinked_events"):
        assert after[key] == live_state[key], (
            f"migreringen endret {key}: {live_state[key]} -> {after[key]}"
        )
    assert after["deps_epoch"] is True
    missing = EPOCH_TRIGGERS - set(after["epoch_triggers"])
    assert not missing, f"migreringen mangler triggere: {sorted(missing)}"

    historical = conn.execute(
        "SELECT task_id, payload FROM task_events WHERE kind = 'unlinked' ORDER BY id"
    ).fetchall()
    print("historiske unlinked-hendelser (skrevet før fiksen):")
    for ev in historical:
        print(f"  {ev['task_id']}: {ev['payload']}")

    row = conn.execute(
        "SELECT parent_id, child_id FROM task_links "
        "ORDER BY child_id, parent_id LIMIT 1"
    ).fetchone()
    if row is None:
        print("ingen kanter i brettet — hopper over epokeprøve")
    else:
        child = row["child_id"]
        parent = row["parent_id"]
        e0 = kb.dependency_epoch(conn, child)
        parent_status = conn.execute(
            "SELECT status FROM tasks WHERE id = ?", (parent,)
        ).fetchone()["status"]
        removed = kb.unlink_tasks(
            conn, parent, child,
            reason="migrasjonsproeve paa kopi (t_35246ebb)",
            actor="faber",
            force=True,
        )
        e1 = kb.dependency_epoch(conn, child)
        with kb.write_txn(conn):
            conn.execute(
                "INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)",
                (parent, child),
            )
        e2 = kb.dependency_epoch(conn, child)
        print(
            f"kant {parent} -> {child} (forelderstatus {parent_status!r}): "
            f"unlink={removed}, epoke {e0} -> {e1} -> {e2} (direkte SQL-insert)"
        )
        assert removed is True and e0 is not None and e1 == e0 + 1
        assert e2 is not None and e1 is not None and e2 == e1 + 1

    conn.close()
    print("OK: migrering og epoke verifisert paa kopi; originalen er ikke skrevet")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
