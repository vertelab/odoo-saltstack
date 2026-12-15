# Design — Borg-arkivcache på värdssidan

Se `proposal.md` — Why. Detta dokument beskriver hur.

## Context

Dagens kedja (verifierad i koden 2026-12-14):

```
cron.task borg_archive_cache (week, seq 25, timeout 7200)
  → salt_call tull1  cmd.run 'ls /srv/borgbackup/lxd'
  → per LXD-värd:  salt_call tull1  storage.borg_archive_cache <host> 50
        → borg list --json <repo>            (1,2 s)
        → borg info --json <repo>::<arkiv>   (17 s, exklusivt cachelås)   ← kostnaden
        → /var/lib/storage-info/borg-archives.json   (cache A)
  → läses av storage.borg_totals()

storage.info → storage.borg() → borg list + borg info (budget 1 arkiv)
        → /var/lib/storage-info/borg-sizes.json       (cache B)
  → skapar borg_container-rader med method='measured'|'estimated'
```

Två cachar, två läsare, två skrivare — och `remaining` räknas ur ett fält
(`archives_total`) som aldrig skickas.

Mätt i produktion 2026-12-14: `borg_archive_cache` körde 464 520 ms (20 arkiv,
`remaining=0`); `storage_collect` 200–1130 s per körning; `saltstack_storage_measurement`
har 72 379 rader varav 26 identiska `borg_container`-rader (253 461 006 B) per
container och svep.

## Goals / Non-Goals

**Goals:**

- En cache, en skrivare, två läsare.
- Värdjobbet äger all `borg info`-kostnad och är inkrementellt.
- Cachen är sann: gallrad och återstoden redovisad.
- Odoo-tasken blir en snabb läsning (sekunder, inte minuter).

**Non-Goals:**

- Ändra borgs retention eller backuppens schema.
- Mäta om redan mätta arkiv (cachen är auktoritativ tills arkivet försvinner).
- Flytta repona. `tull1` är repositoryts värd; `tull0` är en LXD-värd vars
  repository ligger på tull1.
- Backfill av äldre `estimated`-rader.

## Decisions

### D1 — Värdjobb (script + cron), inte Odoo-task

`borg info repo::arkiv` ska köras på den maskin som har repositoryt lokalt.
En Odoo-task som anropar Salt per värd betalar Salt-API + SSH + bash för varje
arkiv (mätt: 464 s för 20 arkiv) och dör vid Odoos `limit_time_real` = 1200 s.

**Beslut:** ett fristående skript på borgvärden med egen cron-rad:

- `flock` (en instans), atomisk skrivning (`.tmp` + `mv`)
- budget: max N nya arkiv per körning (`--budget`, default 50) OCH max körtid
  (`--max-seconds`, default 1800) — två bromsar, eftersom 17 s/arkiv är en
  tumregel som kan slå fel
- `--lock-wait 60`, och avbryter prydligt om låset inte går att få
- körfönster: start 10:15 (efter fors status 10:00 och publish 10:20), och
  aldrig söndag 12:00–14:00 (prune-fönstret)
- `--dry-run --list`

*Alternativ som övervägdes:*
- **Behålla Odoo-tasken med kortare timeout.** Löser inte att workern dödar
  den och att `last_run` aldrig sätts; och Salt-API:t är fortfarande i vägen.
- **Öka `limit_time_real`.** Global inställning för alla cron-jobb. Nej.
- **Lägga skriptet i `borg/`-staten (host-level).** Väljs bort: cachen hör till
  LXD-backupen (`lxd_backup`), samma artefakt och samma schema.

### D2 — Två filer, en läsare

| Fil | Innehåll | Läsare |
|---|---|---|
| `borg-archives.json` | fullständigt per arkiv: `original/compressed/deduplicated/nfiles/ts/measured_at` | bara ägaren (inkrementell återupptagning) |
| `borg-totals.json` | aggregerat per `(host, kind, subject)`: `archives/original/compressed/deduplicated/latest` + `generated`, `archives_total`, `measured_archives`, `unmapped` | Odoo (`storage.borg_totals`, `storage.borg`) |

Den lilla filen är det enda Odoo behöver. Att läsa den är ett filuppslag
(ingen `borg`-körning), så Odoo kan läsa den per mätning utan kostnad.

**Beslut:** `storage.borg_totals` och `storage.borg` läser `borg-totals.json`
(direkt, lokalt på värden via deras befintliga Salt-anrop). Push till Odoo
(via webhook) väljs bort i denna ändring: det kräver ett nytt endpoint med
Bearer-kontrakt, och pull via `salt_call` är redan en billig väg (ett anrop
per värd, inte per arkiv).

### D3 — En cache: `borg-sizes.json` avvecklas

`storage.borg()` läser i dag `borg-sizes.json`. Den ska i stället läsa
`borg-totals.json` — samma fil som `borg_totals`.

**Beslut:** `borg()`
- letar arkivet i cachen (nyckel `repo::arkivnamn`); finns det → `measured`
  med cachens tal
- annars → fallback `total_csize / antal_subjekt`, markerad `estimated`

och `_borg_archive_stats()` anropas aldrig från `borg()` längre — per-arkiv
mätningen sker bara i värdjobbet. `archive_stats`-parametern behålls i
signaturen (utan effekt) så gamla anrop inte kraschar, och docstringen säger
att den är deprecated. `borg-sizes.json` läses inte längre; gamla värden blir
`estimated` tills nya cachen är varm.

### D4 — Återstoden: `archives_total` måste skickas

Salt-modulen ska returnera `archives_total` (antal arkivnamn i `borg list`
för samtliga repon den läste) utöver `measured_archives`. Odoos formel
`archives_total − measured_archives` blir då sann, och när listan inte kunde
läsas utelämnas fältet (som i dag) i stället för att bli 0.

### D5 — Gallring: cachen är en projection, inte en logg

Varje körning bygger nyckeluppsättningen ur `borg list` (alla repon för
värden). Arkiv i cachen som inte finns i listan tas bort innan `totals`
räknas om. `borg list` som misslyckas (rc≠0 eller tom utdata med rc≠0) ska
lämna den repots arkiv orörda och rapporteras som fel — en misslyckad läsning
är inte "inga arkiv" (samma fälla som `lxd-backup-prune.sh` hade).

### D6 — Namnklassificering

Nuvarande regex kräver `-YYYY-MM-DDTHH:MM:SS`. Arkiv som
`…-containers-adminsystem-FINAL-2026-12-08` faller utanför.

**Beslut:** klassificera på två led — `<värd>-<kategori>-` som prefix, resten
är `subjekt` + valfri tidsstämpel (ISO eller `-FINAL-YYYY-MM-DD`). Tidsstämpeln
plockas ur namnet om den går att hitta; annars sätts `ts` till tomt och
arkivet sorteras på `measured_at` i stället för att hoppas över. Antal namn
som inte kan mappas alls (värd/kategori okänt) räknas i `unmapped` och
redovisas i körningens resultat.

Kategorier som läses: allt under `/srv/borgbackup/lxd/` (inte bara en katalog),
plus de övriga repository-kategorierna om de hör till samma värd (verifieras
mot `borg list` i denna ändring — `kvm` och `buckets` tas med om de ligger i
samma rot; annars kvarstår de som en känd lucka i `unmapped`).

### D7 — Timeout under worker-gränsen

Odoo-tasken blir en läsning. `timeout_seconds` sätts till 300 (var 7200 s,
vilket var 6× Odoos `limit_time_real` = 1200 s och därför en timeout som
aldrig hann slå till).

### D8 — Ingen ny historikrad per oförändrat värde

`_upsert` skapar alltid en ny rad. För `borg_container`/`borg_db` där värdet
är `estimated` och oförändrat sedan senaste raden ska ingen ny rad skapas —
bara `measured_at` uppdateras på den befintliga. (Historik är poängen för
**ändrade** värden; 26 identiska rader per svep är dubbletter.)

## Risks / Trade-offs

- **Cachen är kall efter ändringen** → alla `borg_container`-rader blir
  `estimated` tills värdjobbet har mätt dem (50 arkiv/körning, ~5 arkiv/min).
  Mitigering: värdjobbet körs dagligen, och `measured_archives` visas så man
  ser uppvärmningen.
- **Två filer kan glida isär om skrivningen avbryts** → skriv `borg-archives.json`
  först (atomiskt), räkna om `totals` och skriv `borg-totals.json` sist.
  Läsaren ser därmed aldrig en totals som är nyare än underlaget.
- **`borg list` på en stor repo kostar ~1,2 s** → en körning per värd, inte per
  container. Acceptabelt.
- **Klassificeringen kan bli fel för ett okänt namnformat** → `unmapped`
  räknas och redovisas; inget tyst bortfall.
- **Salt-modulens signatur ändras (nytt returfält)** → additivt; gamla
  anropare ignorerar fältet.

## Migration Plan

1. Salt-modulen (`_modules/storage.py`): `archives_total`, gallring,
   klassificering, `--budget`/`--max-seconds` på `borg_archive_cache`.
2. Värdjobb: skript i `lxd_backup`-staten + cron-rad på borgvärden.
3. Odoo: `borg()` läser `borg-totals.json`; `_cron_borg_archive_cache` läser
   aggregeringen i stället för att bygga cachen; `timeout_seconds` 300;
   D8 i `_upsert`.
4. Rollback: `borg-sizes.json` finns kvar orörd på disk (läses inte längre);
   Odoo-sidan kan återställas med en revert av modulbumpen.

## Open Questions

- Exakt filsökväg i salt-repot för värdjobbet (`lxd_backup/files/` vs
  `borg/files/`) — verifieras mot masterns `/srv/salt` innan implementation.
- Om `kvm`/`buckets`-kategorierna ska ingå i samma cache eller lämnas till
  `kvm-status.sh` (som redan har egna aggregat).
