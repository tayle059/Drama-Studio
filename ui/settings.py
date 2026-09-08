"""Gradio construction for the Settings & diagnostics workspace.

The adapter supplies already-hydrated diagnostics and continues to own event
wiring.  Keeping this component tree in its own module makes the technical
surface independently testable and leaves the creative tabs focused on story
decisions.
"""

from __future__ import annotations

from typing import Any

import gradio as gr


def build_settings_tab(
    *,
    startup_runtime_status: str,
    startup_runtime_rows: list[list[Any]],
    startup_provider_benchmark_status: str,
    startup_provider_benchmark_rows: list[list[Any]],
    startup_workflow_status: str,
    startup_workflow_image: str | None,
    startup_workflow_canvas: str,
    startup_workflow_rows: list[list[Any]],
    startup_benchmark_status: str,
    startup_benchmark_rows: list[list[Any]],
    startup_orchestration_status: str,
    startup_orchestration_rows: list[list[Any]],
    startup_handoff_status: str,
    startup_handoff_rows: list[list[Any]],
    startup_orchestration_job_status: str,
    startup_orchestration_job_choices: list[Any],
    startup_orchestration_job_value: Any,
    startup_orchestration_jobs: list[list[Any]],
) -> dict[str, Any]:
    """Build diagnostics controls and return components by callback name."""
    with gr.Tab('Settings & diagnostics', id='settings'):
        gr.Markdown(
            '## Settings & diagnostics\nModel details, performance checks, and recovery tools live here so the creative workflow can stay focused.'
        )
        with gr.Row():
            system_check_button = gr.Button('Run system check', variant='primary', scale=1)
            settings_status = gr.Textbox(label='System status', value='The last saved checks are shown below.', interactive=False, scale=3)
        with gr.Accordion('System readiness', open=True):
            runtime_status = gr.Textbox(label='Renderer status', value=startup_runtime_status, interactive=False)
            refresh_runtime_button = gr.Button('Check renderer', visible=False)
            runtime_table = gr.Dataframe(
                value=startup_runtime_rows,
                headers=['Check', 'Status', 'Details'],
                interactive=False,
                type='array',
                label='Local runtime checks',
            )
            provider_benchmark_status = gr.Textbox(label='Provider status', value=startup_provider_benchmark_status, interactive=False)
            provider_benchmark_button = gr.Button('Run provider benchmark', visible=False)
            provider_benchmark_table = gr.Dataframe(
                value=startup_provider_benchmark_rows,
                headers=['Provider', 'Role', 'State', 'Runtime', 'Probe ms', 'Detail'],
                interactive=False,
                type='array',
                label='Local provider readiness',
            )
        with gr.Accordion('Episode workflow details', open=False):
            workflow_map_status = gr.Textbox(label='Workflow status', value=startup_workflow_status, interactive=False)
            refresh_workflow_map_button = gr.Button('Refresh workflow map', visible=False)
            workflow_map_image = gr.Image(label='Production workflow', value=startup_workflow_image, type='filepath', interactive=False, height=300)
            workflow_canvas = gr.HTML(value=startup_workflow_canvas)
            workflow_map_table = gr.Dataframe(
                value=startup_workflow_rows,
                headers=['Stage', 'Status', 'Evidence', 'Next action'],
                interactive=False,
                type='array',
                label='Workflow stages',
            )
        with gr.Accordion('Performance benchmark', open=False):
            gr.Markdown('Inspect existing rendered takes and record media facts without starting a new render.')
            with gr.Row():
                benchmark_button = gr.Button('Run performance benchmark', scale=1)
                benchmark_status = gr.Textbox(label='Benchmark status', value=startup_benchmark_status, interactive=False, scale=3)
            benchmark_table = gr.Dataframe(
                value=startup_benchmark_rows,
                headers=['Shot', 'State', 'Render seconds', 'Duration', 'Resolution', 'Audio', 'Result'],
                interactive=False,
                type='array',
                label='Measured takes',
            )
        with gr.Accordion('Advanced model details', open=False):
            orchestration_status = gr.Textbox(label='Orchestrator status', value=startup_orchestration_status, interactive=False)
            refresh_orchestration_button = gr.Button('Check model scheduler', visible=False)
            orchestration_table = gr.Dataframe(
                value=startup_orchestration_rows,
                headers=['Service', 'Status', 'Details'],
                interactive=False,
                type='array',
                label='Model and GPU scheduler',
            )
            handoff_status = gr.Textbox(label='Handoff status', value=startup_handoff_status, interactive=False)
            refresh_handoff_button = gr.Button('Refresh handoff plan', visible=False)
            handoff_table = gr.Dataframe(
                value=startup_handoff_rows,
                headers=['Stage', 'Model', 'Runtime', 'State', 'Switch behavior', 'Provider detail'],
                interactive=False,
                type='array',
                label='Production model handoff',
            )
        with gr.Accordion('Job history and recovery', open=False):
            with gr.Row():
                orchestration_job_status = gr.Textbox(label='Provider job history', value=startup_orchestration_job_status, interactive=False, scale=3)
                recover_orchestration_button = gr.Button('Recover interrupted jobs', scale=1)
            with gr.Row():
                orchestration_job_selector = gr.Dropdown(label='Selected provider job', choices=startup_orchestration_job_choices, value=startup_orchestration_job_value, scale=3)
                cancel_orchestration_button = gr.Button('Cancel selected job', scale=1)
                retry_orchestration_button = gr.Button('Retry selected job', scale=1)
            orchestration_job_table = gr.Dataframe(
                value=startup_orchestration_jobs,
                headers=['Job', 'Kind', 'Role', 'Status', 'Model', 'Seconds', 'Error', 'Recovery'],
                interactive=False,
                type='array',
                label='Recent orchestration jobs',
            )
    return {
        'system_check_button': system_check_button,
        'settings_status': settings_status,
        'runtime_status': runtime_status,
        'refresh_runtime_button': refresh_runtime_button,
        'runtime_table': runtime_table,
        'provider_benchmark_status': provider_benchmark_status,
        'provider_benchmark_button': provider_benchmark_button,
        'provider_benchmark_table': provider_benchmark_table,
        'workflow_map_status': workflow_map_status,
        'refresh_workflow_map_button': refresh_workflow_map_button,
        'workflow_map_image': workflow_map_image,
        'workflow_canvas': workflow_canvas,
        'workflow_map_table': workflow_map_table,
        'benchmark_button': benchmark_button,
        'benchmark_status': benchmark_status,
        'benchmark_table': benchmark_table,
        'orchestration_status': orchestration_status,
        'refresh_orchestration_button': refresh_orchestration_button,
        'orchestration_table': orchestration_table,
        'handoff_status': handoff_status,
        'refresh_handoff_button': refresh_handoff_button,
        'handoff_table': handoff_table,
        'orchestration_job_status': orchestration_job_status,
        'recover_orchestration_button': recover_orchestration_button,
        'orchestration_job_selector': orchestration_job_selector,
        'cancel_orchestration_button': cancel_orchestration_button,
        'retry_orchestration_button': retry_orchestration_button,
        'orchestration_job_table': orchestration_job_table,
    }
