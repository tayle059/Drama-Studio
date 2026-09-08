"""Regression tests for the extracted Settings workspace builder."""

from __future__ import annotations

import unittest

import gradio as gr

from ui.settings import build_settings_tab


class SettingsWorkspaceTests(unittest.TestCase):
    def test_settings_builder_returns_diagnostics_components(self):
        with gr.Blocks() as app:
            components = build_settings_tab(
                startup_runtime_status='Runtime ready.',
                startup_runtime_rows=[['GPU', 'Ready', 'RTX']],
                startup_provider_benchmark_status='Providers ready.',
                startup_provider_benchmark_rows=[['Writer', 'writing', 'Ready', 'LM Studio', 1, 'ready']],
                startup_workflow_status='Workflow ready.',
                startup_workflow_image=None,
                startup_workflow_canvas='<svg></svg>',
                startup_workflow_rows=[['Plan', 'Ready', 'saved', 'Continue']],
                startup_benchmark_status='No benchmark yet.',
                startup_benchmark_rows=[],
                startup_orchestration_status='Orchestrator ready.',
                startup_orchestration_rows=[['GPU', 'Ready', 'serialized']],
                startup_handoff_status='Handoff ready.',
                startup_handoff_rows=[['Plan', 'Writer', 'LM Studio', 'Ready', 'switch', 'ready']],
                startup_orchestration_job_status='No jobs.',
                startup_orchestration_job_choices=[],
                startup_orchestration_job_value=None,
                startup_orchestration_jobs=[],
            )

        expected = {
            'system_check_button', 'settings_status', 'runtime_status',
            'refresh_runtime_button', 'runtime_table', 'provider_benchmark_status',
            'provider_benchmark_button', 'provider_benchmark_table',
            'workflow_map_status', 'refresh_workflow_map_button',
            'workflow_map_image', 'workflow_canvas', 'workflow_map_table',
            'benchmark_button', 'benchmark_status', 'benchmark_table',
            'orchestration_status', 'refresh_orchestration_button',
            'orchestration_table', 'handoff_status', 'refresh_handoff_button',
            'handoff_table', 'orchestration_job_status',
            'recover_orchestration_button', 'orchestration_job_selector',
            'cancel_orchestration_button', 'retry_orchestration_button',
            'orchestration_job_table',
        }
        self.assertIsInstance(app, gr.Blocks)
        self.assertEqual(set(components), expected)
        self.assertEqual(components['system_check_button'].value, 'Run system check')
        self.assertEqual(components['runtime_status'].value, 'Runtime ready.')
        self.assertEqual(components['workflow_canvas'].value, '<svg></svg>')


if __name__ == '__main__':
    unittest.main()
