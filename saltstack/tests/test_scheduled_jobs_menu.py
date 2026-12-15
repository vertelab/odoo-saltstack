# Copyright (C) 2026 Vertel Sverige AB (<https://vertel.se>).
"""saltstack — menyn "Alla schemalagda jobb" (T/12800, T/51526 del 2).

Run with: checkmodule -d <db> -m saltstack -t
Covers: att menyn finns i Saltstack-roten och öppnar BÅDA schemaläggarna
(`cron.task` och `ir.cron`), att menyn kräver den grupp som behövs för
`ir.cron` (`base.group_system`), och att historik-kolumnerna är ärliga:
`cron.task` visar senaste körstatus ur `cron.task.log`, `ir.cron` skriver
ut "ingen körhistorik" i stället för en påhittad nolla.

Why: två schemaläggare levde sida vid sida utan en gemensam yta, och
`ir.cron` saknar körlogg. Utan testen kan en framtida menyändring tappa
gruppkravet (operatören får tom lista) eller göra en siffra av en utebliven
mätning.
"""

from odoo.tests.common import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestScheduledJobsMenu(TransactionCase):
    """Menyn i Saltstack-roten visar cron.task och ir.cron tillsammans."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Menu = cls.env['ir.ui.menu']
        cls.root = cls.env.ref('saltstack.menu_saltstack_root')

    def _menu(self, xmlid):
        return self.env.ref('saltstack.%s' % xmlid)

    # ── Menystruktur ────────────────────────────────────────────────────

    def test_menu_exists_under_saltstack_root(self):
        """"Alla schemalagda jobb" ligger i Saltstack-roten."""
        menu = self._menu('menu_saltstack_all_jobs')
        self.assertEqual(menu.parent_id, self.root)

    def test_menu_requires_group_system(self):
        """Menyn kräver base.group_system — ir.cron nekar annars fältet.

        `ir.cron`-listan är kopplad till `base.group_cron` (Settings). En
        meny med bara `saltstack.group_saltstack_officer` skulle visa en tom
        lista för operatören.
        """
        menu = self._menu('menu_saltstack_all_jobs')
        self.assertIn(
            self.env.ref('base.group_system'), menu.groups_id,
            'menyn måste kräva base.group_system, har %s' % (menu.groups_id,))

    def test_submenus_open_both_schedulers(self):
        """Två undermenyer: en mot cron.task, en mot ir.cron."""
        jobs = self._menu('menu_saltstack_all_jobs')
        children = self.Menu.search(
            [('parent_id', '=', jobs.id)], order='sequence, id')
        models = [c.action and c.action.res_model for c in children]
        self.assertEqual(
            models, ['cron.task', 'ir.cron'],
            'undermenyerna ska öppna cron.task först, ir.cron sedan')

    def test_cron_task_action_is_not_module_filtered(self):
        """cron_tick-listan visar ALLA modulers jobb — inte bara saltstacks."""
        action = self._menu('menu_saltstack_all_cron_tasks').action
        self.assertFalse(
            action.domain or '',
            'listan ska inte filtrera på modul, har %r' % (action.domain,))

    def test_untrained_officer_does_not_see_the_menu(self):
        """Saltstack-officer UTAN Settings ser inte menyn (verifierat).

        ir.cron kräver `base.group_system`. En officer som bara har
        `saltstack.group_saltstack_officer` ska inte se ingången — i stället
        för att se menyn och få en tom lista.
        """
        officer = new_test_user(
            self.env, login='t12800_officer',
            groups='base.group_user,saltstack.group_saltstack_officer')
        visible = self.Menu.with_user(officer)._visible_menu_ids()
        menu_id = self._menu('menu_saltstack_all_jobs').id
        self.assertNotIn(
            menu_id, visible,
            'officer utan base.group_system ska inte se "Alla schemalagda '
            'jobb"')

    # ── Kolumner i listvyn ──────────────────────────────────────────────

    def test_cron_task_list_shows_run_history(self):
        """cron.task-listan visar körningsantal och senaste status."""
        view = self.env.ref('saltstack.view_saltstack_all_cron_tasks_list')
        arch = view.arch
        self.assertIn('run_log_count', arch)
        self.assertIn('last_log_status', arch)

    def test_ir_cron_list_shows_honest_history_field(self):
        """ir.cron-listan visar lastcall, failure_count och historiktexten."""
        view = self.env.ref('saltstack.view_saltstack_all_ir_cron_list')
        arch = view.arch
        for field_name in ('lastcall', 'failure_count',
                           'saltstack_run_history'):
            self.assertIn(field_name, arch)

    # ── Ärliga värden ───────────────────────────────────────────────────

    def test_task_without_log_says_no_run_history(self):
        """En cron.task utan loggpost skriver "ingen körhistorik"."""
        task = self.env['cron.task'].create({
            'name': 'T12800 tom uppgift',
            'technical_name': 't12800_no_history',
            'model_name': 'ir.config_parameter',
            'method_name': 'search_read',
            'cadence': 'daily',
        })
        task.invalidate_recordset(['last_log_status'])
        self.assertEqual(task.last_log_status, 'ingen körhistorik')

    def test_task_with_log_shows_latest_status(self):
        """Finns en loggpost visas dess status, inte "ingen körhistorik"."""
        task = self.env['cron.task'].create({
            'name': 'T12800 loggad uppgift',
            'technical_name': 't12800_with_history',
            'model_name': 'ir.config_parameter',
            'method_name': 'search_read',
            'cadence': 'daily',
        })
        self.env['cron.task.log'].create({
            'task_id': task.id,
            'task_name': task.name,
            'status': 'error',
        })
        task.invalidate_recordset(['last_log_status'])
        self.assertEqual(task.last_log_status, 'Error')

    def test_ir_cron_history_field_never_claims_zero(self):
        """ir.cron säger "ingen körhistorik" — aldrig en nolla."""
        cron = self.env['ir.cron'].search([], limit=1)
        self.assertTrue(cron, 'testdatabasen har inga ir.cron-poster')
        self.assertIn('ingen körhistorik', cron.saltstack_run_history)
