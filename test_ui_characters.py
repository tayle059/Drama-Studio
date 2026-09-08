"""Regression tests for the extracted Characters workspace builder."""

from __future__ import annotations

import unittest

import gradio as gr

from ui.characters import build_characters_tab


class CharactersWorkspaceTests(unittest.TestCase):
    def test_characters_builder_keeps_approval_visible_and_labs_hidden(self):
        with gr.Blocks() as app:
            components = build_characters_tab(
                startup_cast_style='<section>cast</section>',
                startup_cast_workspace='<section>world</section>',
                cast_ai_headers=['Name', 'Appearance', 'Voice'],
                voice_model_reference='C:/models/qwen3-tts',
            )

        self.assertIsInstance(app, gr.Blocks)
        self.assertEqual(components['cast_style_card'].value, '<section>cast</section>')
        self.assertEqual(components['cast_style_workspace'].value, '<section>world</section>')
        self.assertEqual(components['approve_cast_style_button'].value, 'Approve cast & style')
        self.assertFalse(components['approve_cast_style_button'].visible)
        self.assertFalse(components['character_advanced_column'].visible)
        self.assertEqual(components['character_tools_toggle'].value, False)
        self.assertIn('display:none', components['character_tools_style'].value)
        self.assertEqual(components['voice_model_ref'].value, 'C:/models/qwen3-tts')


if __name__ == '__main__':
    unittest.main()
