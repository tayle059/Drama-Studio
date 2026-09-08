"""Pure episode-stage decisions used by the UI and future pipeline services.

This module deliberately has no Gradio, filesystem, or provider imports.  The
screen layer supplies the facts it has loaded from an episode and receives a
small creative state model in return.  Keeping this decision model separate
means the production pipeline, CLI, and future UI surfaces can share the same
next-action rules without duplicating them.
"""

from __future__ import annotations

from typing import Any


def production_stage_names(*, generate_storyboards: bool = False, generate_visual_review: bool = False) -> list[str]:
    """Return the persisted child stages in the order used by production.

    Both the production runner and the shared job bar use this contract.  A
    skipped optional stage still appears in the run record, which keeps resume
    and progress percentages stable across restarts.
    """
    stages = ["dialogue_audio", "video_render", "export"]
    if generate_visual_review:
        stages.insert(-1, "visual_review")
    if generate_storyboards:
        stages.insert(0, "storyboard_generation")
    return stages


def completed_production_stage_count(stage_results: dict[str, Any], stage_names: list[str]) -> int:
    """Count completed or intentionally skipped child stages."""
    return sum(
        isinstance(stage_results.get(name), dict)
        and str(stage_results.get(name, {}).get("status", "") or "").casefold() in {"completed", "skipped"}
        for name in stage_names
    )


def empty_episode_stage_snapshot() -> dict[str, Any]:
    """Return the Home state before an episode has been selected."""
    return {
        "title": "Start your first episode",
        "subtitle": "Describe the story you want to make. Drama Studio will build the production plan.",
        "action": "Start a new episode",
        "workspace": "home",
        "progress": 0,
        "stages": [
            ("Story", False, "Waiting"),
            ("Cast & style", False, "Waiting"),
            ("Production", False, "Waiting"),
            ("Review", False, "Waiting"),
            ("Export", False, "Waiting"),
        ],
    }


def episode_stage_snapshot(
    *,
    title: str,
    scene_count: int,
    shot_count: int,
    character_count: int,
    reference_count: int,
    included_count: int,
    rendered_count: int,
    cut_issue_count: int,
    story_approved: bool,
    cast_style_material_ready: bool,
    cast_style_approved: bool,
    cut_approved: bool,
    exported: bool,
) -> dict[str, Any]:
    """Build the user-facing creative checkpoint and recommended next action.

    Counts and approval flags are intentionally passed in rather than loaded
    here.  That keeps episode persistence and provider work outside the
    workflow decision layer while preserving the existing Home contract.
    """
    story_built = bool(scene_count and shot_count)
    cast_ready = bool(cast_style_material_ready and cast_style_approved)
    production_ready = bool(included_count and rendered_count == included_count)
    review_ready = bool(shot_count and not cut_issue_count and cut_approved)
    export_ready = bool(exported and cut_approved and not cut_issue_count)
    stages = [
        (
            "Story",
            bool(story_approved),
            ("Approved" if story_approved else f"{scene_count} scene(s) · {shot_count} shot(s)"),
        ),
        (
            "Cast & style",
            cast_ready,
            ("Approved" if cast_ready else f"{character_count} character(s) · {reference_count} reference(s)"),
        ),
        ("Production", production_ready, f"{rendered_count}/{included_count} shots ready"),
        ("Review", review_ready, "Cut approved" if review_ready else f"{cut_issue_count} issue(s) to resolve"),
        ("Export", export_ready, "Delivery ready" if export_ready else "Waiting for approved cut"),
    ]

    if not story_built:
        action, workspace = "Build episode plan", "create"
        subtitle = "Turn the premise into a screenplay, cast list, and shot plan."
    elif not story_approved:
        action, workspace = "Review story package", "create"
        subtitle = "Review the screenplay, cast suggestions, look, and shot plan before approving them."
    elif not cast_style_material_ready:
        action, workspace = "Finish cast and style", "characters"
        subtitle = "Approve character references and the visual identity before rendering."
    elif not cast_style_approved:
        action, workspace = "Approve cast and style", "characters"
        subtitle = "The cast and visual direction are ready for your second approval checkpoint."
    elif not production_ready:
        remaining = max(0, included_count - rendered_count)
        action, workspace = "Generate episode", "create"
        subtitle = f"{remaining} included shot(s) still need a finished take. Drama Studio will render and assemble them for you."
    elif cut_issue_count:
        action, workspace = "Review the episode", "review"
        subtitle = f"Resolve {cut_issue_count} review issue(s), then approve the cut."
    elif not cut_approved:
        action, workspace = "Approve cut", "review"
        subtitle = "All included shots are ready. Review the screening room, then approve the cut."
    elif not exported:
        action, workspace = "Export episode", "export"
        subtitle = "The cut is ready for the YouTube delivery package."
    else:
        action, workspace = "Open finished episode", "export"
        subtitle = "The latest delivery is ready. You can review it or create the next episode."

    ready_count = sum(1 for _, ready, _ in stages if ready)
    return {
        "title": str(title or "Untitled episode"),
        "subtitle": subtitle,
        "action": action,
        "workspace": workspace,
        "progress": int(round(ready_count / len(stages) * 100)),
        "stages": stages,
    }
