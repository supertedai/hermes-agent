#!/usr/bin/env python3
"""Reproduser inntilstand: ``specify`` erstatter bodyen og sletter krav.

Kjør fra et arbeidstre (eller en sjekk ut av koden) med et python som har
prosjektets avhengigheter:

    python3 evidens/t_42a251f7/repro_specify_body_loss.py

Skriptet er selvstendig (egen blokk-hashing) med vilje: det skal kunne kjøres
både på kodebasen FØR fiksen (hvor ``kanban_body_revision`` ikke finnes) og
etter, og gi et sammenlignbart tall begge steder.

Skriver én linje per navngitt kravblokk med sha256 FØR og ETTER overgangen, og
avslutter:

    1  = defekten er til stede (blokker forsvant/endret, overgangen ble likevel
         gjennomført) — forventet på en ufikset kodebase
    0  = overgangen nektet å endre en bevart blokk (fikset oppførsel)

Ingen LLM kalles: ``LLM_BODY`` under er nøyaktig formen specifieren produserer
(fire seksjoner, uten eierens fem), altså det som ble målt 2026-12-03.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

ORIGINAL = """# CI-klassifisering PR #33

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

# Det specifieren faktisk skrev tilbake: eierens fem seksjoner er borte.
LLM_BODY = """**Goal**
Klassifiser CI-kjoeringen.

**Approach**
- Les loggen
- Klassifiser

**Acceptance criteria**
- [ ] Alt er klassifisert
"""

_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*$")


def _normalize(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.split("\n")).strip()


def block_hashes(body: str) -> dict[str, str]:
    """Én sha256 per navngitt kravblokk (markdown-overskrift + innholdet under)."""
    blocks: dict[str, str] = {}
    key, chunk, seen = "(preamble)", [], {}

    def flush() -> None:
        text = _normalize("\n".join(chunk))
        if text:
            blocks[key] = hashlib.sha256(text.encode("utf-8")).hexdigest()

    for line in (body or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if _HEADING_RE.match(line):
            flush()
            raw = line.rstrip()
            seen[raw] = seen.get(raw, 0) + 1
            key = raw if seen[raw] == 1 else f"{raw} #{seen[raw]}"
            chunk = [line]
        else:
            chunk.append(line)
    flush()
    return blocks


def main() -> int:
    # Denne prosessen kjører som kanban-worker, altså med
    # HERMES_DELEGATED_CHILD_CONTEXT satt. Skriptet er ikke et delegate_task-barn;
    # conftest fjerner samme markør for testene.
    os.environ.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)

    from hermes_cli import kanban_db as kb

    tmp = tempfile.mkdtemp(prefix="repro-specify-")
    os.environ["HERMES_HOME"] = tmp
    os.environ.pop("HERMES_KANBAN_DB", None)
    os.environ.pop("HERMES_KANBAN_BOARD", None)
    os.environ.pop("HERMES_KANBAN_HOME", None)

    conn = kb.connect(Path(tmp) / "kanban.db")
    tid = kb.create_task(conn, title="CI-klassifisering", body=ORIGINAL, triage=True)
    before = block_hashes(ORIGINAL)

    refused = False
    refused_blocks = 0
    try:
        kb.specify_triage_task(conn, tid, title="Klassifiser CI", body=LLM_BODY, author="repro")
    except Exception as exc:  # fikset kodebase: BodyContentLoss
        refused = True
        diff = getattr(exc, "diff", None)
        if diff is not None:
            refused_blocks = len(diff.changed) + len(diff.removed)
            render = getattr(diff, "render", None)
            print(f"NEKTET: {type(exc).__name__}: {exc}")
            print(render() if callable(render) else diff)
        else:
            print(f"NEKTET: {type(exc).__name__}: {exc}")

    task = kb.get_task(conn, tid)
    assert task is not None, "task vanished during the transition"
    after = block_hashes(task.body or "")

    print(f"status: {task.status}")
    print(f"body foer: {len(ORIGINAL)} tegn / {len(before)} blokker")
    print(f"body etter: {len(task.body or '')} tegn / {len(after)} blokker")
    for key, sha in before.items():
        now = after.get(key)
        verdict = "BEVART" if now == sha else ("ENDRET" if now else "FORSVANT")
        print(f"  {verdict:8s} {key}  {sha[:16]} -> {(now or '-')[:16]}")

    lost = [k for k, v in before.items() if after.get(k) != v]
    if refused:
        print(f"OK: overgangen nektet aa endre {refused_blocks} blokk(er); "
              f"bodyen er uendret og kortet staar fortsatt i triage")
        return 0
    if lost:
        print(f"DEFEKT: {len(lost)} av {len(before)} kravblokker forsvant/endret, "
              f"overgangen gikk gjennom (status={task.status})")
        return 1
    print("OK: alle kravblokker bevart")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
