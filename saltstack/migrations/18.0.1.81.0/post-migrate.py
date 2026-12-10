# Copyright (C) 2026 Vertel Sverige AB (<https://vertel.se>).
"""Recompute salt.minion.state after `faulty` was removed.

Before 18.0.1.81.0 `_compute_state` folded two measures into one: a minion
with any unresolved alert became `faulty`, even when it answered perfectly.
Measured 2026-12-10 (T/12748): 97 minions showed `faulty` while answering, and
the 49 that showed `online` were the ones that had NOT been seen recently —
the numbers were inverted against reality.

`state` now answers only "does the machine answer?" (online/offline). The
alert state lives in `open_alert_count`. `state` is stored, so rows still
carrying the retired `faulty` value must be recomputed against `last_seen`.
"""

import logging

from odoo import api, SUPERUSER_ID

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return

    env = api.Environment(cr, SUPERUSER_ID, {})
    Minion = env['salt.minion']

    minions = Minion.with_context(active_test=False).search([])
    if not minions:
        return

    # Re-run the compute over every row. `_compute_state` only depends on
    # last_seen now, so the retired `faulty` values resolve to online/offline
    # against the current freshness window. Direct assignment inside the
    # compute marks the stored field dirty; flush persists it.
    minions._compute_state()
    env.flush_all()

    remaining = Minion.with_context(active_test=False).search_count(
        [('state', 'not in', ('online', 'offline'))])
    _logger.info(
        'T/12748: recomputed state for %s minions (%s non-online/offline left)',
        len(minions), remaining)
