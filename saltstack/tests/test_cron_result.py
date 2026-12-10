# Copyright (C) 2026 Vertel Sverige AB (<https://vertel.se>).
"""saltstack — the cron tasks' run result follows the cron_tick contract.

Run with: checkmodule -d <db> -m saltstack -t
Covers: `minion_sync` reports the fleet's size (count + pillar metrics) and
never reports a failed sync as a sync of zero minions; `alert_count_backfill`
reports the minion count; `alert_auto_resolve` keeps its three categories in
`metrics` and the sum in `count`.

Why: `cron_tick` stores what the task returns (`cron.task.log.line`). A task
that returns its own private dict shape is logged as opaque context — the
counters an operator filters on stay empty. See
`openspec/changes/cron-task-result-saltstack`.
"""

from datetime import timedelta
from unittest.mock import MagicMock, patch

from odoo import fields
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMinionSyncResult(TransactionCase):
    """`minion_sync` — fleet size as count, pillars as metrics (design D1/D2)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.SaltMinion = cls.env['salt.minion']
        cls.SaltPillar = cls.env['salt.pillar']

    def _sync(self, minion_result, pillar_result):
        """Run `action_cron_sync_all` with both syncs stubbed out."""
        with patch.object(
                type(self.SaltMinion), 'action_sync_all_minions',
                return_value=minion_result), \
                patch.object(
                    type(self.SaltPillar), 'action_sync_from_salt',
                    return_value=pillar_result):
            return self.SaltMinion.action_cron_sync_all()

    def test_sync_reports_count_and_pillars(self):
        """A sync of 3 minions and 5 pillars reports 3 and pillars: 5."""
        result = self._sync(
            {'created': 1, 'updated': 2, 'deactivated': 0, 'total': 3},
            {'created': 2, 'updated': 3, 'deactivated': 0,
             'source_minions': 3})
        self.assertEqual(result['result']['count'], 3)
        self.assertEqual(result['result']['failed'], 0)
        self.assertEqual(result['metrics']['pillars'], 5)
        self.assertIn('3 minions', result['result']['summary'])
        # No object rows: the fleet is not a list anyone clicks through.
        self.assertNotIn('objects', result)

    def test_pillar_error_reported_without_hiding_the_count(self):
        """A pillar failure is `failed: 1`; the minion count stays."""
        result = self._sync(
            {'created': 0, 'updated': 3, 'deactivated': 0, 'total': 3},
            {'error': 'No pillar data from minions'})
        self.assertEqual(result['result']['count'], 3)
        self.assertEqual(result['result']['failed'], 1)
        self.assertEqual(result['metrics']['pillars'], 0)
        self.assertEqual(result['metrics']['pillar_sync_error'],
                         'No pillar data from minions')

    def test_failed_sync_reports_no_count(self):
        """A sync that fell on all retries is not a sync of zero minions."""
        result = self._sync(
            {'error': 'concurrent update — synken kolliderade tre gånger'},
            {'created': 1, 'updated': 0, 'deactivated': 0,
             'source_minions': 1})
        self.assertNotIn('count', result['result'])
        self.assertEqual(result['result']['failed'], 1)
        self.assertEqual(
            result['metrics']['minion_sync_error'],
            'concurrent update — synken kolliderade tre gånger')

    def test_sync_through_the_engine_writes_the_counters(self):
        """The engine's log record carries the counters, not opaque context."""
        task = self.env['cron.task'].search(
            [('technical_name', '=', 'minion_sync')], limit=1)
        self.assertTrue(task, 'minion_sync is not registered')
        with patch.object(
                type(self.SaltMinion), 'action_sync_all_minions',
                return_value={'created': 0, 'updated': 3, 'deactivated': 0,
                              'total': 3}), \
                patch.object(
                    type(self.SaltPillar), 'action_sync_from_salt',
                    return_value={'created': 2, 'updated': 0,
                                  'deactivated': 0, 'source_minions': 3}):
            task._execute(owner='test', trigger='manual')
        log = self.env['cron.task.log'].search(
            [('task_id', '=', task.id)], order='id desc', limit=1)
        self.assertTrue(log, 'the run produced no log record')
        self.assertEqual(log.result_count, 3)
        self.assertEqual(log.result_json.get('pillars'), 2)


@tagged('post_install', '-at_install')
class TestAlertJobResults(TransactionCase):
    """`alert_count_backfill` and `alert_auto_resolve` (task 2.1/2.2)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Alert = cls.env['saltstack.alert']
        cls.Minion = cls.env['salt.minion']

    def test_backfill_reports_the_minion_count(self):
        """`count` is the number of active minions whose counter was redone."""
        self.Minion.create({'name': 'cron-result-a'})
        self.Minion.create({'name': 'cron-result-b'})
        result = self.Minion.action_cron_backfill_alert_counts()
        self.assertEqual(
            result['result']['count'],
            self.Minion.search_count([('active', '=', True)]))

    def test_auto_resolve_reports_categories_and_sum(self):
        """3 Zabbix + 2 stale info = count 5, with the three keys in metrics.

        Real alert records, not a mock: the rules read `normalized_trigger`,
        `last_occurrence` and `create_date`, and a mocked `search` would hide
        a rule that never matches. The Zabbix API is stubbed — base
        `saltstack` has no `zabbix.api` model (that is `saltstack_zabbix`).
        """
        minion = self.Minion.create({'name': 'cron-result-alerts'})
        # `source` is extended by saltstack_zabbix / saltstack_wazuh via
        # selection_add and is empty in a base install. Widen the selection
        # for the duration of the test so the real rule 1 domain matches.
        # The columns are converted from the selection once, at setup — a
        # later change is not picked up, so the columns are refreshed too.
        def widen_source():
            source_field = type(self.Alert)._fields['source']
            original_selection = source_field.selection
            source_field.selection = (
                original_selection
                + [('zabbix', 'Zabbix'), ('wazuh', 'Wazuh')])
            source_field._selection = source_field.get_values(self.env)
            self.env.flush_all()
            self.env.cr.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'saltstack_alert' "
                "AND udt_name = 'varchar'")
            for (column,) in self.env.cr.fetchall():
                self.env.cr.execute(
                    'ALTER TABLE saltstack_alert ALTER COLUMN "%s" '
                    'TYPE varchar' % column)
            return source_field, original_selection

        source_field, original_selection = widen_source()
        self.addCleanup(setattr, source_field, 'selection',
                        original_selection)
        zabbix_alerts = self.Alert.browse()
        for index in range(3):
            zabbix_alerts |= self.Alert.create({
                'host': minion.id,
                'source': 'zabbix',
                'trigger_name': 'Cron result trigger %s' % index,
                'resolved': False,
            })
        info_alerts = self.Alert.browse()
        for index in range(2):
            info_alerts |= self.Alert.create({
                'host': minion.id,
                'source': 'wazuh',
                'severity': 1,
                'trigger_name': 'Cron result info %s' % index,
                'resolved': False,
            })
        # Rule 1 only resolves alerts with no activity in the last 30 min;
        # rule 2 only those older than 7 days. `create_date` is a magic field
        # and needs a raw write.
        (zabbix_alerts | info_alerts).flush_recordset()
        self.env.cr.execute(
            'UPDATE saltstack_alert SET create_date = %s WHERE id IN %s',
            (fields.Datetime.now() - timedelta(days=30),
             tuple((zabbix_alerts | info_alerts).ids)))
        (zabbix_alerts | info_alerts).invalidate_recordset()

        # Zabbix reports no active problems: every Zabbix alert is recovered.
        # The search is scoped to the alerts this test created — the rules
        # scan the whole table, and other tests leave stale alerts behind.
        # `search` is a model method, so the domain is filtered before the
        # real search runs (a recordset intersection would come too late).
        zabbix_api = MagicMock()
        zabbix_api.zabbix_call.return_value = '[]'
        created = zabbix_alerts | info_alerts
        real_search = type(self.Alert).search

        def scoped_search(model_self, domain, *args, **kwargs):
            domain = list(domain) + [('id', 'in', created.ids)]
            return real_search(model_self, domain, *args, **kwargs)

        def resolve_one(alert_self, alert):
            # Rule 3 selects on `occurrences == 1` and would also catch the
            # info alerts; a real resolve would drop them from rule 2.
            if alert not in created:
                return False
            alert.write({'resolved': True, 'state': 'resolved'})
            return True

        with patch.dict(self.env.registry.models, {
                'zabbix.api': MagicMock(return_value=zabbix_api)}), \
                patch.object(type(self.Alert), 'search', scoped_search), \
                patch.object(type(self.Alert), '_resolve_one',
                             resolve_one):
            result = self.Alert.action_cron_auto_resolve()
        # `kept_alive` was added upstream (T/12748): rule 2/3 may not close an
        # alert Zabbix still reports as active, and the kept count is part of
        # the stats. Assert the three categories, not the whole dict.
        self.assertEqual(
            {k: result['metrics'][k] for k in
             ('zabbix_recovered', 'stale_info', 'stale_dupes')},
            {'zabbix_recovered': 3, 'stale_info': 2, 'stale_dupes': 0})
        self.assertEqual(result['result']['count'], 5)

    def test_auto_resolve_with_nothing_to_do_reports_zero(self):
        """No stale alerts is a count of 0 — a real, measured zero."""
        with patch.object(type(self.Alert), 'search',
                          return_value=self.env['saltstack.alert']):
            result = self.Alert.action_cron_auto_resolve()
        self.assertEqual(result['result']['count'], 0)
        self.assertEqual(result['metrics']['zabbix_recovered'], 0)
