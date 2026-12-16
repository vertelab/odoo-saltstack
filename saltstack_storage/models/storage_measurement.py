# Copyright (C) 2026 Vertel Sverige AB (<https://vertel.se>).
"""Storage measurements per minion and artefact.

One row per (minion, artefact, subject) and measurement. Rows are never
overwritten: the history is what makes the trend possible. "Current" is
simply the latest row per key.

Two design rules that the whole module rests on:

1. **Dirvish is not an artefact.** Dirvish is retired (Borg + Restic
   replaced it). The artefact selection is an allowlist, so a Dirvish value
   cannot enter a sum by accident. Historical values may be parked in
   `legacy_reference`, which is never summed.

2. **Backup is never primary data.** A Borg archive of a container contains
   the container's bytes. Summing them together would double-count the
   customer. The summary therefore has two independent layers.
"""

import json
import logging
import time

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

_logger = logging.getLogger(__name__)

GB = 1024.0 ** 3

# Artefact → whether it belongs to the primary-data layer (True) or the
# backup layer (False). This is the single place that decides what a sum
# means; adding an artefact here is the only way to make it countable.
ARTIFACT_LAYER = {
    'lxd_container': 'primary',
    'disk': 'primary',
    'postgres_db': 'primary',
    'filestore_s3': 'primary',
    'borg_db': 'backup',
    'borg_container': 'backup',
    'restic_filestore': 'backup',
}

# Artefacts that carry a second, non-additive value. The S3 bucket size is
# shown as a deviation against the recorded attachment size — it is NOT
# added to the primary sum, because the bucket may hold other data and the
# recorded size is the customer's data.
DEVIATION_ARTIFACTS = ('filestore_s3',)

# A measurement older than this is flagged as stale in the views. The weekly
# cron_tick task is the slowest cadence, so allow a generous margin.
STALE_AFTER_DAYS = 10


class StorageMeasurement(models.Model):
    _name = 'saltstack.storage.measurement'
    _description = 'Storage Measurement'
    _order = 'measured_at desc, id desc'
    _rec_name = 'display_name'

    # ── Identity ──────────────────────────────────────────────────────────

    artifact = fields.Selection(
        selection=[
            ('lxd_container', 'LXD container'),
            ('disk', 'Disk (värdfilsystem)'),
            ('filestore_s3', 'Filestore (S3)'),
            ('postgres_db', 'PostgreSQL database'),
            ('borg_db', 'Borg backup — database'),
            ('borg_container', 'Borg backup — container'),
            ('restic_filestore', 'Restic backup — filestore'),
        ],
        string='Artefakt',
        required=True,
        index=True,
        help='Which artefact was measured. Dirvish is deliberately absent: '
             'it is retired and must never enter a sum.',
    )
    minion_id = fields.Many2one(
        'salt.minion',
        string='Minion',
        ondelete='cascade',
        index=True,
        help='The minion the measurement belongs to.',
    )
    partner_id = fields.Many2one(
        'res.partner',
        string='Kund',
        related='minion_id.partner_id',
        store=True,
        index=True,
        readonly=True,
        help='Customer, taken from the minion. Empty rows show up in the '
             '"not customer-linked" view instead of silently disappearing.',
    )
    subject = fields.Char(
        string='Delobjekt',
        index=True,
        help='What inside the artefact was measured: volume name, database '
             'name, bucket or archive name. Empty for single-object '
             'artefacts.',
    )

    # ── Values ────────────────────────────────────────────────────────────

    bytes_allocated = fields.Float(
        string='Allokerat (byte)',
        digits=(20, 0),
        help='Allocated size (LXD volume quota, bucket quota). Not the same '
             'as used bytes.',
    )
    bytes_used = fields.Float(
        string='Använt (byte)',
        digits=(20, 0),
        help='Actually used bytes — the value that goes into the sums.',
    )
    bytes_secondary = fields.Float(
        string='Jämförelsevärde (byte)',
        digits=(20, 0),
        help='Second, NON-additive value: the S3 bucket size for '
             'filestore_s3, the uncompressed source size for borg_db. Shown '
             'as a deviation, never summed.',
    )

    # Lagrade (store=True): pivot- och graph-vyer aggregerar i PostgreSQL,
    # och ett icke-lagrat compute-fält har ingen kolumn att summera. Samma
    # gäller sum="..." i listvyn. Beroendena är alla lagrade fält, så
    # värdet kan inte hamna i ofas.
    used_gb = fields.Float(
        string='Använt (GB)',
        compute='_compute_gb',
        store=True,
        digits=(16, 2),
    )
    allocated_gb = fields.Float(
        string='Allokerat (GB)',
        compute='_compute_gb',
        store=True,
        digits=(16, 2),
    )
    secondary_gb = fields.Float(
        string='Jämförelse (GB)',
        compute='_compute_gb',
        store=True,
        digits=(16, 2),
    )
    deviation_gb = fields.Float(
        string='Avvikelse (GB)',
        compute='_compute_gb',
        store=True,
        digits=(16, 2),
        help='bytes_used − bytes_secondary, only for artefacts where the '
             'second value is a deviation (filestore_s3).',
    )

    # ── Provenance ────────────────────────────────────────────────────────

    source = fields.Char(
        string='Källa',
        help='Where the value came from: lxd, salt, psql, borg, restic, '
             'garage.',
    )
    method = fields.Selection(
        selection=[
            ('measured', 'Uppmätt'),
            ('estimated', 'Beräknat'),
        ],
        string='Metod',
        default='measured',
        required=True,
        help='measured = straight from a measuring tool. estimated = derived '
             '(e.g. a Borg archive size inferred from repository statistics). '
             'An estimate is never presented as a measurement.',
    )
    measured_at = fields.Datetime(
        string='Mätt',
        default=fields.Datetime.now,
        required=True,
        index=True,
    )
    raw = fields.Json(
        string='Rådata',
        help='Raw output from the measurement (includes the db host for '
             'postgres_db, so a wrong database can be detected afterwards).',
    )
    legacy_reference = fields.Boolean(
        string='Historisk referens',
        default=False,
        help='True for imported values from a retired source (e.g. Dirvish). '
             'Reference only — never included in any sum.',
    )
    note = fields.Char(string='Anteckning')

    # ── Layer / freshness (computed, not stored) ──────────────────────────

    layer = fields.Selection(
        selection=[
            ('primary', 'Primärdata'),
            ('backup', 'Backup'),
        ],
        string='Lager',
        compute='_compute_layer',
        store=True,
        index=True,
    )
    is_stale = fields.Boolean(
        string='Inaktuell',
        compute='_compute_is_stale',
        search='_search_is_stale',
        help='True when the measurement is older than %s days.'
             % STALE_AFTER_DAYS,
    )
    display_name = fields.Char(
        compute='_compute_display_name',
        store=True,
    )

    # ── Computes ──────────────────────────────────────────────────────────

    @api.depends('bytes_used', 'bytes_allocated', 'bytes_secondary',
                 'artifact')
    def _compute_gb(self):
        for rec in self:
            rec.used_gb = round((rec.bytes_used or 0.0) / GB, 2)
            rec.allocated_gb = round((rec.bytes_allocated or 0.0) / GB, 2)
            rec.secondary_gb = round((rec.bytes_secondary or 0.0) / GB, 2)
            if rec.artifact in DEVIATION_ARTIFACTS and rec.bytes_secondary:
                rec.deviation_gb = round(
                    ((rec.bytes_used or 0.0) - rec.bytes_secondary) / GB, 2)
            else:
                rec.deviation_gb = 0.0

    @api.depends('artifact')
    def _compute_layer(self):
        for rec in self:
            rec.layer = ARTIFACT_LAYER.get(rec.artifact, 'primary')

    @api.depends('measured_at')
    def _compute_is_stale(self):
        limit = fields.Datetime.subtract(
            fields.Datetime.now(), days=STALE_AFTER_DAYS)
        for rec in self:
            rec.is_stale = bool(rec.measured_at and rec.measured_at < limit)

    def _search_is_stale(self, operator, value):
        if operator not in ('=', '!=') or not isinstance(value, bool):
            raise ValidationError(_('Invalid search on is_stale.'))
        limit = fields.Datetime.subtract(
            fields.Datetime.now(), days=STALE_AFTER_DAYS)
        stale = [('measured_at', '<', limit)]
        fresh = ['|', ('measured_at', '>=', limit), ('measured_at', '=', False)]
        want_stale = (operator == '=') == value
        return stale if want_stale else fresh

    @api.depends('artifact', 'subject', 'minion_id.name', 'measured_at')
    def _compute_display_name(self):
        labels = dict(self._fields['artifact'].selection)
        for rec in self:
            # artifact kan vara False på en ny, ännu oifylld post (t.ex. i en
            # onchange-snapshot från formuläret). Utan fallback hamnar False i
            # join() och ger "expected str instance, bool found".
            parts = [rec.minion_id.name or _('(ingen minion)'),
                     labels.get(rec.artifact) or rec.artifact or _('(ingen artefakt)')]
            if rec.subject:
                parts.append(rec.subject)
            rec.display_name = ' — '.join(parts)

    # ── Constraints ───────────────────────────────────────────────────────

    @api.constrains('artifact')
    def _check_artifact(self):
        """Belt and braces: the selection already blocks unknown values, but
        a direct SQL insert or a stale cache must not smuggle in a retired
        source."""
        for rec in self:
            if rec.artifact not in ARTIFACT_LAYER:
                raise ValidationError(_(
                    'Artefakten "%s" är inte tillåten. Dirvish är avvecklat '
                    'och får aldrig ingå i en lagringssumma.') % rec.artifact)

    @api.constrains('bytes_used', 'bytes_allocated', 'bytes_secondary')
    def _check_non_negative(self):
        for rec in self:
            if (rec.bytes_used or 0.0) < 0 or (rec.bytes_allocated or 0.0) < 0:
                raise ValidationError(_('Lagringsstorlek kan inte vara negativ.'))

    # ── Helpers ───────────────────────────────────────────────────────────

    def _measurement_key(self):
        """Stable key for one logical measurement target."""
        self.ensure_one()
        return (self.minion_id.id or 0, self.artifact, self.subject or '')

    @api.model
    def _upsert(self, minion, artifact, subject, bytes_used,
                bytes_allocated=None, bytes_secondary=None, source=None,
                method='measured', raw=None, note=None):
        """Record a measurement.

        A NEW row is always created — the history is the point. The views
        show the latest row per (minion, artifact, subject) as "current".

        EXCEPTION (2026-12-14, openspec borg-cache-host-side-json, D8): a
        `borg_container`/`borg_db` row that is `estimated` and UNCHANGED
        since the latest row for the same key is not a new measurement — it
        is the same fallback share (26 identical rows per container and
        sweep). Then only `measured_at` is refreshed on the existing row.
        """
        if artifact not in ARTIFACT_LAYER:
            raise ValidationError(_(
                'Okänd artefakt: %s') % artifact)
        if (artifact in ('borg_container', 'borg_db')
                and method == 'estimated'):
            latest = self.search([
                ('minion_id', '=', minion.id if minion else False),
                ('artifact', '=', artifact),
                ('subject', '=', subject or False),
            ], order='measured_at desc, id desc', limit=1)
            if (latest and latest.method == 'estimated'
                    and abs(latest.bytes_used - (bytes_used or 0.0)) < 1.0
                    and abs(latest.bytes_secondary
                            - (bytes_secondary or 0.0)) < 1.0):
                latest.write({'measured_at': fields.Datetime.now()})
                return latest
        return self.create({
            'minion_id': minion.id if minion else False,
            'artifact': artifact,
            'subject': subject or False,
            'bytes_used': bytes_used or 0.0,
            'bytes_allocated': bytes_allocated or 0.0,
            'bytes_secondary': bytes_secondary or 0.0,
            'source': source or '',
            'method': method,
            'measured_at': fields.Datetime.now(),
            'raw': raw,
            'note': note,
        })

    @api.model
    def _current(self, domain=None):
        """Latest measurement per (minion, artifact, subject).

        Returns a recordset. Implemented in Python (not SQL) because the
        per-key grouping is small and the readability is worth more than the
        microseconds on this data volume.
        """
        rows = self.search((domain or []) + [('legacy_reference', '=', False)],
                           order='measured_at desc, id desc')
        seen = set()
        current = self.browse()
        for row in rows:
            key = row._measurement_key()
            if key in seen:
                continue
            seen.add(key)
            current |= row
        return current

    # ── Summary ───────────────────────────────────────────────────────────

    @api.model
    def _summarise(self, rows):
        """Two-layer summary of a measurement set.

        - primary = lxd_container + postgres_db + filestore_s3 (recorded
          attachment size; the bucket size is a deviation, not a summand)
        - backup  = borg_db + borg_container + restic_filestore
        - total   = primary + backup, always labelled as "backup is a copy"

        Missing artefacts are reported as missing — never as 0 in a total
        that pretends to be complete.
        """
        rows = rows.filtered(lambda r: not r.legacy_reference)
        primary = rows.filtered(lambda r: r.layer == 'primary')
        backup = rows.filtered(lambda r: r.layer == 'backup')

        primary_bytes = sum(primary.mapped('bytes_used'))
        backup_bytes = sum(backup.mapped('bytes_used'))
        estimated_bytes = sum(
            rows.filtered(lambda r: r.method == 'estimated').mapped('bytes_used'))

        present = set(rows.mapped('artifact'))
        missing = sorted(set(ARTIFACT_LAYER) - present)

        deviations = {}
        for row in rows.filtered(lambda r: r.artifact in DEVIATION_ARTIFACTS):
            if not row.bytes_secondary:
                continue
            deviations.setdefault(row.artifact, 0.0)
            deviations[row.artifact] += row.deviation_gb

        return {
            'primary_gb': round(primary_bytes / GB, 2),
            'backup_gb': round(backup_bytes / GB, 2),
            'total_gb': round((primary_bytes + backup_bytes) / GB, 2),
            'estimated_gb': round(estimated_bytes / GB, 2),
            'estimated_ratio': (
                round(estimated_bytes / (primary_bytes + backup_bytes), 3)
                if (primary_bytes + backup_bytes) else 0.0),
            'artifacts_present': sorted(present),
            'artifacts_missing': missing,
            'is_complete': not missing,
            'deviations_gb': deviations,
            'row_count': len(rows),
        }

    # ── Collection entry point (cron.task) ────────────────────────────────

    @api.model
    def _cron_borg_archive_cache(self):
        """Read the Borg archive cache the host-side job has built.

        THE GROVJOB IS NOT HERE (2026-12-14, openspec
        borg-cache-host-side-json). `borg info <repo>::<archive>` costs ~17 s
        and takes an exclusive repository lock, so the heavy pass runs as a
        cron job ON THE BORG HOST (`borg-archive-cache.sh`, 10:15) and writes
        `/var/lib/storage-info/borg-totals.json`. This task only READS that
        small aggregate (via `storage.borg_totals`) — seconds, not minutes.

        Runs BEFORE `storage_collect` (sequence 25 vs 30) so the collection
        reads a warm cache.

        Returns the `cron_tick` run-result contract: `count` = archives
        measured in the last host run, `remaining` = archives still uncached
        (`archives_total - measured_archives`). When the aggregate is missing
        the remainder is LEFT OUT — an unknown remainder is not zero.
        """
        borg_host = self.env['ir.config_parameter'].sudo().get_param(
            'saltstack_storage.borg_host', '') or 'tull1'
        api = self.env['saltstack.api']

        # The aggregate is per (host, kind, subject). Ask the borg host for
        # one container's total; the cache metadata rides along in the same
        # reply, so one call is enough.
        try:
            raw = api.salt_call('local', borg_host, 'storage.borg_totals',
                                borg_host, borg_host, timeout=120)
            res = json.loads(raw) if isinstance(raw, str) else raw
            payload = (res.get('return') or [{}])[0].get(borg_host) or {}
            rows = payload.get('borg_total') or []
            row = rows[0] if rows else {}
        except Exception as exc:  # noqa: BLE001
            _logger.warning('Borg totals read failed: %s', exc)
            return {
                'result': {'failed': 1,
                           'summary': 'borg totals read failed'},
                'metrics': {'borg_host': borg_host,
                            'error': str(exc)},
            }

        archives_total = row.get('archives_total')
        measured_archives = row.get('measured_archives')
        measured_now = row.get('measured_now')
        if archives_total is None or measured_archives is None:
            # No aggregate yet (host job has not run). Do not claim 0.
            return {
                'result': {'count': 0, 'failed': 0,
                           'summary': 'no borg archive cache yet'},
                'metrics': {'borg_host': borg_host},
            }

        remaining = max(0, int(archives_total) - int(measured_archives))
        count = int(measured_now or 0)
        _logger.info(
            'Borg archive cache: %s measured, %s remaining (read)',
            measured_archives, remaining)
        return {
            'result': {
                'count': count,
                'failed': 0,
                'remaining': remaining,
                'summary': '%d archives cached, %d remaining' % (
                    measured_archives, remaining),
            },
            'metrics': {
                'borg_host': borg_host,
                'archives_total': int(archives_total),
                'measured_archives': int(measured_archives),
                'unmapped': row.get('unmapped'),
            },
        }

    @api.model
    def action_cron_check_storage_age(self):
        """Vakt: har lagringsmätningen uppdaterats nyligen? (T/51562)

        Mäter RESULTATET (max measured_at), inte att jobbet kördes. Samma
        princip som `action_cron_check_sync_age` i saltstack — skillnaden
        som saknades 2026-12-13: svepet stod still i 21 timmar med
        failure_count=0.
        """
        from datetime import timedelta

        # Svepet går hour-cadence. 2x intervallet = 2 h; men en full runda
        # över hela fleetet tar ~5 timmar, så en enskild minion kan vara
        # upp till 7 h gammal med god marginal (godkänt beslut 2026-12-11).
        # Tröskeln är därför 24 h — det larmar först när något är RIKTIGT
        # fel, inte vid normal eftersläpning.
        threshold_hours = int(self.env['ir.config_parameter'].sudo().get_param(
            'saltstack_storage.storage_age_alert_hours', '24') or 24)

        newest = self.search([('legacy_reference', '=', False)],
                             order='measured_at desc', limit=1)
        newest_at = newest.measured_at if newest else False
        cutoff = fields.Datetime.now() - timedelta(hours=threshold_hours)

        Alert = self.env['saltstack.alert']
        trigger = 'Lagringsmätningen har stannat'

        if newest_at and newest_at >= cutoff:
            # Färskt igen — stäng ett tidigare larm.
            stale = Alert.search([
                ('resolved', '=', False),
                ('normalized_trigger', '=', trigger.lower()),
            ])
            if stale:
                stale.write({'resolved': True})
                _logger.info('Lagringsmätningen är färsk igen — stängde %s '
                             'larm', len(stale))
            return {'stale': False, 'newest': str(newest_at),
                    'threshold_hours': threshold_hours,
                    'resolved_alerts': len(stale)}

        existing = Alert.search([
            ('resolved', '=', False),
            ('normalized_trigger', '=', trigger.lower()),
        ], limit=1)
        if not existing:
            Alert.create({
                # INGEN källa: source är ett Selection som basmodulen lämnar
                # tomt (samma fälla som action_cron_check_sync_age).
                'source': False,
                'category': 'process',
                'severity': 12,
                'trigger_name': trigger,
                'description': (
                    'Senaste lagringsmätningen: %s. Tröskel: %s h. '
                    'Svepet (storage_collect) kanske kör men skriver inget — '
                    'kontrollera last_run och failure_count på cron.task.'
                    % (newest_at or '(aldrig)', threshold_hours)),
                'timestamp': fields.Datetime.now(),
                'last_occurrence': fields.Datetime.now(),
            })
        return {'stale': True, 'newest': str(newest_at or ''),
                'threshold_hours': threshold_hours,
                'alert_created': not bool(existing)}

    @api.model
    def _cron_collect_all(self):
        """Collect measurements for every active minion.

        This is the `cron.task` entry point (`storage_collect`, cadence
        `week`). Failures are isolated per minion: one unreachable host must
        not stop the fleet.

        THREE FIXES 2026-11-13 — the sweep had never completed since it was
        created 2026-10-20. `last_run` stayed NULL and `failure_count` 0,
        because `_run_locked_task` cannot write the failure record once the
        transaction is dead: the task looked "never run" instead of "failed".

        1. `write_odoo_stats=False`. The sweep used to write `salt.minion`
           for every minion, competing with `minion_sync` for the same row
           lock. `minion_sync` holds it 121-157 s; `lock_timeout` is 10 s.
           Measured in production 2026-11-12 14:47-14:51: four
           `canceling statement due to lock timeout / while updating tuple
           (N,M) in relation "salt_minion"`. `minion_sync` owns those
           fields; the sweep only measures.

        2. `invalidate_model()` instead of `invalidate_all()`. The latter
           flushes the WHOLE transaction; when the savepoint had already
           rolled back it raised a second SerializationFailure that
           REPLACED the original error and escaped the per-minion
           isolation. Same trap fixed 2026-10-21 in `salt_minion_sync.py`
           and in `salt_minion.py`.

        3. `SET LOCAL lock_timeout = '2s'` per minion. A row lock should
           cost one minion, not the sweep. `SET LOCAL` is
           transaction-local and does not leak through the connection
           pool. 2 s is generous for a normal UPDATE (milliseconds) and
           short enough that 157 minions cannot accumulate minutes of
           waiting.
        """
        # CURSOR ÖVER FLERA KÖRNINGAR (2026-11-18).
        #
        # Mätt: ett `storage.info` tar 28,6 s. Med 164 minions är hela svepet
        # ~78 minuter — men Odoos `limit_time_real` dödar workern efter 20.
        # Svepet kom därför aldrig igenom, `last_run` sattes aldrig, och
        # `storage_collect` blockerade hour-ticken varje vecka.
        #
        # Nu: en tidsbudget per körning (`storage_collect_budget_seconds`,
        # default 600 s = 10 min) och en sparad cursor
        # (`saltstack_storage.collect_cursor`) som håller minion-NAMNET där
        # förra körningen slutade. Nästa veckotick fortsätter där.
        #
        # Varför namn och inte id: sorteringen är på `name`, och ett id kan
        # försvinna mellan körningarna. Namnet är stabilt och sorteringen
        # deterministisk, så `name > cursor` ger exakt nästa svep utan
        # dubbletter och utan hål.
        #
        # När sista minionen är mätt nollställs cursorn, så nästa vecka
        # börjar om från början.
        Param = self.env['ir.config_parameter'].sudo()
        budget = int(Param.get_param(
            'saltstack_storage.storage_collect_budget_seconds', '420') or 420)
        cursor = Param.get_param('saltstack_storage.collect_cursor', '') or ''

        domain = [('active', '=', True)]
        if cursor:
            domain.append(('name', '>', cursor))
        minions = self.env['salt.minion'].search(domain, order='name')

        if not minions and cursor:
            # Cursorn pekade förbi sista minionen (fleet krympte) — börja om.
            _logger.info(
                'Storage collection: cursorn %r ligger efter sista minionen '
                '— börjar om från början', cursor)
            Param.set_param('saltstack_storage.collect_cursor', '')
            cursor = ''
            minions = self.env['salt.minion'].search(
                [('active', '=', True)], order='name')

        done, failed = 0, []
        objects = []
        last_name = cursor
        started = time.monotonic()
        for minion in minions:
            # HOPPA OVER OFFLINE-MINIONER (T/12492, 2026-12-12).
            # storage.info mot en minion som inte svarar kostar HELA
            # timeouten (180 s). Matt: 7-9 minioner per 900 s-budget.
            age_h = (
                (fields.Datetime.now() - minion.last_seen).total_seconds()
                / 3600.0 if minion.last_seen else 9999.0)
            if age_h > 2.0:
                last_name = minion.name
                _logger.info(
                    'Storage collection: hoppar over %s (offline, last_seen '
                    '%.1f h sedan)', minion.name, age_h)
                continue
            if time.monotonic() - started >= budget:
                # Budgeten slut: spara cursorn och fortsätt nästa gång.
                _logger.info(
                    'Storage collection: tidsbudgeten (%ss) nådd efter %s '
                    'minions — fortsätter från %r nästa körning',
                    budget, done, last_name)
                break
            minion_started = time.monotonic()
            try:
                with self.env.cr.savepoint():
                    self.env.cr.execute("SET LOCAL lock_timeout = '2s'")
                    # archive_stats=0 (T/51562): cachen ägs av
                    # `borg_archive_cache` (sequence 25). Att mäta per arkiv
                    # här kostade 75-120 s PER ARKIV och tog svepet till
                    # 372 s/minion — budgeten var 600 s.
                    minion._collect_storage_measurements(
                        write_odoo_stats=False, archive_stats=0)
                done += 1
                last_name = minion.name
                objects.append({
                    'model': 'salt.minion', 'id': minion.id,
                    'role': 'updated',
                    'detail': '%.1f s' % (time.monotonic() - minion_started),
                })
            except Exception as exc:  # noqa: BLE001 — isolate per minion
                # `invalidate_model()`, NOT `invalidate_all()`: the latter
                # flushes every pending write in the transaction and, when
                # the savepoint is already rolled back, raises a second
                # SerializationFailure that escapes this handler and kills
                # the whole sweep. The savepoint has already discarded this
                # minion's writes; dropping the stale cache is enough.
                self.env['saltstack.storage.measurement'].invalidate_model()
                _logger.warning(
                    'Storage collection failed for %s: %s', minion.name, exc)
                failure = '%s: %s' % (minion.name, exc)
                failed.append(failure)
                objects.append({
                    'model': 'salt.minion', 'id': minion.id,
                    'role': 'failed', 'detail': failure,
                })
                # Även ett misslyckat försök flyttar cursorn: annars står
                # svepet still på en permanent trasig värd för evigt.
                last_name = minion.name

        remaining = self.env['salt.minion'].search_count(
            [('active', '=', True), ('name', '>', last_name or '')])
        if remaining:
            Param.set_param('saltstack_storage.collect_cursor', last_name)
        else:
            # Klart — nollställ så nästa vecka börjar om.
            Param.set_param('saltstack_storage.collect_cursor', '')

        _logger.info(
            'Storage collection: %s minions measured, %s failed, %s '
            'remaining%s', done, len(failed), remaining,
            '' if remaining else ' (klart — cursorn nollställd)')
        # `cron_tick` run-result contract (design D3/D4): one object row per
        # minion the run touched — that is the list a technician wants
        # ("which minions did this sweep measure?"). The cursor is kept in
        # `metrics` so a sweep can be followed across runs.
        return {
            'result': {
                'count': done,
                'failed': len(failed),
                'remaining': remaining,
                'summary': '%d measured, %d failed, %d remaining' % (
                    done, len(failed), remaining),
            },
            'metrics': {'cursor': last_name},
            'objects': objects,
        }
