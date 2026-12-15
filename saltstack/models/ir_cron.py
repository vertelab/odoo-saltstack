# Copyright (C) 2026 Vertel Sverige AB (<https://vertel.se>).
"""saltstack — ärlig körhistorik-kolumn på `ir.cron`.

Odoos `ir.cron` loggar inte sina körningar. Den sparar bara `lastcall` och
`failure_count` — ingen rad per körning, ingen feltext. `cron.task` har
däremot `cron.task.log` med status och felmeddelande per körning.

Menyn "Alla schemalagda jobb" visar båda schemaläggarna. För att listan
inte ska påstå något den inte vet skriver den ut texten "ingen körhistorik"
på `ir.cron`-raden, i stället för en nolla som ser ut som en mätning
(samma princip som `cron_tick` använder för `last_result_tokens`: tomt
betyder "inte mätt", aldrig 0).
"""

from odoo import fields, models

# Samma sträng som `cron.task` visar när jobbet saknar körningar — de två
# schemaläggarna ska läsa likadant i den gemensamma vyn.
NO_RUN_HISTORY = 'ingen körhistorik'


class IrCronSaltstack(models.Model):
    _inherit = 'ir.cron'

    saltstack_run_history = fields.Char(
        string='Körhistorik',
        compute='_compute_saltstack_run_history',
        help='ir.cron har ingen körlogg. Fältet säger det rakt ut i stället '
             'för att visa en nolla. Körhistorik per körning finns bara för '
             'cron_tick-jobb (cron.task.log).')

    def _compute_saltstack_run_history(self):
        for cron in self:
            if cron.lastcall:
                cron.saltstack_run_history = (
                    'Ingen körhistorik — bara lastcall/felfrekvens')
            else:
                cron.saltstack_run_history = 'Aldrig körd — ingen körhistorik'
