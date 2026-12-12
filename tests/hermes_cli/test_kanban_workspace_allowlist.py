"""``resolve_workspace`` must refuse workspace paths outside configured roots.

Threat model (trust-handoff audit E4, card t_ed836478): a *card creator* is an
agent. Before this gate, ``workspace_kind=dir``/``worktree`` accepted **any**
absolute ``workspace_path`` — only *relative* paths were refused. For
``worktree`` that is not just a misplaced directory: ``_ensure_git_worktree``
runs ``git -C <repo> worktree add ...`` as a subprocess **in the dispatcher
process**, outside the sandbox, which fires ``reference-transaction`` and
``post-checkout`` hooks in whatever repo the path names. An agent that can
create a card could therefore choose which repo's hooks execute in the host
process.

The gate: an explicit ``workspace_path`` for ``dir``/``worktree`` must live
under one of the *operator-configured* roots —

- every existing board's ``default_workdir`` (the natural anchor: it is the
  persistent project checkout the board is bound to, and ``hermes projects
  link`` mirrors the project's primary repo there),
- every non-archived project's ``primary_path`` (best effort; a project is a
  first-class configured repo),
- ``HERMES_KANBAN_ALLOWED_WORKSPACE_ROOTS`` (``os.pathsep``-separated escape
  hatch for deployments whose repos no board names yet).

Each anchor also contributes its git toplevel, so ``<repo>/.worktrees/<id>``
and subdirectories of a configured repo stay legal — the repo, not the exact
directory, is the unit of trust for git hooks.

``scratch`` is deliberately NOT gated; see
``test_scratch_explicit_path_is_not_gated__documented_decision``.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    """Isolated HERMES_HOME with an empty kanban DB."""
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git", "-C", str(cwd),
            "-c", "user.name=Test User",
            "-c", "user.email=test@example.com",
            "-c", "commit.gpgsign=false",
            *args,
        ],
        check=True, capture_output=True, text=True,
    ).stdout


def _make_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "init", "-b", "main", str(path)],
        check=True, capture_output=True, text=True,
    )
    (path / "README.md").write_text("base\n", encoding="utf-8")
    _git(path, "add", "README.md")
    _git(path, "commit", "-m", "init")
    return path


def _bind_board_default_workdir(path: Path, board: str | None = None) -> None:
    kb.write_board_metadata(board, default_workdir=str(path))


def _dir_task(conn, path: Path, *, title: str = "dir task") -> kb.Task:
    tid = kb.create_task(
        conn, title=title, workspace_kind="dir", workspace_path=str(path)
    )
    task = kb.get_task(conn, tid)
    assert task is not None
    return task


def _worktree_task(conn, path: Path, *, title: str = "worktree task") -> kb.Task:
    tid = kb.create_task(
        conn, title=title, workspace_kind="worktree", workspace_path=str(path)
    )
    task = kb.get_task(conn, tid)
    assert task is not None
    return task


# ---------------------------------------------------------------------------
# The hole: paths outside every configured root
# ---------------------------------------------------------------------------


def test_dir_workspace_path_outside_allowlist_is_rejected(kanban_home, tmp_path):
    """A ``dir`` path outside the configured roots must be refused, not mkdir'd."""
    allowed = _make_repo(tmp_path / "allowed-repo")
    _bind_board_default_workdir(allowed)
    outside = tmp_path / "outside" / "planted"

    with kb.connect() as conn:
        task = _dir_task(conn, outside)
        with pytest.raises(ValueError) as exc:
            kb.resolve_workspace(task)

    message = str(exc.value)
    assert str(outside) in message
    assert kb.ALLOWED_WORKSPACE_ROOTS_ENV in message, (
        "the refusal must name the escape hatch so an operator can fix it "
        "without reading the source"
    )
    assert not outside.exists(), (
        "the dispatcher must not create directories outside the allowlist"
    )


def test_worktree_workspace_path_outside_allowlist_does_not_run_git(
    kanban_home, tmp_path
):
    """Pointing a worktree card at a foreign repo must not fire its hooks.

    ``_ensure_git_worktree`` shells out to ``git -C <repo> worktree add`` in the
    dispatcher process. The gate must fire *before* that, so the foreign repo
    is left untouched.
    """
    allowed = _make_repo(tmp_path / "allowed-repo")
    _bind_board_default_workdir(allowed)
    foreign = _make_repo(tmp_path / "foreign-repo")
    before = _git(foreign, "worktree", "list", "--porcelain")

    with kb.connect() as conn:
        task = _worktree_task(conn, foreign)
        with pytest.raises(ValueError) as exc:
            kb.resolve_workspace(task)

    assert str(foreign) in str(exc.value)
    assert not (foreign / ".worktrees").exists(), (
        "no linked worktree may be created in a repo outside the allowlist"
    )
    assert _git(foreign, "worktree", "list", "--porcelain") == before, (
        "the foreign repo's worktree list must be unchanged"
    )


def test_unconfigured_board_rejects_with_actionable_error(kanban_home, tmp_path):
    """No anchors + no env -> fail closed, and say exactly what to configure."""
    unconfigured = tmp_path / "somewhere"

    with kb.connect() as conn:
        task = _dir_task(conn, unconfigured)
        with pytest.raises(ValueError) as exc:
            kb.resolve_workspace(task)

    message = str(exc.value)
    assert kb.ALLOWED_WORKSPACE_ROOTS_ENV in message
    assert "default_workdir" in message
    assert not unconfigured.exists()


def test_symlink_escaping_the_allowlist_is_rejected(kanban_home, tmp_path):
    """Containment is checked on the resolved path, not the literal string."""
    allowed = _make_repo(tmp_path / "allowed-repo")
    _bind_board_default_workdir(allowed)
    outside = tmp_path / "outside"
    outside.mkdir()
    (allowed / "escape").symlink_to(outside, target_is_directory=True)

    with kb.connect() as conn:
        task = _dir_task(conn, allowed / "escape" / "nested")
        with pytest.raises(ValueError):
            kb.resolve_workspace(task)

    assert not (outside / "nested").exists()


# ---------------------------------------------------------------------------
# The port must stay usable: configured paths keep working
# ---------------------------------------------------------------------------


def test_dir_path_under_board_default_workdir_still_works(kanban_home, tmp_path):
    repo = _make_repo(tmp_path / "repo")
    _bind_board_default_workdir(repo)
    target = repo / "sub" / "dir"

    with kb.connect() as conn:
        task = _dir_task(conn, target)
        ws = kb.resolve_workspace(task)

    assert ws == target
    assert ws.is_dir()


def test_repo_root_as_dir_path_still_works(kanban_home, tmp_path):
    repo = _make_repo(tmp_path / "repo")
    _bind_board_default_workdir(repo)

    with kb.connect() as conn:
        task = _dir_task(conn, repo)
        ws = kb.resolve_workspace(task)

    assert ws == repo


def test_worktree_anchored_on_board_default_workdir_still_works(
    kanban_home, tmp_path
):
    """The anchor-based path (no explicit workspace_path) must keep working."""
    repo = _make_repo(tmp_path / "repo")
    _bind_board_default_workdir(repo)

    with kb.connect() as conn:
        tid = kb.create_task(conn, title="anchored", workspace_kind="worktree")
        task = kb.get_task(conn, tid)
        ws = kb.resolve_workspace(task)

    assert ws == (repo / ".worktrees" / tid).resolve()
    assert (ws / "README.md").exists()
    assert f"worktree {ws}" in _git(repo, "worktree", "list", "--porcelain")


def test_explicit_worktree_under_configured_repo_still_works(kanban_home, tmp_path):
    """An explicit path inside a configured repo stays legal (existing tests
    and project-linked cards pass ``<repo>/.worktrees/<id>``)."""
    repo = _make_repo(tmp_path / "repo")
    _bind_board_default_workdir(repo)
    target = repo / ".worktrees" / "explicit"

    with kb.connect() as conn:
        task = _worktree_task(conn, target)
        ws = kb.resolve_workspace(task)

    assert ws == target
    assert ws.is_dir()


def test_board_default_workdir_inside_repo_anchors_the_whole_repo(kanban_home, tmp_path):
    """A ``default_workdir`` pointing at a subdirectory anchors its repo root.

    Boards are often bound to a project *folder*; the unit of trust for git
    hooks is the repo, so sibling subdirectories must stay legal.
    """
    repo = _make_repo(tmp_path / "repo")
    _bind_board_default_workdir(repo / "pkg")
    target = repo / "other-subdir"

    with kb.connect() as conn:
        task = _dir_task(conn, target)
        ws = kb.resolve_workspace(task)

    assert ws == target


def test_env_override_adds_a_root(kanban_home, tmp_path, monkeypatch):
    """``HERMES_KANBAN_ALLOWED_WORKSPACE_ROOTS`` is the documented escape hatch."""
    allowed = _make_repo(tmp_path / "allowed-repo")
    _bind_board_default_workdir(allowed)
    extra = _make_repo(tmp_path / "extra-repo")
    monkeypatch.setenv(kb.ALLOWED_WORKSPACE_ROOTS_ENV, str(extra))
    target = extra / "sub"

    with kb.connect() as conn:
        task = _dir_task(conn, target)
        ws = kb.resolve_workspace(task)

    assert ws == target


def test_cross_board_default_workdir_is_allowed(kanban_home, tmp_path):
    """Boards are separate projects on one host; cross-board work stays legal."""
    repo_a = _make_repo(tmp_path / "board-a-repo")
    repo_b = _make_repo(tmp_path / "board-b-repo")
    _bind_board_default_workdir(repo_a, board=None)
    kb.write_board_metadata("energy-flow", default_workdir=str(repo_b))

    with kb.connect() as conn:
        task = _dir_task(conn, repo_b / "work")
        ws = kb.resolve_workspace(task)

    assert ws == repo_b / "work"


def test_archived_board_does_not_widen_the_allowlist(kanban_home, tmp_path):
    """An archived board's stale default_workdir is not a trust anchor."""
    allowed = _make_repo(tmp_path / "allowed-repo")
    _bind_board_default_workdir(allowed)
    stale = _make_repo(tmp_path / "stale-repo")
    kb.write_board_metadata("retired", default_workdir=str(stale), archived=True)

    with kb.connect() as conn:
        task = _dir_task(conn, stale / "work")
        with pytest.raises(ValueError):
            kb.resolve_workspace(task)


def test_anchor_that_does_not_exist_yet_still_anchors_its_repo(kanban_home, tmp_path):
    """A configured folder that is not created yet must not shrink the allowlist.

    ``default_workdir`` routinely names a path before it exists (repo not
    cloned yet, folder added early). Probing the nearest existing ancestor keeps
    the repo anchored; without it the gate would silently accept nothing but the
    literally-configured path.
    """
    repo = _make_repo(tmp_path / "repo")
    _bind_board_default_workdir(repo / "not-cloned-yet")
    target = repo / "sibling"

    with kb.connect() as conn:
        task = _dir_task(conn, target)
        ws = kb.resolve_workspace(task)

    assert ws == target


def test_workspace_anchor_roots_reports_the_configured_roots(kanban_home, tmp_path):
    """Operators (and the dashboard) can introspect what the gate accepts."""
    repo = _make_repo(tmp_path / "repo")
    _bind_board_default_workdir(repo / "sub")

    roots = kb.workspace_anchor_roots()

    assert repo.resolve() in roots, (
        "the git toplevel must be reported, not only the configured subdir"
    )


# ---------------------------------------------------------------------------
# Documented non-change: scratch
# ---------------------------------------------------------------------------


def test_scratch_explicit_path_is_not_gated__documented_decision(
    kanban_home, tmp_path
):
    """``scratch`` with an explicit path keeps today's behaviour, on purpose.

    Card t_ed836478 asks whether ``scratch`` should pass the same port. It
    should not, and this test pins that decision:

    - the finding is the *host subprocess* — ``git worktree add`` firing hooks
      in the dispatcher process. ``scratch`` never shells out; it only
      ``mkdir -p``s and can therefore not execute anything;
    - the destructive half (``rmtree`` on completion) is already contained by
      ``_is_managed_scratch_path``, so scratch cannot delete a source tree;
    - gating it would refuse legacy scratch tasks pointed at a reusable
      directory for no reduction in the hook surface.

    Changing this behaviour requires changing this test and stating why.
    """
    allowed = _make_repo(tmp_path / "allowed-repo")
    _bind_board_default_workdir(allowed)
    legacy = tmp_path / "legacy-scratch"

    with kb.connect() as conn:
        tid = kb.create_task(
            conn, title="legacy scratch", workspace_kind="scratch",
            workspace_path=str(legacy),
        )
        task = kb.get_task(conn, tid)
        ws = kb.resolve_workspace(task)

    assert ws == legacy
    assert ws.is_dir()


def test_gate_does_not_touch_the_git_repo_it_refuses(kanban_home, tmp_path):
    """Refusal must be side-effect free: no branch, no lock, no dir."""
    allowed = _make_repo(tmp_path / "allowed-repo")
    _bind_board_default_workdir(allowed)
    foreign = _make_repo(tmp_path / "foreign-repo")
    branches_before = _git(foreign, "branch", "--list")

    with kb.connect() as conn:
        task = _worktree_task(conn, foreign)
        for _ in range(2):
            with pytest.raises(ValueError):
                kb.resolve_workspace(task)

    assert _git(foreign, "branch", "--list") == branches_before
    assert not (foreign / ".worktrees").exists()
