"""Create workspace presentation without persistence or Gradio dependencies.

The guided Create surface receives a loaded episode from the application
adapter and turns it into safe, compact review markup. Keeping this presenter
pure means the same story-package view can be rendered by the packaged desktop
shell or a CLI without importing the monolithic Gradio module.
"""

from __future__ import annotations

import html
from typing import Any, Mapping


_LOOK_FIELDS = ("tone", "palette", "camera_language", "continuity_rules")


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _active_shots(episode: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    shots = episode.get("shots", [])
    return [
        item for item in shots
        if isinstance(item, Mapping) and not item.get("archived", False)
    ] if isinstance(shots, list) else []


def _preview_text(value: Any, limit: int = 180) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def render_story_package_card(
    episode: Mapping[str, Any] | None,
    *,
    approval: Mapping[str, Any] | None = None,
    approved: bool = False,
) -> str:
    """Render the compact story-package gate shown at the top of Create.

    ``approval`` and ``approved`` come from the workflow adapter. The
    presenter intentionally does not calculate signatures or touch storage.
    """
    if not episode:
        return (
            '<section class="story-package-card is-empty"><div><span>STORY PACKAGE</span>'
            '<h3>Create an episode first</h3><p>Add a title and premise, then let the local writer prepare the episode.</p></div></section>'
        )
    script = _mapping(episode.get("script"))
    scenes = script.get("scenes", []) if isinstance(script.get("scenes", []), list) else []
    plan = _mapping(episode.get("story_plan"))
    beats = plan.get("beats", []) if isinstance(plan.get("beats", []), list) else []
    shots = _active_shots(episode)
    characters = _mapping(episode.get("characters"))
    bible = _mapping(episode.get("visual_bible"))
    look_fields = sum(bool(str(bible.get(key, "") or "").strip()) for key in _LOOK_FIELDS)
    built = bool(scenes and shots)
    approval = _mapping(approval)
    if approved:
        state_class, state, detail = (
            "is-approved",
            "Approved",
            "The saved story package matches your approval.",
        )
    elif built and approval.get("approved_at"):
        state_class, state, detail = (
            "is-review",
            "Review changes",
            "The story changed after approval. Review and approve the current version.",
        )
    elif built:
        state_class, state, detail = (
            "is-review",
            "Ready for review",
            "Read the screenplay and shot plan below, then approve this package.",
        )
    else:
        state_class, state, detail = (
            "is-empty",
            "Not built yet",
            "Build the episode plan to create the screenplay, cast, look, and shot list.",
        )
    return (
        f'<section class="story-package-card {state_class}">'
        f'<div><span>STORY PACKAGE · {html.escape(state.upper())}</span><h3>{html.escape(detail)}</h3>'
        f'<p>{len(beats)} beats · {len(scenes)} scenes · {len(characters)} characters · {len(shots)} shots · {look_fields}/4 look fields</p></div>'
        "</section>"
    )


def render_story_package_preview(episode: Mapping[str, Any] | None) -> str:
    """Render a concise, non-technical story-package review surface."""
    empty = (
        '<section class="story-package-preview is-empty"><h3>Story package preview</h3>'
        '<p>Build an episode plan to see the screenplay, cast, look, and shot plan here.</p></section>'
    )
    if not episode:
        return empty
    plan = _mapping(episode.get("story_plan"))
    beats = plan.get("beats", []) if isinstance(plan.get("beats", []), list) else []
    script = _mapping(episode.get("script"))
    scenes = script.get("scenes", []) if isinstance(script.get("scenes", []), list) else []
    characters = _mapping(episode.get("characters"))
    bible = _mapping(episode.get("visual_bible"))
    shots = _active_shots(episode)
    if not beats and not scenes and not shots:
        return empty

    scene_items = []
    for scene in scenes[:8]:
        scene = _mapping(scene)
        heading = scene.get("heading", scene.get("location", "Scene"))
        dialogue = scene.get("dialogue", "")
        detail = f"{heading} · {_preview_text(dialogue, 110)}" if dialogue else heading
        scene_items.append(f"<li>{html.escape(_preview_text(detail, 150))}</li>")
    if len(scenes) > 8:
        scene_items.append(f"<li>+ {len(scenes) - 8} more scenes</li>")

    cast_items = [
        f'<li><strong>{html.escape(str(item.get("name", key) or key))}</strong> · '
        f'{html.escape(_preview_text(item.get("description", ""), 120))}</li>'
        for key, item in list(characters.items())[:8]
        if isinstance(item, Mapping)
    ]
    look_items = []
    for key, label in (
        ("tone", "Tone"),
        ("palette", "Palette"),
        ("camera_language", "Camera"),
        ("continuity_rules", "Continuity"),
    ):
        text = _preview_text(bible.get(key, ""), 135)
        if text:
            look_items.append(f'<li><strong>{label}</strong> · {html.escape(text)}</li>')

    shot_items = []
    for shot in shots[:8]:
        shot_label = str(shot.get("shot_type", "shot")).title()
        direction = _mapping(shot.get("direction"))
        action = _preview_text(shot.get("prompt", "") or direction.get("action", ""), 120)
        shot_items.append(
            f'<li><strong>{html.escape(shot_label)}</strong> · '
            f'{html.escape(action or "Direction pending")}</li>'
        )
    if len(shots) > 8:
        shot_items.append(f"<li>+ {len(shots) - 8} more shots</li>")

    def block(label: str, count: str, items: list[str], empty_text: str = "Not drafted yet.") -> str:
        body = "".join(items) if items else f"<li>{html.escape(empty_text)}</li>"
        return f'<div class="story-preview-block"><span>{label}</span><strong>{count}</strong><ul>{body}</ul></div>'

    look_count = sum(bool(str(bible.get(key, "") or "").strip()) for key in _LOOK_FIELDS)
    return (
        '<section class="story-package-preview">'
        '<div class="story-preview-heading"><div><span>REVIEW BEFORE APPROVAL</span><h3>Story package preview</h3></div>'
        f'<p>{len(beats)} beats · {len(scenes)} scenes · {len(characters)} characters · {len(shots)} shots</p></div>'
        '<div class="story-preview-grid">'
        + block("SCREENPLAY", f"{len(scenes)} scenes", scene_items, "The screenplay is ready after the story plan is built.")
        + block("CAST SUGGESTIONS", f"{len(characters)} characters", cast_items, "No cast suggestions yet.")
        + block("VISUAL DIRECTION", f"{look_count}/4 fields", look_items)
        + block("SHOT PLAN", f"{len(shots)} shots", shot_items, "No shots yet.")
        + "</div></section>"
    )
