# functions_control_center.py
"""
The refresh of the figures Control Center keeps for users, groups and public workspaces.

The scheduled refresh and the **Refresh data** button both run ``refresh_control_center_metrics``.
"""

import logging
from datetime import datetime, timezone

from config import cosmos_groups_container, cosmos_public_workspaces_container, cosmos_user_settings_container
from functions_appinsights import log_event
# The schedule rules are pure and live in functions_control_center_schedule, so the
# admin settings normalizer can share them without importing config.
from functions_control_center_schedule import calculate_next_control_center_auto_refresh_run
from functions_debug import debug_print
from functions_settings import get_settings, update_settings


def _refresh_records(kind, records, enhance):
    """Recalculate and store the figures of each record. Returns ``(refreshed, failed)``."""
    refreshed = failed = 0
    for record in records:
        try:
            # On an error of its own ``enhance`` gives back the record it was given.
            done, error_type = enhance(record, force_refresh=True) is not record, None
        except Exception as error:
            done, error_type = False, type(error).__name__
        if done:
            refreshed += 1
            continue
        failed += 1
        log_event(
            '[CONTROL_CENTER] The figures of a record could not be refreshed.',
            extra={'kind': kind, 'record_id': record.get('id'), 'error_type': error_type}, level=logging.WARNING,
        )
    return refreshed, failed


def refresh_control_center_metrics():
    """Recalculate the stored figures of every user, group and public workspace, one after the other.

    Returns ``refreshed_<kind>`` and ``failed_<kind>`` for ``users``, ``groups`` and
    ``public_workspaces``. When groups or public workspaces cannot be listed, the others are
    refreshed all the same.
    """
    # Loaded here, so that the schedule can be read without the modules that calculate the figures.
    from functions_control_center_metrics import (
        enhance_group_with_activity,
        enhance_public_workspace_with_activity,
        enhance_user_with_activity,
    )

    counts = {}
    for kind, container, query, enhance in (
        ('users', cosmos_user_settings_container,
         'SELECT c.id, c.email, c.display_name, c.lastUpdated, c.settings FROM c', enhance_user_with_activity),
        ('groups', cosmos_groups_container, 'SELECT * FROM c', enhance_group_with_activity),
        ('public_workspaces', cosmos_public_workspaces_container, 'SELECT * FROM c',
         enhance_public_workspace_with_activity),
    ):
        try:
            records = list(container.query_items(query=query, enable_cross_partition_query=True))
        except Exception as error:
            if kind == 'users':
                raise
            log_event(
                '[CONTROL_CENTER] Records could not be listed for the refresh.',
                extra={'kind': kind, 'error_type': type(error).__name__}, level=logging.ERROR,
            )
            records = []
        debug_print(f'[CONTROL_CENTER] Refreshing the figures of {len(records)} {kind}.')
        refreshed, failed = _refresh_records(kind, records, enhance)
        counts[f'refreshed_{kind}'], counts[f'failed_{kind}'] = refreshed, failed
        debug_print(f'[CONTROL_CENTER] Refreshed {refreshed} {kind}, {failed} failed.')
    return counts


def execute_control_center_refresh(manual_execution=False):
    """
    Refresh the stored figures, then record when that was and when the next scheduled run is.

    Args:
        manual_execution: True if triggered manually, False if scheduled

    Returns:
        dict: ``success``, ``error``, ``manual_execution`` and the counts of ``refresh_control_center_metrics``
    """
    results = {
        'success': True, 'error': None, 'manual_execution': manual_execution,
        **{f'{outcome}_{kind}': 0 for kind in ('users', 'groups', 'public_workspaces')
           for outcome in ('refreshed', 'failed')},
    }
    try:
        results.update(refresh_control_center_metrics())

        # Update admin settings with refresh timestamp and calculate next run time
        try:
            settings = get_settings()
            if settings:
                current_time = datetime.now(timezone.utc)
                settings_updates = {'control_center_last_refresh': current_time.isoformat()}
                if settings.get('control_center_auto_refresh_enabled', True):
                    next_run = calculate_next_control_center_auto_refresh_run(settings, current_time=current_time)
                    settings_updates['control_center_auto_refresh_next_run'] = next_run.isoformat()
                else:
                    settings_updates['control_center_auto_refresh_next_run'] = None
                if not update_settings(settings_updates):
                    results.update(success=False, error='Unable to save Control Center refresh settings.')
            else:
                results.update(success=False, error='Unable to load Control Center refresh settings.')
        except Exception as settings_error:
            results.update(success=False, error='Unable to save Control Center refresh settings.')
            log_event(
                '[CONTROL_CENTER] The refresh settings could not be saved.',
                extra={'error_type': type(settings_error).__name__}, level=logging.ERROR,
            )

        log_event('control_center_refresh', extra=dict(results))
        return results

    except Exception as e:
        log_event(
            '[CONTROL_CENTER] The refresh failed.',
            extra={'error_type': type(e).__name__}, level=logging.ERROR, exceptionTraceback=True,
        )
        results.update(success=False, error=str(e))
        return results
