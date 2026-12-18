# Copyright (C) 2026 Vertel Sverige AB (<https://vertel.se>).

import json
import logging
import re

from odoo import api, fields, models

_logger = logging.getLogger(__name__)


def _truncate_detail(text, limit):
    """Korta ned en sammanfattning till en läsbar rubrikdel.

    Klipper på ordgräns och tar bort en hängande avdelare i slutet, så att
    rubriken aldrig slutar mitt i en siffra eller på ett ensamt "|".

    FÄLLA (driftfix 2026-11-13, T/12598): rak ``s[:60]`` gav rubriken
    "... 20 FIM-ändringar i /etc" → avklippt till "... | 5", vilket såg ut
    som en statuskod men var första tecknen av "58 hosts".
    """
    s = (text or "").strip()
    if len(s) <= limit:
        return s
    cut = s[:limit]
    # Klipp på sista ordgränsen om vi inte redan står på en.
    if s[limit:limit + 1] not in ("", " "):
        sp = cut.rfind(" ")
        if sp > limit // 2:
            cut = cut[:sp]
    # Ta bort hängande avdelare/punktuering.
    cut = re.sub(r'[\s|,;:/–-]+$', '', cut)
    return cut + " …"


class SaltRunlog(models.Model):
    """Driftslogg — published run reports (backup, highstate, sync...).

    A machine (e.g. the "restic" or "SaltStack" minion) publishes a
    structured run report to /saltstack/log after each scheduled run.
    Unlike saltstack.alert (Driftslarm — problems needing attention) this
    model stores routine status logs so operators can see "what ran and
    what happened" in one place.
    """

    _name = 'saltstack.runlog'
    _description = 'Driftslogg'
    _order = 'timestamp desc, id desc'

    # ── Identity ────────────────────────────────────────────────────────
    name = fields.Char(
        string='Rubrik',
        compute='_compute_name',
        store=True,
    )
    source = fields.Selection([
        ('restic', 'Restic'),
        ('odoosa', 'Odoo SA'),
        ('dirvish', 'Dirvish'),
        ('lxd-backup', 'LXD-backup'),
        ('kvm', 'KVM-backup'),
        ('github-backup', 'GitHub-backup'),
        ('clicktest', 'ClickTest'),
        ('token', 'Token-åtgång'),
        ('image-build', 'Golden images'),
        ('salt', 'Salt'),
        ('zabbix', 'Zabbix'),
        ('wazuh', 'Wazuh'),
        ('daily', 'Dagens drift'),
        # T/51526 (2026-12-10): de schemalagda jobben — fem motorer, en post.
        # FÄLLAN: ett okänt source-värde skrivs TYST om till 'other', så en
        # ny källa måste läggas till här innan publicisten tas i drift —
        # annars blir posten ofiltrerbar utan att någon märker det.
        ('automation', 'Automation'),
        # T/12805 (2026-12-17): återställningsverifieringen (restic-verify.sh).
        # Utan denna rad skrivs posten TYST om till 'other' — samma fälla som
        # kommentaren ovan varnar för.
        ('restore-test', 'Återställningstest'),
        # T/51571 (2026-12-14): täckningsloggen — går BAKVÄGEN (vad som finns,
        # inte vad som backats). Eget source så den går att filtrera.
        ('coverage', 'Täckning'),
            # 2026-12-18: Strix AI-pentest (söndagskörningen). Eget source så
            # pentest-resultatet går att filtrera — utan raden skrivs posten
            # TYST om till 'other' (samma fälla som kommentaren ovan varnar för).
            ('strix', 'Strix AI-pentest'),
        ('manual', 'Manual action'),
        ('other', 'Other'),
    ], string='Source', default='other',
        help='Source system that published the run. "Manuell åtgärd" is '
             'used for notes written by hand about a change made on a '
             'minion.')
    run_type = fields.Selection([
        ('backup', 'Backup'),
        ('highstate', 'Highstate'),
        ('sync', 'Sync'),
        ('translation', 'Odoo SA'),
        ('security', 'Security'),
        ('test', 'Test'),
        ('image-build', 'Golden images'),
        ('status', 'Status overview'),
        ('change', 'Change'),
        ('other', 'Other'),
    ], string='Run type', default='other')
    host = fields.Char(string='Host')
    minion_id = fields.Many2one(
        'salt.minion',
        string='Minion',
        ondelete='set null',
        index=True,
        help='Minion this run/change belongs to. Set automatically from '
             '"host" when a report is published; can also be set manually '
             'on hand-written notes.',
    )

    # ── Result ──────────────────────────────────────────────────────────
    status = fields.Selection([
        ('ok', 'OK'),
        ('warning', 'Varning'),
        ('error', 'Error'),
    ], string='Status', default='ok')
    summary = fields.Char(string='Sammanfattning')
    raw_log = fields.Text(string='Logg')
    json_payload = fields.Text(string='JSON')
    timestamp = fields.Datetime(string='Timestamp')

    # ── Computed ────────────────────────────────────────────────────────

    @api.depends('host', 'run_type', 'status', 'summary', 'timestamp')
    def _compute_name(self):
        for rec in self:
            run_type = dict(rec._fields['run_type'].selection).get(
                rec.run_type, rec.run_type or '')
            status = dict(rec._fields['status'].selection).get(
                rec.status, rec.status or '?')
            ts = rec.timestamp or rec.create_date
            when = fields.Datetime.to_string(ts)[:16] if ts else ''
            # Visa lokal tid (Europe/Stockholm) i stället för UTC —
            # posterna lagras som naive UTC, så konvertera explicit.
            # (Driftfix 2026-09-10: rubriken visade 04:16 (UTC) när
            # backupen kördes 06:16 lokal tid.)
            try:
                from datetime import datetime
                import pytz
                local = pytz.timezone('Europe/Stockholm')
                when = datetime.strptime(when, '%Y-%m-%d %H:%M') \
                    .replace(tzinfo=pytz.utc).astimezone(local).strftime('%Y-%m-%d %H:%M')
            except Exception:
                pass

            # ── Rubriken (T/12110, 2026-10-14) ──────────────────────────
            #
            # FÅLLA: rubriken var "%s — %s (%s)%s %s" → host, run_type,
            # status, scope, tid. Den sa varken VILKEN källa eller VAD som
            # var fel: "* — Backup (Varning) 2026-10-14 11:36". Man måste
            # öppna posten för att veta om det gällde KVM, LXD eller restic.
            #
            # Nu: källan först (från `source`), sedan sammanfattningen i
            # stället för run_type. Chefen läser en rad och vet vad det är.
            #
            #   KVM-backup — 15 OK / 2 stale  (Varning)  2026-10-14 11:36
            #   LXD-backup — 6 artefakter, alla färska  (OK)  2026-10-14 06:40
            #
            # host utelämnas när den är '*' (samlad hälsa) — den tillför
            # inget när källan redan står först. En riktig värd visas.
            source = dict(rec._fields['source'].selection).get(
                rec.source, rec.source or '')
            label = source or run_type or 'Run'
            if rec.host and rec.host != '*':
                label = '%s (%s)' % (label, rec.host)

            # Omfattning: sammanfattningen är det mest informativa vi har.
            # Korta ned den så rubriken förblir läsbar.
            detail = ''
            if rec.summary:
                import re
                s = rec.summary.strip()
                # Plocka bort en ledande käll-prefix. Tre varianter finns:
                #   "KVM-backup: 17 maskiner ..."          (kolon)
                #   "LXD-backup hälsa: 6 artefakter ..."   (mellanslag + hälsa)
                #   "Wazuh 2026-11-13: 668034 larm ..."    (källa + datum + kolon)
                # Alla ska bort — källan står redan först i rubriken.
                #
                # FÄLLA (driftfix 2026-11-13, T/12598): det gamla regexet
                # krävde kolon DIREKT efter källnamnet. Wazuhs summary har
                # ett datum emellan ("Wazuh 2026-11-13: ..."), så prefixet
                # strippades aldrig → rubriken blev
                #   "Wazuh — Wazuh 2026-11-13: 668034 larm ... | 5 (Error)"
                # med källnamnet två gånger.
                s = re.sub(
                    r'^[A-Za-zÅÄÖåäö0-9_-]+'
                    r'(?:\s+hälsa)?'
                    r'(?:\s+\d{4}-\d{2}-\d{2})?'   # valfritt datum
                    r'\s*:\s*',
                    '', s)
                detail = _truncate_detail(s, 60)

            rec.name = '%s — %s (%s)  %s' % (label, detail, status, when)

    # ── Webhook-processing ──────────────────────────────────────────────

    @api.model
    def _parse_timestamp(self, value):
        """Parse ISO timestamp into Odoo naive Datetime."""
        from datetime import datetime
        if not value:
            return fields.Datetime.now()
        try:
            ts = str(value).replace('Z', '+00:00')
            dt = datetime.fromisoformat(ts)
            if dt.tzinfo:
                dt = dt.astimezone().replace(tzinfo=None)
            return dt.strftime('%Y-%m-%d %H:%M:%S')
        except Exception:
            try:
                return fields.Datetime.to_datetime(value)
            except Exception:
                return fields.Datetime.now()

    @api.model
    def _read_group(self, domain, groupby=(), aggregates=(),
                    having=(), offset=0, limit=None, order=None):
        """Order date groups newest first.

        Odoo falls back to an ascending sort on the group term when no
        ``order`` is given (``models._read_group_orderby``), so grouping
        run logs by day puts the oldest day on top while the records inside
        each group read newest first. The search view cannot express the
        direction: its ``group_by`` context carries no ordering, and the
        web client only sends ``__count`` from the Asc/Desc toggle.

        Setting the order here fixes it for every consumer (list, kanban,
        ``web_read_group``, exports) and survives view edits. An explicit
        ``order`` from the user still wins.
        """
        if order is None:
            date_terms = [
                term for term in groupby
                if ':' in term and term.split(':')[0] == 'timestamp'
            ]
            if date_terms:
                # ``nulls last`` keeps the uncategorised group (records
                # without a timestamp) below the dated ones. PostgreSQL
                # sorts NULLs first under DESC, which would otherwise put
                # that group above the newest day.
                order = ', '.join(
                    '%s desc nulls last' % term for term in date_terms)
        return super()._read_group(
            domain, groupby=groupby, aggregates=aggregates,
            having=having, offset=offset, limit=limit, order=order)

    @api.model
    def _find_minion(self, host):
        """Best-effort lookup of the salt.minion a run belongs to.

        Returns an empty recordset when host is empty or does not match
        exactly one minion. Never raises — a failed lookup must not break
        the webhook.
        """
        if not host:
            return self.env['salt.minion']
        try:
            minion = self.env['salt.minion'].sudo().search(
                [('name', '=', host)], limit=1)
            return minion
        except Exception as e:
            _logger.warning('Driftslogg: minion-uppslag misslyckades för '
                            'host=%s: %s', host, e)
            return self.env['salt.minion']

    @api.model
    def _backfill_minion_id(self):
        """Fill minion_id on existing records from their host (idempotent).

        Safe to re-run: only records with an empty minion_id are touched.
        """
        records = self.sudo().search([('minion_id', '=', False),
                                     ('host', '!=', False)])
        filled = 0
        for rec in records:
            minion = self._find_minion(rec.host)
            if minion:
                rec.minion_id = minion.id
                filled += 1
        _logger.info('Driftslogg: backfill satte minion_id på %s/%s poster',
                     filled, len(records))
        return filled

    @api.model
    def process_webhook(self, payload):
        """Process an incoming run-log payload. Returns result dict."""
        try:
            source = str(payload.get('source', '')).strip()
            run_type = str(payload.get('run_type', '')).strip()
            host = str(payload.get('host', '')).strip()
            status = str(payload.get('status', 'ok')).strip()

            if source not in dict(self._fields['source'].selection):
                source = 'other'
            if run_type not in dict(self._fields['run_type'].selection):
                run_type = 'other'
            if status not in dict(self._fields['status'].selection):
                status = 'ok'

            raw_log = str(payload.get('raw_log', '')) or ''
            # Machine-readable metadata (without the raw log — it is already
            # stored in raw_log and would otherwise be duplicated)
            meta = {k: payload.get(k) for k in (
                'source', 'run_type', 'host', 'status', 'summary',
                'timestamp')}

            record = self.create({
                'source': source,
                'run_type': run_type,
                'host': host,
                'minion_id': self._find_minion(host).id or False,
                'status': status,
                'summary': str(payload.get('summary', ''))[:500],
                'raw_log': raw_log[:200000],
                'json_payload': json.dumps(
                    meta, ensure_ascii=False)[:200000],
                'timestamp': self._parse_timestamp(payload.get('timestamp')),
            })

            _logger.info('Driftslogg: %s/%s från %s status=%s',
                         source, run_type, host or '?', status)
            return {'status': 'ok', 'runlog_id': record.id}
        except Exception as e:
            _logger.exception('Driftslogg-webhook misslyckades: %s', e)
            return {'status': 'error', 'error': str(e)}
