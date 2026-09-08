"""Gradio construction for the compact Home workspace.

The adapter still owns the callbacks and repository facts.  This module only
builds the Home components from already-hydrated values and returns them by
semantic name, so the desktop shell can reuse the same workspace layout while
the legacy callbacks continue to work unchanged.
"""

from __future__ import annotations

from typing import Any

import gradio as gr


def build_home_tab(
    *,
    startup_home_summary: str,
    startup_home_action: str,
    startup_home_stages: str,
    startup_library_cards: str,
    startup_library_rows: list[list[Any]],
    startup_library_status: str,
    startup_dashboard: str,
    startup_next: str,
    startup_rows: list[list[Any]],
    sample_available: bool,
) -> dict[str, Any]:
    """Build Home and return the components used by the existing callbacks."""
    with gr.Tab('Home', id='home'):
        gr.Markdown(
            '## Make your next episode\nDrama Studio keeps the technical work in the background and brings you the next creative decision.'
        )
        home_summary = gr.HTML(value=startup_home_summary)
        home_continue_button = gr.Button(startup_home_action, variant='primary')
        home_stage_rail = gr.HTML(value=startup_home_stages)
        with gr.Row():
            sample_episode_button = gr.Button(
                'Open one-minute sample',
                variant='secondary',
                visible=bool(sample_available),
            )
            sample_episode_status = gr.Markdown(
                value='',
                visible=False,
                elem_classes=['sample-status'],
            )
        sample_preview_video = gr.Video(
            label='One-minute sample preview',
            value=None,
            visible=False,
            interactive=False,
        )
        gr.Markdown('### Your episodes')
        home_library_cards = gr.HTML(value=startup_library_cards)
        library_status = gr.Textbox(
            label='Series slate',
            value=startup_library_status,
            interactive=False,
            visible=False,
        )
        refresh_library_button = gr.Button('Refresh series library', visible=False)
        library_table = gr.Dataframe(
            value=startup_library_rows,
            headers=['Episode', 'Title', 'Status', 'Rendered', 'In cut', 'Planned minutes', 'Template', 'Updated'],
            interactive=False,
            type='array',
            label='Recent episodes',
            visible=False,
        )
        # Existing callbacks continue to update these compatibility components
        # while Home transitions to its compact view model.
        dashboard_markdown = gr.Markdown(startup_dashboard, visible=False)
        dashboard_next = gr.Textbox(value=startup_next, interactive=False, visible=False)
        dashboard_table = gr.Dataframe(
            value=startup_rows,
            headers=['Area', 'Status', 'Details'],
            interactive=False,
            type='array',
            visible=False,
        )
        refresh_dashboard_button = gr.Button('Refresh overview', visible=False)
    return {
        'home_summary': home_summary,
        'home_continue_button': home_continue_button,
        'home_stage_rail': home_stage_rail,
        'sample_episode_button': sample_episode_button,
        'sample_episode_status': sample_episode_status,
        'sample_preview_video': sample_preview_video,
        'home_library_cards': home_library_cards,
        'library_status': library_status,
        'refresh_library_button': refresh_library_button,
        'library_table': library_table,
        'dashboard_markdown': dashboard_markdown,
        'dashboard_next': dashboard_next,
        'dashboard_table': dashboard_table,
        'refresh_dashboard_button': refresh_dashboard_button,
    }
