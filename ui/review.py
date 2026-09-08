"""Gradio construction for the Review workspace.

Review keeps the exception queue and screening room visible while placing the
reproducible shot inspector and optional AI labs behind the advanced switch.
Callbacks remain in :mod:`cinema`; this module only creates the component tree.
"""

from __future__ import annotations

from typing import Any, Sequence

import gradio as gr


def build_review_tab(
    *,
    startup_review_issue_queue: str,
    startup_shot_strip: str,
    startup_camera_preview: str,
    review_issue_actions: Sequence[str],
    take_ratings: Sequence[str],
    visual_review_focuses: Sequence[str],
    visual_review_scopes: Sequence[str],
    shot_filters: Sequence[str],
    framing_choices: Sequence[str],
    movement_choices: Sequence[str],
    lens_choices: Sequence[str],
    depth_choices: Sequence[str],
    camera_height_choices: Sequence[str],
    focus_mode_choices: Sequence[str],
    aperture_choices: Sequence[str],
    shot_template_choices: Sequence[str],
    lighting_choices: Sequence[str],
    variant_count_choices: Sequence[int],
    whisper_model_reference: str,
) -> dict[str, Any]:
    """Build Review and return every component used by the legacy callbacks."""
    with gr.Tab('Review', id='review'):
        review_issue_queue = gr.HTML(value=startup_review_issue_queue)
        with gr.Row():
            approve_cut_button = gr.Button('Approve cut', variant='primary', scale=1, visible=False, interactive=False)
            cut_approval_status = gr.Textbox(label='Next step', value='Resolve the review queue, then approve the cut.', interactive=False, scale=3)
        with gr.Row():
            review_issue_selector = gr.Dropdown(choices=[], label='Open issue', info='Choose one exception, then accept it or prepare the shot for a new take.', scale=3)
            review_issue_action = gr.Dropdown(list(review_issue_actions), value=review_issue_actions[0], label='Issue action', scale=1)
            resolve_review_issue_button = gr.Button('Apply issue action', variant='secondary', scale=1)
        review_issue_action_status = gr.Textbox(label='Issue action status', value='Choose an open issue to accept, regenerate, or edit.', interactive=False)
        with gr.Row():
            with gr.Column(scale=2):
                player = gr.Video(label='Screening room', interactive=False, height=390)
                media_status = gr.Textbox(label='Media facts', value='Choose a rendered take to inspect its media facts.', interactive=False)
                takes = gr.Dropdown(label='Takes', choices=[], elem_classes=['advanced-review-panel'])
                with gr.Row(elem_classes=['advanced-review-panel']):
                    take_rating = gr.Dropdown(list(take_ratings), value='Unrated', label='Take decision', scale=1)
                    take_review_notes = gr.Textbox(label='Review notes', placeholder='Continuity, performance, lip sync, or edit note…', scale=2)
                    save_take_review_button = gr.Button('Save review', scale=1)
                with gr.Column(visible=False) as review_labs_column:
                    with gr.Accordion('AI visual review · Qwen3.8-27B', open=False, elem_classes=['advanced-review-panel']):
                        gr.Markdown('Send one representative frame to the configured local LM Studio vision model. The result is saved against this take with its frame, focus, model, and orchestrator job so the editorial decision can be reproduced.')
                        with gr.Row():
                            visual_review_focus = gr.Dropdown(list(visual_review_focuses), value=visual_review_focuses[0], label='Review focus', scale=2)
                            visual_review_button = gr.Button('Run AI visual review', variant='secondary', scale=1)
                        visual_review_status = gr.Textbox(label='Visual review status', value='Choose a rendered take, then run the local visual review.', interactive=False)
                        visual_review_output = gr.Markdown()
                    with gr.Accordion('Episode AI review pass · Qwen3.8-27B', open=False, elem_classes=['advanced-review-panel']):
                        gr.Markdown('Review the current rendered take for every shot in order. The pass extracts one representative frame per shot, saves each review with its output fingerprint, and uses the same pause, resume, and safe-stop behavior as the other supervised passes.')
                        with gr.Row():
                            visual_review_scope = gr.Dropdown(list(visual_review_scopes), value=visual_review_scopes[0], label='Review scope', scale=2)
                            visual_review_batch_preflight_button = gr.Button('Preflight review pass', scale=1)
                            visual_review_batch_button = gr.Button('Run episode review pass', variant='secondary', scale=1)
                            visual_review_batch_pause_button = gr.Button('Pause')
                            visual_review_batch_resume_button = gr.Button('Resume')
                            visual_review_batch_cancel_button = gr.Button('Stop', variant='stop')
                        visual_review_batch_status = gr.Textbox(label='Episode visual review pass', value='Run review preflight after rendering shots.', interactive=False)
                        visual_review_batch_table = gr.Dataframe(headers=['Shot', 'Shot id', 'Result', 'Details'], value=[], interactive=False, type='array', label='Episode review readiness')
                    with gr.Row(elem_classes=['advanced-review-panel']):
                        compare_takes = gr.Button('Compare takes')
                        take_board_status = gr.Textbox(label='Take review', interactive=False, scale=2)
                    take_board = gr.Image(label='Take comparison', type='filepath', interactive=False, height=240, elem_classes=['advanced-review-panel'])
                    with gr.Accordion('AI storyboard still · ComfyUI', open=False, elem_classes=['advanced-review-panel']):
                        gr.Markdown('Generate a landscape SDXL frame from the saved shot direction before using video time. The endpoint, checkpoint, and identity mode come from **Characters → Generate a local character reference**; the still is saved with its prompt, seed, reference, and provider job.')
                        with gr.Row():
                            shot_storyboard_generate_button = gr.Button('Generate storyboard still', variant='secondary', scale=1)
                            shot_storyboard_status = gr.Textbox(label='Storyboard still', value='Select a shot, then generate a planning frame.', interactive=False, scale=3)
                        shot_storyboard_frame = gr.Image(label='Selected shot storyboard', type='filepath', interactive=False, height=240)
                    with gr.Row(elem_classes=['advanced-review-panel']):
                        capture_frame = gr.Dropdown(['First frame', 'Last frame'], value='First frame', label='Capture frame', scale=1)
                        capture_frame_button = gr.Button('Save frame to cast', scale=1)
                use = gr.Button('Use this take in the episode', elem_classes=['advanced-review-panel'])
                table = gr.Dataframe(headers=['Shot', 'Scene', 'State', 'Cut', 'Seconds', 'Dialogue', 'Audio', 'Resolution', 'Review'], interactive=False, label='Episode shot board')
                gr.Markdown('### Visual shot strip')
                shot_strip = gr.HTML(value=startup_shot_strip)
                review_tools_toggle = gr.Checkbox(label='Show advanced shot tools', value=False, info='Open the detailed shot editor, continuity controls, camera recipe, and render actions for a selected shot.')
                review_tools_style = gr.HTML(value='<style>.advanced-review-panel{display:none!important}</style>')
                selected = gr.Dropdown(choices=[], label='Shot to screen', info='Choose a shot to load its saved take. Open advanced shot tools only when it needs editing.')
                with gr.Row(elem_classes=['advanced-review-panel']):
                    new = gr.Button('New shot')
                    duplicate = gr.Button('Duplicate shot')
                    archive = gr.Button('Archive / restore')
                    carry = gr.Button('Use previous ending frame')
                    earlier = gr.Button('Move earlier')
                    later = gr.Button('Move later')
                with gr.Row(elem_classes=['advanced-review-panel']):
                    shot_search = gr.Textbox(label='Find shot', placeholder='Search shot id, scene, type, or dialogue…', scale=2)
                    scene_filter = gr.Dropdown(choices=['All scenes'], value='All scenes', label='Scene', scale=1, info='Focus the browser on one scene.')
                    shot_filter = gr.Dropdown(list(shot_filters), value=shot_filters[0], label='Show', scale=1)
                    shot_browser_status = gr.Textbox(label='Shot browser', interactive=False, scale=2)
            with gr.Column(scale=1, visible=False, elem_classes=['advanced-review-panel']) as review_tools_column:
                character = gr.Dropdown(choices=[], label='Cast', multiselect=True, info='Select every adult visible in this shot. The first selected cast member supplies the primary voice label.')
                reference_choice = gr.Dropdown(choices=[], label='Reference to use', info='Choose a saved angle or wardrobe reference for this shot.')
                with gr.Row():
                    reference = gr.Image(type='filepath', sources=['upload'], label='Starting frame / reference', height=180)
                    ending_reference = gr.Image(type='filepath', sources=['upload'], label='Ending frame (optional)', height=180)
                action = gr.Textbox(label='What happens?', lines=3, placeholder='She sets the unopened letter on the table and waits.')
                dialogue = gr.Textbox(label='Spoken words', info='LTX generates native audio by default. Generate a Qwen3-TTS line below when you want the saved character voice.')
                with gr.Row():
                    generate_line_audio_button = gr.Button('Generate Qwen3-TTS line voice', variant='secondary')
                    line_audio_status = gr.Textbox(label='Dialogue audio', value='Native LTX audio is selected.', interactive=False, scale=2)
                line_audio_preview = gr.Audio(label='Selected external line audio', type='filepath', interactive=False)
                with gr.Accordion('Shot sound design', open=False):
                    gr.Markdown('Add one permitted local sound-effect cue to this shot. It is mixed under native LTX or Qwen3-TTS audio at export and saved with the shot settings.')
                    with gr.Row():
                        shot_sound_effect_upload = gr.Audio(label='Shot sound effect', sources=['upload'], type='filepath', scale=3)
                        shot_sound_effect_gain = gr.Slider(-60, 6, value=-12, step=1, label='Cue gain (dB)', scale=1)
                        shot_sound_effect_loop = gr.Checkbox(value=False, label='Loop to shot length', scale=1)
                    with gr.Row():
                        save_shot_sound_effect_button = gr.Button('Save shot sound effect', variant='secondary')
                        clear_shot_sound_effect_button = gr.Button('Clear shot sound effect')
                        shot_sound_effect_status = gr.Textbox(label='Sound design', value='No shot sound effect saved. Native LTX or Qwen3-TTS audio will be preserved.', interactive=False, scale=3)
                with gr.Accordion('Speech review · Whisper', open=False):
                    gr.Markdown('Transcribe the rendered take locally to compare the spoken result with the script. Saved Whisper segments drive subtitle timing; scripted dialogue remains the fallback.')
                    with gr.Row():
                        whisper_model_ref = gr.Textbox(label='Local Whisper model directory or Hugging Face id', value=whisper_model_reference, scale=2)
                        whisper_language = gr.Dropdown(['Auto', 'English', 'Chinese', 'Japanese', 'Korean', 'French', 'German', 'Spanish', 'Portuguese', 'Russian'], value='Auto', label='Language')
                        whisper_allow_download = gr.Checkbox(value=False, label='Allow model download')
                    with gr.Row():
                        transcribe_button = gr.Button('Transcribe selected take', variant='secondary')
                        transcript_status = gr.Textbox(label='Speech review', value='No Whisper transcript saved for this shot.', interactive=False, scale=2)
                    transcript_preview = gr.Textbox(label='Transcript', lines=3, interactive=False)
                speaker = gr.Dropdown(choices=[], label='Dialogue speaker', info='Choose which selected cast member says the spoken words.')
                location = gr.Textbox(label='Location', value='Apartment kitchen at dusk')
                with gr.Row():
                    location_asset = gr.Dropdown(choices=[], label='Saved location asset', info='Optional reusable place description.', scale=1)
                    prop_assets = gr.Dropdown(choices=[], label='Saved prop assets', multiselect=True, info='Optional reusable objects visible in this shot.', scale=1)
                    continuity_apply_button = gr.Button('Apply to shot', scale=1)
                continuity_apply_status = gr.Textbox(label='Shot continuity', value='No saved location or prop assets assigned.', interactive=False)
                notes = gr.Textbox(label='Continuity notes', lines=2, placeholder='Keep the same jacket, prop, eyeline, and emotional state across adjacent shots.')
                include_in_cut = gr.Checkbox(label='Include in episode cut', value=True, info='Turn this off to keep an alternate or coverage shot in the project without exporting it.')
                with gr.Row():
                    framing = gr.Dropdown(list(framing_choices), value=framing_choices[0], label='Framing')
                    motion = gr.Dropdown(list(movement_choices), value=movement_choices[0], label='Camera movement')
                with gr.Row():
                    lens = gr.Dropdown(list(lens_choices), value=lens_choices[2], label='Lens')
                    depth = gr.Dropdown(list(depth_choices), value=depth_choices[1], label='Depth of field')
                with gr.Row():
                    camera_height = gr.Dropdown(list(camera_height_choices), value=camera_height_choices[0], label='Camera height')
                    focus_mode = gr.Dropdown(list(focus_mode_choices), value=focus_mode_choices[0], label='Focus behavior')
                    aperture = gr.Dropdown(list(aperture_choices), value=aperture_choices[1], label='Aperture')
                gr.Markdown('#### Camera viewfinder\nA lightweight full-frame estimate makes lens, framing, focus, and movement choices visible before a render. It is a prompt-direction aid, not a replacement for a 3D optical renderer.')
                camera_preview = gr.HTML(value=startup_camera_preview)
                with gr.Row():
                    shot_template = gr.Dropdown(list(shot_template_choices), value='Dialogue', label='Shot template', info='Seeds the camera controls from the shot type. You can override each field.')
                    apply_template_button = gr.Button('Apply template')
                with gr.Row():
                    saved_preset = gr.Dropdown(choices=[], label='Saved camera preset', scale=2, info='Episode-scoped recipes for a repeatable visual language.')
                    apply_saved_preset_button = gr.Button('Apply saved preset', scale=1)
                with gr.Row():
                    preset_name = gr.Textbox(label='Preset name', placeholder='Late-night dialogue', scale=2)
                    save_preset_button = gr.Button('Save current camera', scale=1)
                    preset_status = gr.Textbox(label='Preset status', interactive=False, scale=2)
                light = gr.Dropdown(list(lighting_choices), value=lighting_choices[0], label='Lighting')
                with gr.Row():
                    seconds = gr.Slider(2, 10, value=5, step=1, label='Seconds')
                    seed = gr.Number(value=42025, precision=0, label='Seed')
                ai_shot_button = gr.Button('Draft shot with local AI')
                save = gr.Button('Save shot', variant='primary')
                preflight_button = gr.Button('Preflight selected shot')
                preflight_status = gr.Textbox(label='Render preflight', value='Select a shot, then run preflight before using GPU time.', interactive=False)
                preflight_table = gr.Dataframe(headers=['Check', 'Status', 'Details'], interactive=False, type='array', label='Shot readiness')
                render = gr.Button('Generate selected shot', variant='primary')
                with gr.Accordion('Take variants · local LTX', open=False):
                    gr.Markdown('Render several deterministic takes for the selected shot in one supervised pass. Each completed take is preserved in the take board with its seed, media facts, review state, and orchestration job. The newest take stays current until you choose another one.')
                    with gr.Row():
                        variant_count = gr.Dropdown(list(variant_count_choices), value=2, label='Number of takes', scale=1)
                        generate_variants_button = gr.Button('Generate take variants', variant='secondary', scale=2)
                        variant_pause_button = gr.Button('Pause')
                        variant_resume_button = gr.Button('Resume')
                        variant_cancel_button = gr.Button('Stop', variant='stop')
                    variant_batch_status = gr.Textbox(label='Take variant pass', value='Select a saved shot, then choose how many takes to render.', interactive=False)
                gr.Markdown('Camera choices are prompt direction. An ending frame can guide a controlled start-to-end move. Start with short takes; character and voice consistency need review.')
                prompt_preview = gr.Textbox(label='Saved direction', interactive=False, lines=3)
    return {
        name: value for name, value in locals().items()
        if name not in {'review_issue_actions', 'take_ratings', 'visual_review_focuses', 'visual_review_scopes', 'shot_filters', 'framing_choices', 'movement_choices', 'lens_choices', 'depth_choices', 'camera_height_choices', 'focus_mode_choices', 'aperture_choices', 'shot_template_choices', 'lighting_choices', 'variant_count_choices', 'startup_review_issue_queue', 'startup_shot_strip', 'startup_camera_preview', 'whisper_model_reference'}
        and name not in {'Any', 'Sequence', 'gr'}
    }
