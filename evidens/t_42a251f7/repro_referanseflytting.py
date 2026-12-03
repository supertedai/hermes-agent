"""Probe: can a stored (sha256, blocks) reference be moved in place?

Sections A-G run against a *copy* of the schema as it stood before this round,
so the hole is visible even after it has been closed. Section H extracts the
`task_body_revisions` DDL and its triggers from ``hermes_cli/kanban_db.py`` at
the current head and repeats the same attempts against the shipped schema —
that is the measurement that matters.

  A. UPDATE of sha256/blocks                     -> ?
  B. INSERT OR REPLACE on UNIQUE(task_id, seq)   -> ?
  C. INSERT OR REPLACE on the id primary key     -> ?
  D. B with recursive_triggers=ON                -> ?
  E. B with the BEFORE INSERT guard              -> ?
  F. C with the BEFORE INSERT guard              -> ?
  G. plain INSERT of a fresh seq (must still work)
  H. the shipped DDL, extracted from kanban_db.py

Run from the repository root:  python3 evidens/t_42a251f7/repro_referanseflytting.py
"""
import os
import pathlib
import sqlite3
import tempfile

DDL = """
CREATE TABLE tasks (id TEXT PRIMARY KEY, body TEXT, status TEXT);
CREATE TABLE task_body_revisions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    TEXT NOT NULL,
    seq        INTEGER NOT NULL,
    body       TEXT NOT NULL,
    sha256     TEXT NOT NULL,
    blocks     TEXT NOT NULL DEFAULT '{}',
    actor      TEXT,
    reason     TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    UNIQUE (task_id, seq)
);
CREATE TRIGGER task_body_revisions_no_update
BEFORE UPDATE ON task_body_revisions
BEGIN
    SELECT RAISE(ABORT, 'task_body_revisions is append-only');
END;
CREATE TRIGGER task_body_revisions_no_delete
BEFORE DELETE ON task_body_revisions
WHEN EXISTS (SELECT 1 FROM tasks WHERE id = OLD.task_id)
BEGIN
    SELECT RAISE(ABORT, 'task_body_revisions is append-only while the task exists');
END;
"""

GUARD = """
CREATE TRIGGER task_body_revisions_no_replace
BEFORE INSERT ON task_body_revisions
WHEN EXISTS (
    SELECT 1 FROM task_body_revisions
     WHERE id = NEW.id OR (task_id = NEW.task_id AND seq = NEW.seq)
)
BEGIN
    SELECT RAISE(ABORT, 'task_body_revisions is append-only (seq/id already taken)');
END;
"""


def fresh():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(path)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(DDL)
    conn.execute("INSERT INTO tasks VALUES ('t1', '## Krav\n- eiers krav', 'todo')")
    conn.execute(
        "INSERT INTO task_body_revisions (task_id, seq, body, sha256, blocks, actor, reason, created_at)"
        " VALUES ('t1', 1, '## Krav\n- eiers krav', 'REAL_HASH', '{\"## Krav\": \"REAL_HASH\"}', 'morten', 'created', 1)"
    )
    conn.commit()
    return conn, path


def attempt(label, sql, params=(), recursive_triggers=None, guard=False):
    conn, path = fresh()
    if guard:
        conn.executescript(GUARD)
    if recursive_triggers is not None:
        conn.execute(f"PRAGMA recursive_triggers={'ON' if recursive_triggers else 'OFF'}")
    try:
        conn.execute(sql, params)
        conn.commit()
        rows = conn.execute(
            "SELECT id, seq, body, sha256 FROM task_body_revisions WHERE task_id='t1' ORDER BY seq"
        ).fetchall()
        print(f"{label}: ALLOWED -> {[dict(r) for r in rows]}")
    except sqlite3.DatabaseError as exc:
        print(f"{label}: REFUSED -> {type(exc).__name__}: {exc}")
    finally:
        conn.close()
        os.unlink(path)


mem = sqlite3.connect(":memory:")
print("recursive_triggers default:", mem.execute("PRAGMA recursive_triggers").fetchone()[0])

attempt(
    "A  UPDATE sha256/blocks",
    "UPDATE task_body_revisions SET body='FORGED', sha256='FORGED_HASH', blocks='{}' WHERE task_id='t1' AND seq=1",
)

attempt(
    "B  INSERT OR REPLACE by UNIQUE(task_id,seq), auto id",
    "INSERT OR REPLACE INTO task_body_revisions (task_id, seq, body, sha256, blocks, actor, reason, created_at)"
    " VALUES ('t1', 1, 'FORGED', 'FORGED_HASH', '{}', 'mallory', 'edited', 2)",
)

attempt(
    "C  INSERT OR REPLACE by explicit id=1",
    "INSERT OR REPLACE INTO task_body_revisions (id, task_id, seq, body, sha256, blocks, actor, reason, created_at)"
    " VALUES (1, 't1', 1, 'FORGED', 'FORGED_HASH', '{}', 'mallory', 'edited', 2)",
)

attempt(
    "D  B with recursive_triggers=ON",
    "INSERT OR REPLACE INTO task_body_revisions (task_id, seq, body, sha256, blocks, actor, reason, created_at)"
    " VALUES ('t1', 1, 'FORGED', 'FORGED_HASH', '{}', 'mallory', 'edited', 2)",
    recursive_triggers=True,
)

attempt(
    "E  B with BEFORE INSERT guard",
    "INSERT OR REPLACE INTO task_body_revisions (task_id, seq, body, sha256, blocks, actor, reason, created_at)"
    " VALUES ('t1', 1, 'FORGED', 'FORGED_HASH', '{}', 'mallory', 'edited', 2)",
    guard=True,
)

attempt(
    "F  C with BEFORE INSERT guard",
    "INSERT OR REPLACE INTO task_body_revisions (id, task_id, seq, body, sha256, blocks, actor, reason, created_at)"
    " VALUES (1, 't1', 1, 'FORGED', 'FORGED_HASH', '{}', 'mallory', 'edited', 2)",
    guard=True,
)

attempt(
    "G  plain INSERT of a fresh seq (must still work)",
    "INSERT INTO task_body_revisions (task_id, seq, body, sha256, blocks, actor, reason, created_at)"
    " VALUES ('t1', 2, '## Krav\n- nytt', 'H2', '{}', 'morten', 'specified_append', 2)",
    guard=True,
)


# ---------------------------------------------------------------------------
# H. The shipped DDL itself: extract task_body_revisions + its triggers from
#    hermes_cli/kanban_db.py and repeat the same attempts against it.
# ---------------------------------------------------------------------------
def shipped_ddl() -> str:
    """The five statements in SCHEMA_SQL that belong to task_body_revisions."""
    src = pathlib.Path("hermes_cli/kanban_db.py").read_text(encoding="utf-8")
    pieces: list[str] = []

    start = src.index("CREATE TABLE IF NOT EXISTS task_body_revisions")
    pieces.append(src[start:src.index(");", start) + 2])

    idx = src.index("CREATE INDEX IF NOT EXISTS idx_body_revisions_task")
    pieces.append(src[idx:src.index(";", idx) + 1])

    for trigger in (
        "task_body_revisions_no_update",
        "task_body_revisions_no_delete",
        "task_body_revisions_no_replace",
    ):
        start = src.index(f"CREATE TRIGGER IF NOT EXISTS {trigger}")
        end = src.index("\nEND;", start) + len("\nEND;")
        pieces.append(src[start:end])
    return "\n".join(pieces)


try:
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(path)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE tasks (id TEXT PRIMARY KEY, body TEXT, status TEXT, assignee TEXT)"
    )
    conn.executescript(shipped_ddl())
    names = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='trigger' "
        "AND tbl_name='task_body_revisions' ORDER BY name"
    )]
    print("H  triggers in shipped DDL:", names)
    conn.execute(
        "INSERT INTO tasks (id, body, status) VALUES ('t1', '## Krav\n- eiers krav', 'todo')"
    )
    conn.execute(
        "INSERT INTO task_body_revisions (task_id, seq, body, sha256, blocks, actor, reason, created_at)"
        " VALUES ('t1', 1, '## Krav\n- eiers krav', 'REAL_HASH', '{}', 'morten', 'created', 1)"
    )
    conn.commit()
    for label, sql in (
        (
            "H1 REPLACE by (task_id, seq)",
            "INSERT OR REPLACE INTO task_body_revisions "
            "(task_id, seq, body, sha256, blocks, actor, reason, created_at) "
            "VALUES ('t1', 1, 'FORGED', 'F', '{}', 'mallory', 'edited', 2)",
        ),
        (
            "H2 REPLACE by id",
            "INSERT OR REPLACE INTO task_body_revisions "
            "(id, task_id, seq, body, sha256, blocks, actor, reason, created_at) "
            "VALUES (1, 't1', 1, 'FORGED', 'F', '{}', 'mallory', 'edited', 2)",
        ),
        (
            "H3 UPDATE hash columns",
            "UPDATE task_body_revisions SET sha256='F', blocks='{}' WHERE task_id='t1'",
        ),
    ):
        try:
            conn.execute(sql)
            conn.commit()
            print(f"{label}: ALLOWED")
        except sqlite3.DatabaseError as exc:
            print(f"{label}: REFUSED -> {exc}")
    row = conn.execute(
        "SELECT seq, body, sha256 FROM task_body_revisions WHERE task_id='t1'"
    ).fetchone()
    print("H4 row after attempts:", dict(row))
    conn.close()
    os.unlink(path)
except Exception as exc:  # pragma: no cover — the probe must not lie silently
    print(f"H  COULD NOT MEASURE shipped DDL: {type(exc).__name__}: {exc}")
