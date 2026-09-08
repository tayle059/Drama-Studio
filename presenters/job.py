"""Shared AI-job status bar presentation without persistence or Gradio."""

from __future__ import annotations

import html
from typing import Any, Mapping


def render_job_bar(state: Mapping[str, Any] | None = None) -> str:
    """Render a compact status bar from adapter-provided job facts.

    ``variant`` is one of ``idle``, ``working``, or ``warning``. The adapter
    owns run reconciliation and supplies the already-safe plain-language
    title, detail, progress, and state label.
    """
    state = state if isinstance(state, Mapping) else {}
    variant = str(state.get("variant", "idle") or "idle").casefold()
    if variant == "working":
        title = html.escape(str(state.get("title", "AI task") or "AI task"))
        detail = html.escape(str(state.get("detail", "The current AI task is running locally.") or "The current AI task is running locally."))
        percent = max(4, min(100, int(state.get("percent", 18) or 18)))
        state_label = html.escape(str(state.get("state_label", "Working") or "Working"))
        return (
            '<div class="studio-job-bar is-working"><span class="job-dot"></span>'
            f'<div class="job-copy"><strong>{title}</strong><small>{detail}</small></div>'
            f'<div class="job-meter"><span style="width:{percent}%"></span></div>'
            f'<span class="job-state">{state_label}</span></div>'
        )
    if variant == "warning":
        title = html.escape(str(state.get("title", "Production needs attention") or "Production needs attention"))
        detail = html.escape(str(state.get("detail", "Open diagnostics for the recovery action.") or "Open diagnostics for the recovery action.")[:220])
        state_label = html.escape(str(state.get("state_label", "Fix available") or "Fix available"))
        return (
            '<div class="studio-job-bar is-warning"><span class="job-dot"></span>'
            f'<div class="job-copy"><strong>{title}</strong><small>{detail}</small></div>'
            f'<span class="job-state">{state_label}</span></div>'
        )
    title = html.escape(str(state.get("title", "AI production is idle") or "AI production is idle"))
    detail = html.escape(str(state.get("detail", "Your episode is saved. Use the highlighted next action when you are ready.") or "Your episode is saved. Use the highlighted next action when you are ready."))
    state_label = html.escape(str(state.get("state_label", "Ready") or "Ready"))
    return (
        '<div class="studio-job-bar is-idle"><span class="job-dot"></span>'
        f'<div class="job-copy"><strong>{title}</strong><small>{detail}</small></div>'
        f'<span class="job-state">{state_label}</span></div>'
    )
