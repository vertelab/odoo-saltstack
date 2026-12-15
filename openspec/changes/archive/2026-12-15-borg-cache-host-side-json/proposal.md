# Borg-arkivcache: grovjobbet är redan halvfärdigt — gör det till en värdsside-JSON

**Status:** förslag — fynd verifierade 2026-12-14 (kod + `cron.task.log` 157194 + mätrader)

## Why

`borg_archive_cache` bygger en arkivcache i `/var/lib/storage-info/borg-archives.json`
på borgvärden (tull1). Den fungerar — men **resultatet når aldrig fram till
mätraderna**:

- `_cron_borg_archive_cache()` returnerar `count` = 20 arkiv (2026-12-14),
  men `remaining` = 0 är **osant**: Salt-modulen returnerar aldrig fältet
  `archives_total` som Odoo räknar med, så återstoden döljs för alltid.
- Cachen gallras aldrig. `_rebuild_totals` itererar cache-dicten, inte
  `borg list`, så bortprunade arkiv räknas med för evigt.
- `storage.borg()` (som skapar `borg_container`-raderna) läser en **annan**
  cache: `/var/lib/storage-info/borg-sizes.json`. Resultatet syns i datat:
  26 `borg_container`-rader för samma container har exakt samma tal
  (253 461 006 B) och `method='estimated'` — det är fallbacken
  `total_csize / antal_subjekt`, inte en mätning.
- Regexen i cache-modulen kräver ISO-tidsstämpel; arkiv som `…-FINAL-2026-12-08`
  hoppas tyst över.
- Taskens timeout är 7200 s mot Odoos `limit_time_real` = 1200 s. En körning
  med 50 nya arkiv × 5 värdar dör av workern innan `last_run` sätts — samma
  klass av bugg som `storage_collect` hade innan budget + cursor.

Kvar är en cache som kostar **~7–14 minuter per körning** i Salt-anrop och
`borg info` men som bara `borg_totals` konsumerar. Per-arkivsiffrorna är
fortfarande gissningar.

## What Changes

- Grovjobbet (iterera alla arkiv med `borg info --json`) flyttas ur Odoo-tasken
  till ett **fristående skript med egen cron på borgvärden**, som skriver två
  JSON-filer: en fullständig per-arkiv-cache och en liten aggregerad
  sammanfattning per `(host, kind, subject)`.
- Cachen **gallras** mot `borg list` varje körning (arkiv som inte längre finns
  försvinner ur `totals`).
- Arkivnamnsregexen **klassificerar även arkiv utan ISO-tidsstämpel**
  (t.ex. `-FINAL-`) och skriptet läser alla borgkategorier som hör till LXD,
  inte bara `lxd/`.
- Odoo-tasken ersätts av en **läsning** av den aggregerade filen (via
  `storage.borg_totals` eller push till Odoo). Ingen `borg info` från Odoo.
- `storage.borg()` använder den gemensamma cachen i stället för den egna
  `borg-sizes.json`, så `borg_container`-raderna blir `measured` när arkivet
  är mätt och `estimated` bara som fallback.
- Taskens timeout sätts under Odoos worker-gräns.

## Capabilities

### New Capabilities

- `borg-archive-cache`: arkivcachens kontrakt — vilka arkiv som ingår, när en
  mätning är ett mått respektive en uppskattning, hur återstod rapporteras,
  och att cachen speglar den aktuella arkivuppsättningen (inte en historisk).

### Modified Capabilities

- `storage-measurement`: per-minion-mätningen ska läsa arkivcachen i stället
  för att dela upp repositorytoten; `borg_container`-rader ska vara `measured`
  när arkivet finns i cachen.

## Impact

- `saltstack_storage/models/storage_measurement.py` (`_cron_borg_archive_cache`)
- `_modules/storage.py` i salt-repot (`borg_archive_cache`, `borg_totals`, `borg`)
- Ny cron på borgvärden (`tull1`) + nytt skript i `lxd_backup`- eller
  `borg`-staten
- `saltstack_storage/data/cron_borg_cache.xml` (kadens/timeout)
- Icke-bakåtkompatibelt: `borg-sizes.json` slutar användas av `storage.borg()`;
  äldre värden blir `estimated` tills nya cachen är varm.
