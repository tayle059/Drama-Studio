"""Regression tests for the extracted Review workspace builder."""

from __future__ import annotations

import unittest

import gradio as gr

from ui.review import build_review_tab


class ReviewWorkspaceTests(unittest.TestCase):
    def test_review_builder_keeps_exception_queue_and_hides_shot_tools(self):
        with gr.Blocks() as app:
            components = build_review_tab(
                startup_review_issue_queue='<section>issues</section>',
                startup_shot_strip='<section>shots</section>',
                startup_camera_preview='<svg></svg>',
                review_issue_actions=['Accept', 'Regenerate', 'Edit'],
                take_ratings=['Unrated', 'Keep', 'Reject'],
                visual_review_focuses=['Continuity and performance'],
                visual_review_scopes=['Missing AI reviews'],
                shot_filters=['All shots'],
                framing_choices=['Medium shot'],
                movement_choices=['Locked'],
                lens_choices=['35mm', '50mm', '85mm'],
                depth_choices=['Deep', 'Moderate'],
                camera_height_choices=['Eye level'],
                focus_mode_choices=['Continuous'],
                aperture_choices=['f/2', 'f/2.8'],
                shot_template_choices=['Dialogue'],
                lighting_choices=['Natural'],
                variant_count_choices=[2, 3],
                whisper_model_reference='C:/models/whisper',
            )

        self.assertIsInstance(app, gr.Blocks)
        self.assertEqual(components['review_issue_queue'].value, '<section>issues</section>')
        self.assertEqual(components['shot_strip'].value, '<section>shots</section>')
        self.assertEqual(components['review_tools_toggle'].value, False)
        self.assertIn('display:none', components['review_tools_style'].value)
        self.assertFalse(components['review_tools_column'].visible)
        self.assertEqual(components['whisper_model_ref'].value, 'C:/models/whisper')


if __name__ == '__main__':
    unittest.main()
