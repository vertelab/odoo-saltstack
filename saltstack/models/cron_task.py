# Copyright (C) 2026 Vertel Sverige AB (<https://vertel.se>).
"""saltstack — senaste körstatus för `cron.task` i den gemensamma vyn.

`cron.task` bär `run_log_count` (antal körningar) men inte senaste
körningens utfall — det ligger i `cron.task.log.status`. Menyn "Alla
schemalagda jobb" visar båda schemaläggarna i en lista, och där behöver
operatören se om senaste körningen gick bra eller inte.

Fältet är beräknat och icke-lagrat: det läses bara i listvyn. Ett jobb
utan körningar får texten "ingen körhistorik" — inte en påhittad status.
"""

from odoo import fields, models

from .ir_cron import NO_RUN_HISTORY


class CronTaskSaltstack(models.Model):
    _inherit = 'cron.task'

    last_log_status = fields.Char(
        string='Senaste status',
        compute='_compute_last_log_status',
        help='Status för den senaste posten i cron.task.log. Saknas '
             'körningar visas "ingen körhistorik".')

    def _compute_last_log_status(self):
        """Slå upp senaste loggposten per uppgift i EN fråga.

        `cron.task.log` har 97 000 rader på produktionsdatabasen (mätt
        2026-12-15) och rensas först efter tre månader. Att söka upp alla
        loggposter och ta första per uppgift i Python vore att läsa in
        tusentals rader per listrendering. `DISTINCT ON (task_id)` gör
        arbetet i databasen och ger högst en rad per uppgift.
        """
        CronTaskLog = self.env['cron.task.log'].sudo()
        labels = dict(CronTaskLog._fields['status'].selection)
        latest = {}
        if self.ids:
            self.env.cr.execute(
                """
                SELECT DISTINCT ON (task_id) task_id, status
                  FROM cron_task_log
                 WHERE task_id = ANY(%s)
                 ORDER BY task_id, run_at DESC, id DESC
                """,
                (list(self.ids),),
            )
            latest = dict(self.env.cr.fetchall())
        for task in self:
            status = latest.get(task.id)
            task.last_log_status = (
                labels.get(status, status) if status else NO_RUN_HISTORY)
