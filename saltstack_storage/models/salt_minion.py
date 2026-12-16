# Copyright (C) 2026 Vertel Sverige AB (<https://vertel.se>).
"""salt.minion extensions for storage measurement.

Adds three things to the base minion registry:

1. The measurement relation + two-layer totals (smart button).
2. The Odoo tab data: database size, filestore size, the database server
   that was ACTUALLY measured and the demo-data flag.
3. The collection hook, called from the minion sync in a try/except so a
   broken measurement can never affect status or registration.
"""

import json
import logging

from datetime import timedelta

from odoo import _, api, fields, models

_logger = logging.getLogger(__name__)


class SaltMinion(models.Model):
    _inherit = 'salt.minion'

    # ── Measurements ──────────────────────────────────────────────────────

    storage_measurement_ids = fields.One2many(
        'saltstack.storage.measurement',
        'minion_id',
        string='Lagringsmätningar',
    )
    measurement_primary_gb = fields.Float(
        string='Primärdata (GB)',
        compute='_compute_storage_layers',
        digits=(16, 2),
        help='Container + databas + filestore. The customer\'s live data.',
    )
    measurement_backup_gb = fields.Float(
        string='Backup (GB)',
        compute='_compute_storage_layers',
        digits=(16, 2),
        help='Borg + Restic. A COPY of the primary data — never added to it '
             'when the customer\'s own size is reported.',
    )
    measurement_total_gb = fields.Float(
        string='Totalt (GB)',
        compute='_compute_storage_layers',
        digits=(16, 2),
    )
    storage_measured_at = fields.Datetime(
        string='Senast mätt',
        compute='_compute_storage_layers',
        store=True,
        index=True,
        help='When the latest measurement was taken. Stored so it can be '
             'searched and filtered (a computed field without store cannot '
             'be used in a domain).',
    )
    storage_missing_count = fields.Integer(
        string='Saknade artefakter',
        compute='_compute_storage_layers',
        store=True,
        help='Number of artefacts with no measurement. A sum with missing '
             'artefacts is never presented as complete. Stored so the '
             '"incomplete sum" filter works.',
    )
    storage_is_stale = fields.Boolean(
        string='Mätningen är gammal',
        compute='_compute_storage_layers',
        store=True,
        help='True when the last measurement is older than 24 h (or never '
             'taken). Stored so it can be used in a search filter — XML '
             'domains cannot express relative dates in this Odoo version.',
    )
    storage_summary_title = fields.Char(
        string='Lagringssammanfattning',
        compute='_compute_storage_layers',
        help='Tooltip for the storage badge on the kanban card. Built here '
             'instead of in t-attf-title: OWL compiles t-attf-* to plain '
             'JavaScript, where the QWeb concatenation operator is a bitwise '
             'NOT and breaks the template.',
    )

    # ── Odoo tab ──────────────────────────────────────────────────────────

    storage_db_bytes = fields.Float(
        string='Databas (byte)',
        compute='_compute_storage_layers',
        digits=(20, 0),
    )
    storage_filestore_bytes = fields.Float(
        string='Filestore (byte)',
        compute='_compute_storage_layers',
        digits=(20, 0),
    )
    storage_bucket_bytes = fields.Float(
        string='S3-bucket (byte)',
        compute='_compute_storage_layers',
        digits=(20, 0),
        help='Actual bucket size. Shown as a deviation against the recorded '
             'attachment size — not added to the primary sum.',
    )
    storage_db_host = fields.Char(
        string='Mätt databasserver',
        compute='_compute_storage_layers',
        help='The database server the measurement actually hit. A machine '
             'can run a local PostgreSQL with stale data while Odoo uses a '
             'remote one — this field makes the difference visible.',
    )
    storage_db_name = fields.Char(
        string='Databas',
        compute='_compute_storage_layers',
    )
    storage_odoo_measured_at = fields.Datetime(
        string='Odoo-mätning',
        compute='_compute_storage_layers',
    )
    is_odoo_minion = fields.Boolean(
        string='Odoo-minion',
        compute='_compute_is_odoo_minion',
        help='True when the minion has the odoo role. Drives the visibility '
             'of the Odoo tab.',
    )

    # ── Computes ──────────────────────────────────────────────────────────

    @api.depends('roles', 'odoo_version')
    def _compute_is_odoo_minion(self):
        for rec in self:
            roles = [r.strip().lower()
                     for r in (rec.roles or '').split(',') if r.strip()]
            rec.is_odoo_minion = 'odoo' in roles or bool(rec.odoo_version)

    @api.depends('storage_measurement_ids',
                 'storage_measurement_ids.bytes_used',
                 'storage_measurement_ids.artifact',
                 'storage_measurement_ids.method',
                 'storage_measurement_ids.measured_at')
    def _compute_storage_layers(self):
        Measurement = self.env['saltstack.storage.measurement']
        for rec in self:
            rows = Measurement._current([('minion_id', '=', rec.id)])
            summary = Measurement._summarise(rows)
            rec.measurement_primary_gb = summary['primary_gb']
            rec.measurement_backup_gb = summary['backup_gb']
            rec.measurement_total_gb = summary['total_gb']
            rec.storage_missing_count = len(summary['artifacts_missing'])
            missing_n = rec.storage_missing_count
            rec.storage_summary_title = (
                'Saknar mätning för %d artefakt(er) — summan är ofullständig'
                % missing_n
                if missing_n
                else 'Primärdata: container + databas + filestore')
            dates = [d for d in rows.mapped('measured_at') if d]
            rec.storage_measured_at = max(dates) if dates else False
            cutoff = fields.Datetime.now() - timedelta(hours=24)
            rec.storage_is_stale = (
                not rec.storage_measured_at or rec.storage_measured_at < cutoff)

            # Odoo tab values — latest row per artefact/subject.
            db_rows = rows.filtered(lambda r: r.artifact == 'postgres_db')
            fs_rows = rows.filtered(lambda r: r.artifact == 'filestore_s3')
            db_row = db_rows[:1]
            fs_row = fs_rows[:1]
            rec.storage_db_bytes = db_row.bytes_used or 0.0
            rec.storage_filestore_bytes = fs_row.bytes_used or 0.0
            rec.storage_bucket_bytes = fs_row.bytes_secondary or 0.0
            rec.storage_db_name = db_row.subject or False
            raw = (db_row.raw or {}) if db_row else {}
            rec.storage_db_host = raw.get('host') if isinstance(raw, dict) else False
            odoo_dates = [d for d in (db_rows | fs_rows).mapped('measured_at') if d]
            rec.storage_odoo_measured_at = max(odoo_dates) if odoo_dates else False

    # ── Smart button ──────────────────────────────────────────────────────

    def action_show_storage_measurements(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Lagringsmätningar — %s') % self.name,
            'res_model': 'saltstack.storage.measurement',
            'view_mode': 'list,form,pivot',
            'domain': [('minion_id', '=', self.id)],
            'context': {'default_minion_id': self.id},
        }

    def action_measure_storage(self):
        """Knappen "Mät storage" — mät till MÄTNINGARNA, inte gamla tabellen.

        Överskriver `saltstack.action_measure_storage` (T/51562). Den gamla
        implementationen skrev till `salt.minion.storage`, vars rader alla är
        `legacy_reference=True` efter migreringen — mätningen blev osynlig i
        varje vy (form, list, kanban, sökfilter läser alla
        `saltstack.storage.measurement`).

        Samma väg som cron-svepet: `_collect_storage_measurements()` skriver
        till mätningarna. `archive_stats=0` — den dyra per-arkiv-mätningen
        ägs av `borg_archive_cache` (sequence 25) och behövs inte här.
        """
        results = []
        for rec in self:
            try:
                errors = rec._collect_storage_measurements(
                    write_odoo_stats=False, archive_stats=0)
                if errors:
                    results.append('%s: fel (%s)' % (
                        rec.name, ', '.join(str(e) for e in errors[:2])))
                else:
                    results.append('%s: %.1f GB total' % (
                        rec.name, rec.measurement_total_gb))
            except Exception as exc:  # noqa: BLE001 — one minion
                _logger.exception('Storage measurement failed for %s',
                                  rec.name)
                results.append('%s: fel (%s)' % (rec.name, exc))
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Storage mätt'),
                'message': '\n'.join(results),
                'type': 'success',
            },
        }

    # ── Collection ────────────────────────────────────────────────────────

    def _resolve_lxd_host(self, api):
        """Which LXD host owns this container? None when unknown.

        Priority:
          1. The cached `lxd_host`, but ONLY when it is not this minion's own
             name. The grain `host` is the container's own name for every
             container, so a stale `lxd_host == name` means "never resolved".
          2. The IP-keyed container map (`_lxd_container_map`), which is the
             only source that survives name collisions between hosts.

        Returns None rather than guessing: asking the wrong host for a
        container it does not own returns `NONE` silently, and a wrong
        footprint is worse than a missing one.
        """
        self.ensure_one()
        if not self.is_container:
            return None
        candidates = [h for h in (self.lxd_host, self.host_machine)
                      if h and h != self.name]
        ip = (self.private_ip or '').strip()
        if ip:
            try:
                cmap, _hosts = self._lxd_container_map(api)
                mapped = cmap.get(ip)
                if mapped:
                    # Cache it so the next run does not need the map.
                    #
                    # SKRIV INTE HÄR (mätt 2026-12-11): `storage_collect`
                    # sveper 160+ minioner i EN transaktion, och `minion_sync`
                    # håller radlås på `salt_minion` i 120-320 s. Att skriva
                    # `self.lxd_host` inuti svepet gav
                    # `could not serialize access due to concurrent update`
                    # för varje minion — hela mätningen rullades tillbaka och
                    # `lxd_container` förblev tom trots att den MÄTTES.
                    #
                    # Cachen sätts i stället av `minion_sync` (som äger raden)
                    # via `_resolve_lxd_host` i sync-kontexten. Här returnerar
                    # vi bara värdet.
                    return mapped
            except Exception as exc:  # noqa: BLE001 — fall back to cache
                _logger.warning(
                    'Kunde inte slå upp LXD-värd för %s: %s', self.name, exc)
        return candidates[0] if candidates else None

    def _collect_storage_measurements(self, write_odoo_stats=True,
                                      archive_stats=None):
        """Measure every artefact for this minion.

        Delegates to the Salt execution module `storage.info`, which returns
        all six artefacts in one dict. The module owns the measurement logic
        (one place to fix a bug, one transport); this method only persists
        the result.

        Failures are isolated per artefact by the module itself. A host that
        cannot be reached raises here, and the caller (cron / sync) isolates
        it per minion.

        `write_odoo_stats` (2026-11-13) — the Odoo key figures ride in the
        same payload, but they are NOT measurements: they belong to
        `salt.minion`, a row `minion_sync` owns and holds a row lock on for
        121-157 s. Writing them from the collection sweep meant every
        iteration waited for that lock and died on `lock_timeout` (10 s), so
        `storage_collect` never completed. The sweep therefore passes
        `False` and lets `minion_sync` own the fields; the sync path keeps
        the default. An explicit parameter, not a context key, so the intent
        is visible at the call site and cannot be inherited by accident.
        """
        self.ensure_one()
        Measurement = self.env['saltstack.storage.measurement']
        api = self.env['saltstack.api']
        container = self.name

        # LXD-CONTAINERNS EGEN STORLEK MÄTS PÅ VÄRDEN, INTE HÄR (T/12492,
        # 2026-12-11).
        #
        # `storage.info` kör `lxc exec <container> du -sbx /` — men `lxc exec`
        # kräver att man står PÅ LXD-värden. Anropad på containern själv
        # returnerar den tom `lxd_container`, vilket är varför artefakten
        # aldrig har funnits i registret (0 rader sedan starten).
        #
        # Kanban-kortet visar `measurement_primary_gb` = container + databas
        # + filestore. Utan containerdelen visas bara databas + filestore —
        # siffran är då systematiskt för låg, och det är precis vad
        # beställaren ser som "tomt/ofullständigt".
        #
        # Mätningen sker därför i två steg: containern svarar för
        # postgres_db/filestore_s3/odoo_stats, LXD-värden för containerns
        # eget fotavtryck. Samma uppdelning som `_measure_storage()` i
        # basmodulen redan gör — men den vägen anropas bara av knappen, inte
        # av cron.
        # `archive_stats` kan skickas in av anroparen. Cron-svepet skickar 0
        # (T/51562): `borg_archive_cache` äger den dyra mätningen, och ett
        # svep som mäter per arkiv tar 75-120 s per arkiv — mätt 372 s per
        # minion, vilket sprängde både budgeten och hour-ticken.
        if archive_stats is None:
            archive_stats = int(
                self.env['ir.config_parameter'].sudo().get_param(
                    'saltstack_storage.borg_archive_stats', '1') or 1)
        try:
            # salt_call returns a JSON STRING — decode it. Using the raw
            # string as a dict silently produced "'str' object has no
            # attribute 'get'" for every minion.
            #
            # TIMEOUT 60 s, inte 900 (mätt 2026-11-18). Ett normalt anrop
            # tar 28,6 s (33 anrop på 945 s i drift). 900 s var en
            # säkerhetsmarginal som blev skadlig: en enda hängande minion
            # blockerade hela svepet i upp till 15 minuter, och eftersom
            # svepet gör ETT anrop per minion (164 st) blev den totala
            # tiden ~78 min — mot Odoos `limit_time_real` på 20 min.
            # Följden: `storage_collect` kom aldrig igenom, `last_run`
            # sattes aldrig, och den blockerade hour-ticken varje gång.
            #
            # 60 s är ~2x det normala. En långsam värd hoppas över och
            # mäts nästa varv i stället för att stoppa hela svepet.
            timeout_s = int(self.env['ir.config_parameter'].sudo().get_param(
                'saltstack_storage.storage_info_timeout', '60') or 60)
            raw = api.salt_call(
                'local', self.name, 'storage.info', container,
                archive_stats, timeout=timeout_s)
            result = json.loads(raw) if isinstance(raw, str) else raw
        except Exception as exc:  # noqa: BLE001 — host unreachable
            _logger.warning(
                'storage.info failed for %s: %s', self.name, exc)
            return ['storage.info: %s' % exc]

        payload = (result.get('return') or [{}])[0].get(self.name) or {}
        if not isinstance(payload, dict):
            _logger.warning(
                'storage.info for %s returned %r', self.name, payload)
            return ['storage.info: unexpected payload']

        # ── Containerns eget fotavtryck — mäts på LXD-värden ──────────
        #
        # VARFÖR HÄR OCH INTE I `storage.info` (T/12492, 2026-12-11):
        # `storage.info` kör `lxc exec <c> du -sbx /`, vilket kräver att man
        # STÅR PÅ LXD-värden. Anropad på containern själv returnerar den tom
        # `lxd_container` — därför har artefakten aldrig funnits i registret
        # (0 rader sedan starten).
        #
        # FÄLLAN: grainet `host` är containerns EGET namn, inte LXD-värden.
        # `account` har host='account'. `lxd_host` är bara satt för 63 av 117
        # containrar (där `_measure_lxd` råkade hitta dem via IP). Att lita på
        # `lxd_host or host_machine` hade frågat containern om sig själv och
        # fått `NONE` — tyst, varje gång.
        #
        # Rätt källa är `_lxd_container_map()`: en `lxc list` per LXD-värd,
        # keyed på IP (containernamn kolliderar mellan värdar —
        # `ledningssystem` finns på både fors och ring). Vi matchar på
        # `private_ip`, som synken fyller från grains.
        if self.is_container and not payload.get('lxd_container'):
            lxd_host = self._resolve_lxd_host(api)
            if lxd_host:
                try:
                    host_raw = api.salt_call(
                        'local', lxd_host, 'storage.info',
                        self.name, archive_stats, self.name,
                        timeout=timeout_s)
                    host_res = (json.loads(host_raw)
                                if isinstance(host_raw, str) else host_raw)
                    host_payload = ((host_res.get('return') or [{}])[0]
                                    .get(lxd_host) or {})
                    rows = host_payload.get('lxd_container') or []
                    if rows:
                        payload['lxd_container'] = rows
                        _logger.info(
                            'storage.info: containerns fotavtryck mätt på %s '
                            'för %s (%s byte)', lxd_host, self.name,
                            rows[0].get('bytes_used'))
                    else:
                        _logger.info(
                            'storage.info: %s finns inte som container på %s '
                            '(IP %s) — hoppar över fotavtrycket',
                            self.name, lxd_host, self.private_ip)
                except Exception as exc:  # noqa: BLE001 — ett artefakt
                    _logger.warning(
                        'storage.info för containerns fotavtryck misslyckades '
                        '(%s via %s): %s', self.name, lxd_host, exc)

        # ── Borg: arkiven ligger på backup-värden, inte på minionen ────
        #
        # VARFOR (T/12492, 2026-12-11): `storage.info` körs på minionen, och
        # där finns inga Borg-arkiv. Repot ägs av tull1, och arkiven är
        # namngivna `<host>-<kind>-<namn>-<datum>`. Utan detta steg blev
        # `backup`-fältet tomt på 159 av 161 minioner — kanban visade bara
        # primärdata, och "Backup" och "Totalt" stod tomma.
        #
        # `_measure_storage()` i basmodulen har redan logiken, men den vägen
        # anropas bara av knappen — inte av cron. Vi gör samma sak här:
        # fråga backup-värden om arkiven och behåll dem som nämner den här
        # minionen. `subject` innehåller containernamnet.
        if not payload.get('borg_db') and not payload.get('borg_container'):
            borg_host = self.env['ir.config_parameter'].sudo().get_param(
                'saltstack_storage.borg_host', '') or 'tull1'
            # ARKIVEN LIGGER INTE NÖDVÄNDIGT I DEN EGNA VÄRDENS REPO
            # (mätt 2026-12-11). `fors`-repot innehåller bara arkiv från
            # 2026-09-30; de nyare ligger i `strand`-repot trots att
            # containrarna kör på fors. Att bara fråga den egna värden gav
            # 0 träffar för 159 av 161 minioner.
            #
            # Vi frågar därför ALLA repon och behåller de arkiv vars
            # `subject` nämner den här minionen. Det är billigt: listningen
            # cachas per repo i `storage.borg`, och `archive_stats=0` gör
            # att inga per-arkiv-mätningar körs (de tar 75-120 s styck).
            #
            # Repo-listan hämtas ur `saltstorage.borg_repos` om den finns,
            # annars ur standarduppsättningen.
            repos_raw = self.env['ir.config_parameter'].sudo().get_param(
                'saltstorage.borg_repos', '')
            repos = [r.strip() for r in repos_raw.split(',') if r.strip()]
            if not repos:
                repos = ['fors', 'strand', 'tull0', 'tull1']
            # Den egna värden först — den träffar oftast.
            owner = self._resolve_lxd_host(api) or self.name
            if owner in repos:
                repos = [owner] + [r for r in repos if r != owner]

            if borg_host:
                for repo in repos:
                    try:
                        borg_raw = api.salt_call(
                            'local', borg_host, 'storage.borg', repo, 0,
                            timeout=timeout_s)
                        borg_res = (json.loads(borg_raw)
                                    if isinstance(borg_raw, str) else borg_raw)
                        borg_payload = ((borg_res.get('return') or [{}])[0]
                                        .get(borg_host) or {})
                        for key in ('borg_db', 'borg_container'):
                            rows = borg_payload.get(key) or []
                            mine = [r for r in rows
                                    if self.name in (r.get('subject') or '')]
                            if mine:
                                payload.setdefault(key, []).extend(mine)
                        if payload.get('borg_db') or payload.get(
                                'borg_container'):
                            _logger.info(
                                'storage.info: %s Borg-arkiv hittade i '
                                'repot %s', self.name, repo)
                            break
                    except Exception as exc:  # noqa: BLE001 — ett repo
                        _logger.warning(
                            'storage.info för Borg misslyckades (%s via %s/%s'
                            '): %s', self.name, borg_host, repo, exc)

        # Odoo key figures travel in the same payload. They are NOT storage
        # artefacts — they belong on the minion, where the Odoo tab reads
        # them. Writing them here keeps one collection, two destinations —
        # but only when the caller owns that row (see `write_odoo_stats`).
        if write_odoo_stats:
            self._apply_odoo_stats(payload.get('odoo_stats') or [])

        saved = 0
        for artifact, rows in payload.items():
            if artifact in ('odoo_stats', 'lxd_resources'):
                continue
            for row in rows or []:
                try:
                    Measurement._upsert(
                        self,
                        artifact,
                        row.get('subject'),
                        row.get('bytes_used') or 0,
                        bytes_allocated=row.get('bytes_allocated') or 0,
                        bytes_secondary=row.get('bytes_secondary') or 0,
                        source=row.get('source'),
                        method=row.get('method') or 'measured',
                        raw=row.get('raw'),
                    )
                    saved += 1
                except Exception as exc:  # noqa: BLE001 — one row
                    # No env.invalidate_all() (2026-10-21): it flushes the
                    # whole transaction and, inside an already-aborted
                    # transaction, raises a second SerializationFailure that
                    # escapes the per-row isolation. invalidate() on this
                    # model drops the stale cache without any SQL.
                    self.env['saltstack.storage.measurement'].invalidate_model()
                    _logger.warning(
                        'Could not save %s/%s for %s: %s',
                        artifact, row.get('subject'), self.name, exc)
        _logger.info('storage.info: %s measurements saved for %s',
                     saved, self.name)
        return []

    def _apply_odoo_stats(self, rows):
        """Write the Odoo key figures onto the minion.

        Same fields the old `_collect_odoo_stats()` filled — one collection,
        two destinations (measurements + minion fields).
        """
        self.ensure_one()
        if not rows:
            return
        dbs, users, coworkers, tokens = [], 0, 0, 0
        last_login = None
        version = None
        for row in rows:
            db = row.get('database') or ''
            users += int(row.get('users_active') or 0)
            coworkers += int(row.get('coworkers') or 0)
            tokens += int(row.get('tokens_m') or 0)
            dbs.append('%s (demo)' % db if row.get('demo') else db)
            version = version or row.get('version') or None
            val = (row.get('last_login') or '').split('.')[0]
            if val and (not last_login or val > last_login):
                last_login = val
        vals = {
            'odoo_databases': ', '.join(dbs),
            'odoo_user_count': users,
            'odoo_coworker_count': coworkers,
            'odoo_coworker_tokens_m': tokens,
            'odoo_stats_synced': fields.Datetime.now(),
        }
        if version:
            vals['odoo_version'] = version
        if last_login:
            try:
                vals['odoo_last_login'] = fields.Datetime.to_datetime(last_login)
            except (ValueError, TypeError):
                pass
        self.write(vals)
