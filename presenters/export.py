"""Export workspace presentation without persistence or Gradio dependencies."""

from __future__ import annotations

import html
from typing import Any, Mapping, Sequence


def render_export_delivery_card(
    rows: Sequence[Sequence[Any]] | None,
    *,
    preflight_status: str = "",
    cut_approved: bool = False,
    profile: str = "YouTube landscape · 1080p",
    subtitles: str = "",
    final_filename: str = "",
    final_exists: bool = False,
    empty: bool = False,
) -> str:
    """Render the single delivery decision shown on the default Export view."""
    if empty:
        return '<section class="story-package-card is-empty"><div><span>DELIVERY</span><h3>Create an episode first</h3><p>Your approved cut, subtitle choice, and YouTube preset will appear here.</p></div></section>'
    rows = list(rows or [])
    blockers = [row for row in rows if len(row) >= 4 and str(row[2]) == "Blocked"]
    profile = str(profile or "YouTube landscape · 1080p")
    subtitles = str(subtitles or "")
    if blockers:
        details = "".join(
            f"<li>{html.escape(str(row[0]))}: {html.escape(str(row[3]))}</li>"
            for row in blockers[:3]
        )
        return (
            '<section class="story-package-card is-empty"><div><span>DELIVERY · BLOCKED</span>'
            f'<h3>Fix {len(blockers)} item(s) before export</h3><p>{html.escape(str(preflight_status))}</p>'
            f"<ul>{details}</ul></div></section>"
        )
    if not cut_approved:
        return (
            '<section class="story-package-card is-review"><div><span>DELIVERY · REVIEW GATE</span>'
            '<h3>Approve the cut before delivery</h3>'
            f'<p>{html.escape(profile)} · {html.escape(subtitles)} · Preflight is ready. Open Review and approve the current cut.</p>'
            '</div></section>'
        )
    if final_filename and final_exists:
        return (
            '<section class="story-package-card is-approved"><div><span>DELIVERY READY</span>'
            '<h3>The latest YouTube package is saved</h3>'
            f'<p>{html.escape(profile)} · {html.escape(subtitles)} · {html.escape(final_filename)}</p>'
            '</div></section>'
        )
    return (
        '<section class="story-package-card is-review"><div><span>DELIVERY · READY</span>'
        '<h3>Export the approved episode</h3>'
        f'<p>{html.escape(profile)} · {html.escape(subtitles)} · Preflight passed. Select Export episode to create the video, subtitles, backup, and handoff package.</p>'
        '</div></section>'
    )
