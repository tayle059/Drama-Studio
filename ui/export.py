"""Gradio construction for the Export workspace.

The delivery card and final files stay visible in the normal path. Editorial
tools, render settings, recovery, and the supervised pipeline remain grouped
inside the advanced inspector while the adapter keeps all callback wiring.
"""

from __future__ import annotations

from typing import Any, Sequence

import gradio as gr


def build_export_tab(
    *,
    startup_delivery_card: str,
    startup_timeline_rows: list[list[Any]],
    export_profiles: Sequence[str],
    subtitle_modes: Sequence[str],
    cut_timeline_headers: Sequence[str],
    ai_cut_headers: Sequence[str],
    batch_scopes: Sequence[str],
    storyboard_scopes: Sequence[str],
    all_scenes: str,
    ai_cut_plan_start_status: str,
) -> dict[str, Any]:
    """Build Export and return every component used by existing callbacks."""
    profile_default = 'YouTube landscape · 1080p' if 'YouTube landscape · 1080p' in export_profiles else (export_profiles[0] if export_profiles else None)
    subtitle_default = subtitle_modes[0] if subtitle_modes else None
    storyboard_scope_default = storyboard_scopes[0] if storyboard_scopes else None
    with gr.Tab('Export', id='export'):
        export_delivery_card = gr.HTML(value=startup_delivery_card)
        export_review_button = gr.Button('Open Review', variant='primary', visible=False, interactive=False)
        export_tools_toggle = gr.Checkbox(label='Show advanced export tools', value=False, info='Open the timeline editor, recovery controls, render settings, audio bed, and detailed preflight results.')
        export_tools_style = gr.HTML(value='<style>.advanced-export-panel{display:none!important}</style>')
        summary = gr.Textbox(label='Episode progress', lines=7, interactive=False)
        gr.Markdown('The shot board defines the cut order. All shots must have a completed take. Export preflight checks the included media before assembly; subtitles use measured durations when available.')
        with gr.Row():
            export_profile = gr.Dropdown(list(export_profiles), value=profile_default, label='Delivery profile', info='Saved with the episode so exports are repeatable.')
            export_subtitles = gr.Dropdown(list(subtitle_modes), value=subtitle_default, label='Subtitles')
        with gr.Column(visible=False) as export_advanced_column:
            with gr.Row(elem_classes=['advanced-export-panel']):
                storyboard_button = gr.Button('Refresh storyboard', visible=False)
                storyboard_status = gr.Textbox(label='Storyboard status', interactive=False)
            storyboard = gr.Image(label='Storyboard / cut review', type='filepath', interactive=False, elem_classes=['advanced-export-panel'])
            with gr.Row(elem_classes=['advanced-export-panel']):
                timeline_button = gr.Button('Refresh cut timeline', visible=False)
                timeline_status = gr.Textbox(label='Timeline status', interactive=False)
            timeline = gr.Image(label='Editorial cut timeline', type='filepath', interactive=False, height=300, elem_classes=['advanced-export-panel'])
            timeline_table = gr.Dataframe(
                headers=list(cut_timeline_headers),
                datatype=['number', 'str', 'str', 'bool', 'number', 'number', 'number', 'number', 'str', 'str', 'str', 'str', 'str'],
                value=startup_timeline_rows,
                interactive=True,
                type='array',
                label='Editable cut timeline · order, inclusion, and duration are saved to the episode',
                elem_classes=['advanced-export-panel'],
            )
            with gr.Row(elem_classes=['advanced-export-panel']):
                load_timeline_table_button = gr.Button('Reload timeline rows', visible=False)
                save_timeline_button = gr.Button('Save editorial changes', variant='primary')
                timeline_table_status = gr.Textbox(label='Timeline editor', value='Change Order, Include, Duration (s), or Transition, then save.', interactive=False, scale=3)
            with gr.Accordion('AI editorial cut plan · local writer', open=False, elem_classes=['advanced-export-panel']):
                gr.Markdown('Ask the local writer to compare rendered shots, saved visual reviews, dialogue, and media facts. The plan is review-only until you explicitly apply it; existing human take ratings are preserved.')
                with gr.Row():
                    ai_cut_plan_button = gr.Button('Draft AI cut plan', variant='secondary')
                    ai_cut_apply_button = gr.Button('Apply AI inclusion recommendations')
                    ai_cut_status = gr.Textbox(label='AI cut plan status', value=ai_cut_plan_start_status, interactive=False, scale=3)
                ai_cut_summary = gr.Markdown()
                ai_cut_table = gr.Dataframe(headers=list(ai_cut_headers), value=[], interactive=False, type='array', label='AI editorial recommendations')
            with gr.Row(elem_classes=['advanced-export-panel']):
                backup_button = gr.Button('Export project backup')
                backup_status = gr.Textbox(label='Backup status', interactive=False)
            backup_file = gr.File(label='Download project backup', interactive=False, elem_classes=['advanced-export-panel'])
            with gr.Accordion('Revision history · undo a saved episode edit', open=False, elem_classes=['advanced-export-panel']):
                gr.Markdown('Every meaningful episode save keeps a compact JSON revision. Restore one to recover a previous script, shot list, cast assignment, or export setting without touching the media files.')
                with gr.Row():
                    revision_selector = gr.Dropdown(choices=[], label='Saved episode revision', scale=3)
                    refresh_revisions_button = gr.Button('Refresh revisions', scale=1, visible=False)
                    restore_revision_button = gr.Button('Restore selected revision', variant='secondary', scale=1)
                revision_status = gr.Textbox(label='Revision status', value='No revisions loaded.', interactive=False)
            with gr.Accordion('Render settings', open=False, elem_classes=['advanced-export-panel']):
                gr.Markdown('Use 768×448 for the normal landscape preset. If the RTX 5060 runs out of memory, save 512×288 and profile 4, then generate a short test again.')
                with gr.Row():
                    render_resolution = gr.Dropdown(['768x448', '512x288'], label='Resolution', value='768x448')
                    render_profile = gr.Dropdown([4, 5], label='Memory profile', value=5)
                    render_steps = gr.Number(label='Steps', value=8, precision=0, minimum=4, maximum=30)
                workflow_status = gr.Textbox(label='Render settings status', interactive=False)
                workflow_save = gr.Button('Save render settings')
            with gr.Accordion('Music and ambience bed', open=False, elem_classes=['advanced-export-panel']):
                gr.Markdown('Add a permitted local music or ambience file for the episode. The bed loops to the final cut, is mixed under dialogue and shot audio, and is saved with the export metadata. Leave it empty for shot audio only.')
                with gr.Row():
                    audio_bed_upload = gr.Audio(label='Episode music / ambience', sources=['upload'], type='filepath', scale=3)
                    audio_bed_gain = gr.Slider(-60, 6, value=-18, step=1, label='Bed gain (dB)', scale=1)
                    audio_bed_loop = gr.Checkbox(value=True, label='Loop to cut length', scale=1)
                with gr.Row():
                    save_audio_bed_button = gr.Button('Save audio bed', variant='secondary')
                    clear_audio_bed_button = gr.Button('Clear audio bed')
                    audio_bed_status = gr.Textbox(label='Audio bed status', value='No episode audio bed saved. Export will use shot audio only.', interactive=False, scale=3)
            with gr.Accordion('Supervised production pipeline', open=False, elem_classes=['advanced-export-panel']):
                gr.Markdown('Run the episode in order: validate the queue, optionally generate storyboard stills, generate missing saved dialogue audio, render the selected shots, then assemble the delivery file. Every stage is persisted and can be recovered from the orchestration history. Pause waits between shots or stages; Stop finishes the active stage.')
                with gr.Row():
                    production_scope = gr.Dropdown(list(batch_scopes), value='Included cut only', label='Pipeline shot scope', info='Included cut only is the safest delivery run.', scale=2)
                    production_scene = gr.Dropdown(choices=[all_scenes], value=all_scenes, label='Pipeline scene', info='Render and voice only one scene when iterating on an episode.', scale=2)
                    production_generate_dialogue = gr.Checkbox(value=True, label='Generate saved dialogue audio', info='Uses each character’s saved Qwen3-TTS voice before video rendering.', scale=1)
                    production_generate_storyboards = gr.Checkbox(value=False, label='Generate storyboard stills', info='Run the local ComfyUI planning pass before voices and video.', scale=1)
                    production_run_button = gr.Button('Run supervised pipeline', variant='primary', scale=1)
                    production_pause_button = gr.Button('Pause pipeline')
                    production_resume_button = gr.Button('Resume pipeline')
                    production_stop_button = gr.Button('Stop after current stage', variant='stop', scale=1)
                production_storyboard_scope = gr.Dropdown(list(storyboard_scopes), value=storyboard_scope_default, label='Storyboard scope', info='Missing stills is the safest default. The selected pipeline scene is respected.')
                with gr.Row():
                    production_resume_button = gr.Button('Resume last interrupted pipeline', variant='secondary')
                    production_resume_status = gr.Textbox(label='Recovery status', value='No interrupted production pipeline with saved settings is available.', interactive=False, scale=3)
                production_status = gr.Textbox(label='Production pipeline status', value='Choose a scope, then run the pipeline preflight.', interactive=False)
            with gr.Row(elem_classes=['advanced-export-panel']):
                export_preflight_button = gr.Button('Preflight export')
                export_preflight_status = gr.Textbox(label='Export readiness', value='Run an export check before assembling the episode.', interactive=False, scale=3)
            export_preflight_table = gr.Dataframe(headers=['Item', 'State', 'Result', 'Details'], interactive=False, type='array', label='Export gate', elem_classes=['advanced-export-panel'])
            with gr.Row(elem_classes=['advanced-export-panel']):
                delivery_package_button = gr.Button('Create delivery package')
                delivery_package_file = gr.File(label='Download delivery package', interactive=False, scale=2)
                delivery_package_status = gr.Textbox(label='Delivery package', value='Export an episode, then create a compact handoff ZIP.', interactive=False, scale=2)
        assemble = gr.Button('Export episode', variant='primary', visible=False, interactive=False)
        final = gr.Video(label='Episode screening', interactive=False)
        download = gr.File(label='Download episode')
        manifest_file = gr.File(label='Delivery manifest', interactive=False)
        manifest_status = gr.Textbox(label='Handoff manifest', value='No delivery manifest yet. Export an episode to create one.', interactive=False)
        edit_list_file = gr.File(label='Edit decision list (CSV)', interactive=False)
        edit_list_status = gr.Textbox(label='Edit list', value='Export an episode to create a portable shot-timing CSV.', interactive=False)
    return {
        name: value for name, value in locals().items()
        if name not in {
            'startup_delivery_card', 'startup_timeline_rows', 'export_profiles',
            'subtitle_modes', 'cut_timeline_headers', 'ai_cut_headers',
            'batch_scopes', 'storyboard_scopes', 'all_scenes',
            'ai_cut_plan_start_status', 'profile_default', 'subtitle_default',
            'storyboard_scope_default', 'Any', 'Sequence', 'gr',
        }
    }
