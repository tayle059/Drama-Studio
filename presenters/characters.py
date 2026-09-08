"""Characters workspace presentation without persistence or Gradio dependencies.

The application adapter resolves saved references, audio, and shot usage into
small view-model records. This module only formats those records, keeping the
cast/style approval surface reusable by the packaged desktop shell.
"""

from __future__ import annotations

import html
from typing import Any, Mapping


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def render_cast_style_card(
    state: Mapping[str, Any] | None,
    *,
    approval: Mapping[str, Any] | None = None,
    approved: bool = False,
) -> str:
    """Render the cast/style approval checkpoint from adapter facts."""
    if not state:
        return (
            '<section class="story-package-card is-empty"><div><span>CAST &amp; STYLE</span>'
            '<h3>Create an episode first</h3><p>Character identities, voices, and visual continuity will appear here.</p></div></section>'
        )
    state = _mapping(state)
    approval = _mapping(approval)
    if approved:
        state_class, label, detail = "is-approved", "APPROVED", "The cast and style package matches your approval."
    elif approval.get("approved_at"):
        state_class, label, detail = "is-review", "REVIEW CHANGES", "The cast or style changed after approval. Review the current package."
    elif state.get("ready"):
        state_class, label, detail = "is-review", "READY FOR APPROVAL", "Review the identity cards and visual direction, then approve the production look."
    else:
        missing = list(state.get("missing_references", []) or []) or list(state.get("missing_voice_direction", []) or [])
        missing_text = f' · Missing: {", ".join(str(item) for item in missing[:2])}' if missing else ""
        state_class, label, detail = "is-empty", "NEEDS SETUP", f"Add references, voice direction, and the visual look before approval{missing_text}."
    return (
        f'<section class="story-package-card {state_class}">'
        f'<div><span>CAST &amp; STYLE · {html.escape(label)}</span><h3>{html.escape(detail)}</h3>'
        f'<p>{int(state.get("character_count", 0) or 0)} character(s) · {int(state.get("reference_count", 0) or 0)} reference(s) · '
        f'{int(state.get("voice_sample_count", 0) or 0)} voice sample(s) · {int(state.get("look_fields", 0) or 0)}/4 look fields · '
        f'{int(state.get("location_count", 0) or 0)} location(s) · {int(state.get("prop_count", 0) or 0)} prop(s)</p></div></section>'
    )


def _render_character_card(character: Mapping[str, Any]) -> str:
    name = str(character.get("name", character.get("id", "Character")) or "Character").strip()
    key = str(character.get("id", ""))
    thumb = str(character.get("thumbnail", "") or "")
    identity_ready = bool(character.get("reference_ready"))
    media = (
        f'<img class="cast-card-portrait" src="{html.escape(thumb, quote=True)}" alt="{html.escape(name)} reference" />'
        if thumb else '<div class="cast-card-portrait cast-card-placeholder">No reference yet</div>'
    )
    description = str(character.get("description", "") or "").strip() or "Add appearance and wardrobe direction."
    voice_direction = str(character.get("voice_direction", "") or "").strip() or "Add voice and performance direction."
    voice_state = str(character.get("voice_state", "Needs direction") or "Needs direction")
    locations = str(character.get("locations", "No linked locations yet") or "No linked locations yet")
    props = str(character.get("props", "No linked props yet") or "No linked props yet")
    return (
        '<article class="cast-card">'
        f'<div class="cast-card-media">{media}</div>'
        '<div class="cast-card-body">'
        f'<div class="cast-card-title"><div><h4>{html.escape(name)}</h4><span>{html.escape(key)}</span></div>'
        f'<b class="cast-card-badge {"is-ready" if identity_ready else "is-missing"}">{html.escape("Reference ready" if identity_ready else "Reference needed")}</b></div>'
        f'<p class="cast-card-description">{html.escape(description[:300])}</p>'
        f'<div class="cast-card-field"><span>VOICE · {html.escape(voice_state.upper())}</span><p>{html.escape(voice_direction[:220])}</p></div>'
        f'<div class="cast-card-field"><span>CONTINUITY</span><p>{int(character.get("active_shot_count", 0) or 0)} active shot(s) · {int(character.get("scene_count", 0) or 0)} scene(s)</p>'
        f'<small>Locations: {html.escape(locations)}<br>Props: {html.escape(props)}</small></div>'
        '</div></article>'
    )


def _render_world_cards(records: Any, label: str) -> str:
    cards = []
    for record in records if isinstance(records, list) else []:
        record = _mapping(record)
        name = str(record.get("name", "") or "")
        description = str(record.get("description", "") or "No description saved.")
        notes = str(record.get("continuity_notes", "") or "No continuity note saved.")
        cards.append(
            '<article class="world-card">'
            f'<div class="world-card-label">{html.escape(label.upper())}</div>'
            f'<h4>{html.escape(name)}</h4>'
            f'<p>{html.escape(description[:180])}</p>'
            f'<small>{int(record.get("reference_count", 0) or 0)} reference(s) · used in {int(record.get("use_count", 0) or 0)} active shot(s)<br>{html.escape(notes[:180])}</small>'
            '</article>'
        )
    return "".join(cards)


def render_character_board(model: Mapping[str, Any] | None) -> str:
    """Render the identity, voice, world, and visual-language board."""
    if not model:
        return (
            '<section class="cast-board cast-board-empty">'
            '<div class="cast-board-kicker">CHARACTER BUILDER</div>'
            '<h3>Create an episode to build the cast</h3>'
            '<p>Character references, voices, locations, and props will stay together here.</p>'
            '</section>'
        )
    model = _mapping(model)
    characters = list(model.get("characters", []) or [])
    cards_html = "".join(_render_character_card(item) for item in characters if isinstance(item, Mapping))
    if not cards_html:
        cards_html = '<div class="cast-board-empty-inline">No characters saved yet. Build the story package or add a character below.</div>'
    locations_html = _render_world_cards(model.get("locations", []), "Location")
    props_html = _render_world_cards(model.get("props", []), "Prop")
    world_html = locations_html + props_html
    if not world_html:
        world_html = '<div class="cast-board-empty-inline">No locations or props saved yet. Add them in Advanced tools when the story needs recurring continuity.</div>'
    language = []
    for item in model.get("visual_language", []) if isinstance(model.get("visual_language", []), list) else []:
        item = _mapping(item)
        language.append(
            f'<div class="look-field"><span>{html.escape(str(item.get("label", "")).upper())}</span>'
            f'<p>{html.escape(str(item.get("value", "") or "Not set")[:180])}</p></div>'
        )
    bible_html = "".join(language)
    return (
        '<section class="cast-board">'
        '<div class="cast-board-heading"><div><div class="cast-board-kicker">CHARACTER BUILDER</div>'
        '<h3>Identity, voice, and continuity</h3><p>Review the pieces that must stay consistent before you approve the cast and style.</p></div>'
        f'<span class="cast-board-count">{len(characters)} character(s) · {int(model.get("location_count", 0) or 0)} location(s) · {int(model.get("prop_count", 0) or 0)} prop(s)</span></div>'
        f'<div class="cast-card-grid">{cards_html}</div>'
        '<div class="cast-board-subheading"><div><span>WORLD CONTINUITY</span><h4>Places and story objects used by the cast</h4></div></div>'
        f'<div class="world-card-grid">{world_html}</div>'
        '<div class="cast-board-subheading"><div><span>VISUAL LANGUAGE</span><h4>Shared direction for every character and scene</h4></div></div>'
        f'<div class="look-field-grid">{bible_html}</div>'
        '</section>'
    )
