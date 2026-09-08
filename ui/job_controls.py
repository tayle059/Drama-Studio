"""Pure decisions for the shared guided-workflow job controls.

The Gradio shell owns component construction. This module only translates
persisted run facts into the four safe actions that should be visible beside
the shared job bar, so the desktop shell and tests can reuse the same rule.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any


ACTIVE_STATES = frozenset({'running', 'pausing', 'paused', 'stopping'})
PARENT_KINDS = frozenset({'production_pipeline', 'story_package'})
RECOVERABLE_STATES = frozenset({'failed', 'interrupted', 'stopped'})


def job_controls_decision(
    runs: Iterable[Mapping[str, Any]] | None = None,
    *,
    active_provider_job: bool = False,
    parent_run_live: bool = True,
    resumable_production: bool = False,
) -> dict[str, Any]:
    """Return visibility and labels for the shared job-control row.

    ``parent_run_live`` is supplied only for the newest active parent run.
    A persisted parent with a start timestamp but no live marker belongs to a
    previous session and is offered as recovery instead of as an active run.
    """
    records = [item for item in (runs or []) if isinstance(item, Mapping)]
    active_run = next(
        (item for item in reversed(records) if str(item.get('status', '') or '').casefold() in ACTIVE_STATES),
        None,
    )
    if active_run:
        kind = str(active_run.get('kind', '') or '').casefold()
        if kind in PARENT_KINDS and str(active_run.get('started_at', '') or '').strip() and not parent_run_live:
            active_run = None
    if active_run:
        status = str(active_run.get('status', '') or '').casefold()
        return {
            'visible': True,
            'pause': status in {'running', 'pausing'},
            'resume': status in {'paused', 'pausing', 'stopping'},
            'stop': True,
            'fix': False,
            'fix_label': 'Fix automatically',
        }
    if active_provider_job:
        return {
            'visible': True,
            'pause': True,
            'resume': False,
            'stop': True,
            'fix': False,
            'fix_label': 'Fix automatically',
        }

    latest = records[-1] if records else None
    needs_recovery = bool(
        resumable_production
        or (
            latest
            and str(latest.get('status', '') or '').casefold() in RECOVERABLE_STATES
        )
    )
    if needs_recovery:
        return {
            'visible': True,
            'pause': False,
            'resume': False,
            'stop': False,
            'fix': True,
            'fix_label': 'Resume production' if resumable_production else 'Fix automatically',
        }
    return {
        'visible': False,
        'pause': False,
        'resume': False,
        'stop': False,
        'fix': False,
        'fix_label': 'Fix automatically',
    }

