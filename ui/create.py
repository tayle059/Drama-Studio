"""Guided Create workspace components.

This builder owns only the short story-package path shown to every user. The
legacy screenplay, queue, provider, and render inspectors stay in the adapter
until each can move behind its own tested boundary.
"""

from __future__ import annotations

from typing import Any

import gradio as gr

from ui.visibility import ADVANCED_CREATE_FOCUSES, advanced_create_focus_style


def build_create_guidance(
    *,
    startup_story_package: str,
    startup_story_package_preview: str,
) -> dict[str, Any]:
    """Build the guided Create header and return its callback components."""
    gr.Markdown(
        '## Build the story package\nDescribe the episode once. The local writer will create the beats, screenplay, cast suggestions, visual direction, scenes, and shot plan. Nothing visual is generated until you approve the package.'
    )
    with gr.Row():
        plan_premise = gr.Textbox(
            label='What happens in this episode?',
            placeholder='Describe the central problem, characters, stakes, and ending you want. Leave empty to use the saved premise.',
            lines=4,
            scale=3,
        )
        plan_target = gr.Number(
            label='Target minutes',
            value=60,
            minimum=1,
            maximum=180,
            precision=1,
            scale=1,
        )
    blueprint_button = gr.Button('Build episode plan', variant='primary')
    story_package_card = gr.HTML(value=startup_story_package)
    with gr.Row():
        approve_story_button = gr.Button(
            'Approve story package',
            variant='primary',
            scale=1,
            visible=False,
            interactive=False,
        )
        story_approval_status = gr.Textbox(
            label='Next step',
            value='Build or review the story package, then approve it.',
            interactive=False,
            scale=3,
        )
    story_package_preview = gr.HTML(value=startup_story_package_preview)
    generate_episode_button = gr.Button('Generate episode', variant='primary', visible=False)
    guided_generation_status = gr.Textbox(
        label='Episode generation',
        value='Approve cast & style to unlock episode generation.',
        interactive=False,
        visible=False,
    )
    with gr.Row():
        guided_storyboard_toggle = gr.Checkbox(
            label='Create storyboard stills',
            value=False,
            info='Optional local planning frames before rendering.',
            visible=False,
        )
        guided_visual_review_toggle = gr.Checkbox(
            label='Run AI quality review',
            value=False,
            info='Optional local visual checks after rendering.',
            visible=False,
        )
    with gr.Accordion('Advanced tools', open=False):
        advanced_tools_toggle = gr.Checkbox(
            label='Show all advanced tools',
            value=False,
            info='Open every technical Create inspector at once. For a smaller view, choose one Advanced focus below.',
        )
        advanced_create_focus = gr.Dropdown(
            list(ADVANCED_CREATE_FOCUSES),
            value='None',
            label='Advanced focus',
            info='Open one stage-specific inspector without exposing the rest of Create.',
        )
        advanced_tools_style = gr.HTML(value=advanced_create_focus_style(False, 'None'))
    return {
        'plan_premise': plan_premise,
        'plan_target': plan_target,
        'blueprint_button': blueprint_button,
        'story_package_card': story_package_card,
        'approve_story_button': approve_story_button,
        'story_approval_status': story_approval_status,
        'story_package_preview': story_package_preview,
        'generate_episode_button': generate_episode_button,
        'guided_generation_status': guided_generation_status,
        'guided_storyboard_toggle': guided_storyboard_toggle,
        'guided_visual_review_toggle': guided_visual_review_toggle,
        'advanced_tools_toggle': advanced_tools_toggle,
        'advanced_create_focus': advanced_create_focus,
        'advanced_tools_style': advanced_tools_style,
    }
