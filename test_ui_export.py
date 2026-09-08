"""Regression tests for the extracted Export workspace builder."""

from __future__ import annotations

import unittest

import gradio as gr

from ui.export import build_export_tab


class ExportWorkspaceTests(unittest.TestCase):
    def test_export_builder_keeps_delivery_visible_and_editorial_tools_hidden(self):
        with gr.Blocks() as app:
            components = build_export_tab(
                startup_delivery_card='<section>delivery</section>',
                startup_timeline_rows=[[1, 'shot_001', 'Scene', True, 5, 0, 5, 0, '', '', '', '', '']],
                export_profiles=['YouTube landscape · 1080p', 'Vertical · 1080p'],
                subtitle_modes=['Auto subtitles', 'No subtitles'],
                cut_timeline_headers=['Order', 'Shot', 'Scene', 'Include', 'Seconds', 'In', 'Out', 'Transition', 'Dialogue', 'Audio', 'Video', 'Review', 'Notes'],
                ai_cut_headers=['Shot', 'Include', 'Reason'],
                batch_scopes=['Included cut only', 'All unfinished shots'],
                storyboard_scopes=['Missing storyboard stills', 'All active shots'],
                all_scenes='All scenes',
                ai_cut_plan_start_status='Render shots, then draft a local editorial plan.',
            )

        self.assertIsInstance(app, gr.Blocks)
        self.assertEqual(components['export_delivery_card'].value, '<section>delivery</section>')
        self.assertEqual(components['export_profile'].value, 'YouTube landscape · 1080p')
        self.assertEqual(components['export_subtitles'].value, 'Auto subtitles')
        self.assertFalse(components['export_advanced_column'].visible)
        self.assertEqual(components['export_tools_toggle'].value, False)
        self.assertIn('display:none', components['export_tools_style'].value)
        self.assertEqual(components['assemble'].value, 'Export episode')
        self.assertFalse(components['assemble'].visible)


if __name__ == '__main__':
    unittest.main()
