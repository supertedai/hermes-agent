# t_42a251f7 — `specify` skal ikke kunne slette krav fra bodyen

Målt 2026-12-03 på brettet `energy-flow-cosmology`, kort `t_9b4899e6` og deretter
på dette kortet selv under frigivelsen:

```
før:   3 876 tegn, 5 navngitte kravseksjoner, status triage
hermes kanban specify <kort> --author morten
etter: 2 401 tegn, 0 av 5 seksjoner, status ready      (uten diff, uten varsel)
```

Målt på nytt i denne grenen, med den ekte CLI-kommandoen og en stubet aux-LLM
(ingen nettverkskall) — se `cli-for-fiks.txt` / `cli-etter-fiks.txt`:

| kjøring | kravseksjoner bevart | body | status | exit |
|---|---|---|---|---|
| ufikset kode (`056547bd`) | 0 av 3 | 52 tegn | ready | 0 |
| denne grenen | 3 av 3 + spec ved siden av | 293 tegn | ready | 0 |

## Hva fiksen gjør

Tre lag, i den rekkefølgen de fanger feilen:

1. **`hermes_cli/kanban_body_revision.py`** (ny) — `sha256` per navngitt
   kravblokk (markdown-overskrift + teksten under, og preamble når bodyen er
   substansiell), `sha256` for hele bodyen, `compare_bodies()` med unified diff,
   og `append_beside()` som legger en spec under den opprinnelige bodyen i
   stedet for oppå den. Normaliseringen er bevisst konservativ (linjeslutt,
   trailing whitespace, blanke kantlinjer) — en setning lagt til under en bevart
   overskrift gir derfor ny blokk-hash. Markørtelling finnes ikke, med vilje:
   den passerer nøyaktig den feilen eieren skjerpet kravet mot.

2. **`hermes_cli/kanban_db.py`** — ny tabell `task_body_revisions`
   (`seq`, `body`, `sha256`, `blocks` som JSON, `actor`, `reason`,
   `created_at`) med `UNIQUE(task_id, seq)`. Triggere gjør den append-only:
   `UPDATE` avvises alltid; `DELETE` avvises så lenge kortet finnes (hard-sletting
   av et arkivert kort sletter kortraden først, og er den ene bevisste veien
   historikken kan forsvinne). `create_task` lagrer versjon 1, `specify_triage_task`
   lagrer hver nye versjon og bootstrapper den gamle bodyen som
   `preserved_pre_change` når kortet ble laget før tabellen fantes.
   `specify_triage_task(..., confirm_body_replace=False)` **nekter** overgangen
   (ingen skriving, kortet blir stående i `triage`) når en eksisterende
   kravblokk ville blitt endret eller fjernet, og kaster `BodyContentLoss` med
   diffen. `confirm_body_replace=True` er den eksplisitte bekreftelsen.

3. **`hermes_cli/kanban_specify.py` + `hermes_cli/kanban.py`** — specifieren
   komponerer svaret: en substansiell body får specen *ved siden av* seg når
   svaret ville endret en blokk, ellers brukes svaret som det er. CLI-en får
   `--replace-body` (eksplisitt bekreftelse) og skriver diffen til stderr når
   vernet nekter.

## Bevis i denne mappa

| fil | hva den er |
|---|---|
| `repro_specify_body_loss.py` | selvstendig repro (egen blokk-hashing, ingen avhengighet til den nye modulen). Exit 1 = defekt, 0 = nektet/bevart. |
| `fore-fiks.txt` | `repro` kjørt på ufikset kode: 6 av 6 blokker forsvant, status `ready`. |
| `etter-fiks.txt` | `repro` kjørt på denne grenen: nektet, alle 6 hasher identiske, status `triage`, diff skrevet ut. |
| `cli-for-fiks.txt` | ekte `./hermes kanban specify` mot ufikset kode: 0 av 3 seksjoner igjen. |
| `cli-etter-fiks.txt` | samme kommando på denne grenen: 3 av 3 bevart, spec lagt ved siden av. |
| `for-fiks-test.txt` | den nye testfila kjørt mot ufikset kode (med bare hjelpemodulen til stede): **12 av 17 feiler**, bl.a. `Failed: DID NOT RAISE BodyContentLoss`. |

Testfila ligger i `tests/hermes_cli/test_kanban_specify_body_guard.py` (20 tester,
etter runde 2 — se under).
Den viktigste er `test_specify_refuses_a_change_under_a_preserved_heading`: samme
fem overskrifter, én setning lagt til under én av dem → blokk-hashen avviker,
overgangen nektes, bodyen er uendret, kortet står i `triage`.

## Testkjøringer (målt, ikke antatt)

Kjørt serielt (`-j 1`, eget `--basetemp`) fra hvert sitt arbeidstre, med
flåtens release-venv (`HERMES_PYTHON=~/.hermes/hermes-agent/venv/bin/python`):

```
denne grenen : 10 filer, 90 tester passerte, 0 feilet
ufikset base :  9 filer, 73 tester passerte, 0 feilet   (samme filer minus den nye)
```

Filer: `test_kanban_specify*.py`, `test_kanban_db.py`, `test_kanban_db_init.py`,
`test_kanban_decompose*.py`, `test_kanban_cli.py`,
`test_kanban_core_functionality.py`, `test_kanban_write_guard.py`.

Merk: med standard parallell kjøring (`-j 16`) og delt `--basetemp` feiler
tilfeldige tester i denne sandkassen (`Directory not empty`, `disk I/O error`) —
det gjelder både før og etter endringen og er en harness-egenskap, ikke koden.
Seriell kjøring er derfor målingen som er rapportert.

## Grenser — det denne grenen IKKE beviser

* **Produksjon er et annet tre.** Flåten kjører `~/.hermes/hermes-agent` på
  `3b42157858` (NousResearch `origin/main`, 2026-11-09). Denne grenen er basert
  på forken sin `main`, `056547bd` (2026-09-08), som er ~48 000 commits bak
  upstream. Samme defekt finnes i produksjonskoden (`kanban_specify.py` +
  `specify_triage_task`), men i den nyere modulstrukturen
  (`kanban_db_connect.py`). **`verifisert i produksjon` er derfor ikke gjort av
  dette kortet**, og kan ikke bli det ved å merge til forkens `main` alene:
  det krever en porterings-PR mot koden som faktisk kjører, og deretter
  menneskeord.
* **Ingen LLM i målingen.** Aux-kallet er stubet i CLI-kjøringen (se over) og
  mocke­t i pytest. Det som er målt er overgangen og innholdet, ikke modellvalg.
* **Kjent kant:** når bodyen er substansiell og modellen gjentar eierens tekst
  i svaret sitt, kan den vedlagte specen duplisere materiale. Ingenting går
  tapt, men det blir støy. `append_beside()` kunne deduplisert; det er bevisst
  ikke gjort, fordi en dedup er en ny måte å miste tekst på.

## Runde 2 — kollisjonssikker blokknøkkel (reviewfunn, 2026-12-03)

Review runde 1 fant en reell, korrigerbar defekt: disambigueringen av gjentatte
overskrifter brukte `<raw> #2` som nøkkel. En body som *også* inneholdt en
bokstavelig `## Krav #2`, ga to distinkte blokker med samme nøkkel, og
`block_hashes()` (et dict) mistet den ene. Målt med eksakt form:

```
OLD = "## Krav\n- eiers krav 1\n\n## Krav\n- eiers krav 2\n\n## Krav #2\n- eiers krav 3"
NEW = "## Krav\n- eiers krav 1\n\n## Krav #2\n- eiers krav 3"   # dropper «eiers krav 2»

før runde 2: compare_bodies(OLD, NEW).loses_content -> False   (skulle vært True)
etter runde 2: -> True, fjernet = "[2] ## Krav"               (nektes med BodyContentLoss)
```

Fiksen: disambigueringen er gjort **out-of-band** — nøkkelen for den n-te
gjentatte overskriften er `[n] <raw>` i stedet for `<raw> #n`. En ATX-overskrift
begynner alltid med `#`, så en nøkkel som begynner med `[` kan aldri kollidere
med en bokstavelig overskrift. To distinkte blokker deler aldri nøkkel.

Tre regresjonstester i `test_kanban_specify_body_guard.py`:
`test_requirement_block_keys_never_collide_with_a_literal_numbered_heading`
(3 distinkte nøkler), `test_compare_bodies_detects_a_dropped_block_under_numbered_headings`
(`loses_content=True`), og `test_specify_refuses_a_dropped_block_even_when_headings_look_numbered`
(`BodyContentLoss`, kortet står i `triage`).

Målt med flåtens release-venv (`~/.hermes/hermes-agent/venv/bin/python`):
`test_kanban_specify_body_guard.py` → **20 passed** (7,0 s).
