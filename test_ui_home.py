"""Regression tests for the extracted Home workspace builder."""

from __future__ import annotations

import unittest

import gradio as gr

from ui.home import build_home_tab


class HomeWorkspaceTests(unittest.TestCase):
    def test_home_builder_returns_callback_compatibility_components(self):
        with gr.Blocks() as app:
            components = build_home_tab(
                startup_home_summary='<section>summary</section>',
                startup_home_action='Build episode plan',
                startup_home_stages='<div>stages</div>',
                startup_library_cards='<div>cards</div>',
                startup_library_rows=[],
                startup_library_status='No episodes yet.',
                startup_dashboard='dashboard',
                startup_next='next',
                startup_rows=[],
                sample_available=True,
            )

        expected = {
            'home_summary',
            'home_continue_button',
            'home_stage_rail',
            'sample_episode_button',
            'sample_episode_status',
            'sample_preview_video',
            'home_library_cards',
            'library_status',
            'refresh_library_button',
            'library_table',
            'dashboard_markdown',
            'dashboard_next',
            'dashboard_table',
            'refresh_dashboard_button',
        }
        self.assertIsInstance(app, gr.Blocks)
        self.assertEqual(set(components), expected)
        self.assertEqual(components['home_continue_button'].value, 'Build episode plan')
        self.assertTrue(components['sample_episode_button'].visible)


if __name__ == '__main__':
    unittest.main()
