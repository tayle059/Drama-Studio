"""Production workflow graph presentation without persistence or Gradio."""

from __future__ import annotations

import html
from typing import Any, Sequence


def render_workflow_canvas(rows: Sequence[Sequence[Any]] | None, status: str = "") -> str:
    """Build a self-contained, escaped SVG workflow graph from stage rows."""
    rows = list(rows or [])
    if not rows:
        return '<div class="workflow-canvas-empty">Choose or create an episode to view the production graph.</div>'
    palette = {
        "Ready": ("#14532d", "#4ade80"),
        "In progress": ("#78350f", "#fbbf24"),
        "Needs work": ("#7f1d1d", "#fb7185"),
        "Waiting": ("#1e293b", "#94a3b8"),
        "Blocked": ("#450a0a", "#fb7185"),
    }
    width, height = 1200, 430
    card_w, card_h = 260, 132
    positions = [(30 + (index % 4) * 300, 78 + (index // 4) * 176) for index in range(len(rows))]
    pieces = [
        '<div class="workflow-canvas" style="font-family:system-ui,-apple-system,Segoe UI,sans-serif;background:#0f172a;border:1px solid #334155;border-radius:14px;padding:16px;color:#e2e8f0">',
        '<div style="display:flex;justify-content:space-between;align-items:baseline;gap:12px;margin:0 4px 10px">',
        '<strong style="font-size:16px;letter-spacing:.02em">Production graph</strong>',
        f'<span style="font-size:12px;color:#94a3b8">{html.escape(str(status))}</span></div>',
        f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="Production workflow graph" style="display:block;width:100%;height:auto">',
    ]
    for index in range(len(rows) - 1):
        x1, y1 = positions[index]
        x2, y2 = positions[index + 1]
        start_x, start_y = x1 + card_w, y1 + card_h / 2
        end_x, end_y = x2, y2 + card_h / 2
        if y2 > y1:
            start_x, start_y = x1 + card_w / 2, y1 + card_h
            end_x, end_y = x2 + card_w / 2, y2
        pieces.append(
            f'<line x1="{start_x:g}" y1="{start_y:g}" x2="{end_x:g}" y2="{end_y:g}" stroke="#64748b" stroke-width="2" stroke-dasharray="5 4" />'
        )
    for index, row in enumerate(rows):
        name, state, evidence, action = (list(row) + ["", "", "", ""])[:4]
        name = html.escape(str(name))
        state = html.escape(str(state))
        evidence = html.escape(str(evidence))
        action = html.escape(str(action))
        x, y = positions[index]
        fill, stroke = palette.get(str(row[1]), ("#1e293b", "#cbd5e1"))
        pieces.extend([
            f'<g><rect x="{x}" y="{y}" width="{card_w}" height="{card_h}" rx="12" fill="{fill}" stroke="{stroke}" stroke-width="2" />',
            f'<text x="{x + 16}" y="{y + 27}" fill="#ffffff" font-size="16" font-weight="700">{name}</text>',
            f'<text x="{x + 16}" y="{y + 51}" fill="{stroke}" font-size="13" font-weight="700">{state}</text>',
            f'<text x="{x + 16}" y="{y + 77}" fill="#e2e8f0" font-size="12">{evidence[:48]}</text>',
            f'<text x="{x + 16}" y="{y + 101}" fill="#cbd5e1" font-size="11">{action[:48]}</text></g>',
        ])
    pieces.extend([
        "</svg>",
        '<div style="font-size:12px;color:#94a3b8;margin:10px 4px 0">Each node is driven by the saved episode records, provider health, queue state, review decisions, and export gate.</div>',
        "</div>",
    ])
    return "".join(pieces)
