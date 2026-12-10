# Copyright (C) 2026 Vertel Sverige AB (<https://vertel.se>).

"""Regel 2/3 får inte stänga ett Zabbix-problem som fortfarande lever.

Mätt 2026-12-10 (T/12748): Zabbix skickar bara webhook vid NYTT problem,
aldrig recovery. `last_occurrence` fryser därför, och regel 2/3 tittade bara
på ålder/antal. De stängde 168 par som fortfarande var aktiva — `hoary`
HTTP 500 stängdes efter 14 dagar medan problemet levde.

Testet mockar Zabbix-svaret och verifierar att ett gammalt Zabbix-larm som
finns kvar bland aktiva problem BEVARAS, medan ett som inte gör det stängs.
"""

from unittest.mock import patch

from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestAutoResolveZabbixGuard(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.minion = cls.env['salt.minion'].create({
            'name': 'guard-test-minion',
            'active': True,
        })

    def _alert(self, trigger, severity, days_old, occurrences=1):
        from datetime import datetime, timedelta
        old = datetime.now() - timedelta(days=days_old)
        return self.env['saltstack.alert'].create({
            'source': 'zabbix',
            'category': 'other',
            'severity': severity,
            'trigger_name': trigger,
            'host': self.minion.id,
            'timestamp': old,
            'last_occurrence': old,
            'occurrences': occurrences,
        })

    def _run_with_zabbix(self, active_pairs):
        """Kör auto-resolve med ett mockat Zabbix-svar.

        `active_pairs` = set av (host, trigger) som Zabbix säger är aktiva.
        None = Zabbix går inte att fråga.
        """
        Alert = self.env['saltstack.alert']

        def fake_call(method, params):
            import json
            if method == 'problem.get':
                return json.dumps([
                    {'eventid': str(i), 'objectid': str(i), 'name': name}
                    for i, (_h, name) in enumerate(active_pairs or [])
                ])
            if method == 'trigger.get':
                return json.dumps([
                    {'triggerid': str(i),
                     'hosts': [{'host': host}]}
                    for i, (host, _n) in enumerate(active_pairs or [])
                ])
            return json.dumps([])

        with patch.object(type(self.env['zabbix.api']), 'zabbix_call',
                          side_effect=fake_call):
            return Alert.action_cron_auto_resolve()

    def test_active_zabbix_problem_is_kept(self):
        """Ett gammalt larm vars problem LEVER ska inte stängas av regel 2/3."""
        alert = self._alert('Linux: High swap space usage', 2, days_old=20)
        self._run_with_zabbix({('guard-test-minion',
                                'linux: high swap space usage')})
        self.assertFalse(alert.resolved,
                         'Regel 2 stängde ett aktivt Zabbix-problem')

    def test_recovered_zabbix_problem_is_resolved(self):
        """Ett gammalt larm vars problem är BORTA ska stängas."""
        alert = self._alert('Linux: High swap space usage', 2, days_old=20)
        self._run_with_zabbix(set())
        self.assertTrue(alert.resolved,
                        'Regel 2 lämnade ett återhämtat larm öppet')

    def test_no_zabbix_answer_resolves_nothing(self):
        """Kan Zabbix inte frågas får ingenting stängas — en gissning är värre."""
        alert = self._alert('Linux: High swap space usage', 2, days_old=20)
        stats = self._run_with_zabbix(None)
        self.assertFalse(alert.resolved,
                         'Regel 2 stängde utan att veta om problemet lever')
        self.assertGreaterEqual(stats.get('kept_alive', 0), 1)

    def test_non_zabbix_source_still_resolves(self):
        """Regeln gäller bara Zabbix — andra källor stängs som förut."""
        from datetime import datetime, timedelta
        old = datetime.now() - timedelta(days=20)
        alert = self.env['saltstack.alert'].create({
            'source': 'salt',
            'category': 'other',
            'severity': 2,
            'trigger_name': 'Egen vakt',
            'host': self.minion.id,
            'timestamp': old,
            'last_occurrence': old,
            'occurrences': 1,
        })
        self._run_with_zabbix(set())
        self.assertTrue(alert.resolved,
                        'Icke-Zabbix-larm ska fortfarande stängas på ålder')
