# Copyright (C) 2026 Vertel Sverige AB (<https://vertel.se>).
"""Sync hook: collect storage measurements after the minion sync.

The hook is deliberately a separate file so the base sync stays untouched
and readable. It is called from `action_sync_all_minions()` in a try/except:
a failing measurement must never affect status, registration or
deactivation.
"""

import logging
import time

from odoo import models

_logger = logging.getLogger(__name__)

#: Wall-clock budget for the storage hook inside the sync, in seconds.
#:
#: WHY THIS EXISTS (2026-12-08, T/12492). The hook used to measure EVERY
#: active minion with no budget at all. One `storage.info` call costs ~28 s,
#: so 168 minions took ~78 minutes — inside a cron worker whose
#: `limit_time_real` is 1200 s (20 min). The worker was killed mid-run every
#: hour:
#:
#:     WorkerCron (…) timeout after 1200s      ← 2026-12-07 19:38, 20:38, …
#:
#: The kill rolled back the ENTIRE sync transaction, including every
#: `last_sync`/`last_seen` write it had already made. Result: `minion_sync`
#: reported `ok` (the storage hook swallowed its own error) while the registry
#: froze at 2026-10-29 — for 39 days, while the fleet was healthy.
#:
#: The dedicated `storage_collect` task already solves this correctly with a
#: cursor + budget. The hook does not need to duplicate it: it measures a
#: BOUNDED slice per sync and lets the task do the rest. A short hook cannot
#: be killed, so it cannot roll back the sync.
_HOOK_BUDGET_SECONDS = 120


class SaltMinionSyncStorage(models.Model):
    _inherit = 'salt.minion'

    def action_sync_all_minions(self):
        """Base sync, then the storage hook — never the other way around.

        The base result is computed first and returned unchanged. Storage
        collection runs afterwards inside `_sync_storage_measurements()`,
        which isolates every failure. A broken measurement therefore cannot
        change `created`/`updated`/`deactivated`, and cannot roll back the
        sync transaction.

        The hook is BUDGETED (2026-12-08, T/12492): see
        `_HOOK_BUDGET_SECONDS`. An unbudgeted hook ran ~78 minutes inside a
        1200 s worker, got killed, and rolled back the whole sync — the
        registry froze for 39 days without a single failed cron run.
        """
        result = super().action_sync_all_minions()
        if not isinstance(result, dict) or result.get('error'):
            return result
        try:
            with self.env.cr.savepoint():
                synced = self.search([('active', '=', True)])
                self._sync_storage_measurements(synced)
        except Exception as exc:  # noqa: BLE001 — the sync already succeeded
            _logger.warning(
                'Storage collection after sync failed (sync result kept): %s',
                exc)
        return result

    def _sync_storage_measurements(self, minions):
        """Collect measurements for the given minions, best-effort.

        Controlled by the `saltstack_storage.enabled` setting. Errors are
        logged per minion and never propagated — the caller's sync result is
        the answer to "did the sync work", and storage is not part of it.

        BUDGETED (2026-12-08, T/12492). Stops after `_HOOK_BUDGET_SECONDS`
        wall-clock and leaves the rest to the dedicated `storage_collect`
        task. Measuring the whole fleet here is what killed the cron worker
        and rolled back the sync; a bounded hook cannot do that.
        """
        enabled = self.env['ir.config_parameter'].sudo().get_param(
            'saltstack_storage.enabled', 'True')
        if str(enabled).lower() in ('false', '0', ''):
            return {'skipped': 'disabled'}

        started = time.monotonic()
        measured, failed, skipped = 0, [], 0
        for minion in minions:
            if time.monotonic() - started >= _HOOK_BUDGET_SECONDS:
                # Budget spent — `storage_collect` continues from its cursor.
                # Logged at INFO, not WARNING: this is the designed behaviour,
                # not a fault.
                skipped = len(minions) - measured - len(failed)
                _logger.info(
                    'Storage hook: budget (%ss) reached after %s minions — '
                    'leaving %s to storage_collect',
                    _HOOK_BUDGET_SECONDS, measured, skipped)
                break
            try:
                with self.env.cr.savepoint():
                    minion._collect_storage_measurements()
                measured += 1
            except Exception as exc:  # noqa: BLE001 — isolate per minion
                # NOTE (2026-10-21): no env.invalidate_all() here. It flushes
                # every pending write in the transaction, so when the outer
                # savepoint was already rolled back it raised a SECOND
                # SerializationFailure and the "isolated" failure escaped all
                # the way to the UI. The savepoint has already discarded this
                # minion's writes; the caller's cache invalidation is enough.
                _logger.warning(
                    'Storage measurement failed during sync for %s: %s',
                    minion.name, exc)
                failed.append(minion.name)
        return {'measured': measured, 'failed': failed, 'skipped': skipped}
