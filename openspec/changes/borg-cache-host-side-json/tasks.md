## 1. Salt-modulen: cachen blir sann

- [x] 1.1 Låt `borg_archive_cache()` returnera `archives_total` (antal arkivnamn i `borg list` för de repon den läste) och utelämna fältet när inget repo kunde listas; verifiera med `grep -n "archives_total" _modules/storage.py`
- [x] 1.2 Gallra cachen mot `borg list` i varje körning: ta bort arkivnycklar som inte längre finns i listan innan `_rebuild_totals()` anropas; en misslyckad `borg list` (rc≠0) ska lämna repots arkiv orörda och räknas som fel — verifiera med ett test som tar bort ett arkiv ur en temporär cache
- [x] 1.3 Ersätt den ISO-bundna `_BORG_NAME_RE` med klassificering på `<värd>-<kategori>-`-prefix + resten som subjekt, med valfri tidsstämpel (ISO eller `-FINAL-YYYY-MM-DD`); räkna omappade namn i `unmapped` och returnera antalet
- [x] 1.4 Lägg till `budget` och `max_seconds` (eller motsvarande bryt) i `borg_archive_cache()` så körningen avslutar prydligt när budgeten är slut och sparar atomiskt (`.tmp` + `mv`), med oförändrat resultat vid omkörning
- [x] 1.5 Skriv `borg-totals.json` (liten aggregatfil: per `(host, kind, subject)` + `generated`, `archives_total`, `measured_archives`, `unmapped`) sist, efter `borg-archives.json`
- [x] 1.6 Låt `borg_totals()` och `borg()` läsa `borg-totals.json` i stället för `borg-sizes.json`; `borg()` ska ge `measured` för arkiv som finns i cachen och `estimated` (delning av repositorytoten) annars, och aldrig anropa `_borg_archive_stats()` per arkiv
- [x] 1.7 Skriv värdjobbet (script) som anropar `borg_archive_cache` med `--budget`, `--max-seconds`, `--dry-run` och flock-skydd; verifiera med `bash -n`

## 2. Odoo-modulen: läsningen

- [x] 2.1 Ändra `_cron_borg_archive_cache()` i `saltstack_storage/models/storage_measurement.py` så att den läser den färdiga aggregeringen (via `storage.borg_totals`) i stället för att anropa `storage.borg_archive_cache`; verifiera att `remaining` kommer ur `archives_total − measured_archives` och utelämnas när underlaget saknas
- [x] 2.2 Sätt `timeout_seconds` i `saltstack_storage/data/cron_borg_cache.xml` till 300 (och uppdatera kommentaren: 7200 var 6× Odoos `limit_time_real`)
- [x] 2.3 I `_upsert`/insamlingen: hoppa över att skapa ny historikrad för `borg_container`/`borg_db` när värdet är `estimated` och oförändrat sedan senaste raden; uppdatera `measured_at` på befintlig rad — verifiera med test som kör insamlingen två gånger och räknar rader
- [x] 2.4 Lägg test som verifierar att `borg_container`-raden blir `measured` med cachens tal för ett arkiv som finns i `borg-totals.json`, och `estimated` annars

## 3. Tester och verifiering

- [x] 3.1 Kör `saltstack_storage`-sviten lokalt (`checkmodule -d <test-DB> -m saltstack_storage -t -l test > /tmp/storage.log 2>&1`) och verifiera att antalet fel matchar baseline (7 pre-existerande)
- [x] 3.2 Kör Salt-modulens tester/enhetstester för `borg_archive_cache` (inkl. `unmapped`, gallring och `archives_total`)
- [x] 3.3 `ast.parse` på ändrade `.py`-filer och XML-parse på ändrad datafil
- [x] 3.4 Bumpa `saltstack_storage/__manifest__.py` (18.0.1.1.6 → 18.0.1.1.7) och verifiera med `grep version saltstack_storage/__manifest__.py`

## 4. Dokumentation

- [x] 4.1 Uppdatera `saltstack_storage/README.md` med den nya arkitekturbilden (värdjobb, två filer, en cache) och påpeka att `borg-sizes.json` inte längre läses
- [x] 4.2 Uppdatera `borg-backup`-skillens avsnitt om cache (värdjobbet + fönstret 10:15–22:00, aldrig sön 12–14)
- [ ] 4.3 Committa i `vertelab/odoo-saltstack` (branch `18.0`) och salt-repot med engelsk commit-text som namnger rotorsaken (`archives_total` saknat, dubbel cache, ingen gallring)
