"""Regression tests for the extracted guided Create header."""

from __future__ import annotations

import unittest

import gradio as gr

from ui.create import build_create_guidance


class CreateGuidanceTests(unittest.TestCase):
    def test_guidance_builder_keeps_the_primary_story_action(self):
        with gr.Blocks() as app:
            components = build_create_guidance(
                startup_story_package='<section>package</section>',
                startup_story_package_preview='<section>preview</section>',
            )

        self.assertIsInstance(app, gr.Blocks)
        self.assertEqual(components['blueprint_button'].value, 'Build episode plan')
        self.assertEqual(components['approve_story_button'].value, 'Approve story package')
        self.assertFalse(components['approve_story_button'].visible)
        self.assertEqual(components['advanced_create_focus'].value, 'None')
        self.assertIn('advanced-create-panel', components['advanced_tools_style'].value)


if __name__ == '__main__':
    unittest.main()
