"""Gradio construction for the Characters workspace.

The default surface keeps cast/style approval and the identity editor visible;
reference generation, cast extraction, and voice design remain behind one
advanced container. Provider callbacks stay in :mod:`cinema`.
"""

from __future__ import annotations

from typing import Any, Sequence

import gradio as gr

from ui.visibility import advanced_character_tools_style


VOICE_LANGUAGES = ('Auto', 'English', 'Chinese', 'Japanese', 'Korean', 'French', 'German', 'Spanish', 'Portuguese', 'Russian')


def build_characters_tab(
    *,
    startup_cast_style: str,
    startup_cast_workspace: str,
    cast_ai_headers: Sequence[str],
    voice_model_reference: str,
) -> dict[str, Any]:
    """Build Characters and return every component used by existing callbacks."""
    with gr.Tab('Characters', id='characters'):
        gr.Markdown('## Approve the cast and style\nReview the identity cards, voice direction, references, and visual language before spending render time.')
        cast_style_card = gr.HTML(value=startup_cast_style)
        cast_style_workspace = gr.HTML(value=startup_cast_workspace)
        with gr.Row():
            approve_cast_style_button = gr.Button('Approve cast & style', variant='primary', scale=1, visible=False, interactive=False)
            cast_style_approval_status = gr.Textbox(label='Next step', value='Complete the cast and style setup, then approve it.', interactive=False, scale=3)
        cast_selected = gr.Dropdown(choices=[], label='Character to edit', info='Clear the selection to add someone new.')
        with gr.Row():
            cast_image = gr.Image(type='filepath', sources=['upload'], label='Character reference', height=340)
            with gr.Column():
                cast_name = gr.Textbox(label='Name')
                cast_voice_id = gr.Textbox(label='Voice continuity label', placeholder='voice-mara')
                appearance = gr.Textbox(label='Appearance and wardrobe', lines=4)
                voice = gr.Textbox(label='Voice and performance direction', lines=3)
                cast_extra_images = gr.File(label='Additional reference angles / wardrobe', file_types=['.png', '.jpg', '.jpeg', '.webp'], type='filepath', file_count='multiple')
        cast_save = gr.Button('Save character', variant='primary')
        gr.Markdown('Reference boards and voice direction are enough to approve the cast. Open the optional labs only when you want the local models to generate more assets.')
        character_tools_toggle = gr.Checkbox(label='Show advanced character tools', value=False, info='Open AI cast extraction, reference generation, and the voice lab.')
        character_tools_style = gr.HTML(value=advanced_character_tools_style(False))
        cast_gallery = gr.Gallery(label='Reference board', columns=4, height=220, object_fit='cover', interactive=False)
        with gr.Column(visible=False) as character_advanced_column:
            with gr.Accordion('AI cast pass · screenplay to editable characters', open=False, elem_classes=['advanced-character-panel']):
                gr.Markdown('Use the saved local LM Studio writer to extract named screenplay characters and conservative, repeatable appearance and voice direction. Existing manual cast entries are preserved. New entries are saved without images so you can review them before generating identity references.')
                with gr.Row():
                    cast_ai_button = gr.Button('Extract cast from screenplay', variant='secondary', scale=2)
                    cast_ai_status = gr.Textbox(label='AI cast pass status', value='Save a screenplay, then run the local AI cast pass.', interactive=False, scale=3)
                cast_ai_table = gr.Dataframe(headers=list(cast_ai_headers), value=[], interactive=False, type='array', label='AI cast review')
            with gr.Accordion('Generate a local character reference with ComfyUI', open=False, elem_classes=['advanced-character-panel']):
                gr.Markdown('Use SDXL for fast references, IP-Adapter or PhotoMaker after saving a primary reference, and FLUX.2 Klein for a slower quality pass. All enabled engines run locally and save their prompt, seed, model, references, and provider job into the episode board.')
                with gr.Row():
                    comfy_endpoint = gr.Textbox(label='ComfyUI endpoint', value='http://127.0.0.1:8188', scale=2)
                    comfy_checkpoint = gr.Dropdown(label='SDXL checkpoint (SDXL modes)', value='sd_xl_base_1.0.safetensors', allow_custom_value=True, scale=2)
                    comfy_checkpoints_button = gr.Button('Discover checkpoints', scale=1)
                    comfy_save_button = gr.Button('Save still settings', scale=1)
                comfy_identity_mode = gr.Dropdown(
                    ['SDXL baseline', 'SDXL + IP-Adapter identity', 'SDXL + PhotoMaker identity', 'FLUX.2 Klein quality'],
                    value='SDXL baseline',
                    label='Reference method',
                    info='IP-Adapter and PhotoMaker reuse a saved primary reference. FLUX.2 Klein uses its local Qwen encoder and VAE for a quality pass.',
                )
                comfy_prompt = gr.Textbox(label='Reference prompt', placeholder='Leave empty to build one from the character description.', lines=4)
                comfy_negative = gr.Textbox(label='Negative prompt', value='cartoon, illustration, distorted face, extra fingers, text, watermark', lines=2)
                with gr.Row():
                    comfy_width = gr.Dropdown([512, 768, 1024], value=768, label='Width')
                    comfy_height = gr.Dropdown([512, 768, 1024], value=768, label='Height')
                    comfy_seed = gr.Number(value=42025, precision=0, label='Seed')
                    comfy_primary = gr.Checkbox(value=True, label='Make primary reference')
                with gr.Row():
                    comfy_generate_button = gr.Button('Generate local reference', variant='primary')
                    comfy_status = gr.Textbox(label='Reference generation status', interactive=False, scale=3)
            with gr.Accordion('Voice lab · Qwen3-TTS', open=False, elem_classes=['advanced-character-panel']):
                gr.Markdown('Generate a reusable voice design or clone locally. Point this at an already downloaded Qwen3-TTS model directory; model downloads are disabled unless you explicitly enable them. Use only audio you have permission to clone.')
                with gr.Row():
                    voice_mode = gr.Dropdown(['Voice design', 'Voice clone'], value='Voice design', label='Voice mode')
                    voice_language = gr.Dropdown(list(VOICE_LANGUAGES), value='English', label='Language')
                    voice_model_ref = gr.Textbox(label='Local model directory or Hugging Face id', value=voice_model_reference, scale=2)
                    voice_allow_download = gr.Checkbox(value=False, label='Allow model download')
                voice_text = gr.Textbox(label='Spoken text', placeholder='A short line for this character.', lines=3)
                voice_instruction = gr.Textbox(label='Voice description / acting direction', placeholder='Low, calm American voice; restrained worry, then a breath of relief.', lines=2)
                with gr.Row():
                    voice_reference_audio = gr.Audio(label='Reference audio for clone mode', sources=['upload'], type='filepath', scale=2)
                    voice_reference_text = gr.Textbox(label='Reference transcript', placeholder='Exact words spoken in the reference audio.', lines=3, scale=2)
                    voice_x_vector = gr.Checkbox(value=False, label='X-vector only')
                with gr.Row():
                    voice_generate_button = gr.Button('Generate character voice', variant='primary')
                    voice_status = gr.Textbox(label='Voice generation status', interactive=False, scale=3)
                voice_preview = gr.Audio(label='Generated voice preview', type='filepath', interactive=False)
        gr.Markdown('Select a character to load and edit their reference board, appearance, and voice direction. Renaming preserves their links to shots.')
    return {
        name: value for name, value in locals().items()
        if name not in {'startup_cast_style', 'startup_cast_workspace', 'cast_ai_headers', 'voice_model_reference', 'Any', 'Sequence', 'gr'}
    }
