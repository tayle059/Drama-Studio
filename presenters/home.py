"""Home workspace presentation without persistence or Gradio dependencies."""

from __future__ import annotations

import html
from typing import Any


def render_home(state: dict[str, Any]) -> tuple[str, str, str]:
    """Render the Home hero, next-action label, and five-stage rail."""
    title = html.escape(str(state.get("title", "Start your first episode")))
    subtitle = html.escape(str(state.get("subtitle", "")))
    action = html.escape(str(state.get("action", "Start a new episode")))
    progress = int(state.get("progress", 0) or 0)
    summary = (
        '<section class="home-hero">'
        '<div class="home-kicker">YOUR CURRENT EPISODE</div>'
        f"<h2>{title}</h2>"
        f'<div class="home-next">Next: {action}</div>'
        f"<p>{subtitle}</p>"
        f'<div class="home-meter" aria-label="Episode progress {progress} percent">'
        f'<span style="width:{progress}%"></span></div>'
        f'<div class="home-percent">{progress}% through the creative workflow</div>'
        "</section>"
    )
    stage_cards = []
    for name, ready, detail in state.get("stages", []):
        stage_cards.append(
            f'<div class="home-stage {"is-ready" if ready else "is-waiting"}">'
            f'<span class="home-stage-mark">{"✓" if ready else "·"}</span>'
            f"<div><strong>{html.escape(str(name))}</strong>"
            f"<small>{html.escape(str(detail))}</small></div></div>"
        )
    stage_rail = '<div class="home-stage-rail">' + "".join(stage_cards) + "</div>"
    return summary, str(state.get("action", "Start a new episode")), stage_rail


def render_episode_cards(rows: list[list[Any]], active_code: str = "") -> str:
    """Render the compact episode slate used by Home.

    The presenter receives repository rows rather than loading episodes itself,
    keeping the card layout reusable by a desktop shell and easy to test.
    """
    if not rows:
        return '<div class="episode-card-empty">No episodes yet. Open “Start a new episode” above.</div>'
    cards = []
    for row in rows[-6:]:
        code, title, status, rendered, included, runtime, _, updated = (list(row) + [''] * 8)[:8]
        selected = str(code) == str(active_code) or str(status) == 'Active'
        cards.append(
            f'<article class="episode-card {"is-active" if selected else ""}">'
            f'<div><span>{html.escape(str(code))}</span><strong>{html.escape(str(title))}</strong></div>'
            f'<b>{"Current" if selected else html.escape(str(status))}</b>'
            f'<small>{html.escape(str(rendered))} rendered · {html.escape(str(included))} in cut · {html.escape(str(runtime))}</small>'
            f'<time>{html.escape(str(updated))}</time>'
            '</article>'
        )
    return '<div class="episode-card-grid">' + ''.join(cards) + '</div>'
