# t_35246ebb — evidens for unlink-fiksen

Alt er produsert i dette arbeidstreet (`wt/t_35246ebb`, basert på
`origin/main` = `056547bd98`). Arbeidstreet er identitetsprobet med
`git rev-parse --show-toplevel`.

| Fil | Hva den viser | Reproduseres med |
|---|---|---|
| `01-prefiks-31-av-32-feiler.txt` | De to nye testmodulene kjørt mot **uendret** kjerne: 31 av 32 testtilfeller feiler | `git worktree add --detach <tmp> 056547bd98`; kopier de to testmodulene inn; `pytest <begge> -q` |
| `02-etter-fiks-32-av-32-passerer.txt` | Samme moduler mot denne grenen: 32 av 32 passerer | `pytest tests/hermes_cli/test_kanban_unlink_guarded.py tests/plugins/test_kanban_unlink_parity.py -q` |
| `03-kanban-suite-for-og-etter.txt` | Hele kanban-suiten før/etter: samme 22 forhåndseksisterende miljøfeil i begge trær, **null** nye | `pytest tests/hermes_cli/test_kanban_*.py tests/plugins/test_kanban_*.py -q` |
| `05-panel-luna-svar.json` | Panelets svar (gpt-5.6-luna, `model_verified: true`, rute `openai`), BLOCK 0,97 — jf. tabellen under |
| `06-panel-deepseek-eskalering.json` | Eskaleringens svar (deepseek-v4-pro, `model_verified: true`, rute `deepseek`), BLOCK 0,85 |
| `04-live-brett-migrering.txt` | Migreringen kjørt mot en **kopi** av det levende brettet (2327 kort / 346 kanter / 25 080 hendelser): trigger-settet kompletteres (insert/delete/update + kaskade), ingen radtap, epoken 0→1→2 på en ekte kant | `env -u HERMES_DELEGATED_CHILD_CONTEXT python evidens/t_35246ebb/maal_live_brett_migrering.py` (skriptet ligger ved) |

Én test passerer på uendret kjerne med vilje:
`test_forced_promote_allows_the_blockers_the_caller_saw`. Den er en
**regresjonsvakt** for den eksisterende `force`-kontrakten (en kjent blokkert
forelder skal kunne overstyres), ikke en påstand om at noe var ødelagt.
Race 3-testen (`test_two_simultaneous_claims_produce_exactly_one_run`) feiler
på uendret kjerne bare fordi den bruker de nye nøkkelargumentene; selve
invarianten — én claim, én run — holdt allerede, og testen er en
regresjonsvakt.

De 22 forhåndseksisterende feilene er miljøbetingede (profilregister og
`HERMES_HOME`-skrivevakt i denne sandkassen) og rammer identisk på
`origin/main` uten denne grenen. De er ikke dempet, flyttet eller merket
`xfail`. Sammenligningen er et sett-diff av test-id-er, ikke påstand om
byte-identisk utskrift.

## Kontrakten som testes

1. `unlinked`-hendelsen bærer `actor`, `reason`, `force`, `parent_status`,
   `parent_missing` og `deps_epoch_before/_after`. Det er nok til at
   leveransepakken kan føre avvikslinjen fra hendelsesstrømmen alene.
2. Unlink uten `reason` avvises (`reason_required`) — CLI (exit 2),
   dashboard-HTTP (400) og kjernen (exception med `.code`) gir samme kode og
   samme JSON-nøkkelsett (`ok`/`code`/`message`).
3. Unlink av ikke-terminal forelder uten `force` avvises (`force_required`);
   med `force` + grunn tillates den og spores. En kant hvis forelderrad er
   borte er en orphan, ikke en levende gate: den ryddes med grunn, uten force.
4. `deps_epoch` er monoton per barn og økes av **triggere** på `task_links`
   (INSERT, DELETE og UPDATE) og av kaskaden ved sletting av en task. Derfor
   teller også direkte SQL, MCP-verktøy og framtidige kallere. Migreringen
   seeder epoken fra det eksisterende kantsettet, én gang.
5. `claim_task` og `promote_task` validerer foreldre + epoke i **samme**
   `BEGIN IMMEDIATE` som skrivingen, og skrivingen er betinget av den
   validerte epoken (`AND deps_epoch = ?`). Endres grafen eller en
   forelderstatus i vinduet, avvises handlingen med `stale_dependency_check`
   (egen kode, eget event). En ren statusflipp på kortet gir `not_ready`, en
   konkurrerende lås `claimed_by_other`, en utløpt lås `stale_claim_lock` —
   samme avvisning, ærligere diagnose.
6. `dispatch_once` fester epoken den listet kortet med og sender den inn i
   claimet: flytter grafen seg mellom liste og claim, hoppes kortet over.

## Tolkning av race-kriteriene (revieweren må lese dette)

SQLite serialiserer skrivere. Det finnes derfor ingen rekkefølge der en
unlink skjer «midt i» et claim: enten committer claimet først, eller unlinken.

- **Unlink committer først:** neste tick leser den nye epoken. Kortet kan
  kjøre — men bare fordi en *autorisert, sporet* handling fjernet gaten, og
  avvikslinjen er kompensasjonen. Vedtaket (Q3) sier eksplisitt at unlink
  **ikke** skal endre status automatisk, så kjernen demoterer ikke barnet.
- **Claim committer først:** unlinken lander etterpå som en sporet
  etterregistrering.

Kriteriet «barnet havner ikke i running» er derfor implementert som: *claimet
som validerte mot den gamle kanten avvises med `stale_dependency_check`* —
testet både som hendelsesreplay (`test_incident_replay_edge_removed_between_listing_and_claim`)
og som TOCTOU-vindu (`before_commit`-hook; fem tester). `before_commit` er et
eksplisitt testseam: det kjører inne i transaksjonen, etter validering og før
den epokebetingede skrivingen, og testene muterer grafen med **rå SQL** der —
nettopp for å bevise at vernet ikke avhenger av at alle går gjennom
`unlink_tasks`.

Prisen for det konservative valget: en claim som listes før en *hvilken som
helst* graftrekk (også en ufarlig, terminal unlink) avvises i det ticket og
prøves igjen neste tick. Det er én ticks forsinkelse i et sjeldent tilfelle,
ikke et tap — og det er samme valg som gjør at ingen kan kjøre på en
foreldreløs validering.

## Second opinion (steg 10b-grunnlag)

To panelister så samme prompt (kontrakt C1–C6 + diff + testmodul), uten min
konklusjon:

| Runde | Rute | Modell (verifisert) | Dom | Konfidens |
|---|---|---|---|---|
| panel | `openai` direkte API | `gpt-5.6-luna` (ekko) | BLOCK | 0,97 |
| eskalering (BLOCK) | `deepseek` direkte API | `deepseek-v4-pro` (ekko) | BLOCK | 0,85 |

Bookingen ligger i `/opt/opus-ledger/andremening.jsonl` (begge kall med
`--kort t_35246ebb`). Begge dommene gjelder **head `deccaef938`**.

| # | Funn | Dom | Tag | Hva som ble gjort |
|---|---|---|---|---|
| 1 | `UPDATE task_links` bumpet ikke epoken | akseptert | L0 | `task_links_epoch_update`-trigger + test |
| 2 | `promote(force=True)` slapp gjennom forelder som ble ikke-terminal i vinduet | akseptert | L1 | `force` dekker nå bare blokkere som sås ved validering; nye blokkere i vinduet gir `stale_dependency_check` + test |
| 3 | `dry_run` ignorerte `expected_deps_epoch` | akseptert | L0 | dry-run validerer epoken + test |
| 4 | Orphan-kant (forelderrad borte) krevde `force` | akseptert | L1 | orphan ryddes med grunn, uten force; `parent_missing` føres på hendelsen + test |
| 5 | CLI brukte `detail`, HTTP `message` | akseptert | L0 | begge `ok`/`code`/`message`; paritetstest sammenligner nøkkelsettet |
| 6 | `DELETE FROM tasks` etterlot kant uten epokebump | akseptert | L1 | `tasks_delete_cascade_links`-trigger + test |
| 7 | `reject_info` tom ved ukjent kort | akseptert | L0 | `no_such_task` + test |
| 8 | `stale_dependency_check` brukt for ren statusendring | akseptert | L1 | `not_ready` / `claimed_by_other` / `stale_claim_lock` fordelt + test |
| 9 | Epoken ble ikke initialisert fra grafen | akseptert | L1 | seeding ved migrering + test |
| 10 | Trigger-hull ved delvis skjema | akseptert | L1 | `_ensure_dependency_epoch_triggers` kalles på alle init-veier + test |
| 11 | Nested transaksjon dispatch→claim | avvist | L0 | verifisert: `claim_task` kalles utenfor `write_txn`; dispatcheren holder fillås, ikke SQLite-transaksjon |
| 12 | `expected_deps_epoch` er opt-in | avvist som defekt | L1 | `dispatch_once` passerer den alltid; CLI-`claim` er en menneskehandling uten liste. Dokumentert, ikke skjult |
| 13 | Brutt API for eksisterende kallere | akseptert som tilsiktet | L0 | alle kallere i repoet oppdatert; `grep` over Hetzner/faber-ops/energy-rent finner ingen andre |
| 14 | Migreringsrisiko på 2327 kort | avvist (målt) | L0 | kjørt mot kopi av det levende brettet: additiv kolonne, ingen radtap (`04`) |

**Dommene binder `deccaef938`.** Rettingene etter funn 1–10 kom etterpå og er
ikke panelvurdert; de skal uavhengig reviewes som en delta.

## Out of scope, med vilje

- **Q3-rapporteringen** (`unlinked` som avvikslinje i leveransepakken) eies av
  `t_f7c6d8b0` og rører `hermes-opus/leveranseport.py`. Her er bare
  *datagrunnlaget* levert. Ingenting i denne grenen påstår at Q3 er levert.
- Ingen armering (`t_d225ba29`), ingen endring av publisert PASS-status eller
  menneskegater.

## Bieffekt målt under arbeidet (ikke denne grenens feil)

Kanban-suiten i denne sandkassen skriver til den **env-oppgitte**
`HERMES_KANBAN_DB` når den kjøres som helhet: et decoy-styrt løp viste at
filen opprettes, og et løp uten denne grenens to nye testmoduler lekker like
mye. Det er altså en forhåndseksisterende isolasjonsfeil i suiten (de samme 22
miljøfeilene), ikke i de nye testene — de to nye modulene alene etterlater
decoy-stien urørt (målt).

Konsekvensen her: det levende brettet
`/opt/hermes-tavle/kanban/boards/energy-flow-cosmology/kanban.db` fikk
`deps_epoch` (alle rader 0) og de to første triggerne fra en tidlig versjon av
denne grenen under en suite-kjøring. Målt read-only etterpå: 2327 kort / 346
kanter / 25 080 hendelser — **ingen rad er endret eller tapt**, og gammel kode
ignorerer kolonnen. `04` viser at migreringen kompletterer trigger-settet.
Endringen er additiv og reversibel; den er rapportert på kortet.

## Blast radius og rollback

- **Flate:** `unlink` (CLI, dashboard-HTTP, dashboard-UI-bundle), `claim_task`,
  `promote_task`, `recompute_ready`, `dispatch_once`, skjema
  (+`deps_epoch`, fire triggere).
- **Migrering:** additiv (`ALTER TABLE ... NOT NULL DEFAULT 0`), idempotente
  `CREATE TRIGGER IF NOT EXISTS`, og seeding av epoken kun i migreringen som
  legger til kolonnen.
- **Rollback:** revert commiten. Kolonne og triggere er additive og kan stå
  igjen uten å påvirke eldre kode.
- **Menneskegate:** merge er menneskeord. Den kjørende installasjonen ligger i
  `~/.hermes/hermes-agent` (vendored, nullstilles 04:30), så atferden i
  live-tavla endres først ved landing + deploy — ikke ved at PR-en er åpen.
  `t_d225ba29` må armeres mot den deployerte koden.
