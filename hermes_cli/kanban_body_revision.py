"""Append-only body revisions and requirement-block hashes for the Kanban kernel.

Why this module exists (measured 2026-12-03, board ``energy-flow-cosmology``):
``hermes kanban specify`` promoted a triage task and *replaced* its body with an
LLM-rewritten spec. Five named requirement sections and a measured table
disappeared — no diff, no warning, no way back:

    before  5 587 chars, 5/5 named sections   status triage
    after   2 775 chars, 0/5 named sections   status ready   (title rewritten)

A second measurement on the same defect (the release of the card that reports
it) lost 1 475 of 3 876 chars. A status transition must never change the
content it hands over, so this module gives the kernel the primitives to
enforce that:

* ``block_hashes`` — one sha256 per *named requirement block* (a markdown
  heading plus the text under it, and the preamble before the first heading),
  so "the heading survived but its requirement did not" is detectable. Marker
  counting is deliberately not offered: it passes that exact failure.
* ``body_sha256`` — sha256 of the whole normalised body (the version hash).
* ``compare_bodies`` — preserved / changed / removed / added blocks plus a
  unified diff against the previous version.
* ``append_beside`` — the safe composition ``specify`` uses: the generated
  spec is appended *below* the owner's body instead of replacing it.

Normalisation is deliberately conservative: ``\\r\\n`` → ``\\n``, trailing
whitespace per line dropped, leading/trailing blank lines trimmed. Nothing
else is rewritten, so a sentence added under a preserved heading changes that
block's hash — that is the point.

What counts as guarded content: every *named* block (a markdown heading plus
the text under it), and the preamble too whenever the body is substantive.
A heading-less one-liner guards nothing — turning that into a real spec is
exactly what ``specify`` exists for.
"""

from __future__ import annotations

import difflib
import hashlib
import re
from dataclasses import dataclass
from typing import Optional

# Key for the text before the first markdown heading. A body that only has a
# preamble still has one requirement block, and it is guarded like any other.
PREAMBLE_KEY = "(preamble)"

#: Heading a spec is appended under when the original body must be preserved.
SPEC_HEADING = "## Spesifikasjon (specify)"

_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*$")

#: A body with no headings and at most this many characters is a one-liner
#: idea, not a specification: replacing it is what ``specify`` is for.
_ONELINER_LIMIT = 600


def normalize_text(text: str) -> str:
    """Canonical text for hashing and comparison."""
    if not text:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    return "\n".join(lines).strip()


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class RequirementBlock:
    """One named requirement block: its heading (or ``PREAMBLE_KEY``) and hash."""

    key: str
    text: str
    sha256: str


def requirement_blocks(body: Optional[str]) -> tuple[RequirementBlock, ...]:
    """Split ``body`` into requirement blocks keyed by their heading line.

    A block runs from one ATX heading (``#`` … ``######``) to the next heading
    of any level. Repeated heading text is disambiguated with ``[2]``,
    ``[3]`` … prefixed in document order, so a spec appended below an existing
    body can never shadow the owner's block of the same name.

    The prefix is a bracket, not a `` #N`` suffix, deliberately: an ATX
    heading line always begins with ``#``, so a key that begins with ``[`` can
    never equal a *literal* heading. The old ``" #2"`` suffix collided with a
    body that genuinely contained a ``## Krav #2`` heading — two distinct
    blocks shared one key, and ``block_hashes`` dropped one of them (measured
    2026-12-03, review round 1 of this card). Two distinct blocks must never
    share a key, so the disambiguation is out-of-band, not in-band text.
    """
    text = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return ()

    blocks: list[RequirementBlock] = []
    key = PREAMBLE_KEY
    chunk: list[str] = []
    seen: dict[str, int] = {}

    def flush() -> None:
        normalized = normalize_text("\n".join(chunk))
        if normalized:
            blocks.append(RequirementBlock(key=key, text=normalized, sha256=_sha256(normalized)))

    for line in text.split("\n"):
        if _HEADING_RE.match(line):
            flush()
            raw = line.rstrip()
            seen[raw] = seen.get(raw, 0) + 1
            key = raw if seen[raw] == 1 else f"[{seen[raw]}] {raw}"
            chunk = [line]
        else:
            chunk.append(line)
    flush()
    return tuple(blocks)


def block_hashes(body: Optional[str]) -> dict[str, str]:
    """``{block key: sha256}`` for every named requirement block."""
    return {block.key: block.sha256 for block in requirement_blocks(body)}


def body_sha256(body: Optional[str]) -> str:
    """Version hash of the whole body (normalised)."""
    return _sha256(normalize_text(body or ""))


def is_substantive(body: Optional[str]) -> bool:
    """True when the body carries structure the specifier must not replace.

    Any markdown heading makes a body substantive. A heading-less body is
    substantive only when it is longer than a one-liner idea
    (``_ONELINER_LIMIT``), because replacing *that* is exactly what
    ``specify`` exists to do.
    """
    if not (body or "").strip():
        return False
    blocks = requirement_blocks(body)
    if any(block.key != PREAMBLE_KEY for block in blocks):
        return True
    return len(normalize_text(body or "")) > _ONELINER_LIMIT


@dataclass(frozen=True)
class BodyDiff:
    """What a proposed body would do to the current one."""

    old_sha256: str
    new_sha256: str
    preserved: tuple[str, ...]
    changed: tuple[str, ...]
    removed: tuple[str, ...]
    added: tuple[str, ...]
    diff: str
    #: False when the previous body carried no requirement content worth
    #: guarding (a heading-less one-liner) — the case ``specify`` exists for.
    guarded: bool = True

    @property
    def loses_content(self) -> bool:
        """True when an existing requirement block would be altered or dropped."""
        return self.guarded and bool(self.changed or self.removed)

    def summary(self) -> str:
        """One-line, human-readable verdict for CLI/stderr and event payloads."""
        if not self.loses_content:
            if self.changed or self.removed:
                return "body replaced (no named requirement blocks to preserve)"
            return f"body preserved ({len(self.preserved)} block(s), +{len(self.added)} new)"
        parts = []
        if self.changed:
            parts.append(f"{len(self.changed)} block(s) changed")
        if self.removed:
            parts.append(f"{len(self.removed)} block(s) removed")
        names = ", ".join(self.removed + self.changed)
        return f"{' and '.join(parts)}: {names}"

    def render(self) -> str:
        """Full unified diff against the previous version (may be long)."""
        return self.diff


def _unified(old: Optional[str], new: Optional[str], *, limit: int = 8000) -> str:
    old_lines = normalize_text(old or "").split("\n") if (old or "").strip() else []
    new_lines = normalize_text(new or "").split("\n") if (new or "").strip() else []
    text = "\n".join(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile="body (previous)",
            tofile="body (proposed)",
            lineterm="",
            n=2,
        )
    )
    if len(text) > limit:
        text = text[:limit] + f"\n… ({len(text) - limit} more characters)"
    return text


def compare_bodies(old: Optional[str], new: Optional[str]) -> BodyDiff:
    """Compare two body versions block by block, with a unified diff."""
    old_blocks = {block.key: block for block in requirement_blocks(old)}
    new_blocks = {block.key: block for block in requirement_blocks(new)}

    preserved = tuple(k for k, b in old_blocks.items() if k in new_blocks and new_blocks[k].sha256 == b.sha256)
    changed = tuple(k for k, b in old_blocks.items() if k in new_blocks and new_blocks[k].sha256 != b.sha256)
    removed = tuple(k for k in old_blocks if k not in new_blocks)
    added = tuple(k for k in new_blocks if k not in old_blocks)
    return BodyDiff(
        old_sha256=body_sha256(old),
        new_sha256=body_sha256(new),
        preserved=preserved,
        changed=changed,
        removed=removed,
        added=added,
        diff=_unified(old, new),
        guarded=is_substantive(old),
    )


def append_beside(
    original: Optional[str],
    spec: Optional[str],
    *,
    heading: str = SPEC_HEADING,
    stamp: Optional[str] = None,
) -> str:
    """Return ``original`` with ``spec`` appended below it, nothing replaced.

    Used when the generated spec would otherwise alter or drop a requirement
    block: the owner's text keeps its exact bytes (and therefore its block
    hashes), and the machine's proposal arrives beside it where a human can
    diff the two.

    Idempotent: when that exact spec already sits below that heading, the
    original is returned unchanged. Re-specifying a task therefore cannot grow
    a second copy of the same proposal — ``specify`` called twice on the same
    reply must not produce a second revision (measured 2026-12-03, this card's
    point 1).
    """
    spec_text = (spec or "").strip()
    if not spec_text:
        return original or ""
    header = f"{heading}, {stamp}" if stamp else heading
    base = (original or "").rstrip()
    if not base:
        return f"{header}\n\n{spec_text}"
    if f"{header}\n\n{spec_text}" in base or f"{heading}\n\n{spec_text}" in base:
        return original or ""
    return f"{base}\n\n{header}\n\n{spec_text}"


class BodyContentLoss(Exception):
    """Raised when a transition would alter or drop an existing requirement.

    Carries the :class:`BodyDiff`, so callers can show the diff against the
    previous version instead of asking the user to trust a refusal.
    """

    def __init__(self, diff: BodyDiff):
        self.diff = diff
        super().__init__(diff.summary())


def compose_spec_beside(
    original: Optional[str],
    spec: Optional[str],
    *,
    confirm_replace: bool = False,
    stamp: Optional[str] = None,
) -> tuple[Optional[str], bool]:
    """Return ``(body_to_write, appended)`` for a machine-written spec.

    * a one-liner (no named requirement blocks) is replaced — that is what
      ``specify`` is for;
    * a substantive body keeps the reply verbatim when every existing block
      survives;
    * otherwise the reply is appended beside the original body, unless
      ``confirm_replace`` says the human explicitly asked for a replacement.
    """
    if spec is None:
        return original, False
    if confirm_replace or not is_substantive(original):
        return spec, False
    if compare_bodies(original, spec).loses_content:
        composed = append_beside(original, spec, stamp=stamp)
        if composed == (original or ""):
            # That proposal already sits beside the body: nothing to add, and
            # reporting ``appended`` would claim a write that did not happen.
            return original, False
        return composed, True
    return spec, False


__all__ = [
    "PREAMBLE_KEY",
    "SPEC_HEADING",
    "BodyContentLoss",
    "BodyDiff",
    "RequirementBlock",
    "append_beside",
    "block_hashes",
    "body_sha256",
    "compare_bodies",
    "compose_spec_beside",
    "is_substantive",
    "normalize_text",
    "requirement_blocks",
]
