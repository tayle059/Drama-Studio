"""Read-only visual shot-strip presentation without persistence or Gradio."""

from __future__ import annotations

import html
from typing import Any, Mapping, Sequence


def render_shot_strip(
    shots: Sequence[Mapping[str, Any]] | None,
    *,
    selected: str | None = None,
    empty_message: str | None = None,
) -> str:
    """Render normalized shot cards for fast episode review."""
    shots = [item for item in (shots or []) if isinstance(item, Mapping)]
    if not shots:
        message = empty_message or "No active shots yet. Build coverage in Story &amp; Queue."
        return f'<div style="padding:16px;border:1px dashed #475569;border-radius:12px;color:#94a3b8">{message}</div>'
    colors = {
        "rendered": ("#14532d", "#4ade80"),
        "ready": ("#1e3a8a", "#93c5fd"),
        "draft": ("#334155", "#cbd5e1"),
        "error": ("#7f1d1d", "#fb7185"),
    }
    cards = []
    for index, shot in enumerate(shots, start=1):
        shot_id = str(shot.get("id", f"shot_{index:03d}"))
        state = str(shot.get("status", "draft") or "draft").casefold()
        _, border = colors.get(state, ("#334155", "#cbd5e1"))
        is_selected = str(selected or "") == shot_id
        thumb = str(shot.get("thumbnail", "") or "")
        if thumb:
            media = f'<img src="{html.escape(thumb, quote=True)}" alt="Shot {html.escape(shot_id)} storyboard" style="width:100%;height:132px;object-fit:cover;border-radius:8px;background:#0f172a" />'
        else:
            media = '<div style="height:132px;border-radius:8px;background:#0f172a;display:flex;align-items:center;justify-content:center;color:#64748b;font-size:12px">No planning frame</div>'
        dialogue = str(shot.get("dialogue", "") or "").strip()
        dialogue = (dialogue[:76] + "…") if len(dialogue) > 76 else dialogue
        review_rating = str(shot.get("review_rating", "Unrated") or "Unrated")
        cut = "In cut" if shot.get("include_in_cut", True) else "Coverage only"
        try:
            duration = float(shot.get("duration_seconds", 0) or 0)
        except (TypeError, ValueError):
            duration = 0.0
        style = f"border:2px solid {border};" if is_selected else "border:1px solid #334155;"
        cards.append(
            f'<article style="{style}background:#111827;border-radius:12px;padding:10px;min-width:220px;flex:1 1 220px;max-width:320px">'
            f"{media}"
            '<div style="display:flex;justify-content:space-between;gap:8px;align-items:baseline;margin-top:8px">'
            f'<strong style="color:#f8fafc">{index:02d} · {html.escape(shot_id)}</strong>'
            f'<span style="color:{border};font-size:11px;font-weight:700">{html.escape(state.title())}</span></div>'
            f'<div style="color:#cbd5e1;font-size:12px;margin-top:4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">{html.escape(str(shot.get("scene", "Untitled scene")))}</div>'
            f'<div style="color:#94a3b8;font-size:11px;margin-top:5px">{duration:.1f}s · {html.escape(cut)} · Review: {html.escape(review_rating)}</div>'
            f'<div style="color:#e2e8f0;font-size:12px;margin-top:6px;min-height:30px">{html.escape(dialogue or "No spoken line")}</div>'
            "</article>"
        )
    rendered = sum(str(item.get("status", "")).casefold() == "rendered" for item in shots)
    return (
        '<div style="background:#0f172a;border:1px solid #334155;border-radius:14px;padding:14px;font-family:system-ui,-apple-system,Segoe UI,sans-serif">'
        '<div style="display:flex;justify-content:space-between;align-items:baseline;gap:12px;margin-bottom:10px">'
        '<strong style="font-size:16px;color:#f8fafc">Visual shot strip</strong>'
        f'<span style="font-size:12px;color:#94a3b8">{rendered}/{len(shots)} rendered · {len(shots)} active shots</span></div>'
        f'<div style="display:flex;flex-wrap:wrap;gap:10px">{"".join(cards)}</div>'
        '<div style="font-size:11px;color:#64748b;margin-top:10px">Select a shot below to edit its direction, takes, voice, and camera recipe. Cards show saved storyboard or review evidence when available.</div>'
        "</div>"
    )
