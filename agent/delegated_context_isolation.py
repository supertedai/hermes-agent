"""Opt-in launch metadata for cooperating context-injection hooks."""

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

from agent.delegation_context import is_delegated_child_context

_isolation_requested: ContextVar[bool] = ContextVar(
    "hermes_delegated_context_isolation", default=False,
)


@contextmanager
def scoped_context_isolation(requested: bool) -> Iterator[None]:
    """Set, rather than inherit, this child's per-launch choice."""
    token = _isolation_requested.set(requested is True)
    try:
        yield
    finally:
        _isolation_requested.reset(token)


def is_isolated_delegated_child() -> bool:
    return is_delegated_child_context() and _isolation_requested.get()
