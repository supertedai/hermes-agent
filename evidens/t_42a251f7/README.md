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
| `repro_referanseflytting.py` | selvstendig probe (stdlib): kan en lagret `(sha256, blocks)`-referanse flyttes in place? Seksjon A–G mot skjemaet slik det sto, seksjon H mot den ekte DDL-en lest ut av `kanban_db.py`. |
| `referanse-probe.txt` | proben kjørt: `UPDATE` avvist, `INSERT OR REPLACE` **tillatt** før fiksen (B, C), avvist etter (E, F), og mot ekte DDL (H1–H4). |
| `skriveveier.txt` | hver skrivevei til `task_body_revisions` og til `tasks.body`, med `fil:linje`, og ja/nei-svaret på referansespørsmålet. |
| `gruppe1-gjentatt-specify.txt` | gruppe 1, 3 tester, grønn. |
| `gruppe2-samtidige-revisjoner.txt` | gruppe 2, 2 tester, grønn (ekte barrièr, to tilkoblinger). |
| `gruppe3-delvis-blokk.txt` | gruppe 3, 3 tester, grønn (kortere/lengre/omformulert). |
| `gruppe4-referanseintegritet.txt` | gruppe 4, 9 tester, grønn. |
| `regresjon-99cacb079e.txt` | de 17 testene mot `99cacb079e`: 9 passed / 8 failed, klassifisert per test (egenskapsfeil vs. nytt API vs. pinnet). |
| `ci-rapport.txt` | hele kanban-suiten på begge tre, test-id-nivå: 0 nye regresjoner, 4 eksisterende gjelds-id-er + 1 flaky (identisk på begge). |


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

## Runde 3 — fire kontrollpunkter (eier 2026-12-03)

Fire nye testgrupper i `tests/hermes_cli/test_kanban_body_ref_integrity.py`
(17 tester). Navnene sier hvilken egenskap de beviser.

| # | gruppe | tester | resultat |
|---|---|---|---|
| 1 | `test_repeated_specify_*` | 3 | grønn — 3 kall gir 1 revisjon, identiske blokk-hasher |
| 2 | `test_concurrent_revision_*` | 2 | grønn — ekte barrièr mellom `MAX(seq)` og `INSERT`, to tilkoblinger |
| 3 | `test_partial_block_*` | 3 | grønn — kortere / lengre / omformulert, navngir blokken |
| 4 | `test_reference_*`, `test_audit_*` | 9 | grønn — se svaret under |

### Svaret på hovedpunktet: kan referansen selv flyttes?

**Ja, det kunne den — og det var en ekte omgåelse.** Målt i
`referanse-probe.txt`:

```
A  UPDATE sha256/blocks                    REFUSED
B  INSERT OR REPLACE (task_id, seq)        ALLOWED   ← raden erstattet in place
C  INSERT OR REPLACE (id)                  ALLOWED   ← samme
D  B med recursive_triggers=ON             REFUSED
```

`INSERT OR REPLACE` er DELETE + INSERT, og SQLite fyrer DELETE-triggere for den
implisitte slettingen bare når `PRAGMA recursive_triggers=ON` — som er default
OFF og er en per-tilkobling-innstilling. Den gamle bodyen, hash-en og
blokk-referansen ble altså borte, og den nye hash-en stemte med det nye
innholdet: endringen så intakt ut etterpå. `UPDATE` og `DELETE` var vernet;
denne formen var det ikke.

Tettet med `task_body_revisions_no_replace` (kanban_db.py:1397): en
BEFORE INSERT-vakt som avviser enhver innsetting som kolliderer med en
eksisterende `id` eller `(task_id, seq)`. En legitim append kolliderer aldri;
enhver REPLACE må kollidere med én av dem. Målt mot den ekte DDL-en
(probe H1/H2) og i `test_reference_insert_or_replace_cannot_move_a_stored_reference`
— som feiler på `99cacb079e` med `DID NOT RAISE DatabaseError`.

Resten av svaret, per skrivevei (`skriveveier.txt` har `fil:linje` for alle):

* `confirm_body_replace=True` er **ikke** en nøkkel til å gjøre noe usynlig:
  ny body og ny hash skrives i samme transaksjon, men den gamle raden står
  igjen med egen id, body og hash (test: `..._confirm_body_replace_keeps_the_
  old_reference_as_its_own_revision`).
* `record_body_revision()` var en divergens-vei: den skrev historikk uten å
  skrive `tasks.body`, så referansen kunne peke på en versjon som aldri var
  kortets body. Nå skriver den begge i samme transaksjon og har samme vern
  (`BodyContentLoss`) som overgangen.
* `_record_body_change()` bootstrappet bare når historikken var **tom**. En
  divergert body ble derfor droppet av neste overgang (`[1,2]` i stedet for
  `[1,2,3]`). Nå tas snapshot ved avvik, med `reason="preserved_diverged"`.
* Det som **ikke** kan forhindres: en rå `INSERT` av en ny rad med en
  `sha256` som ikke stemmer med bodyen i samme rad. SQLite har ingen
  sha256-funksjon, så en trigger kan ikke avvise den. Den er gjort synlig med
  `audit_body_revisions()` (kanban_db.py:6123), som regner hver rad på nytt.
  Samme grense gjelder den som kan `DROP TRIGGER`: ingen mekanisme i samme
  database beskytter mot den som eier fila.

### Kjøringer

```
denne grenen : 37 filer, 193 passerte, 4 feilet   (4 feil = eksisterende gjeld)
99cacb079e   : 36 filer, 176 passerte, 4 feilet   (samme 4 test-id-er)
nye regresjoner på test-id-nivå: ingen
nye testfila mot 99cacb079e: 9 passed, 8 failed (5 egenskapsfeil + 3 nytt API)
```

Se `ci-rapport.txt` (test-id-nivå) og `regresjon-99cacb079e.txt` (hvilke av de
17 som feiler på basen, og med hvilken feil).

CI på nytt head (run 47162414224) mot forrige head (run 47157580825): 33 mot 34
feilende test-id-er, **0 nye**. Én jobbfeil var min egen: `ruff check .` felte
`evidens/t_42a251f7/repro_referanseflytting.py` for `read_text()` uten
`encoding=`. Rettet i oppfølgingscommit; `ruff check .` er grønn lokalt.
`infographic-check` og `Windows footguns` feiler på begge heads — eksisterende
gjelds to filer (`hermes_cli/web_server.py:4754`,
`hermes_cli/dashboard_auth/user_store.py:129`).


