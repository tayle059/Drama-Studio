import json
import tempfile
import unittest
import time
from pathlib import Path
from unittest.mock import patch
import zipfile
import subprocess
from PIL import Image
import cinema as app


class CinemaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=app.ROOT)
        self.root = Path(self.temp.name)
        self.patcher = patch.object(app.core, 'EPISODES_ROOT', self.root)
        self.patcher.start()
        app.BATCH_CANCEL.clear()
        app.BATCH_PAUSE.clear()
        self.project = app.core.new_project('Test', 'A secret', project_name='test')

    def tearDown(self):
        app.BATCH_CANCEL.clear()
        app.BATCH_PAUSE.clear()
        self.patcher.stop()
        self.temp.cleanup()

    def test_direction_dialogue_and_take_preservation(self):
        app.save_cast('test', 'Mara', 'Green sweater', 'Soft American accent', None)
        args = ['test', None, 'mara', 'She hesitates.', 'I kept the letter.', app.FRAMING[0], app.MOVEMENT[1], app.LIGHTING[0], 'Kitchen', 5, 22, None]
        app.save_shot(*args)
        p, ep = app.load('test')
        shot = ep['shots'][0]
        preset = json.loads((p / shot['preset_path']).read_text())
        self.assertIn('I kept the letter.', preset['prompt'])
        self.assertIn('Soft American accent', preset['prompt'])
        self.assertIn('Slow push in', preset['prompt'])
        shot.update(status='rendered', output_path='rendered/previous.mp4')
        app.core.save_episode(p, ep)
        args[1] = shot['id']
        args[3] = 'She smiles.'
        app.save_shot(*args)
        _, ep = app.load('test')
        self.assertEqual(ep['shots'][0]['takes'][0]['output_path'], 'rendered/previous.mp4')
        self.assertEqual(ep['shots'][0]['takes'][0]['direction']['action'], 'She hesitates.')
        self.assertEqual(ep['shots'][0]['status'], 'ready')

    def test_continuity_assets_attach_to_shot_and_prompt(self):
        app.core.add_continuity_asset(
            self.project,
            'Location',
            'mara-kitchen',
            "Mara's kitchen",
            'Narrow galley kitchen with a worn oak table and amber practicals.',
            'Green mug stays frame right; envelope remains unopened until the reveal.',
        )
        app.core.add_continuity_asset(
            self.project,
            'Prop',
            'green-mug',
            'Green mug',
            'Chipped green ceramic mug with a thin white rim.',
            'Keep the handle pointing toward camera.',
        )
        app.save_shot(
            'test', None, [], 'She waits beside the table.', '', app.FRAMING[0], app.MOVEMENT[0],
            app.LIGHTING[0], 'Kitchen', 5, 42, None,
        )
        shot_id = app.load('test')[1]['shots'][0]['id']
        status = app.apply_continuity_assets('test', shot_id, 'mara_kitchen', ['green_mug'])
        self.assertIn('Mara\'s kitchen', status)
        _, episode = app.load('test')
        shot = episode['shots'][0]
        self.assertEqual(shot['location_asset_id'], 'mara_kitchen')
        self.assertEqual(shot['prop_asset_ids'], ['green_mug'])
        preset = json.loads((self.project / shot['preset_path']).read_text())
        self.assertIn('Narrow galley kitchen', preset['prompt'])
        self.assertIn('Green mug', preset['prompt'])

    def test_continuity_asset_migration_adds_empty_library(self):
        payload = {
            'schema_version': 2,
            'metadata': {'title': 'Old'},
            'workflow': {'fps': 24},
            'shots': [{'id': 'old-shot', 'duration_seconds': 3}],
        }
        path = self.project / 'episode.json'
        path.write_text(json.dumps(payload), encoding='utf-8')
        _, episode = app.load('test')
        self.assertEqual(episode['schema_version'], app.core.CURRENT_SCHEMA_VERSION)
        self.assertEqual(episode['continuity_assets'], {'locations': {}, 'props': {}})
        self.assertEqual(episode['shots'][0]['location_asset_id'], '')
        self.assertEqual(episode['shots'][0]['prop_asset_ids'], [])

    def test_scene_continuity_pass_updates_every_shot_and_preserves_takes(self):
        app.core.add_continuity_asset(self.project, 'Location', 'hallway', 'Apartment hallway', 'Long narrow hallway.', 'The blue runner stays centered.')
        app.core.add_continuity_asset(self.project, 'Prop', 'keys', 'Brass keys', 'A small brass key ring.', 'Keys remain in the right hand.')
        for index in range(2):
            app.save_shot(
                'test', None, [], f'Shot {index + 1}', '', app.FRAMING[0], app.MOVEMENT[0],
                app.LIGHTING[0], 'Hallway', 5, 40 + index, None,
            )
        path, episode = app.load('test')
        episode['shots'][0]['status'] = 'rendered'
        episode['shots'][0]['output_path'] = 'rendered/kept.mp4'
        app.core.save_episode(path, episode)
        rows, status = app.apply_scene_continuity_assets('test', 'Hallway', 'hallway', ['keys'])
        self.assertIn('2 shot(s)', status)
        self.assertEqual(len(rows), 1)
        _, episode = app.load('test')
        self.assertTrue(all(shot['location_asset_id'] == 'hallway' for shot in episode['shots']))
        self.assertTrue(all(shot['prop_asset_ids'] == ['keys'] for shot in episode['shots']))
        self.assertEqual(episode['shots'][0]['status'], 'ready')
        self.assertEqual(episode['shots'][0]['takes'][0]['output_path'], 'rendered/kept.mp4')
        self.assertIn('Apartment hallway', json.loads((self.project / episode['shots'][0]['preset_path']).read_text())['prompt'])

    def test_next_episode_copies_continuity_library_and_reference_files(self):
        source_image = self.project / 'references' / 'kitchen.png'
        source_image.write_bytes(b'PNG')
        app.core.add_continuity_asset(
            self.project, 'Location', 'kitchen', 'Kitchen set',
            'A narrow kitchen with amber practicals.', 'The green mug stays on frame right.',
            [str(source_image)],
        )
        dropdown, status = app.create('Next episode', 'A new secret', 1, 2, 60, 'test')
        self.assertIn('continuity asset(s)', status)
        target_name = dropdown.value
        target_path, target_episode = app.load(target_name)
        asset = target_episode['continuity_assets']['locations']['kitchen']
        self.assertEqual(asset['name'], 'Kitchen set')
        self.assertTrue(asset['reference_images'])
        self.assertTrue(Path(asset['reference_images'][0]).is_file())
        self.assertNotEqual(Path(asset['reference_images'][0]).resolve(), source_image.resolve())

    def test_failed_render_cannot_reuse_old_video(self):
        app.core.add_shot(self.project, 'test-shot', 'Kitchen', 'reaction', 'She waits.')
        (self.project / 'rendered' / 'old.mp4').write_bytes(b'old')
        with patch.object(app.core.subprocess, 'run') as runner:
            runner.return_value.returncode = 0
            with self.assertRaises(RuntimeError):
                app.core.render_shot(self.project)
        self.assertEqual(app.load('test')[1]['shots'][0]['status'], 'error')

    def test_keyboard_interrupt_marks_render_retryable(self):
        app.core.add_shot(self.project, 'interrupt-shot', 'Kitchen', 'reaction', 'She waits.')
        with patch.object(app.core.subprocess, 'run', side_effect=KeyboardInterrupt()):
            with self.assertRaises(KeyboardInterrupt):
                app.core.render_shot(self.project)
        shot = app.load('test')[1]['shots'][0]
        self.assertEqual(shot['status'], 'error')
        self.assertIn('interrupted', shot['last_error'].lower())
        self.assertNotIn('render_phase', shot)

    def test_render_launches_wan2gp_with_unbuffered_output(self):
        app.core.add_shot(self.project, 'startup-check', 'Kitchen', 'reaction', 'She waits.')
        captured = {}

        def fake_run(command, **kwargs):
            if '--output-dir' not in command:
                return subprocess.CompletedProcess(command, 0, 'No models are currently loaded\n', '')
            captured['command'] = command
            captured['env'] = kwargs.get('env', {})
            output_dir = Path(command[command.index('--output-dir') + 1])
            output_dir.mkdir(parents=True, exist_ok=True)
            (output_dir / 'startup-check.mp4').write_bytes(b'video')
            return subprocess.CompletedProcess(command, 0, '', '')

        media = {
            'path': str(self.project / 'rendered' / 'startup-check.mp4'),
            'size_bytes': 5,
            'duration_seconds': 5.0,
            'video': {'codec': 'h264', 'width': 512, 'height': 288},
            'audio': None,
            'has_audio': False,
            'probe_status': 'verified',
        }
        with patch.object(app.core.subprocess, 'run', side_effect=fake_run), patch.object(app.core, 'inspect_media', return_value=media):
            app.core.render_shot(self.project)

        self.assertEqual(captured['command'][1], '-u')
        self.assertEqual(captured['command'][2], 'wgp.py')
        self.assertEqual(captured['env']['PYTHONUNBUFFERED'], '1')
        self.assertTrue(captured['env']['NUMBA_CACHE_DIR'].endswith('cache\\numba'))
        self.assertTrue(Path(captured['env']['NUMBA_CACHE_DIR']).is_dir())
        telemetry = app.load('test')[1]['shots'][0]['render_telemetry']
        self.assertIn('sample_count', telemetry)
        log_path = self.project / 'rendered' / 'logs' / '0001-startup_check.stdout.log'
        self.assertIn('Launching Wan2GP', log_path.read_text(encoding='utf-8'))
        self.assertIn('startup/model load', (self.project / 'rendered' / 'logs' / '0001-startup_check.stderr.log').read_text(encoding='utf-8'))

    def test_generation_error_explains_gpu_memory_recovery(self):
        message = app.format_generation_error(RuntimeError('CUDA out of memory while allocating latent'))
        self.assertIn('512×288', message)
        self.assertIn('profile 4', message)
        self.assertIn('completed takes are safe', message)

    def test_generation_error_explains_provider_recovery(self):
        message = app.format_generation_error(RuntimeError('ComfyUI endpoint http://127.0.0.1:8188 refused connection'))
        self.assertIn('could not reach or start the local image provider', message)
        self.assertIn('saved ComfyUI log', message)

    def test_orchestrator_job_controls_cancel_and_retry(self):
        queued = app.ORCHESTRATOR.start_job(
            self.project,
            role='writing',
            model_id='writer-qwen3.8-9b-uncensored',
            kind='screenplay_draft',
            payload={'prompt': 'draft'},
        )
        rows, status, selector = app.cancel_orchestration_job('test', queued['id'])
        self.assertIn('cancelled', status)
        self.assertTrue(rows)
        retry_rows, retry_status, retry_selector = app.retry_orchestration_job('test', queued['id'])
        self.assertIn('Queued retry', retry_status)
        self.assertTrue(retry_rows)
        self.assertTrue(hasattr(retry_selector, 'choices'))

    def test_orchestration_job_startup_data_does_not_create_a_component(self):
        app.ORCHESTRATOR.start_job(
            self.project,
            role='writing',
            model_id='writer-qwen3.8-9b-uncensored',
            kind='screenplay_draft',
            payload={'prompt': 'draft'},
        )
        choices, selected = app._orchestration_job_choice_values('test')
        self.assertTrue(choices)
        self.assertEqual(selected, choices[0][1])
        # Event callbacks still return a Gradio update, while build_ui uses the
        # pure data helper so no orphan dropdown is rendered above the masthead.
        hydrated = app.orchestration_job_choices('test')
        self.assertEqual(hydrated.choices, choices)
        self.assertEqual(hydrated.value, selected)

    def test_replayable_orchestrator_retry_runs_original_operation(self):
        queued = app.ORCHESTRATOR.start_job(
            self.project,
            role='video',
            model_id='video-ltx2.5-distilled-nvfp4',
            kind='video_render',
            payload={'shot_id': 'first'},
        )
        app.ORCHESTRATOR.cancel_job(self.project, queued['id'])
        with patch.object(app, 'generate', return_value=('rendered/first.mp4', 'Retry finished')) as renderer:
            _, status, selector = app.retry_orchestration_job('test', queued['id'])
            retry_id = selector.value
            for _ in range(50):
                retry = app.ORCHESTRATOR.get_job(self.project, retry_id)
                if retry.get('status') in {'completed', 'failed'}:
                    break
                time.sleep(0.02)
        self.assertIn('Started retry', status)
        self.assertEqual(retry.get('status'), 'completed')
        self.assertEqual(retry.get('result'), 'Retry finished')
        renderer.assert_called_once_with('test', 'first')

    def test_lmstudio_retry_replays_saved_editor_handler(self):
        queued = app.ORCHESTRATOR.start_job(
            self.project,
            role='writing',
            model_id='writer-qwen3.8-9b-uncensored',
            kind='lmstudio_completion',
            payload={
                'endpoint': 'http://127.0.0.1:1234',
                'model': 'writer-local',
                'replay': {'handler': 'screenplay_expand_from_plan'},
            },
        )
        app.ORCHESTRATOR.cancel_job(self.project, queued['id'])
        with patch.object(app, 'expand_screenplay_from_plan_with_ai', return_value=('Expanded', 'screenplay', [])) as editor:
            _, status, selector = app.retry_orchestration_job('test', queued['id'])
            retry_id = selector.value
            for _ in range(50):
                retry = app.ORCHESTRATOR.get_job(self.project, retry_id)
                if retry.get('status') in {'completed', 'failed'}:
                    break
                time.sleep(0.02)
        self.assertIn('Started retry', status)
        self.assertEqual(retry.get('status'), 'completed')
        editor.assert_called_once_with('test', 'http://127.0.0.1:1234', 'writer-local')

    def test_visual_review_retry_replays_saved_shot_and_take(self):
        queued = app.ORCHESTRATOR.start_job(
            self.project,
            role='review',
            model_id='review-qwen3.5-9b',
            kind='visual_take_review',
            payload={
                'endpoint': 'http://127.0.0.1:1234',
                'model': 'qwen/qwen3.8-27b',
                'replay': {'handler': 'visual_take_review', 'shot_id': 'first', 'take': 'current', 'focus': 'Composition and identity'},
            },
        )
        app.ORCHESTRATOR.cancel_job(self.project, queued['id'])
        with patch.object(app, 'ai_visual_review', return_value=('Review saved', 'Review')) as reviewer:
            _, status, selector = app.retry_orchestration_job('test', queued['id'])
            retry_id = selector.value
            for _ in range(50):
                retry = app.ORCHESTRATOR.get_job(self.project, retry_id)
                if retry.get('status') in {'completed', 'failed'}:
                    break
                time.sleep(0.02)
        self.assertIn('Started retry', status)
        self.assertEqual(retry.get('status'), 'completed')
        reviewer.assert_called_once_with(
            'test', 'first', 'current', 'http://127.0.0.1:1234', 'qwen/qwen3.8-27b', 'Composition and identity'
        )

    def test_comfyui_reference_generation_saves_provenance_and_job(self):
        app.save_cast('test', 'Mara', 'Adult woman in a green sweater', 'Quiet voice', None, voice_id='voice-mara')

        class FakeComfy:
            def __init__(self, endpoint):
                self.endpoint = endpoint

            def health(self):
                return {'system': 'ok'}

            def sdxl_workflow(self, *args, **kwargs):
                return {'workflow': True}

            def generate_sdxl(self, workflow, target):
                target = Path(target)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b'PNG')
                return target, 'prompt-1', {'filename': target.name, 'subfolder': '', 'type': 'output'}

        with patch.object(app, 'ComfyUIClient', FakeComfy), patch.object(app.ORCHESTRATOR, '_run_lms', return_value=(False, 'not used')):
            status, output, references = app.generate_character_reference(
                'test', 'mara', '', '', 'http://127.0.0.1:8188', 'sd_xl_base_1.0.safetensors', 512, 512, 42, True
            )
        self.assertIn('Generated and saved', status)
        self.assertTrue(Path(output).is_file())
        _, episode = app.load('test')
        character = episode['characters']['mara']
        self.assertEqual(character['reference_image'], output)
        self.assertEqual(character['reference_sources'][-1]['prompt_id'], 'prompt-1')
        manifest = json.loads((self.project / 'orchestration.json').read_text(encoding='utf-8'))
        self.assertTrue(any(item.get('kind') == 'character_reference' for item in manifest.get('artifacts', [])))
        jobs = app.ORCHESTRATOR.list_jobs(self.project)
        self.assertTrue(any(job.get('kind') == 'character_reference' and job.get('status') == 'completed' for job in jobs))

    def test_comfyui_ipadapter_reference_reuses_saved_primary(self):
        source = self.root / 'source.png'
        source.write_bytes(b'PNG')
        app.save_cast('test', 'Mara', 'Adult woman in a green sweater', 'Quiet voice', str(source), voice_id='voice-mara')
        calls = {}

        class FakeComfy:
            def __init__(self, endpoint):
                self.endpoint = endpoint

            def health(self):
                return {'system': 'ok'}

            def stage_input_image(self, source, prefix='drama_studio'):
                calls['staged_source'] = str(source)
                return 'drama_studio/mara-reference.png'

            def sdxl_ipadapter_workflow(self, *args, **kwargs):
                calls['workflow'] = kwargs
                return {'workflow': 'identity'}

            def generate_sdxl(self, workflow, target):
                target = Path(target)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b'PNG')
                return target, 'prompt-ipadapter', {'filename': target.name, 'subfolder': '', 'type': 'output'}

        with patch.object(app, 'ComfyUIClient', FakeComfy), patch.object(app.ORCHESTRATOR, '_run_lms', return_value=(False, 'not used')):
            status, output, references = app.generate_character_reference(
                'test', 'mara', '', '', 'http://127.0.0.1:8188', 'sd_xl_base_1.0.safetensors', 512, 512, 43, True,
                'SDXL + IP-Adapter identity'
            )
        self.assertIn('IP-Adapter identity', status)
        self.assertTrue(Path(output).is_file())
        self.assertTrue(Path(calls['staged_source']).is_file())
        self.assertEqual(calls['workflow']['reference_image'], 'drama_studio/mara-reference.png')
        _, episode = app.load('test')
        self.assertEqual(episode['characters']['mara']['reference_sources'][-1]['model_id'], 'identity-ip-adapter')

    def test_comfyui_shot_storyboard_saves_provenance_and_job(self):
        app.save_cast('test', 'Mara', 'Adult woman in a green sweater', 'Quiet voice', None, voice_id='voice-mara')
        app.save_shot(
            'test', None, ['mara'], 'She opens the envelope beneath the kitchen light.',
            'I never sent that letter.', app.FRAMING[0], app.MOVEMENT[0], app.LIGHTING[0],
            'Kitchen', 5, 42, None, speaker='mara', notes='Keep the envelope visible in her left hand.',
        )
        shot_id = app.load('test')[1]['shots'][0]['id']
        calls = {}

        class FakeComfy:
            def __init__(self, endpoint):
                self.endpoint = endpoint

            def health(self):
                return {'system': 'ok'}

            def sdxl_workflow(self, *args, **kwargs):
                calls['workflow'] = kwargs
                calls['prompt'] = args[0]
                return {'workflow': 'storyboard'}

            def generate_sdxl(self, workflow, target):
                target = Path(target)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b'PNG')
                return target, 'prompt-storyboard', {'filename': target.name, 'subfolder': '', 'type': 'output'}

        with patch.object(app, 'ComfyUIClient', FakeComfy), patch.object(app.ORCHESTRATOR, '_run_lms', return_value=(False, 'not used')):
            status, output = app.generate_shot_storyboard(
                'test', shot_id, 'http://127.0.0.1:8188', 'sd_xl_base_1.0.safetensors', 'SDXL baseline'
            )
        self.assertIn('Generated storyboard still', status)
        self.assertTrue(Path(output).is_file())
        self.assertEqual(calls['workflow']['width'], 768)
        self.assertEqual(calls['workflow']['height'], 448)
        self.assertIn('opens the envelope', calls['prompt'])
        _, episode = app.load('test')
        shot = episode['shots'][0]
        self.assertTrue(shot['storyboard_path'].endswith('.png'))
        self.assertEqual(shot['storyboard']['model_id'], 'image-sdxl-1.0')
        self.assertEqual(shot['storyboard']['prompt_id'], 'prompt-storyboard')
        manifest = json.loads((self.project / 'orchestration.json').read_text(encoding='utf-8'))
        self.assertTrue(any(item.get('kind') == 'shot_storyboard' for item in manifest.get('artifacts', [])))
        jobs = app.ORCHESTRATOR.list_jobs(self.project)
        self.assertTrue(any(job.get('kind') == 'shot_storyboard' and job.get('status') == 'completed' for job in jobs))

    def test_comfyui_flux_quality_reference_records_flux_components(self):
        app.save_cast('test', 'Mara', 'Adult woman in a green sweater', 'Quiet voice', None, voice_id='voice-mara')
        calls = {}

        class FakeComfy:
            def __init__(self, endpoint):
                self.endpoint = endpoint

            def health(self):
                return {'system': 'ok'}

            def flux2_klein_workflow(self, *args, **kwargs):
                calls['workflow'] = kwargs
                return {'1': {'inputs': {'unet_name': 'flux.safetensors'}, 'class_type': 'UNETLoader'}, '2': {'inputs': {'clip_name': 'qwen.safetensors'}}, '5': {'inputs': {'vae_name': 'flux.vae'}}}

            def generate_sdxl(self, workflow, target):
                target = Path(target)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b'PNG')
                return target, 'prompt-flux', {'filename': target.name, 'subfolder': '', 'type': 'output'}

        with patch.object(app, 'ComfyUIClient', FakeComfy), patch.object(app.ORCHESTRATOR, '_run_lms', return_value=(False, 'not used')):
            status, output, references = app.generate_character_reference(
                'test', 'mara', '', '', 'http://127.0.0.1:8188', '', 512, 512, 44, True,
                'FLUX.2 Klein quality'
            )
        self.assertIn('FLUX.2 Klein', status)
        self.assertTrue(Path(output).is_file())
        self.assertEqual(calls['workflow']['width'], 512)
        _, episode = app.load('test')
        self.assertEqual(episode['characters']['mara']['reference_sources'][-1]['model_id'], 'image-flux2-klein-4b-fp8')

    def test_qwen_tts_voice_generation_saves_audio_and_provenance(self):
        app.save_cast('test', 'Mara', 'Adult woman in a green sweater', 'Low, calm American voice', None, voice_id='voice-mara')

        class FakeTTS:
            def __init__(self, model_ref, allow_download=False):
                self.model_ref = model_ref
                self.closed = False

            def generate_voice_design(self, text, language, instruction, output):
                target = Path(output)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b'WAV')
                return target, 24000

            def close(self):
                self.closed = True

        with patch.object(app, 'QwenTTSRuntime', FakeTTS), patch.object(app.ORCHESTRATOR, '_run_lms', return_value=(False, 'not used')):
            status, output = app.generate_character_voice(
                'test', 'mara', 'Voice design', 'I never sent that letter.', 'English',
                'Low, restrained American voice with a breath of worry.',
                str(self.root / 'tts-model'), None, '', False, False
            )
        self.assertIn('Generated and saved a designed voice', status)
        self.assertTrue(Path(output).is_file())
        _, episode = app.load('test')
        self.assertEqual(episode['characters']['mara']['voice_audio_path'], output)
        self.assertEqual(episode['voices']['mara']['sample_rate'], 24000)
        manifest = json.loads((self.project / 'orchestration.json').read_text(encoding='utf-8'))
        self.assertTrue(any(item.get('kind') == 'character_voice' for item in manifest.get('artifacts', [])))

    def test_qwen_tts_line_audio_is_assigned_to_shot_and_exported_as_external_track(self):
        app.save_cast('test', 'Mara', 'Adult woman in a green sweater', 'Low, calm American voice', None, voice_id='voice-mara')
        app.core.add_shot(self.project, 'line', 'Kitchen', 'dialogue', 'She speaks.', dialogue='I kept it.', character_ids=['mara'], speaker_id='mara')
        path, episode = app.load('test')
        episode['voices']['mara'] = {
            'origin': 'qwen3_tts_voice_design',
            'model_id': 'voice-qwen3-tts-1.7b-voicedesign',
            'model_ref': str(self.root / 'tts-model'),
            'language': 'English',
            'instruction': 'Low, calm American voice with restrained worry.',
        }
        app.core.save_episode(path, episode)

        class FakeTTS:
            def __init__(self, model_ref, allow_download=False):
                self.model_ref = model_ref

            def generate_voice_design(self, text, language, instruction, output):
                target = Path(output)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b'WAV')
                return target, 24000

            def close(self):
                return None

        with patch.object(app, 'QwenTTSRuntime', FakeTTS):
            status, output = app.generate_shot_dialogue_audio('test', 'line')
        self.assertIn('Export will use it', status)
        self.assertTrue(Path(output).is_file())
        _, episode = app.load('test')
        shot = episode['shots'][0]
        self.assertEqual(shot['audio_source'], 'qwen3_tts')
        self.assertEqual(shot['audio_path'], output)
        self.assertEqual(app.dialogue_audio_state('test', 'line')[0], output)
        manifest = json.loads((self.project / 'orchestration.json').read_text(encoding='utf-8'))
        self.assertTrue(any(item.get('kind') == 'shot_dialogue_audio' for item in manifest.get('artifacts', [])))

    def test_dialogue_audio_pass_is_persisted_and_skips_existing_tracks(self):
        app.save_cast('test', 'Mara', 'Adult woman in a green sweater', 'Low, calm American voice', None, voice_id='voice-mara')
        app.core.add_shot(self.project, 'line-1', 'Kitchen', 'dialogue', 'She speaks.', dialogue='I kept it.', character_ids=['mara'], speaker_id='mara')
        app.core.add_shot(self.project, 'line-2', 'Kitchen', 'reaction', 'She answers.', dialogue='Then you know why.', character_ids=['mara'], speaker_id='mara')
        path, episode = app.load('test')
        episode['voices']['mara'] = {
            'origin': 'qwen3_tts_voice_design',
            'model_id': 'voice-qwen3-tts-1.7b-voicedesign',
            'model_ref': str(self.root / 'tts-model'),
            'language': 'English',
            'instruction': 'Low, calm American voice with restrained worry.',
        }
        existing = path / 'audio' / 'dialogue' / 'existing.wav'
        existing.parent.mkdir(parents=True, exist_ok=True)
        existing.write_bytes(b'WAV')
        episode['shots'][0]['audio_path'] = str(existing)
        episode['shots'][0]['audio_source'] = 'qwen3_tts'
        app.core.save_episode(path, episode)

        rows, status = app.dialogue_audio_preflight('test', 'All dialogue shots')
        self.assertEqual(len(rows), 2)
        self.assertIn('1 shot(s) need audio', status)

        class FakeTTS:
            def __init__(self, model_ref, allow_download=False):
                self.model_ref = model_ref

            def generate_voice_design(self, text, language, instruction, output):
                target = Path(output)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b'WAV')
                return target, 24000

            def close(self):
                return None

        with patch.object(app, 'QwenTTSRuntime', FakeTTS):
            events = list(app.generate_all_dialogue_audio_live('test', 'All dialogue shots'))
        self.assertTrue(events)
        self.assertIn('complete', str(events[-1][1]).lower())
        _, episode = app.load('test')
        self.assertTrue(Path(episode['shots'][1]['audio_path']).is_file())
        run = episode['batch_runs'][-1]
        self.assertEqual(run['kind'], 'dialogue_audio')
        self.assertEqual(run['status'], 'completed')
        self.assertEqual(run['skipped_shots'], ['line_1'])
        self.assertEqual(set(run['completed_shots']), {'line_1', 'line_2'})

    def test_dialogue_audio_preflight_blocks_missing_saved_voice(self):
        app.core.add_shot(self.project, 'line', 'Kitchen', 'dialogue', 'She speaks.', dialogue='I kept it.', character_ids=[], speaker_id='')
        rows, status = app.dialogue_audio_preflight('test', 'Missing line audio only')
        self.assertEqual(len(rows), 1)
        self.assertIn('blocked', status.lower())
        with self.assertRaisesRegex(ValueError, 'preflight blocked'):
            list(app.generate_all_dialogue_audio_live('test', 'Missing line audio only'))

    def test_supervised_production_pipeline_persists_stage_results(self):
        app.core.add_shot(self.project, 'scene', 'Kitchen', 'establishing', 'Open on the table.')

        def fake_render(value, scope):
            yield None, 'Batch render queued.'
            yield None, 'Batch complete · 1 shots rendered in 0m 01s.'

        with patch.object(app, 'queue_preflight', return_value=([], 'Queue preflight passed · 1 shot ready.')), \
             patch.object(app, 'generate_all_live', fake_render), \
             patch.object(app, 'export_preflight', return_value=([], 'Export preflight passed · 1 included shot ready.')), \
             patch.object(app, 'export', return_value=('episode.mp4', 'episode.mp4', 'Episode exported.')):
            events = list(app.production_pipeline_live('test', 'Included cut only', False, 'YouTube landscape · 1080p', app.core.EXPORT_SUBTITLE_MODES[0]))
        self.assertTrue(events)
        self.assertIn('complete', str(events[-1][0]).lower())
        _, episode = app.load('test')
        run = episode['batch_runs'][-1]
        self.assertEqual(run['kind'], 'production_pipeline')
        self.assertEqual(run['status'], 'completed')
        self.assertEqual(run['stage_results']['video_render']['status'], 'completed')
        self.assertEqual(run['stage_results']['export']['status'], 'completed')
        self.assertEqual(run['settings']['scope'], 'Included cut only')
        self.assertFalse(run['settings']['generate_storyboards'])
        self.assertEqual(run['completed_shots'], ['scene'])
        self.assertIn('Completed', app.production_pipeline_state('test'))
        self.assertFalse(app.LOCK.locked())

    def test_supervised_pipeline_can_run_storyboard_stage_before_video(self):
        app.core.add_shot(self.project, 'scene', 'Kitchen', 'establishing', 'Open on the table.')

        def fake_storyboards(*args):
            yield [], 'Storyboard pass complete · 1 still generated.'

        def fake_render(value, scope, scene_filter=app.ALL_SCENES):
            yield None, 'Batch complete · 1 shot rendered in 0m 01s.'

        with patch.object(app, 'storyboard_preflight', return_value=([], 'Storyboard preflight passed · 1 shot ready.')) as preflight, \
             patch.object(app, 'generate_storyboards_live', side_effect=fake_storyboards) as storyboard, \
             patch.object(app, 'queue_preflight', return_value=([], 'Queue preflight passed · 1 shot ready.')), \
             patch.object(app, 'generate_all_live', fake_render), \
             patch.object(app, 'export_preflight', return_value=([], 'Export preflight passed · 1 included shot ready.')), \
             patch.object(app, 'export', return_value=('episode.mp4', 'episode.mp4', 'Episode exported.')):
            events = list(app.production_pipeline_live(
                'test', 'Included cut only', False, 'YouTube landscape · 1080p',
                app.core.EXPORT_SUBTITLE_MODES[0], app.ALL_SCENES, True,
                'Missing storyboard stills', 'http://127.0.0.1:8188',
                'sd_xl_base_1.0.safetensors', 'SDXL baseline',
            ))
        self.assertTrue(events)
        preflight.assert_called_once()
        storyboard.assert_called_once()
        _, episode = app.load('test')
        run = episode['batch_runs'][-1]
        self.assertEqual(run['status'], 'completed')
        self.assertEqual(run['stage_results']['storyboard_generation']['status'], 'completed')
        self.assertEqual(run['stage_results']['video_render']['status'], 'completed')
        self.assertFalse(app.LOCK.locked())

    def test_supervised_pipeline_can_run_visual_review_before_export(self):
        app.core.add_shot(self.project, 'scene', 'Kitchen', 'establishing', 'Open on the table.')

        def fake_render(value, scope):
            yield None, 'Batch complete · 1 shot rendered in 0m 01s.'

        def fake_reviews(*args):
            yield [], 'Visual review pass complete · 1 shot reviewed in 0m 01s.'

        with patch.object(app, 'queue_preflight', return_value=([], 'Queue preflight passed · 1 shot ready.')), \
             patch.object(app, 'generate_all_live', fake_render), \
             patch.object(app, '_visual_review_candidates', return_value=[{'shot_id': 'scene', 'label': '01 · Kitchen · scene', 'reviewed_current': False, 'output_path': 'rendered/scene.mp4'}]), \
             patch.object(app, 'visual_review_preflight', return_value=([], 'Visual review preflight passed · 1 shot ready.')), \
             patch.object(app, 'generate_all_visual_reviews_live', side_effect=fake_reviews), \
             patch.object(app, 'export_preflight', return_value=([], 'Export preflight passed · 1 included shot ready.')), \
             patch.object(app, 'export', return_value=('episode.mp4', 'episode.mp4', 'Episode exported.')):
            events = list(app.production_pipeline_live(
                'test', 'Included cut only', False, 'YouTube landscape · 1080p', app.core.EXPORT_SUBTITLE_MODES[0],
                app.ALL_SCENES, False, 'Missing storyboard stills', 'http://127.0.0.1:8188',
                'sd_xl_base_1.0.safetensors', 'SDXL baseline', True, 'Missing AI reviews',
                'http://127.0.0.1:1234', 'review-qwen3.8-27b', 'Continuity and performance',
            ))
        self.assertTrue(events)
        _, episode = app.load('test')
        run = episode['batch_runs'][-1]
        self.assertEqual(run['status'], 'completed')
        self.assertEqual(run['stage_results']['visual_review']['status'], 'completed')
        self.assertTrue(run['settings']['generate_visual_review'])
        self.assertEqual(run['settings']['visual_review_model'], 'review-qwen3.8-27b')
        self.assertFalse(app.LOCK.locked())

    def test_interrupted_production_pipeline_can_resume_from_saved_settings(self):
        app.core.add_shot(self.project, 'scene', 'Kitchen', 'establishing', 'Open on the table.')
        path, episode = app.load('test')
        episode['batch_runs'] = [{
            'id': 'batch-interrupted',
            'kind': 'production_pipeline',
            'status': 'interrupted',
            'scope': 'Included cut only',
            'started_at': app.core.now_iso(),
            'finished_at': app.core.now_iso(),
            'shot_ids': ['scene'],
            'completed_shots': [],
            'failed_shots': ['scene'],
            'current_shot': '',
            'stage': 'video_render',
            'stage_results': {'storyboard_generation': {'status': 'completed'}},
            'settings': {
                'scope': 'Included cut only',
                'generate_dialogue': False,
                'export_profile': 'YouTube landscape · 1080p',
                'subtitle_mode': app.core.EXPORT_SUBTITLE_MODES[0],
                'scene_filter': app.ALL_SCENES,
                'generate_storyboards': False,
            },
        }]
        app.core.save_episode(path, episode)
        self.assertIn('Resume available', app.production_pipeline_resume_state('test'))

        def fake_render(value, scope, scene_filter=app.ALL_SCENES):
            yield None, 'Batch complete · 1 shot rendered in 0m 01s.'

        with patch.object(app, 'queue_preflight', return_value=([], 'Queue preflight passed · 1 shot ready.')), \
             patch.object(app, 'generate_all_live', fake_render), \
             patch.object(app, 'export_preflight', return_value=([], 'Export preflight passed · 1 included shot ready.')), \
             patch.object(app, 'export', return_value=('episode.mp4', 'episode.mp4', 'Episode exported.')):
            events = list(app.resume_production_pipeline('test'))
        self.assertTrue(events)
        _, episode = app.load('test')
        self.assertEqual(episode['batch_runs'][0]['status'], 'resumed')
        self.assertEqual(episode['batch_runs'][-1]['status'], 'completed')
        self.assertIn('settings', episode['batch_runs'][-1])
        self.assertIn('No interrupted production pipeline', app.production_pipeline_resume_state('test'))
        self.assertFalse(app.LOCK.locked())

    def test_whisper_transcription_saves_segments_and_updates_subtitles(self):
        app.save_cast('test', 'Mara', 'Adult woman in a green sweater', 'Low, calm American voice', None, voice_id='voice-mara')
        app.core.add_shot(self.project, 'line', 'Kitchen', 'dialogue', 'She speaks.', dialogue='I kept it.', character_ids=['mara'], speaker_id='mara')
        path, episode = app.load('test')
        video = path / 'rendered' / 'line.mp4'
        video.parent.mkdir(parents=True, exist_ok=True)
        video.write_bytes(b'video')
        episode['shots'][0].update(status='rendered', output_path='rendered/line.mp4', media={'has_audio': True, 'video': {'width': 768, 'height': 448}, 'duration_seconds': 5.0})
        app.core.save_episode(path, episode)

        class FakeWhisper:
            def __init__(self, model_ref, allow_download=False):
                self.model_ref = model_ref

            def transcribe(self, audio, language='Auto', beam_size=5):
                return {
                    'text': 'I kept it.',
                    'segments': [
                        {'start': 0.4, 'end': 1.3, 'text': 'I kept it.', 'words': []},
                    ],
                    'language': 'en',
                    'language_probability': 0.99,
                    'source': str(audio),
                }

            def close(self):
                return None

        with patch.object(app, 'WhisperRuntime', FakeWhisper):
            status, preview = app.transcribe_shot('test', 'line', str(self.root / 'whisper-model'), 'English', False)
        self.assertIn('Transcribed line with Whisper', status)
        self.assertEqual(preview, 'I kept it.')
        _, episode = app.load('test')
        self.assertEqual(episode['shots'][0]['transcript']['segments'][0]['start'], 0.4)
        srt = app.core.write_srt('test').read_text(encoding='utf-8')
        self.assertIn('00:00:00,400 --> 00:00:01,300', srt)
        self.assertIn('I kept it.', srt)
        manifest = json.loads((self.project / 'orchestration.json').read_text(encoding='utf-8'))
        self.assertTrue(any(item.get('kind') == 'transcript' for item in manifest.get('artifacts', [])))

    def test_saving_changed_dialogue_clears_stale_external_audio(self):
        app.save_cast('test', 'Mara', 'Green sweater', 'Quiet voice', None)
        app.core.add_shot(self.project, 'line', 'Kitchen', 'dialogue', 'She speaks.', dialogue='Old line.', character_ids=['mara'], speaker_id='mara')
        path, episode = app.load('test')
        audio = path / 'audio' / 'line.wav'
        audio.parent.mkdir(parents=True, exist_ok=True)
        audio.write_bytes(b'WAV')
        episode['shots'][0].update(audio_path=str(audio), audio_source='qwen3_tts', audio_metadata={'sample_rate': 24000})
        app.core.save_episode(path, episode)
        app.save_shot('test', 'line', ['mara'], 'She speaks.', 'New line.', app.FRAMING[0], app.MOVEMENT[0], app.LIGHTING[0], 'Kitchen', 5, 22, None, speaker='mara')
        _, episode = app.load('test')
        self.assertEqual(episode['shots'][0]['audio_path'], '')
        self.assertEqual(episode['shots'][0]['audio_source'], 'ltx_native')

    def test_recover_interrupted_render_marks_missing_and_verified_outputs(self):
        app.core.add_shot(self.project, 'missing', 'Kitchen', 'reaction', 'She waits.')
        app.core.add_shot(self.project, 'finished', 'Hallway', 'reaction', 'She turns.')
        path, episode = app.load('test')
        output = path / 'rendered' / 'finished.mp4'
        output.write_bytes(b'verified')
        episode['shots'][0].update(status='rendering', render_started_at=app.core.now_iso())
        episode['shots'][1].update(status='rendering', output_path='rendered/finished.mp4', render_started_at=app.core.now_iso())
        episode['batch_runs'] = [{
            'id': 'batch-crashed', 'status': 'running', 'started_at': app.core.now_iso(),
            'shot_ids': ['missing', 'finished'], 'completed_shots': [], 'failed_shots': [],
        }]
        app.core.save_episode(path, episode)
        facts = {'probe_status': 'verified', 'has_audio': False, 'video': {'width': 768, 'height': 448}, 'size_bytes': 8}
        with patch.object(app.core, 'inspect_media', return_value=facts):
            status = app.core.recover_interrupted_renders('test')
        self.assertIn('Recovered 1 interrupted render', status)
        _, episode = app.load('test')
        self.assertEqual(episode['shots'][0]['status'], 'error')
        self.assertEqual(episode['shots'][1]['status'], 'rendered')
        self.assertEqual(episode['shots'][1]['media']['probe_status'], 'verified')
        self.assertEqual(episode['batch_runs'][0]['status'], 'interrupted')
        self.assertEqual(episode['batch_runs'][0]['failed_shots'], ['missing'])

    def test_subtitles_follow_actual_frame_duration(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'reaction', 'Wait.')
        app.core.add_shot(self.project, 'second', 'Kitchen', 'dialogue', 'Speak.', dialogue='Hello.')
        text = app.core.write_srt(self.project).read_text()
        self.assertIn('00:00:05,192', text)

    def test_subtitles_prefer_measured_media_duration_when_available(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'dialogue', 'Speak.', dialogue='Hello.', duration_seconds=5)
        app.core.add_shot(self.project, 'second', 'Kitchen', 'dialogue', 'Answer.', dialogue='Stay.', duration_seconds=5)
        path, episode = app.load('test')
        episode['shots'][0]['media'] = {'duration_seconds': 2.4}
        episode['shots'][1]['media'] = {'duration_seconds': 1.6}
        app.core.save_episode(path, episode)
        text = app.core.write_srt(path).read_text()
        self.assertIn('00:00:00,150 --> 00:00:02,250', text)
        self.assertIn('00:00:02,550 --> 00:00:03,850', text)

    def test_burn_in_subtitle_export_uses_ffmpeg_video_filter(self):
        app.core.add_shot(self.project, 'captioned', 'Kitchen', 'dialogue', 'She speaks.', dialogue='Stay.', duration_seconds=2)
        path, episode = app.load('test')
        output = path / 'rendered' / 'captioned.mp4'
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b'video')
        episode['shots'][0].update(status='rendered', output_path='rendered/captioned.mp4')
        app.core.save_episode(path, episode)
        subtitle = app.core.write_srt(path)
        self.assertTrue(subtitle.is_file())
        calls = []

        def fake_ffmpeg(args, log_path):
            calls.append(args)
            Path(args[-1]).parent.mkdir(parents=True, exist_ok=True)
            Path(args[-1]).write_bytes(b'export')
            return subprocess.CompletedProcess(args, 0, '', '')

        with patch.object(app.core, 'ffmpeg_run', side_effect=fake_ffmpeg):
            _, exports = app.core.assemble_episode('test', 'Master · source resolution', 'Burn in subtitles')
        final_args = calls[-1]
        self.assertIn('-vf', final_args)
        self.assertTrue(any('subtitles=filename=' in str(value) for value in final_args))
        self.assertNotIn('-c:s', final_args)
        self.assertEqual(exports['subtitle_mode'], 'Burn in subtitles')

    def test_export_record_uses_measured_cut_duration(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'reaction', 'Wait.', duration_seconds=5)
        path, episode = app.load('test')
        output = path / 'rendered' / 'first.mp4'
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b'video')
        episode['shots'][0].update(status='rendered', output_path='rendered/first.mp4', media={'duration_seconds': 2.4})
        app.core.save_episode(path, episode)

        def fake_ffmpeg(args, log_path):
            Path(args[-1]).parent.mkdir(parents=True, exist_ok=True)
            Path(args[-1]).write_bytes(b'export')
            return subprocess.CompletedProcess(args, 0, '', '')

        with patch.object(app.core, 'ffmpeg_run', side_effect=fake_ffmpeg):
            _, exports = app.core.assemble_episode('test', 'Master · source resolution', 'No subtitles')
        self.assertEqual(exports['cut_duration_seconds'], 2.4)
        edit_list = path / 'exports' / 'edit-decision-list.csv'
        self.assertTrue(edit_list.is_file())
        edit_text = edit_list.read_text(encoding='utf-8-sig')
        self.assertIn('timeline_start_seconds', edit_text)
        self.assertIn('first', edit_text)
        self.assertEqual(exports['edit_decision_list'], 'exports/edit-decision-list.csv')

    def test_edit_decision_list_state_and_delivery_package_include_csv(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'dialogue', 'Wait.', dialogue='Stay.', duration_seconds=2)
        path, episode = app.load('test')
        video = path / 'rendered' / 'first.mp4'
        video.parent.mkdir(parents=True, exist_ok=True)
        video.write_bytes(b'video')
        episode['shots'][0].update(status='rendered', output_path='rendered/first.mp4')
        app.core.save_episode(path, episode)

        def fake_ffmpeg(args, log_path):
            Path(args[-1]).parent.mkdir(parents=True, exist_ok=True)
            Path(args[-1]).write_bytes(b'export')
            return subprocess.CompletedProcess(args, 0, '', '')

        with patch.object(app.core, 'ffmpeg_run', side_effect=fake_ffmpeg):
            app.core.assemble_episode('test', 'Master · source resolution', 'No subtitles')
        file_path, status = app.edit_list_state('test')
        self.assertEqual(Path(file_path), path / 'exports' / 'edit-decision-list.csv')
        self.assertIn('portable CSV', status)
        package, _ = app.export_delivery_package('test')
        with zipfile.ZipFile(package) as archive:
            self.assertIn('edit-decision-list.csv', archive.namelist())

    def test_assembly_muxes_selected_external_voice_before_concat(self):
        app.core.add_shot(self.project, 'line', 'Kitchen', 'dialogue', 'She speaks.', dialogue='Stay.', duration_seconds=5)
        path, episode = app.load('test')
        video = path / 'rendered' / 'line.mp4'
        voice = path / 'audio' / 'dialogue.wav'
        video.parent.mkdir(parents=True, exist_ok=True)
        voice.parent.mkdir(parents=True, exist_ok=True)
        video.write_bytes(b'video')
        voice.write_bytes(b'voice')
        episode['shots'][0].update(status='rendered', output_path='rendered/line.mp4', audio_path=str(voice), audio_source='qwen3_tts')
        app.core.save_episode(path, episode)
        calls = []

        def fake_ffmpeg(args, log_path):
            calls.append(args)
            Path(args[-1]).parent.mkdir(parents=True, exist_ok=True)
            Path(args[-1]).write_bytes(b'export')
            return subprocess.CompletedProcess(args, 0, '', '')

        with patch.object(app.core, 'ffmpeg_run', side_effect=fake_ffmpeg):
            _, exports = app.core.assemble_episode('test', 'Master · source resolution', 'No subtitles')
        self.assertEqual(exports['included_shots'], ['line'])
        self.assertTrue(any('audio-mux' in str(args[-1]) for args in calls))
        concat = (path / 'edit' / 'concat.txt').read_text(encoding='utf-8')
        self.assertIn('audio-mux', concat)
        _, episode = app.load('test')
        self.assertTrue(episode['shots'][0]['audio_mix']['path'].startswith('edit/audio-mux/'))

    def test_assembly_mixes_saved_sound_effect_under_native_audio(self):
        app.core.add_shot(self.project, 'impact', 'Kitchen', 'reaction', 'A glass breaks.', duration_seconds=5)
        path, episode = app.load('test')
        video = path / 'rendered' / 'impact.mp4'
        effect = path / 'audio' / 'sound-effects' / 'glass.wav'
        video.parent.mkdir(parents=True, exist_ok=True)
        effect.parent.mkdir(parents=True, exist_ok=True)
        video.write_bytes(b'video')
        effect.write_bytes(b'effect')
        episode['shots'][0].update(
            status='rendered',
            output_path='rendered/impact.mp4',
            sound_effect={'path': 'audio/sound-effects/glass.wav', 'gain_db': -9, 'loop': True, 'source': 'local_upload'},
        )
        app.core.save_episode(path, episode)
        calls = []

        def fake_ffmpeg(args, log_path):
            calls.append(args)
            Path(args[-1]).parent.mkdir(parents=True, exist_ok=True)
            Path(args[-1]).write_bytes(b'export')
            return subprocess.CompletedProcess(args, 0, '', '')

        with patch.object(app.core, 'ffmpeg_run', side_effect=fake_ffmpeg), patch.object(app.core, 'inspect_media', return_value={'has_audio': True}):
            _, exports = app.core.assemble_episode('test', 'Master · source resolution', 'No subtitles')
        self.assertEqual(exports['included_shots'], ['impact'])
        self.assertTrue(any('amix=inputs=2' in value and 'volume=-9dB' in value for args in calls for value in args if isinstance(value, str)))
        _, episode = app.load('test')
        self.assertEqual(episode['shots'][0]['audio_mix']['mode'], 'sound_effect')
        manifest = json.loads((path / 'exports' / 'delivery-manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['shots'][0]['sound_effect']['path'], 'audio/sound-effects/glass.wav')

    def test_shot_sound_effect_save_and_clear_is_reproducible(self):
        app.core.add_shot(self.project, 'cue', 'Kitchen', 'reaction', 'She looks up.')
        source = self.root / 'door.wav'
        source.write_bytes(b'wav')
        status, preview, gain, loop = app.save_shot_sound_effect('test', 'cue', str(source), -15, True)
        self.assertIn('Saved shot sound effect', status)
        self.assertEqual(gain, -15)
        self.assertTrue(loop)
        self.assertTrue(Path(preview).is_file())
        _, episode = app.load('test')
        self.assertEqual(episode['shots'][0]['sound_effect']['path'], 'audio/sound-effects/' + Path(preview).name)
        loaded, loaded_gain, loaded_loop, loaded_status = app.load_shot_sound_effect('test', 'cue')
        self.assertEqual(Path(loaded), Path(preview))
        self.assertEqual(loaded_gain, -15)
        self.assertTrue(loaded_loop)
        self.assertIn('ready', loaded_status)
        app.save_shot_sound_effect('test', 'cue', None, -12, False)
        loaded, _, _, loaded_status = app.load_shot_sound_effect('test', 'cue')
        self.assertIsNone(loaded)
        self.assertIn('No shot sound effect', loaded_status)

    def test_export_preflight_blocks_missing_saved_shot_sound_effect(self):
        app.core.add_shot(self.project, 'cue', 'Kitchen', 'reaction', 'She looks up.')
        path, episode = app.load('test')
        video = path / 'rendered' / 'cue.mp4'
        video.parent.mkdir(parents=True, exist_ok=True)
        video.write_bytes(b'video')
        episode['shots'][0].update(status='rendered', output_path='rendered/cue.mp4', sound_effect={'path': 'audio/sound-effects/missing.wav', 'gain_db': -12, 'loop': False})
        app.core.save_episode(path, episode)
        rows, status = app.export_preflight('test')
        self.assertIn('Export preflight blocked', status)
        self.assertTrue(any(row[0] == 'cue' and 'sound effect' in row[3] for row in rows))

    def test_episode_audio_bed_is_saved_and_mixed_under_the_cut(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'reaction', 'Wait.')
        path, episode = app.load('test')
        video = path / 'rendered' / 'first.mp4'
        bed = path / 'source-bed.wav'
        video.parent.mkdir(parents=True, exist_ok=True)
        video.write_bytes(b'video')
        bed.write_bytes(b'bed')
        episode['shots'][0].update(status='rendered', output_path='rendered/first.mp4')
        app.core.save_episode(path, episode)
        status, saved, gain = app.save_audio_bed('test', str(bed), -20, True)
        self.assertIn('Saved the episode audio bed', status)
        self.assertEqual(saved, str(bed.resolve()))
        self.assertEqual(gain, -20)

        calls = []

        def fake_ffmpeg(args, log_path):
            calls.append(args)
            Path(args[-1]).parent.mkdir(parents=True, exist_ok=True)
            Path(args[-1]).write_bytes(b'export')
            return subprocess.CompletedProcess(args, 0, '', '')

        with patch.object(app.core, 'ffmpeg_run', side_effect=fake_ffmpeg):
            _, exports = app.core.assemble_episode('test', 'Master · source resolution', 'No subtitles')
        self.assertTrue(any('amix=inputs=2' in value for args in calls for value in args if isinstance(value, str)))
        self.assertEqual(exports['audio_bed']['gain_db'], -20)
        self.assertTrue(exports['audio_bed']['path'].endswith('source-bed.wav'))

    def test_export_preflight_blocks_missing_saved_audio_bed(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'reaction', 'Wait.')
        path, episode = app.load('test')
        video = path / 'rendered' / 'first.mp4'
        video.parent.mkdir(parents=True, exist_ok=True)
        video.write_bytes(b'video')
        episode['shots'][0].update(status='rendered', output_path='rendered/first.mp4')
        episode['audio'] = {'bed_path': str(path / 'audio' / 'beds' / 'missing.wav'), 'bed_gain_db': -18, 'bed_loop': True}
        app.core.save_episode(path, episode)
        rows, status = app.export_preflight('test')
        self.assertIn('Export preflight blocked', status)
        self.assertTrue(any(row[0] == 'Audio bed' and row[2] == 'Blocked' for row in rows))

    def test_incomplete_episode_cannot_export(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'reaction', 'Wait.')
        with self.assertRaisesRegex(ValueError, 'Render every shot'):
            app.export('test')

    def test_export_requires_cut_approval_before_assembly(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'reaction', 'Wait.')
        path, episode = app.load('test')
        source = path / 'rendered' / 'first.mp4'
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(b'video')
        episode['shots'][0].update(status='rendered', output_path='rendered/first.mp4', review_rating='Keep')
        app.core.save_episode(path, episode)

        button = app.export_action_state('test')
        self.assertFalse(button.visible)
        review_button = app.export_review_state('test')
        self.assertTrue(review_button.visible)
        with self.assertRaisesRegex(ValueError, 'Approve the cut'):
            app.export('test')

        app.approve_cut('test')
        button = app.export_action_state('test')
        self.assertTrue(button.visible)
        self.assertTrue(button.interactive)
        review_button = app.export_review_state('test')
        self.assertFalse(review_button.visible)

        source.unlink()
        self.assertFalse(app.export_action_state('test').visible)
        self.assertTrue(app.export_review_state('test').visible)

    def test_export_action_creates_backup_and_delivery_package(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'reaction', 'Wait.')
        path, episode = app.load('test')
        source = path / 'rendered' / 'first.mp4'
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(b'video')
        episode['shots'][0].update(status='rendered', output_path='rendered/first.mp4', review_rating='Keep')
        app.core.save_episode(path, episode)
        app.approve_cut('test')
        final = path / 'exports' / 'first-final.mp4'
        with patch.object(app.core, 'assemble_episode', return_value=(final, {'output_size': 'source'})), \
             patch.object(app, 'export_project_bundle', return_value=('backup.zip', 'backup ready')) as backup, \
             patch.object(app, 'export_delivery_package', return_value=('delivery.zip', 'delivery ready')) as delivery:
            result = app.export('test')
        self.assertEqual(result[0], str(final))
        backup.assert_called_once_with('test')
        delivery.assert_called_once_with('test')
        self.assertIn('Backup and delivery package are ready', result[2])

    def test_reorder_and_duplicate_preserve_original_media(self):
        for key in ('first', 'second', 'third'):
            app.core.add_shot(self.project, key, key, 'reaction', 'Wait.')
        app.move_shot('test', 'third', -1)
        shots = app.load('test')[1]['shots']
        self.assertEqual([s['id'] for s in shots], ['first', 'third', 'second'])
        self.assertEqual([s['order'] for s in shots], [1,2,3])
        shots[0].update(status='rendered', output_path='rendered/old.mp4', takes=[{'seed': 8}])
        p, ep = app.load('test')
        ep['shots'] = shots
        app.core.save_episode(p, ep)
        _, key = app.duplicate_shot('test', 'first')
        shots = app.load('test')[1]['shots']
        self.assertEqual(shots[0]['output_path'], 'rendered/old.mp4')
        self.assertEqual(shots[1]['id'], key)
        self.assertEqual(shots[1]['takes'], [])
        self.assertEqual(shots[1]['output_path'], '')
        self.assertEqual([s['order'] for s in shots], [1,2,3,4])

    def test_select_take_restores_dialogue_and_retains_current(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'dialogue', 'Wait.', dialogue='Old line')
        p, ep = app.load('test')
        shot = ep['shots'][0]
        shot.update(output_path='rendered/old.mp4', status='rendered')
        (p/'rendered/old.mp4').write_bytes(b'old')
        snapshot = dict(shot)
        shot.update(output_path='rendered/new.mp4', dialogue='New line', frames=49, takes=[snapshot])
        (p/'rendered/new.mp4').write_bytes(b'new')
        app.core.save_episode(p, ep)
        app.use_take('test', 'first', '0')
        restored = app.load('test')[1]['shots'][0]
        self.assertEqual(restored['dialogue'], 'Old line')
        self.assertEqual(restored['frames'], 121)
        self.assertEqual(restored['takes'][-1]['dialogue'], 'New line')
        self.assertEqual(restored['output_path'], 'rendered/old.mp4')

    def test_rename_character_keeps_shot_links(self):
        app.save_cast('test', 'Mara', 'Green sweater', 'Quiet', None)
        app.core.add_shot(self.project, 'first', 'Kitchen', 'reaction', 'Wait.', character_ids=['mara'])
        app.save_cast('test', 'Mara Jones', 'Blue sweater', 'Quiet', None, 'mara')
        ep = app.load('test')[1]
        self.assertEqual(ep['characters']['mara']['name'], 'Mara Jones')
        self.assertEqual(ep['shots'][0]['character_ids'], ['mara'])
        self.assertEqual(app.load_cast('test', 'mara')[:3], ('Mara Jones', 'Blue sweater', 'Quiet'))

    def test_cast_reference_board_preserves_multiple_angles(self):
        primary = self.root / 'primary.png'
        profile = self.root / 'profile.png'
        primary.write_bytes(b'primary')
        profile.write_bytes(b'profile')
        app.save_cast('test', 'Mara', 'Green sweater', 'Quiet', str(primary), None, 'voice-mara', [str(profile)])
        episode = app.load('test')[1]
        references = episode['characters']['mara']['reference_images']
        self.assertEqual(len(references), 2)
        self.assertTrue(all(Path(item).is_file() for item in references))
        loaded = app.load_cast('test', 'mara')
        self.assertEqual(len(loaded[5]), 2)

    def test_shot_can_select_secondary_cast_reference(self):
        primary = self.root / 'primary.png'
        profile = self.root / 'profile.png'
        primary.write_bytes(b'primary')
        profile.write_bytes(b'profile')
        app.save_cast('test', 'Mara', 'Green sweater', 'Quiet', str(primary), None, 'voice-mara', [str(profile)])
        options = app.reference_options('test', 'mara')
        self.assertEqual(len(options.choices), 2)
        secondary = options.choices[1][1]
        app.save_shot('test', None, 'mara', 'She turns.', '', app.FRAMING[0], app.MOVEMENT[0], app.LIGHTING[0], 'Kitchen', 5, 22, None, '', secondary)
        shot = app.load('test')[1]['shots'][0]
        self.assertEqual(shot['reference_image'], secondary)

    def test_shot_can_assign_multiple_cast_members_and_build_context(self):
        app.save_cast('test', 'Mara', 'Green sweater', 'Quiet voice', None, None, 'voice-mara')
        app.save_cast('test', 'Eli', 'Blue shirt', 'Low voice', None, None, 'voice-eli')
        app.save_shot('test', None, ['mara', 'eli'], 'They face each other.', 'Tell me the truth.', app.FRAMING[0], app.MOVEMENT[0], app.LIGHTING[0], 'Kitchen', 5, 22, None, speaker='eli')
        path, ep = app.load('test')
        shot = ep['shots'][0]
        self.assertEqual(shot['character_ids'], ['mara', 'eli'])
        self.assertEqual(shot['speaker_id'], 'eli')
        preset = json.loads((path / shot['preset_path']).read_text())
        self.assertIn('Mara: Green sweater.', preset['prompt'])
        self.assertIn('Eli: Blue shirt.', preset['prompt'])
        self.assertIn('Dialogue speaker: Eli', preset['prompt'])
        references = app.reference_options('test', ['mara', 'eli'])
        self.assertEqual(len(references.choices), 0)
        speakers = app.speaker_options('test', ['mara', 'eli'])
        self.assertEqual({item[1] for item in speakers.choices}, {'mara', 'eli'})

    def test_lens_and_depth_direction_reach_saved_preset(self):
        app.save_shot('test', None, None, 'She looks toward the door.', '', app.FRAMING[0], app.MOVEMENT[0], app.LIGHTING[0], 'Kitchen', 5, 22, None, '', '', app.LENSES[3], app.DEPTH[2])
        path, ep = app.load('test')
        shot = ep['shots'][0]
        preset = json.loads((path / shot['preset_path']).read_text())
        self.assertEqual(shot['direction']['lens'], '85mm portrait')
        self.assertEqual(shot['direction']['depth'], 'Shallow depth of field')
        self.assertIn('Lens: 85mm portrait', preset['prompt'])
        self.assertIn('Shallow depth of field', preset['prompt'])

    def test_physical_camera_controls_are_persisted_and_prompted(self):
        app.save_shot(
            'test', None, None, 'She looks toward the door.', '', app.FRAMING[0], app.MOVEMENT[0],
            app.LIGHTING[0], 'Kitchen', 5, 22, None, '', '', app.LENSES[3], app.DEPTH[2],
            None, True, '', 'Low angle', 'Foreground rack focus', 'f/1.8',
        )
        path, ep = app.load('test')
        shot = ep['shots'][0]
        self.assertEqual(shot['direction']['camera_height'], 'Low angle')
        self.assertEqual(shot['direction']['focus_mode'], 'Foreground rack focus')
        self.assertEqual(shot['direction']['aperture'], 'f/1.8')
        preset = json.loads((path / shot['preset_path']).read_text())
        self.assertIn('Camera height: Low angle', preset['prompt'])
        self.assertIn('Focus behavior: Foreground rack focus', preset['prompt'])
        self.assertIn('Aperture: f/1.8', preset['prompt'])
        selected = app.select_shot('test', shot['id'])
        self.assertEqual(selected[-3:], ('Low angle', 'Foreground rack focus', 'f/1.8'))

    def test_camera_physics_and_viewfinder_preview_are_reproducible(self):
        physics = app.camera_physics('24mm wide', 'Wide establishing shot', 'Deep focus', 'Eye level', 'Deep focus', 'f/5.6')
        self.assertEqual(physics['focal_length_mm'], 24.0)
        self.assertGreater(physics['horizontal_fov_deg'], 70)
        self.assertEqual(physics['subject_distance_m'], 8.0)
        preview = app.camera_preview_html('Close-up', '85mm portrait', 'Shallow depth of field', 'Shoulder height', 'Subject lock', 'f/1.8', 'Slow push in', 'Moody low key lighting')
        self.assertIn('<svg', preview)
        self.assertIn('FOV', preview)
        self.assertIn('85mm portrait', preview)
        self.assertIn('Slow push in', preview)
        app.save_shot('test', None, None, 'She looks toward the door.', '', app.FRAMING[2], app.MOVEMENT[1], app.LIGHTING[2], 'Kitchen', 5, 22, None, '', '', app.LENSES[3], app.DEPTH[2], None, True, '', 'Shoulder height', 'Subject lock', 'f/1.8')
        shot = app.load('test')[1]['shots'][0]
        self.assertEqual(shot['direction']['camera_physics']['focal_length_mm'], 85.0)
        self.assertIn('horizontal field of view', shot['prompt'])

    def test_shot_type_seeds_camera_template(self):
        app.core.add_shot(self.project, 'reaction', 'Hallway', 'reaction', 'She flinches.')
        values = app.select_shot('test', 'reaction')
        self.assertEqual(values[3], 'Close-up')
        self.assertEqual(values[4], 'Slow push in')
        self.assertEqual(values[6], '85mm portrait')
        self.assertEqual(values[8], 'Reaction')

    def test_apply_template_returns_camera_direction(self):
        self.assertEqual(app.apply_template('Insert'), ('Extreme close-up', 'Locked camera', 'Warm practical lighting', '100mm macro', 'Very shallow focus'))

    def test_camera_preset_saves_and_applies_across_shots(self):
        status, picker = app.save_camera_preset(
            'test', 'Late-night dialogue', 'Dialogue', 'Medium close-up',
            'Slow push in', 'Moody low key lighting', '85mm portrait',
            'Shallow depth of field', 6,
        )
        self.assertIn('Saved camera preset', status)
        self.assertEqual(picker.choices[0][1], 'late_night_dialogue')
        values = app.apply_camera_preset('test', 'late_night_dialogue')
        self.assertEqual(values[:7], (
            'Dialogue', 'Medium close-up', 'Slow push in',
            'Moody low key lighting', '85mm portrait',
            'Shallow depth of field', 6.0,
        ))
        _, ep = app.load('test')
        self.assertEqual(ep['shot_presets']['late_night_dialogue']['lens'], '85mm portrait')
        self.assertIn('Review the action', values[7])
        self.assertEqual(app.camera_preset_camera_fields('test', 'late_night_dialogue'), ('Eye level', 'Subject lock', 'f/2.8'))

        app.save_camera_preset(
            'test', 'Low angle insert', 'Insert', app.FRAMING[4], app.MOVEMENT[0], app.LIGHTING[0],
            app.LENSES[4], app.DEPTH[3], 4, 'Low angle', 'Foreground rack focus', 'f/1.8',
        )
        self.assertEqual(app.camera_preset_camera_fields('test', 'low_angle_insert'), ('Low angle', 'Foreground rack focus', 'f/1.8'))

    def test_new_shot_values_start_with_clean_editor(self):
        values = app.new_shot_values()
        self.assertEqual(len(values), 22)
        self.assertEqual(values[0], [])
        self.assertEqual(values[8], 'Dialogue')
        self.assertEqual(values[9], 'Apartment kitchen at dusk')
        self.assertIsNone(values[12])
        self.assertTrue(hasattr(values[17], 'choices'))
        self.assertTrue(values[18])
        self.assertEqual(values[-3:], ('Eye level', 'Subject lock', 'f/2.8'))

    def test_shot_browser_filters_long_episode_queue(self):
        app.core.add_shot(self.project, 'wide', 'Kitchen', 'establishing', 'Open.')
        app.core.add_shot(self.project, 'line', 'Kitchen', 'dialogue', 'Stay with me.', dialogue='Stay with me.')
        app.core.add_shot(self.project, 'hall', 'Hallway', 'reaction', 'She turns.')
        path, ep = app.load('test')
        ep['shots'][0]['status'] = 'rendered'
        app.core.save_episode(path, ep)
        picker, status, key = app.shot_browser('test', 'kitchen', 'Needs render', 'wide')
        self.assertEqual(picker.value, 'line')
        self.assertEqual(key, 'line')
        self.assertIn('1/3 shots shown', status)
        picker, status, key = app.shot_browser('test', '', 'Rendered', None)
        self.assertEqual(picker.value, 'wide')
        self.assertEqual(key, 'wide')
        self.assertIn('1/3 shots shown', status)

    def test_startup_shot_key_uses_data_only_hydration(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'dialogue', 'She waits.')
        app.core.add_shot(self.project, 'second', 'Hallway', 'reaction', 'He turns.')
        self.assertEqual(app.startup_shot_key('test'), 'first')

    def test_shot_browser_scene_navigator_filters_without_losing_selection(self):
        app.core.add_shot(self.project, 'kitchen-wide', 'Kitchen', 'establishing', 'Open the door.')
        app.core.add_shot(self.project, 'kitchen-line', 'Kitchen', 'dialogue', 'Stay.', dialogue='Stay.')
        app.core.add_shot(self.project, 'hall-reaction', 'Hallway', 'reaction', 'She turns.')
        options = app.scene_filter_options('test')
        self.assertEqual([item[0] for item in options.choices], [app.ALL_SCENES, 'Kitchen', 'Hallway'])
        picker, status, key = app.shot_browser('test', '', 'All shots', 'hall-reaction', 'Kitchen')
        self.assertEqual(key, 'kitchen_wide')
        self.assertEqual(picker.value, 'kitchen_wide')
        self.assertIn('scene “Kitchen”', status)
        picker, status, key = app.shot_browser('test', '', 'All shots', 'hall-reaction', 'Hallway')
        self.assertEqual(key, 'hall_reaction')

    def test_start_and_ending_frames_reach_ltx_preset(self):
        start = self.root / 'start.png'
        end = self.root / 'end.png'
        start.write_bytes(b'start')
        end.write_bytes(b'end')
        app.save_shot('test', None, None, 'She crosses the room.', '', app.FRAMING[1], app.MOVEMENT[4], app.LIGHTING[1], 'Hallway', 5, 22, str(start), '', '', app.LENSES[2], app.DEPTH[1], str(end))
        path, ep = app.load('test')
        shot = ep['shots'][0]
        preset = json.loads((path / shot['preset_path']).read_text())
        self.assertEqual(preset['image_prompt_type'], 'SE')
        self.assertEqual(preset['image_start'], shot['reference_image'])
        self.assertEqual(preset['image_end'], shot['end_reference'])
        self.assertTrue(Path(shot['end_reference']).is_file())

    def test_previous_ending_frame_can_seed_next_shot_without_losing_take(self):
        ending = self.root / 'ending.png'
        ending.write_bytes(b'ending')
        app.core.add_shot(self.project, 'first', 'Kitchen', 'establishing', 'She turns.', end_reference=str(ending))
        app.core.add_shot(self.project, 'second', 'Hallway', 'reaction', 'He freezes.')
        path, ep = app.load('test')
        second = ep['shots'][1]
        second.update(status='rendered', output_path='rendered/old.mp4')
        (path / 'rendered' / 'old.mp4').write_bytes(b'old')
        app.core.save_episode(path, ep)
        status, key = app.use_previous_ending_frame('test', 'second')
        self.assertIn('Carried first ending frame into second', status)
        self.assertEqual(key, 'second')
        updated = app.load('test')[1]['shots'][1]
        self.assertEqual(Path(updated['reference_image']), ending.resolve())
        self.assertEqual(updated['status'], 'ready')
        self.assertEqual(updated['takes'][0]['output_path'], 'rendered/old.mp4')
        options = app.reference_options('test', None, 'second')
        self.assertEqual(options.choices[0][0], 'Shot reference · ending.png')

    def test_take_board_lists_current_and_previous_takes(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'dialogue', 'Wait.', dialogue='First line.')
        path, ep = app.load('test')
        shot = ep['shots'][0]
        (path / 'rendered').mkdir(exist_ok=True)
        (path / 'rendered' / 'old.mp4').write_bytes(b'old')
        (path / 'rendered' / 'current.mp4').write_bytes(b'current')
        snapshot = dict(shot)
        snapshot.update(output_path='rendered/old.mp4', seed=8, status='rendered')
        shot.update(output_path='rendered/current.mp4', status='rendered', seed=9, takes=[snapshot])
        app.core.save_episode(path, ep)
        sample = path / 'sample.jpg'
        Image.new('RGB', (64, 36), '#d97706').save(sample)
        with patch.object(app, '_thumbnail_for_video', return_value=sample):
            output, status = app.build_take_board('test', 'first')
        self.assertTrue(Path(output).is_file())
        self.assertIn('2/2 takes', status)

    def test_take_review_persists_rating_and_notes_per_take(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'dialogue', 'Wait.', dialogue='First line.')
        path, ep = app.load('test')
        shot = ep['shots'][0]
        (path / 'rendered').mkdir(exist_ok=True)
        (path / 'rendered' / 'old.mp4').write_bytes(b'old')
        (path / 'rendered' / 'current.mp4').write_bytes(b'current')
        snapshot = dict(shot)
        snapshot.update(output_path='rendered/old.mp4', seed=8, status='rendered')
        shot.update(output_path='rendered/current.mp4', status='rendered', seed=9, takes=[snapshot])
        app.core.save_episode(path, ep)
        status = app.save_take_review('test', 'first', '0', 'Keep', 'Best eyeline and stable lip sync.')
        self.assertEqual(status, 'Saved take review: Keep.')
        _, ep = app.load('test')
        self.assertEqual(ep['shots'][0]['takes'][0]['review_rating'], 'Keep')
        self.assertEqual(ep['shots'][0]['takes'][0]['review_notes'], 'Best eyeline and stable lip sync.')
        choices = app.take_choices('test', 'first')
        self.assertIn('Keep', choices.choices[0][0])
        rating, notes = app.take_review_state('test', 'first', '0')
        self.assertEqual(rating.value, 'Keep')
        self.assertEqual(notes, 'Best eyeline and stable lip sync.')

    def test_export_profile_records_delivery_settings_and_normalizes_output(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'dialogue', 'Wait.', dialogue='Stay.')
        path, ep = app.load('test')
        source = path / 'rendered' / 'source.mp4'
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(b'source')
        ep['shots'][0].update(status='rendered', output_path='rendered/source.mp4')
        app.core.save_episode(path, ep)
        calls = []

        def fake_ffmpeg(args, log_path):
            calls.append(args)
            Path(args[-1]).parent.mkdir(parents=True, exist_ok=True)
            Path(args[-1]).write_bytes(b'export')
            return subprocess.CompletedProcess(args, 0, '', '')

        with patch.object(app.core, 'ffmpeg_run', side_effect=fake_ffmpeg):
            app.core.write_srt(path)
            output, exports = app.core.assemble_episode('test', 'YouTube landscape · 1080p', 'Attach subtitle track')
        self.assertTrue(output.name.endswith('-youtube-1080p.mp4'))
        self.assertEqual(exports['profile'], 'YouTube landscape · 1080p')
        self.assertEqual(exports['output_size'], '1920x1080')
        self.assertTrue(any('scale=1920:1080' in value for args in calls for value in args if isinstance(value, str)))
        self.assertIn('mov_text', calls[-1])
        self.assertEqual(exports['manifest_path'], 'exports/delivery-manifest.json')
        manifest = json.loads((path / exports['manifest_path']).read_text(encoding='utf-8'))
        self.assertEqual(manifest['kind'], 'drama_studio_delivery_manifest')
        self.assertEqual(manifest['shots'][0]['id'], 'first')
        self.assertEqual(manifest['shots'][0]['timeline_start_seconds'], 0.0)
        self.assertTrue(manifest['final_video']['sha256'])
        self.assertIn('source_signature', manifest['shots'][0])
        self.assertIn('rendered_signature', manifest['shots'][0])
        self.assertIn('render_settings', manifest['shots'][0])
        self.assertIn('storyboard', manifest['shots'][0])

    def test_export_preflight_blocks_missing_video_and_dialogue_without_audio(self):
        app.core.add_shot(self.project, 'missing', 'Kitchen', 'reaction', 'Wait.')
        app.core.add_shot(self.project, 'silent', 'Kitchen', 'dialogue', 'Speak.', dialogue='Stay.')
        path, episode = app.load('test')
        episode['shots'][0].update(status='rendered', output_path='rendered/missing.mp4')
        episode['shots'][1].update(status='rendered', output_path='rendered/silent.mp4', media={
            'probe_status': 'verified', 'has_audio': False, 'video': {'width': 768, 'height': 448},
        })
        (path / 'rendered').mkdir(parents=True, exist_ok=True)
        (path / 'rendered' / 'silent.mp4').write_bytes(b'silent')
        app.core.save_episode(path, episode)
        rows, status = app.export_preflight('test')
        self.assertIn('Export preflight blocked', status)
        self.assertTrue(any(row[0] == 'missing' and row[2] == 'Blocked' and 'missing' in row[3] for row in rows))
        self.assertTrue(any(row[0] == 'silent' and row[2] == 'Blocked' and 'audio' in row[3] for row in rows))
        with patch.object(app.core, 'assemble_episode') as assembler:
            with self.assertRaisesRegex(ValueError, 'Export preflight blocked'):
                app.export('test')
        assembler.assert_not_called()

    def test_excluded_shot_is_omitted_from_subtitles_and_export_cut(self):
        app.core.add_shot(self.project, 'keep', 'Kitchen', 'dialogue', 'Keep.', dialogue='Keep line.')
        app.core.add_shot(self.project, 'omit', 'Hallway', 'dialogue', 'Omit.', dialogue='Omit line.')
        path, ep = app.load('test')
        for shot in ep['shots']:
            output = path / 'rendered' / f'{shot["id"]}.mp4'
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(shot['id'].encode())
            shot.update(status='rendered', output_path=str(output.relative_to(path)).replace('\\', '/'))
        ep['shots'][1]['include_in_cut'] = False
        app.core.save_episode(path, ep)
        subtitles = app.core.write_srt(path).read_text()
        self.assertIn('Keep line.', subtitles)
        self.assertNotIn('Omit line.', subtitles)
        calls = []

        def fake_ffmpeg(args, log_path):
            calls.append(args)
            Path(args[-1]).parent.mkdir(parents=True, exist_ok=True)
            Path(args[-1]).write_bytes(b'export')
            return subprocess.CompletedProcess(args, 0, '', '')

        with patch.object(app.core, 'ffmpeg_run', side_effect=fake_ffmpeg):
            _, exports = app.core.assemble_episode('test', 'YouTube landscape · 720p', 'No subtitles')
        concat = (path / 'edit' / 'concat.txt').read_text()
        self.assertIn('keep.mp4', concat)
        self.assertNotIn('omit.mp4', concat)
        self.assertEqual(exports['included_shots'], ['keep'])

    def test_export_settings_normalize_legacy_windows_label(self):
        path, ep = app.load('test')
        ep['exports'] = {'profile': 'YouTube landscape Â· 720p', 'subtitle_mode': 'No subtitles'}
        app.core.save_episode(path, ep)
        self.assertEqual(app.load_export_settings('test'), ('YouTube landscape · 720p', 'No subtitles'))

    def test_initial_board_and_empty_state(self):
        self.assertEqual(app.board(None)[1], [])
        app.core.add_shot(self.project, 'first', 'Kitchen', 'reaction', 'Wait.')
        self.assertEqual(app.board('test')[3].value, 'first')
        self.assertIn('Test ready · 1 shots · 0/1 rendered · 5.0s planned cut.', app.episode_status('test'))

    def test_shot_board_surfaces_media_and_review_fields(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'reaction', 'Wait.')
        path, episode = app.load('test')
        episode['shots'][0].update(status='rendered', review_rating='Keep', media={
            'has_audio': True,
            'video': {'width': 768, 'height': 448},
        })
        app.core.save_episode(path, episode)
        row = app.board('test')[1][0]
        self.assertEqual(row[-3:], ['Yes', '768×448', 'Keep'])

    def test_create_episode_saves_series_metadata(self):
        selector, status = app.create('Second chance', 'A difficult return.', 2, 7, 42)
        self.assertTrue(selector.value.startswith('second-chance-'))
        self.assertIn('Season 2, episode 7 created', status)
        _, episode = app.load(selector.value)
        self.assertEqual(episode['metadata']['season'], 2)
        self.assertEqual(episode['metadata']['episode'], 7)
        self.assertEqual(episode['metadata']['target_minutes'], 42.0)
        with self.assertRaisesRegex(ValueError, 'Target runtime'):
            app.create('Too long', '', 1, 1, 181)

    def test_create_next_episode_carries_series_assets_and_increments_number(self):
        app.save_cast('test', 'Mara', 'Green sweater', 'Quiet voice', None, voice_id='voice-mara')
        selector, status = app.create_next_episode('test')
        self.assertIn('created from “Test”', status)
        _, episode = app.load(selector.value)
        self.assertEqual(episode['metadata']['season'], 1)
        self.assertEqual(episode['metadata']['episode'], 2)
        self.assertEqual(episode['metadata']['template_source']['episode_id'], 'test')
        self.assertIn('mara', episode['characters'])
        self.assertEqual(episode['shots'], [])

    def test_create_episode_from_template_copies_series_assets_without_shots(self):
        reference = self.root / 'mara.png'
        Image.new('RGB', (96, 96), '#d97706').save(reference)
        app.save_cast('test', 'Mara', 'Green sweater', 'Quiet voice', str(reference), voice_id='voice-mara')
        app.save_camera_preset('test', 'Night dialogue', 'Dialogue', app.FRAMING[0], app.MOVEMENT[0], app.LIGHTING[0], app.LENSES[2], app.DEPTH[1], 5)
        source_path, source = app.load('test')
        source['visual_bible'] = {
            'version': 3,
            'tone': 'Grounded family drama',
            'palette': 'Amber practicals and faded teal shadows',
            'camera_language': 'Patient locked frames',
            'continuity_rules': 'Mara always wears the green sweater',
        }
        app.core.save_episode(source_path, source)
        selector, status = app.create('Second chance', 'A difficult return.', 1, 2, 45, 'test')
        self.assertIn('created from “Test”', status)
        target_path, target = app.load(selector.value)
        self.assertEqual(target['metadata']['template_source']['episode_id'], 'test')
        self.assertEqual(target['metadata']['target_minutes'], 45.0)
        self.assertEqual(target['shots'], [])
        self.assertIn('mara', target['characters'])
        self.assertTrue(Path(target['characters']['mara']['reference_image']).is_file())
        self.assertIn('night_dialogue', target['shot_presets'])
        self.assertEqual(target['visual_bible']['palette'], 'Amber practicals and faded teal shadows')
        self.assertNotEqual(target['characters']['mara']['reference_image'], str(reference))

    def test_create_episode_template_copies_saved_voice_assets(self):
        app.save_cast('test', 'Mara', 'Green sweater', 'Quiet voice', None, voice_id='voice-mara')
        source_path, source = app.load('test')
        voice_path = source_path / 'audio' / 'voices' / 'mara.wav'
        voice_path.parent.mkdir(parents=True, exist_ok=True)
        voice_path.write_bytes(b'WAV')
        source['characters']['mara']['voice_audio_path'] = str(voice_path)
        source['characters']['mara']['voice_references'] = [{'path': str(voice_path), 'origin': 'qwen3_tts_voice_design'}]
        source['voices']['mara'] = {'path': str(voice_path), 'model_id': 'voice-qwen3-tts-1.7b-voicedesign'}
        app.core.save_episode(source_path, source)
        selector, status = app.create('Voice sequel', 'A difficult return.', 1, 2, 45, 'test')
        target_path, target = app.load(selector.value)
        copied_path = Path(target['characters']['mara']['voice_audio_path'])
        self.assertTrue(copied_path.is_file())
        self.assertTrue(str(copied_path).startswith(str(target_path)))
        self.assertTrue(Path(target['voices']['mara']['path']).is_file())
        self.assertNotEqual(copied_path, voice_path)

    def test_startup_episode_key_selects_first_episode(self):
        self.assertEqual(app.startup_episode_key(), 'test')

    def test_episode_repository_backing_shell_accessors(self):
        from repositories.episodes import EpisodeRepository

        self.assertIsInstance(app.EPISODE_REPOSITORY, EpisodeRepository)
        self.assertEqual(app.EPISODE_REPOSITORY.path('test'), self.project)
        self.assertEqual(app.EPISODE_REPOSITORY.load('test')[1]['metadata']['title'], 'Test')
        self.assertEqual(app.EPISODE_REPOSITORY.choices(), [('Test', 'test')])
        self.assertIn('Test ready · 0 shots · 0/0 rendered', app.EPISODE_REPOSITORY.status('test'))

    def test_story_plan_drafts_idempotent_render_queue(self):
        status, preview, rows, _ = app.create_story_plan('test', 'A secret arrives at the wrong door.', 60)
        self.assertIn('12-beat plan', status)
        self.assertIn('Beat 01: Cold open', preview)
        self.assertEqual(len(rows), 0)
        status, preview, rows, _ = app.draft_story_queue('test')
        self.assertIn('36 draft shot placeholders', status)
        self.assertEqual(len(rows), 36)
        self.assertEqual(rows[0][0:4], [1, 'Cold open', 'b01_establishing', 'establishing'])
        self.assertEqual(rows[-1][0:4], [36, 'Aftermath', 'b12_reaction', 'reaction'])
        status, _, rows, _ = app.draft_story_queue('test')
        self.assertIn('Added 0 draft shot placeholders', status)
        self.assertEqual(len(rows), 36)

    def test_screenplay_saves_scene_cards_and_drafts_reviewable_shots(self):
        screenplay = """INT. APARTMENT KITCHEN - NIGHT

MARA
I never sent that letter.

ELI watches the envelope and says nothing.

EXT. PARKING LOT - NIGHT

MARA
Then who did?
"""
        status, rows = app.save_script('test', screenplay)
        self.assertIn('parsed into 2 scene cards', status)
        self.assertEqual(rows[0][1], 'INT. APARTMENT KITCHEN - NIGHT')
        self.assertIn('Mara: I never sent that letter.', rows[0][4])
        self.assertEqual(app.load('test')[1]['script']['scenes'][1]['location'], 'PARKING LOT - NIGHT')
        status, queue = app.draft_script_queue('test')
        self.assertIn('Added 6 screenplay shot placeholders', status)
        self.assertEqual(len(queue), 6)
        shots = app.load('test')[1]['shots']
        self.assertEqual({shot['script_scene_id'] for shot in shots}, {'scene_001', 'scene_002'})
        self.assertTrue(all(shot['status'] == 'draft' for shot in shots))

    def test_target_queue_coverage_scales_to_planned_beat_length(self):
        path = self.project
        _, ep = app.load('test')
        ep['story_plan'] = {
            'status': 'draft',
            'target_minutes': 1,
            'beats': [{
                'id': 'short', 'order': 1, 'title': 'One minute beat',
                'purpose': 'Build pressure.', 'summary': 'A secret is revealed.',
                'planned_minutes': 1.0,
            }],
        }
        app.core.save_episode(path, ep)
        _, created = app.core.draft_shots_from_plan('test', 'target')
        self.assertEqual(created, 12)
        shots = app.load('test')[1]['shots']
        self.assertEqual(shots[-1]['id'], 'b01_reaction_alt_12')
        self.assertEqual(len({shot['id'] for shot in shots}), 12)
        _, created_again = app.core.draft_shots_from_plan('test', 'target')
        self.assertEqual(created_again, 0)

    def test_storyboard_builds_cut_order_contact_sheet(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'establishing', 'Open.')
        app.core.add_shot(self.project, 'second', 'Hallway', 'reaction', 'Wait.')
        path, ep = app.load('test')
        ep['shots'][0].update(status='rendered', output_path='rendered/first.mp4')
        app.core.save_episode(path, ep)
        sample = path / 'sample.jpg'
        Image.new('RGB', (64, 36), '#d97706').save(sample)
        with patch.object(app, '_thumbnail_for_shot', return_value=sample):
            output, status = app.build_storyboard('test')
        self.assertTrue(Path(output).is_file())
        self.assertIn('1/2 visible shots', status)

    def test_storyboard_contact_sheet_uses_saved_ai_still_before_render(self):
        app.core.add_shot(self.project, 'planned', 'Kitchen', 'establishing', 'Open the letter.')
        path, episode = app.load('test')
        still = path / 'assets' / 'storyboards' / 'planned.png'
        still.parent.mkdir(parents=True, exist_ok=True)
        Image.new('RGB', (96, 54), '#0f766e').save(still)
        shot = episode['shots'][0]
        shot['storyboard_path'] = str(still.relative_to(path)).replace('\\', '/')
        shot['storyboard'] = {'model_id': 'image-sdxl-1.0'}
        app.core.save_episode(path, episode)
        output, status = app.build_storyboard('test')
        self.assertTrue(Path(output).is_file())
        self.assertIn('1 AI storyboard still', status)

    def test_storyboard_preflight_checks_comfyui_and_identity_references(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'establishing', 'Open the letter.')
        app.core.add_shot(self.project, 'second', 'Hallway', 'reaction', 'She waits.')

        class FakeComfy:
            def __init__(self, endpoint):
                self.endpoint = endpoint

            def health(self):
                return {'system': 'ok'}

        with patch.object(app, 'ComfyUIClient', FakeComfy):
            rows, status = app.storyboard_preflight('test', 'Missing storyboard stills', 'http://127.0.0.1:8188', 'sdxl.safetensors', 'SDXL baseline')
        self.assertEqual(len(rows), 2)
        self.assertIn('passed', status)
        with patch.object(app, 'ComfyUIClient', FakeComfy):
            rows, status = app.storyboard_preflight('test', 'All active shots', 'http://127.0.0.1:8188', 'sdxl.safetensors', 'SDXL + IP-Adapter identity')
        self.assertEqual(len(rows), 2)
        self.assertIn('blocked', status)
        self.assertTrue(all(row[2] == 'Blocked' for row in rows))

    def test_storyboard_batch_generates_missing_stills_in_cut_order(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'establishing', 'Open the letter.')
        app.core.add_shot(self.project, 'second', 'Hallway', 'reaction', 'She waits.')
        calls = []

        class FakeComfy:
            def __init__(self, endpoint):
                self.endpoint = endpoint

            def health(self):
                return {'system': 'ok'}

        def fake_generate(value, selected, endpoint, checkpoint, identity_mode):
            calls.append(selected)
            path, episode = app.load(value)
            shot = next(item for item in episode['shots'] if item['id'] == selected)
            still = path / 'assets' / 'storyboards' / f'{selected}.png'
            still.parent.mkdir(parents=True, exist_ok=True)
            still.write_bytes(b'PNG')
            shot['storyboard_path'] = str(still.relative_to(path)).replace('\\', '/')
            shot['storyboard'] = {'model_id': 'image-sdxl-1.0', 'seed': 42}
            app.core.save_episode(path, episode)
            return f'Generated storyboard still for {selected}.', str(still)

        with patch.object(app, 'ComfyUIClient', FakeComfy), patch.object(app, 'generate_shot_storyboard', side_effect=fake_generate):
            updates = list(app.generate_storyboards_live('test', 'Missing storyboard stills', 'http://127.0.0.1:8188', 'sdxl.safetensors', 'SDXL baseline'))
        self.assertEqual(calls, ['first', 'second'])
        self.assertIn('complete', updates[-1][1])
        history_rows, _ = app.batch_history('test')
        self.assertEqual(history_rows[0][1], 'Storyboard Generation · Completed')

    def test_cut_timeline_records_scene_duration_and_included_cut(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'establishing', 'Open.', duration_seconds=4)
        app.core.add_shot(self.project, 'second', 'Kitchen', 'dialogue', 'Speak.', duration_seconds=6, dialogue='Stay.')
        app.core.add_shot(self.project, 'coverage', 'Hallway', 'reaction', 'Wait.', duration_seconds=3)
        path, ep = app.load('test')
        ep['shots'][0]['status'] = 'rendered'
        ep['shots'][1]['status'] = 'rendered'
        ep['shots'][0]['review_rating'] = 'Keep'
        ep['shots'][2]['include_in_cut'] = False
        app.core.save_episode(path, ep)
        output, status = app.build_cut_timeline('test')
        self.assertTrue(Path(output).is_file())
        self.assertIn('0.17 included minutes', status)
        self.assertIn('2 scenes', status)

    def test_editable_cut_timeline_rows_show_audio_lanes_and_offsets(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'establishing', 'Open.', duration_seconds=4)
        app.core.add_shot(self.project, 'second', 'Kitchen', 'dialogue', 'Speak.', duration_seconds=6, dialogue='Stay.')
        path, ep = app.load('test')
        ep['shots'][0]['audio_path'] = 'audio/first.wav'
        ep['shots'][0]['audio_source'] = 'qwen3_tts'
        ep['shots'][0]['sound_effect'] = {'path': 'audio/door.wav', 'gain_db': -12, 'loop': False}
        app.core.save_episode(path, ep)
        rows = app.cut_timeline_rows('test')
        self.assertEqual(rows[0][1], 'first')
        self.assertEqual(rows[0][4], 4.0)
        self.assertEqual(rows[0][6], 0.0)
        self.assertEqual(rows[0][7], 4.042)
        self.assertEqual(rows[0][9], 'Qwen3-TTS + SFX')
        self.assertEqual(rows[0][12], 'Cut')
        self.assertEqual(rows[1][6], 4.042)
        self.assertEqual(rows[1][7], 10.083)

    def test_save_cut_timeline_reorders_duration_and_preserves_old_take(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'establishing', 'Open.', duration_seconds=4)
        app.core.add_shot(self.project, 'second', 'Hallway', 'reaction', 'Wait.', duration_seconds=6)
        path, ep = app.load('test')
        ep['shots'][0].update(status='rendered', output_path='rendered/first.mp4')
        app.core.save_episode(path, ep)
        rows = app.cut_timeline_rows('test')
        rows[0][0], rows[1][0] = 2, 1
        rows[0][4] = 7.0
        rows[0][12] = 'Fade'
        saved, status = app.save_cut_timeline('test', rows)
        self.assertIn('Saved editorial timeline', status)
        self.assertEqual(saved[0][1], 'second')
        _, updated = app.load('test')
        first = next(shot for shot in updated['shots'] if shot['id'] == 'first')
        self.assertEqual(first['order'], 2)
        self.assertEqual(first['duration_seconds'], 7.0)
        self.assertEqual(first['frames'], app.core.frames_for_seconds(7.0, 24))
        self.assertEqual(first['status'], 'draft')
        self.assertEqual(first['output_path'], '')
        self.assertEqual(first['takes'][0]['output_path'], 'rendered/first.mp4')
        self.assertEqual(first['transition_in'], 'fade')

    def test_assembly_applies_saved_fade_transitions_and_records_them(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'establishing', 'Open.', duration_seconds=4)
        app.core.add_shot(self.project, 'second', 'Hallway', 'reaction', 'Wait.', duration_seconds=4)
        path, episode = app.load('test')
        for index, shot in enumerate(episode['shots'], start=1):
            output = path / 'rendered' / f'{shot["id"]}.mp4'
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(b'video')
            shot.update(status='rendered', output_path=str(output.relative_to(path)).replace('\\', '/'), media={'duration_seconds': 4.0, 'has_audio': True})
        episode['shots'][1]['transition_in'] = 'fade'
        episode['shots'][1]['transition_duration'] = 0.5
        app.core.save_episode(path, episode)
        calls = []

        def fake_ffmpeg(args, log_path):
            calls.append(args)
            Path(args[-1]).parent.mkdir(parents=True, exist_ok=True)
            Path(args[-1]).write_bytes(b'export')
            return subprocess.CompletedProcess(args, 0, '', '')

        with patch.object(app.core, 'ffmpeg_run', side_effect=fake_ffmpeg):
            _, exports = app.core.assemble_episode('test', 'Master · source resolution', 'No subtitles')
        self.assertEqual(len(exports['transitions']), 2)
        self.assertTrue(any('fade=t=out' in value for args in calls for value in args if isinstance(value, str)))
        self.assertTrue(any('fade=t=in' in value for args in calls for value in args if isinstance(value, str)))
        manifest = json.loads((path / 'exports' / 'delivery-manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['shots'][1]['transition_in'], 'fade')

    def test_save_cut_timeline_rejects_duplicate_or_unknown_shots(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'establishing', 'Open.')
        app.core.add_shot(self.project, 'second', 'Hallway', 'reaction', 'Wait.')
        rows = app.cut_timeline_rows('test')
        rows[1][1] = 'first'
        with self.assertRaises(ValueError):
            app.save_cut_timeline('test', rows)
        rows = app.cut_timeline_rows('test')
        rows[1][1] = 'missing'
        with self.assertRaises(ValueError):
            app.save_cut_timeline('test', rows)

    def test_project_backup_contains_episode_record_and_excludes_old_backups(self):
        path, _ = app.load('test')
        (path / 'script.md').write_text('# Test', encoding='utf-8')
        old_backup = path / 'edit' / 'backups' / 'old.zip'
        old_backup.parent.mkdir(parents=True, exist_ok=True)
        old_backup.write_bytes(b'old')
        output, status = app.export_project_bundle('test')
        self.assertTrue(Path(output).is_file())
        self.assertIn('Project backup exported', status)
        with zipfile.ZipFile(output) as archive:
            names = set(archive.namelist())
        self.assertIn('episode.json', names)
        self.assertIn('script.md', names)
        self.assertNotIn('edit/backups/old.zip', names)

    def test_delivery_package_contains_final_video_manifest_and_subtitles(self):
        path, ep = app.load('test')
        final = path / 'edit' / 'test-final.mp4'
        manifest = path / 'exports' / 'delivery-manifest.json'
        subtitle = path / 'subtitles' / 'episode.srt'
        final.parent.mkdir(parents=True, exist_ok=True)
        manifest.parent.mkdir(parents=True, exist_ok=True)
        subtitle.parent.mkdir(parents=True, exist_ok=True)
        final.write_bytes(b'final-video')
        manifest.write_text('{"kind":"drama_studio_delivery_manifest"}\n', encoding='utf-8')
        subtitle.write_text('1\n00:00:00,000 --> 00:00:01,000\nStay.\n', encoding='utf-8')
        ep['exports'] = {'final_video': 'edit/test-final.mp4', 'manifest_path': 'exports/delivery-manifest.json', 'profile': 'Master · source resolution'}
        app.core.save_episode(path, ep)
        output, status = app.export_delivery_package('test')
        self.assertTrue(Path(output).is_file())
        self.assertIn('Delivery package created', status)
        with zipfile.ZipFile(output) as archive:
            names = set(archive.namelist())
        self.assertIn('video/test-final.mp4', names)
        self.assertIn('delivery-manifest.json', names)
        self.assertIn('subtitles/episode.srt', names)
        self.assertIn('DELIVERY-INFO.txt', names)
        package_file, package_status = app.delivery_package_state('test')
        self.assertEqual(Path(package_file), Path(output))
        self.assertIn('Delivery package ready', package_status)

    def test_project_backup_import_creates_new_episode_and_repairs_references(self):
        reference = self.project / 'references' / 'mara.png'
        reference.write_bytes(b'png')
        app.save_cast('test', 'Mara', 'Green sweater', 'Quiet voice', str(reference), None, 'voice-mara')
        backup, _ = app.export_project_bundle('test')
        dropdown, status = app.import_project_bundle(backup)
        self.assertIn('Imported', status)
        imported = app.load(dropdown.value)[1]
        imported_path = app.episode_path(dropdown.value)
        imported_reference = Path(imported['characters']['mara']['reference_image'])
        self.assertEqual(imported['metadata']['title'], 'Test')
        self.assertTrue(imported_reference.is_file())
        self.assertTrue(imported_reference.is_relative_to(imported_path))

    def test_queue_shot_loads_into_cinema_editor(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'dialogue', 'Wait.')
        status, selection = app.open_queue_shot('test', 'first')
        self.assertIn('loaded into the shot inspector', status)
        self.assertEqual(selection.value, 'first')

    def test_story_plan_edits_persist_and_refresh_markdown(self):
        app.create_story_plan('test', 'A secret arrives at the wrong door.', 60)
        rows = app.plan_rows('test')
        rows[0][2] = 'Open on the unopened letter under the door.'
        rows[0][3] = 3.0
        status, markdown, refreshed, _ = app.save_story_plan('test', rows)
        self.assertIn('Beat edits saved', status)
        self.assertIn('Open on the unopened letter under the door.', markdown)
        self.assertEqual(refreshed[0][3], 3.0)
        self.assertEqual(app.load('test')[1]['story_plan']['beats'][0]['planned_minutes'], 3.0)

    def test_voice_and_continuity_metadata_reach_preset(self):
        app.save_cast('test', 'Mara', 'Green sweater', 'Soft American accent', None, None, 'voice-mara')
        args = ['test', None, 'mara', 'She waits.', 'I kept it.', app.FRAMING[0], app.MOVEMENT[0], app.LIGHTING[0], 'Kitchen', 5, 22, None, 'Her green sweater and the envelope stay in frame.']
        app.save_shot(*args)
        path, ep = app.load('test')
        shot = ep['shots'][0]
        preset = json.loads((path / shot['preset_path']).read_text())
        self.assertEqual(shot['voice_id'], 'voice-mara')
        self.assertIn('Voice continuity label: voice-mara', preset['prompt'])
        self.assertIn('Continuity notes: Her green sweater and the envelope stay in frame.', preset['prompt'])

    def test_continuity_report_flags_missing_media_and_voice_assignment(self):
        app.core.add_shot(self.project, 'dialogue', 'Kitchen', 'dialogue', 'Speak.', dialogue='Where is it?')
        path, ep = app.load('test')
        ep['shots'][0].update(status='rendered', output_path='rendered/missing.mp4')
        app.core.save_episode(path, ep)
        report = app.continuity_report('test')
        self.assertIn('marked rendered, but its video file is missing', report)
        self.assertIn('spoken dialogue has no character assigned', report)

    def test_ai_continuity_report_returns_shot_level_fixes_without_mutating_episode(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'dialogue', 'Mara waits.', dialogue='Stay.')
        app.core.add_shot(self.project, 'second', 'Hallway', 'reaction', 'Mara turns.')
        before = json.dumps(app.load('test')[1], sort_keys=True)
        review = {
            'summary': 'The emotional handoff is clear, but the prop continuity needs a check.',
            'issues': [{
                'severity': 'high', 'shot_id': 'second',
                'issue': 'The envelope is referenced in the prior beat but is absent from this shot direction.',
                'fix': 'Add the envelope to the foreground and carry the same hand position into the reaction take.'
            }]
        }
        payload = {'choices': [{'message': {'content': json.dumps(review)}}]}

        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self):
                return json.dumps(payload).encode('utf-8')

        with patch.object(app.urllib.request, 'urlopen', return_value=Response()) as request:
            report = app.ai_continuity_report('test', 'http://127.0.0.1:1234', 'local-critic')
        self.assertIn('AI continuity review', report)
        self.assertIn('HIGH · second', report)
        self.assertIn('carry the same hand position', report)
        self.assertEqual(json.dumps(app.load('test')[1], sort_keys=True), before)
        sent = json.loads(request.call_args.args[0].data.decode('utf-8'))
        self.assertEqual(sent['model'], 'local-critic')

    def test_ai_cut_plan_is_reviewable_and_apply_preserves_human_rating(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'dialogue', 'Mara waits.', dialogue='Stay.')
        app.core.add_shot(self.project, 'second', 'Hallway', 'reaction', 'Eli turns.')
        path, episode = app.load('test')
        for shot in episode['shots']:
            output = path / 'rendered' / f"{shot['id']}.mp4"
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(f"video-{shot['id']}".encode('utf-8'))
            shot.update(status='rendered', output_path=str(output.relative_to(path)).replace('\\', '/'), media={'duration_seconds': 4.0, 'has_audio': True})
        episode['shots'][1]['review_rating'] = 'Keep'
        app.core.save_episode(path, episode)
        plan = {
            'summary': 'Keep the kitchen dialogue and remove the weak hallway reaction from the first cut.',
            'shots': [
                {'shot_id': 'first', 'recommendation': 'Keep', 'reason': 'The dialogue establishes the emotional turn clearly.'},
                {'shot_id': 'second', 'recommendation': 'Reject', 'reason': 'The reaction repeats the preceding beat without new information.'},
            ],
        }

        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self):
                return json.dumps({'choices': [{'message': {'content': json.dumps(plan)}}]}).encode('utf-8')

        with patch.object(app.urllib.request, 'urlopen', return_value=Response()) as request:
            status, rows, summary = app.draft_ai_cut_plan('test', 'http://127.0.0.1:1234', 'local-drama-7b')
        self.assertIn('2 recommendation(s)', status)
        self.assertIn('Keep the kitchen dialogue', summary)
        self.assertEqual(rows[1][2], 'Reject')
        self.assertEqual(request.call_count, 1)
        _, episode = app.load('test')
        self.assertTrue(all(shot['include_in_cut'] for shot in episode['shots']))
        self.assertIn('ai_cut_plan', episode['edit'])
        apply_status = app.apply_ai_cut_plan('test')
        self.assertIn('2 AI inclusion recommendation(s)', apply_status)
        _, episode = app.load('test')
        self.assertTrue(episode['shots'][0]['include_in_cut'])
        self.assertFalse(episode['shots'][1]['include_in_cut'])
        self.assertEqual(episode['shots'][1]['review_rating'], 'Keep')
        output = path / 'rendered' / 'first.mp4'
        output.write_bytes(b're-rendered-video')
        _, stale_status, _ = app.ai_cut_plan_state('test')
        self.assertIn('stale', stale_status.lower())

    def test_ai_visual_review_saves_frame_result_against_selected_take(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'dialogue', 'Mara waits.', dialogue='Stay.', character_ids=['mara'])
        app.save_cast('test', 'Mara', 'Adult woman in a green sweater', 'Quiet voice', None)
        path, ep = app.load('test')
        source = path / 'rendered' / 'first.mp4'
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(b'video')
        ep['shots'][0].update(status='rendered', output_path='rendered/first.mp4', media={'duration_seconds': 4.0, 'has_audio': True})
        app.core.save_episode(path, ep)
        review = {
            'score': 'usable',
            'summary': 'The green sweater and guarded eyeline read clearly in the kitchen light.',
            'strengths': ['Stable framing'],
            'issues': [{'severity': 'low', 'issue': 'The envelope is not visible in this frame.', 'fix': 'Capture a coverage frame that includes the prop.'}],
        }
        payload = {'choices': [{'message': {'content': json.dumps(review)}}]}

        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self):
                return json.dumps(payload).encode('utf-8')

        def fake_ffmpeg(args, log_path):
            Image.new('RGB', (96, 54), '#d97706').save(args[-1])
            return subprocess.CompletedProcess(args, 0, '', '')

        with patch.object(app.core, 'ffmpeg_run', side_effect=fake_ffmpeg), patch.object(app.urllib.request, 'urlopen', return_value=Response()) as request:
            status, markdown = app.ai_visual_review('test', 'first', 'current', 'http://127.0.0.1:1234', 'local-vision', 'Composition and identity')
        self.assertIn('Visual review saved for first', status)
        self.assertIn('AI visual review', markdown)
        self.assertIn('envelope is not visible', markdown)
        sent = json.loads(request.call_args.args[0].data.decode('utf-8'))
        self.assertEqual(sent['model'], 'local-vision')
        image_parts = sent['messages'][1]['content']
        self.assertTrue(image_parts[1]['image_url']['url'].startswith('data:image/jpeg;base64,'))
        _, saved = app.load('test')
        visual = saved['shots'][0]['visual_review']
        self.assertEqual(visual['model_id'], 'review-qwen3.5-9b')
        self.assertEqual(visual['focus'], 'Composition and identity')
        self.assertTrue(Path(visual['frame_path']).is_file())
        self.assertTrue(list((path / 'logs' / 'orchestrator').glob('*.json')))

    def test_visual_review_switches_shared_writer_selection_to_registered_vision_model(self):
        writer = app.ORCHESTRATOR.model('writer-qwen3.8-9b-uncensored').get('local_model_id')
        review = app.ORCHESTRATOR.model('review-qwen3.5-9b').get('local_model_id')
        self.assertEqual(app._vision_model_id(writer), review)
        self.assertEqual(app._vision_model_id(''), review)

    def test_visual_review_live_wrapper_releases_lock_after_local_job(self):
        with patch.object(app, 'ai_visual_review', return_value=('saved', 'review')):
            updates = list(app.ai_visual_review_live('test', 'first', 'current'))
        self.assertTrue(updates)
        self.assertEqual(updates[-1], ('saved', 'review'))
        self.assertFalse(app.LOCK.locked())

    def test_episode_visual_review_pass_is_resumable_and_fingerprinted(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'dialogue', 'Mara waits.', dialogue='Stay.')
        app.core.add_shot(self.project, 'second', 'Hallway', 'reaction', 'Eli turns.')
        path, episode = app.load('test')
        for shot in episode['shots']:
            output = path / 'rendered' / f"{shot['id']}.mp4"
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(f"video-{shot['id']}".encode('utf-8'))
            shot.update(status='rendered', output_path=str(output.relative_to(path)).replace('\\', '/'))
        app.core.save_episode(path, episode)

        def fake_review(value, key, take, endpoint='', model='', focus='Continuity and performance'):
            project, saved_episode = app.load(value)
            shot = next(item for item in saved_episode['shots'] if item['id'] == key)
            shot['visual_review'] = {
                'job_id': f'review-{key}',
                'output_path': shot['output_path'],
                'output_fingerprint': app.core.source_asset_fingerprint(project, shot['output_path']),
                'focus': focus,
            }
            app.core.save_episode(project, saved_episode)
            return f'Visual review saved for {key}', 'review'

        with patch.object(app, '_lmstudio_model_ids', return_value=('http://127.0.0.1:1234', ['qwen/qwen3.8-27b'])), patch.object(app, 'ai_visual_review', side_effect=fake_review):
            rows, preflight = app.visual_review_preflight('test', 'Missing AI reviews', 'http://127.0.0.1:1234', 'qwen/qwen3.8-27b')
            self.assertIn('2/2 rendered shot(s) ready', preflight)
            updates = list(app.generate_all_visual_reviews_live('test', 'Missing AI reviews', 'http://127.0.0.1:1234', 'qwen/qwen3.8-27b'))
            self.assertIn('complete', updates[-1][1].lower())
            rows, preflight = app.visual_review_preflight('test', 'Missing AI reviews', 'http://127.0.0.1:1234', 'qwen/qwen3.8-27b')
        self.assertIn('every rendered shot', preflight)
        self.assertTrue(all(row[2] == 'Existing' for row in rows))
        _, episode = app.load('test')
        self.assertEqual(episode['batch_runs'][-1]['kind'], 'visual_review')
        self.assertEqual(episode['batch_runs'][-1]['status'], 'completed')
        self.assertTrue(all(shot['visual_review']['output_fingerprint']['sha256'] for shot in episode['shots']))
        self.assertFalse(app.LOCK.locked())

    def test_lmstudio_connection_status_reports_loaded_models(self):
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self):
                return json.dumps({'data': [{'id': 'local-drama-7b'}, {'id': 'local-critic'}]}).encode('utf-8')

        with patch.object(app.urllib.request, 'urlopen', return_value=Response()) as request:
            status = app.lmstudio_connection_status('http://127.0.0.1:1234')
        self.assertIn('2 model(s) available', status)
        self.assertIn('local-drama-7b', status)
        self.assertTrue(request.call_args.args[0].full_url.endswith('/v1/models'))

    def test_lmstudio_connection_status_explains_offline_server(self):
        with patch.object(app.urllib.request, 'urlopen', side_effect=app.urllib.error.URLError('offline')):
            status = app.lmstudio_connection_status('http://127.0.0.1:1234/v1')
        self.assertIn('offline', status.lower())

    def test_lmstudio_model_choices_hydrates_selected_model(self):
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self):
                return json.dumps({'data': [{'id': 'local-drama-7b'}, {'id': 'local-critic'}]}).encode('utf-8')

        with patch.object(app.urllib.request, 'urlopen', return_value=Response()):
            dropdown, status = app.lmstudio_model_choices('http://127.0.0.1:1234', 'local-critic')
        self.assertEqual(dropdown.value, 'local-critic')
        self.assertEqual(dropdown.choices, [('local-drama-7b', 'local-drama-7b'), ('local-critic', 'local-critic')])
        self.assertIn('2 model(s) available', status)

    def test_ai_settings_save_and_reload_with_episode(self):
        status = app.save_ai_settings('test', 'http://127.0.0.1:1234/v1', 'local-drama-7b')
        self.assertIn('local-drama-7b', status)
        self.assertEqual(app.load_ai_settings('test'), ('http://127.0.0.1:1234/v1', 'local-drama-7b'))
        _, episode = app.load('test')
        self.assertEqual(episode['ai']['provider'], 'lmstudio')

    def test_comfyui_settings_save_and_reload_with_episode(self):
        status = app.save_comfyui_settings('test', 'http://127.0.0.1:8188', 'story_sdxl.safetensors', 'SDXL + IP-Adapter identity')
        self.assertIn('IP-Adapter', status)
        self.assertEqual(
            app.load_comfyui_settings('test'),
            ('http://127.0.0.1:8188', 'story_sdxl.safetensors', 'SDXL + IP-Adapter identity'),
        )
        _, episode = app.load('test')
        self.assertEqual(episode['comfyui']['checkpoint'], 'story_sdxl.safetensors')

    def test_ai_settings_startup_discovers_loaded_model(self):
        app.save_ai_settings('test', 'http://127.0.0.1:1234/v1', 'local-critic')

        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self):
                return json.dumps({'data': [{'id': 'local-drama-7b'}, {'id': 'local-critic'}]}).encode('utf-8')

        with patch.object(app.urllib.request, 'urlopen', return_value=Response()):
            endpoint, dropdown, status = app.load_ai_settings_and_discover('test')
        self.assertEqual(endpoint, 'http://127.0.0.1:1234/v1')
        self.assertEqual(dropdown.value, 'local-critic')
        self.assertEqual(dropdown.choices, [('local-drama-7b', 'local-drama-7b'), ('local-critic', 'local-critic')])
        self.assertIn('2 model(s) available', status)

    def test_ai_settings_startup_does_not_use_review_model_for_writing(self):
        app.save_ai_settings('test', 'http://127.0.0.1:1234/v1', 'qwen/qwen3.8-27b')

        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self):
                return json.dumps({'data': [
                    {'id': 'qwen/qwen3.8-27b'},
                    {'id': 'qwen3.5-9b-uncensored-hauhaucs-aggressive'},
                ]}).encode('utf-8')

        with patch.object(app.urllib.request, 'urlopen', return_value=Response()):
            _, dropdown, status = app.load_ai_settings_and_discover('test')
        self.assertEqual(dropdown.value, 'qwen3.5-9b-uncensored-hauhaucs-aggressive')
        self.assertIn('Writing model selected', status)

    def test_lmstudio_request_includes_explicit_model(self):
        payload = {'choices': [{'message': {'content': '{"ok": true}'}}]}

        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self):
                return json.dumps(payload).encode('utf-8')

        with patch.object(app.urllib.request, 'urlopen', return_value=Response()) as request:
            app._request_lmstudio_json('http://127.0.0.1:1234', 'system', 'user', model='local-drama-7b')
        sent = json.loads(request.call_args.args[0].data.decode('utf-8'))
        self.assertEqual(sent['model'], 'local-drama-7b')

    def test_local_lmstudio_drafts_reviewable_screenplay_without_saving(self):
        screenplay = '''INT. APARTMENT KITCHEN - NIGHT

MARA
You came back.

ELI
I forgot something important.

EXT. APARTMENT STOOP - LATER

MARA follows him outside, holding the unopened envelope.'''
        payload = {'choices': [{'message': {'content': screenplay}}]}

        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self):
                return json.dumps(payload).encode('utf-8')

        with patch.object(app.urllib.request, 'urlopen', return_value=Response()) as request:
            status, drafted, rows = app.draft_screenplay_with_ai('test', 'A letter changes a family dinner.', 'http://127.0.0.1:1234', 'local-drama-7b')
        self.assertIn('drafted 2 screenplay scene(s)', status)
        self.assertEqual(drafted, screenplay)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][1], 'INT. APARTMENT KITCHEN - NIGHT')
        self.assertEqual(app.load('test')[1]['script']['text'], '')
        sent = json.loads(request.call_args.args[0].data.decode('utf-8'))
        self.assertEqual(sent['model'], 'local-drama-7b')
        path, _ = app.load('test')
        manifest = json.loads((path / 'orchestration.json').read_text(encoding='utf-8'))
        self.assertTrue(manifest['jobs'])
        self.assertEqual(manifest['jobs'][-1]['role'], 'writing')
        job_path = path / 'jobs' / f"{manifest['jobs'][-1]['id']}.json"
        job = json.loads(job_path.read_text(encoding='utf-8'))
        self.assertEqual(job['status'], 'completed')
        self.assertEqual(job['artifacts'][0]['kind'], 'lmstudio_response')

    def test_local_lmstudio_expands_saved_plan_into_reviewable_screenplay(self):
        app.create_story_plan('test', 'A secret arrives at the wrong door.', 60)
        scenes = []
        for index in range(1, 13):
            scenes.append(f'INT. LOCATION {index} - NIGHT\n\nMARA\nThe pressure rises in beat {index}.')
        screenplay = '\n\n'.join(scenes)
        payload = {'choices': [{'message': {'content': screenplay}}]}

        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self):
                return json.dumps(payload).encode('utf-8')

        with patch.object(app.urllib.request, 'urlopen', return_value=Response()) as request:
            status, drafted, rows = app.expand_screenplay_from_plan_with_ai('test', 'http://127.0.0.1:1234', 'local-drama-7b')
        self.assertIn('expanded 12 screenplay scene(s)', status)
        self.assertEqual(drafted, screenplay)
        self.assertEqual(len(rows), 12)
        self.assertEqual(app.load('test')[1]['script']['text'], '')
        sent = json.loads(request.call_args.args[0].data.decode('utf-8'))
        self.assertEqual(sent['model'], 'local-drama-7b')
        path, _ = app.load('test')
        records = [json.loads(item.read_text(encoding='utf-8')) for item in (path / 'logs' / 'orchestrator').glob('*.json')]
        self.assertTrue(any(item.get('operation') == 'screenplay_expand_from_plan' for item in records))

    def test_local_lmstudio_creates_scene_coverage_package(self):
        app.save_script('test', 'INT. APARTMENT KITCHEN - NIGHT\n\nMARA\nYou came back.')
        coverage = {
            'shots': [
                {'shot_type': 'establishing', 'action': 'The quiet kitchen waits around the unopened envelope.', 'dialogue': '', 'camera': 'Wide locked frame.', 'continuity_notes': 'Keep the envelope centered on the table.', 'speaker': ''},
                {'shot_type': 'dialogue', 'action': 'Mara turns toward the doorway and holds her breath.', 'dialogue': 'You came back.', 'camera': 'Slow push in to a medium close-up.', 'continuity_notes': 'Mara wears the same green sweater and keeps her eyeline on the doorway.', 'speaker': 'Mara'},
                {'shot_type': 'reaction', 'action': 'The silence settles as Mara waits for an answer.', 'dialogue': '', 'camera': 'Close reaction with shallow focus.', 'continuity_notes': 'Preserve the guarded expression and the unopened envelope in the foreground.', 'speaker': ''},
            ]
        }
        payload = {'choices': [{'message': {'content': json.dumps(coverage)}}]}

        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self):
                return json.dumps(payload).encode('utf-8')

        with patch.object(app.urllib.request, 'urlopen', return_value=Response()) as request:
            status, rows = app.draft_scene_coverage_with_ai('test', 'scene_001', 'http://127.0.0.1:1234', 'local-drama-7b')
        self.assertIn('created 3 tailored shots', status)
        self.assertEqual(len(rows), 3)
        _, episode = app.load('test')
        self.assertEqual([shot['shot_type'] for shot in episode['shots']], ['establishing', 'dialogue', 'reaction'])
        self.assertTrue(all(shot.get('coverage_source') == 'ai' and shot.get('status') == 'draft' for shot in episode['shots']))
        self.assertTrue(all(shot.get('preset_path') for shot in episode['shots']))
        sent = json.loads(request.call_args.args[0].data.decode('utf-8'))
        self.assertEqual(sent['model'], 'local-drama-7b')

    def test_ai_scene_coverage_preflight_and_pass_are_resumable(self):
        app.save_script(
            'test',
            'INT. KITCHEN - NIGHT\n\nMARA\nYou came back.\n\n'
            'EXT. STOOP - LATER\n\nMARA\nDo not leave yet.',
        )
        with patch.object(app, '_lmstudio_model_ids', return_value=('http://127.0.0.1:1234', ['local-drama-7b'])):
            rows, status = app.ai_scene_coverage_preflight('test', 'http://127.0.0.1:1234', 'local-drama-7b')
            self.assertIn('2/2 scene(s) ready', status)
            self.assertEqual(len(rows), 2)

            def fake_coverage(value, scene_id, endpoint='', model=''):
                path, episode = app.load(value)
                app.core.add_shot(path, f'{scene_id}-coverage', scene_id, 'dialogue', 'A tailored coverage shot.')
                path, episode = app.load(value)
                shot = episode['shots'][-1]
                shot['script_scene_id'] = scene_id
                shot['coverage_source'] = 'ai'
                app.core.save_episode(path, episode)
                return f'Local AI created 1 tailored shot for {scene_id}.', app.queue_rows(value)

            with patch.object(app, 'draft_scene_coverage_with_ai', side_effect=fake_coverage):
                updates = list(app.generate_all_scene_coverage_live('test', 'http://127.0.0.1:1234', 'local-drama-7b'))
        self.assertTrue(updates)
        self.assertIn('complete', updates[-1][1].lower())
        _, episode = app.load('test')
        self.assertEqual(len(episode['shots']), 2)
        self.assertTrue(all(shot.get('coverage_source') == 'ai' for shot in episode['shots']))
        self.assertEqual(episode['batch_runs'][-1]['kind'], 'scene_coverage')
        self.assertEqual(episode['batch_runs'][-1]['status'], 'completed')

    def test_shot_archive_is_reversible_and_excluded_from_render_queue(self):
        app.core.add_shot(self.project, 'coverage', 'Kitchen', 'reaction', 'Mara waits.')
        status, key = app.toggle_shot_archive('test', 'coverage')
        self.assertEqual(key, 'coverage')
        self.assertIn('Archived coverage', status)
        _, episode = app.load('test')
        self.assertTrue(episode['shots'][0]['archived'])
        self.assertFalse(episode['shots'][0]['include_in_cut'])
        self.assertEqual(app._batch_shots(episode), [])
        picker, _, selected = app.shot_browser('test', status_filter='Archived')
        self.assertEqual(selected, 'coverage')
        self.assertIn(('01 · Kitchen · coverage', 'coverage'), picker.choices)
        checks, preflight = app.shot_preflight('test', 'coverage', runtime_rows=[])
        self.assertIn('blocked', preflight.lower())
        self.assertTrue(any(row[0] == 'Archive state' and row[1] == 'Block' for row in checks))
        status, _ = app.toggle_shot_archive('test', 'coverage')
        self.assertIn('Restored coverage', status)
        _, episode = app.load('test')
        self.assertFalse(episode['shots'][0]['archived'])
        self.assertTrue(episode['shots'][0]['include_in_cut'])

    def test_visual_bible_saves_and_refreshes_shot_preset_without_promoting_draft(self):
        app.core.add_shot(self.project, 'bible-shot', 'Kitchen', 'dialogue', 'Mara waits.', dialogue='Wait.')
        status = app.save_visual_bible('test', 'Restrained family drama', 'Amber practicals and teal shadows', 'Patient locked frames', 'The envelope stays unopened until the climax.')
        self.assertIn('4/4 style fields active', status)
        self.assertEqual(app.load_visual_bible('test'), ('Restrained family drama', 'Amber practicals and teal shadows', 'Patient locked frames', 'The envelope stays unopened until the climax.'))
        path, episode = app.load('test')
        self.assertEqual(episode['shots'][0]['status'], 'draft')
        preset = json.loads((path / episode['shots'][0]['preset_path']).read_text())
        self.assertIn('Episode visual bible', preset['prompt'])
        self.assertIn('Amber practicals and teal shadows', preset['prompt'])

    def test_visual_bible_marks_rendered_shot_stale_and_keeps_current_take(self):
        app.core.add_shot(self.project, 'stale-shot', 'Kitchen', 'reaction', 'Mara waits.')
        path, episode = app.load('test')
        shot = episode['shots'][0]
        app.core.build_preset(path, episode, shot)
        shot.update(status='rendered', output_path='rendered/old.mp4', rendered_signature=shot['source_signature'])
        app.core.save_episode(path, episode)

        app.save_visual_bible('test', 'Restrained family drama', 'Amber practicals', 'Slow locked frames', 'The envelope stays visible.')

        _, episode = app.load('test')
        shot = episode['shots'][0]
        self.assertEqual(shot['status'], 'ready')
        self.assertEqual(shot['output_path'], 'rendered/old.mp4')
        self.assertNotEqual(shot['source_signature'], shot['rendered_signature'])
        self.assertIn('render a new take', shot['stale_reason'].lower())
        checks, status = app.shot_preflight('test', shot['id'], runtime_rows=[])
        self.assertIn('preflight passed', status.lower())
        self.assertTrue(any(row[0] == 'Shot status' and 'Re-render required' in row[2] for row in checks))

    def test_workflow_change_marks_rendered_shot_stale(self):
        app.core.add_shot(self.project, 'workflow-shot', 'Kitchen', 'reaction', 'Mara turns.')
        path, episode = app.load('test')
        shot = episode['shots'][0]
        app.core.build_preset(path, episode, shot)
        shot.update(status='rendered', output_path='rendered/old.mp4', rendered_signature=shot['source_signature'])
        app.core.save_episode(path, episode)

        status = app.save_workflow('test', '512x288', 4, 6)

        self.assertIn('1 rendered shot(s) queued for re-render', status)
        _, episode = app.load('test')
        self.assertEqual(episode['shots'][0]['status'], 'ready')
        self.assertEqual(episode['shots'][0]['output_path'], 'rendered/old.mp4')

    def test_reference_file_replacement_marks_rendered_shot_stale(self):
        reference = self.root / 'mara-reference.png'
        reference.write_bytes(b'original-reference')
        app.core.add_shot(self.project, 'reference-shot', 'Kitchen', 'reaction', 'Mara turns.', reference_image=str(reference))
        path, episode = app.load('test')
        shot = episode['shots'][0]
        app.core.build_preset(path, episode, shot)
        shot.update(status='rendered', output_path='rendered/old.mp4', rendered_signature=shot['source_signature'])
        app.core.save_episode(path, episode)

        reference.write_bytes(b'replaced-reference')
        app.core.build_preset(path, episode, shot)

        self.assertEqual(shot['status'], 'ready')
        self.assertIn('render a new take', shot['stale_reason'].lower())
        preset = json.loads((path / shot['preset_path']).read_text(encoding='utf-8'))
        self.assertEqual(len(preset['source_assets']), 1)
        self.assertEqual(preset['source_assets'][0]['size_bytes'], len(b'replaced-reference'))

    def test_visual_bible_marks_storyboard_stale_for_missing_stills_pass(self):
        app.core.add_shot(self.project, 'storyboard-stale', 'Kitchen', 'reaction', 'Mara turns.')
        path, episode = app.load('test')
        shot = episode['shots'][0]
        storyboard_path = path / 'assets' / 'storyboards' / 'storyboard-stale.png'
        storyboard_path.parent.mkdir(parents=True, exist_ok=True)
        storyboard_path.write_bytes(b'PNG')
        signature = app._storyboard_source_signature(
            path, episode, shot, 'http://127.0.0.1:8188', 'sd_xl_base_1.0.safetensors', 'SDXL baseline', seed=42
        )
        relative = str(storyboard_path.relative_to(path)).replace('\\', '/')
        shot['storyboard_path'] = relative
        shot['storyboard'] = {
            'path': relative,
            'model_id': 'image-sdxl-1.0',
            'identity_mode': 'SDXL baseline',
            'checkpoint': 'sd_xl_base_1.0.safetensors',
            'endpoint': 'http://127.0.0.1:8188',
            'seed': 42,
            'source_signature': signature,
        }
        app.core.save_episode(path, episode)
        self.assertEqual(app._storyboard_shots(path, episode), [])

        app.save_visual_bible('test', 'New tone', 'Amber palette', 'Locked frames', 'Keep the envelope visible.')

        path, episode = app.load('test')
        self.assertEqual([item['id'] for item in app._storyboard_shots(path, episode)], ['storyboard_stale'])
        image, status = app.storyboard_state('test', 'storyboard_stale')
        self.assertTrue(image)
        self.assertIn('stale', status.lower())

    def test_local_lmstudio_drafts_and_persists_twelve_beats(self):
        beats = [{'title': f'AI beat {i}', 'summary': f'A specific dramatic turn {i}.', 'planned_minutes': 4.0} for i in range(1, 13)]
        payload = {'choices': [{'message': {'content': json.dumps({'beats': beats})}}]}

        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self):
                return json.dumps(payload).encode('utf-8')

        with patch.object(app.urllib.request, 'urlopen', return_value=Response()) as request:
            status, markdown, _, rows = app.draft_story_plan_with_ai('test', 'A secret arrives.', 60, 'http://127.0.0.1:1234')
        self.assertIn('LM Studio drafted 12 beats locally', status)
        self.assertIn('AI beat 1', markdown)
        self.assertEqual(rows[11][1], 'AI beat 12')
        self.assertIn('/v1/chat/completions', request.call_args.args[0].full_url)

    def test_local_ai_builds_reviewable_episode_blueprint(self):
        beats = [{'title': f'AI beat {i}', 'summary': f'A specific dramatic turn {i}.', 'planned_minutes': 4.0} for i in range(1, 13)]
        scenes = [
            f'INT. LOCATION {index} - NIGHT\n\nMARA\nThe pressure rises in beat {index}.'
            for index in range(1, 13)
        ]
        screenplay = '\n\n'.join(scenes)

        class Response:
            def __init__(self, content):
                self.content = content
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self):
                return json.dumps({'choices': [{'message': {'content': self.content}}]}).encode('utf-8')

        with patch.object(
            app.urllib.request,
            'urlopen',
            side_effect=[
                Response(json.dumps({'beats': beats})),
                Response(screenplay),
                Response(json.dumps({'characters': [{
                    'name': 'Mara',
                    'appearance': 'Adult woman with dark wavy hair and a green sweater.',
                    'voice_direction': 'Low, restrained voice with careful pauses.',
                    'voice_id': 'voice-mara',
                }]})),
                Response(json.dumps({
                    'tone': 'Grounded intimate family drama with restrained performances.',
                    'palette': 'Warm amber practicals against faded teal night shadows.',
                    'camera_language': 'Patient medium shots with gentle push-ins at emotional turns.',
                    'continuity_rules': 'Mara keeps the green sweater; preserve screen direction between scenes.',
                })),
            ],
        ) as request, patch.object(app.ORCHESTRATOR, 'prepare_provider', return_value=[]), patch.object(app.ORCHESTRATOR, 'restore_provider', return_value=[]):
            status, markdown, drafted, scene_rows, queue, beat_rows = app.build_episode_blueprint_with_ai(
                'test', 'A secret arrives at the wrong door.', 60, 'http://127.0.0.1:1234', 'local-drama-7b'
            )
        self.assertIn('Story package ready', status)
        self.assertIn('12 beats', status)
        self.assertIn('AI beat 1', markdown)
        self.assertEqual(drafted, screenplay)
        self.assertEqual(len(scene_rows), 12)
        self.assertEqual(len(beat_rows), 12)
        self.assertEqual(len(queue), 36)
        _, episode = app.load('test')
        self.assertEqual(episode['script']['text'], screenplay)
        self.assertEqual(len(episode['story_plan']['beats']), 12)
        self.assertEqual(len(episode['shots']), 36)
        self.assertIn('mara', episode['characters'])
        self.assertEqual(episode['visual_bible']['source'], 'ai_story_package')
        self.assertEqual(request.call_count, 4)

        card, approval_status = app.approve_story_package('test')
        self.assertIn('APPROVED', card)
        self.assertIn('Next: finish character references', approval_status)
        self.assertEqual(app._episode_stage_snapshot('test')['action'], 'Finish cast and style')

        app.save_script('test', screenplay + '\n\nMARA\nEverything has changed.')
        self.assertIn('REVIEW CHANGES', app.story_package_card_html('test'))
        self.assertEqual(app._episode_stage_snapshot('test')['action'], 'Review story package')

    def test_guided_blueprint_can_generate_scene_aware_coverage_and_direction(self):
        beats = [{'title': f'AI beat {i}', 'summary': f'A specific dramatic turn {i}.', 'planned_minutes': 4.0} for i in range(1, 13)]
        screenplay = '\n\n'.join(
            f'INT. LOCATION {index} - NIGHT\n\nMARA\nThe pressure rises in beat {index}.'
            for index in range(1, 13)
        )

        class Response:
            def __init__(self, content):
                self.content = content
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self):
                return json.dumps({'choices': [{'message': {'content': self.content}}]}).encode('utf-8')

        def fake_coverage(value, scene_id, endpoint='', model=''):
            path, episode = app.load(value)
            app.core.add_shot(path, f'{scene_id}_ai_establishing', scene_id, 'establishing', 'Mara holds the frame.', notes='Keep the green sweater and the guarded eyeline.')
            path, episode = app.load(value)
            episode['shots'][-1].update(script_scene_id=scene_id, coverage_source='ai')
            app.core.save_episode(path, episode)
            return 'Coverage saved.', app.queue_rows(value)

        with patch.object(
            app.urllib.request,
            'urlopen',
            side_effect=[
                Response(json.dumps({'beats': beats})),
                Response(screenplay),
                Response(json.dumps({'characters': [{
                    'name': 'Mara',
                    'appearance': 'Adult woman with dark wavy hair and a green sweater.',
                    'voice_direction': 'Low, restrained voice with careful pauses.',
                    'voice_id': 'voice-mara',
                }]})),
                Response(json.dumps({
                    'tone': 'Grounded intimate family drama.',
                    'palette': 'Warm amber practicals.',
                    'camera_language': 'Patient medium shots.',
                    'continuity_rules': 'Mara keeps the green sweater.',
                })),
            ],
        ), patch.object(app, 'draft_scene_coverage_with_ai', side_effect=fake_coverage) as coverage, \
                patch.object(app.ORCHESTRATOR, 'prepare_provider', return_value=[]), \
                patch.object(app.ORCHESTRATOR, 'restore_provider', return_value=[]):
            status, _, _, _, queue, _ = app.build_episode_blueprint_with_ai(
                'test', 'A secret arrives at the wrong door.', 60, 'http://127.0.0.1:1234', 'local-drama-7b', ai_coverage=True
            )
        self.assertIn('AI scene coverage and shot direction are saved', status)
        self.assertEqual(coverage.call_count, 12)
        self.assertEqual(len(queue), 12)
        _, episode = app.load('test')
        self.assertTrue(all(shot.get('coverage_source') == 'ai' for shot in episode['shots']))
        self.assertEqual(episode['batch_runs'][-1]['completed_shots'], ['story', 'screenplay', 'cast', 'look', 'coverage'])

    def test_queue_rows_hides_archived_coverage(self):
        app.core.add_shot('test', 'active', 'Kitchen', 'establishing', 'The room waits.')
        app.core.add_shot('test', 'old', 'Kitchen', 'reaction', 'The old take waits.')
        path, episode = app.load('test')
        episode['shots'][1]['archived'] = True
        episode['shots'][1]['include_in_cut'] = False
        app.core.save_episode(path, episode)
        rows = app.queue_rows('test')
        self.assertEqual([row[2] for row in rows], ['active'])

    def test_shared_job_bar_marks_stale_parent_run_as_restart_recovery(self):
        _, run_id = app.core.begin_batch_run(
            'test', ['shot_001'], 'Production pipeline', kind='production_pipeline',
            settings={'scope': 'Included cut only'},
        )
        path, episode = app.load('test')
        episode['batch_runs'][-1].update(stage='video_render', current_shot='shot_001', started_at='2026-09-07T20:00:00+00:00')
        app.core.save_episode(path, episode)
        bar = app.shared_job_bar_html('test')
        self.assertIn('Restart recovery available', bar)
        self.assertIn('Resume available', bar)
        self.assertIn('video render', bar.lower())

    def test_production_progress_uses_one_shared_stage_order(self):
        stages = app.production_stage_names(generate_storyboards=True, generate_visual_review=True)
        self.assertEqual(stages, ['storyboard_generation', 'dialogue_audio', 'video_render', 'visual_review', 'export'])
        results = {name: {'status': 'completed'} for name in stages[:2]}
        results['video_render'] = {'status': 'skipped'}
        self.assertEqual(app.completed_production_stage_count(results, stages), 3)

    def test_cast_style_workspace_groups_identity_voice_and_world(self):
        reference = self.root / 'mara.png'
        Image.new('RGB', (96, 96), '#d97706').save(reference)
        app.save_cast('test', 'Mara', 'Adult woman in a green sweater.', 'Quiet, restrained American voice.', str(reference), voice_id='voice-mara')
        app.save_visual_bible('test', 'Grounded family drama', 'Warm amber practicals', 'Patient medium shots', 'The green sweater and unopened letter remain consistent.')
        app.core.add_continuity_asset(
            self.project, 'Location', 'kitchen', "Mara's kitchen", 'Narrow galley kitchen.', 'Green mug stays frame right.'
        )
        app.core.add_continuity_asset(
            self.project, 'Prop', 'letter', 'Unopened letter', 'Cream envelope with a blue stamp.', 'Do not open until the reveal.'
        )
        app.core.add_shot(
            self.project, 'first', 'Kitchen', 'dialogue', 'Mara waits beside the table.',
            character_ids=['mara'], speaker_id='mara', location_asset_id='kitchen', prop_asset_ids=['letter'], dialogue='I kept it.'
        )
        board = app.cast_style_workspace_html('test')
        self.assertIn('CHARACTER BUILDER', board)
        self.assertIn('Mara', board)
        self.assertIn('DIRECTION SAVED', board)
        self.assertIn("Mara&#x27;s kitchen", board)
        self.assertIn('Unopened letter', board)
        self.assertIn('1 active shot(s)', board)
        self.assertIn('VISUAL LANGUAGE', board)

    def test_story_package_resume_reuses_completed_saved_stages(self):
        premise = 'A secret arrives at the wrong door.'
        app.core.create_story_plan('test', premise, 60)
        screenplay = 'INT. KITCHEN - NIGHT\n\nMARA\nI kept the letter.'
        app.save_script('test', screenplay)
        app.save_cast('test', 'Mara', 'Adult woman in a green sweater.', 'Low restrained voice.', None)
        app.save_visual_bible('test', 'Grounded drama', 'Warm amber', 'Patient medium shots', 'Keep the letter sealed.')
        app.draft_script_queue('test', 'Scaffold · 3 shots per beat')
        _, run_id = app.core.begin_batch_run(
            'test',
            ['story', 'screenplay', 'cast', 'look', 'shots'],
            'Build episode plan',
            kind='story_package',
            settings={'premise': premise, 'target_minutes': 60.0, 'coverage': 'Scaffold · 3 shots per beat'},
        )
        app.core.update_batch_run(
            'test', run_id, status='failed',
            completed_shots=['story', 'screenplay', 'cast', 'look', 'shots'],
            failed_shots=['story_package'], error='The app closed before the final checkpoint.', finished=True,
        )

        with patch.object(app, 'draft_story_plan_with_ai') as story, \
                patch.object(app, 'expand_screenplay_from_plan_with_ai') as expand, \
                patch.object(app, 'extract_cast_with_ai') as cast, \
                patch.object(app, 'draft_visual_bible_with_ai') as look:
            status, _, restored_screenplay, _, queue, _ = app.build_episode_blueprint_with_ai(
                'test', premise, 60, 'http://127.0.0.1:1234', 'local-drama-7b'
            )
        story.assert_not_called()
        expand.assert_not_called()
        cast.assert_not_called()
        look.assert_not_called()
        self.assertIn('Story package ready', status)
        self.assertEqual(restored_screenplay, screenplay)
        self.assertTrue(queue)
        _, episode = app.load('test')
        latest = episode['batch_runs'][-1]
        self.assertEqual(latest['status'], 'completed')
        self.assertEqual(latest['settings']['resumed_from_run'], run_id)

    def test_local_ai_extracts_cast_and_preserves_manual_entries(self):
        app.save_cast('test', 'Mara', 'Manual green sweater and silver ring.', 'Manual quiet voice.', None, voice_id='voice-mara')
        app.save_script(
            'test',
            'INT. KITCHEN - NIGHT\n\nMARA\nI kept the letter.\n\n'
            'EXT. STOOP - LATER\n\nELI\nYou should have told me.\n',
        )
        payload = {
            'characters': [
                {
                    'name': 'Mara',
                    'appearance': 'Adult woman with dark wavy hair, a green knit sweater, and a silver ring.',
                    'voice_direction': 'Low, restrained American voice with clipped pauses.',
                    'voice_id': 'voice-mara-ai',
                },
                {
                    'name': 'Eli',
                    'appearance': 'Adult man in his thirties with close-cropped hair and a weathered navy jacket.',
                    'voice_direction': 'Warm baritone, careful rhythm, carrying quiet disappointment.',
                    'voice_id': 'voice-eli',
                },
            ]
        }

        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self):
                return json.dumps({'choices': [{'message': {'content': json.dumps(payload)}}]}).encode('utf-8')

        with patch.object(app.urllib.request, 'urlopen', return_value=Response()) as request:
            status, rows = app.extract_cast_with_ai('test', 'http://127.0.0.1:1234', 'local-drama-7b')
        self.assertIn('created 1 character(s)', status)
        self.assertIn('preserved 1 existing', status)
        self.assertEqual(request.call_count, 1)
        self.assertEqual(rows[0][1], 'Existing · preserved')
        self.assertEqual(rows[1][1], 'Created · review')
        _, episode = app.load('test')
        self.assertEqual(episode['characters']['mara']['description'], 'Manual green sweater and silver ring.')
        self.assertEqual(episode['characters']['mara']['voice_id'], 'voice-mara')
        self.assertEqual(episode['characters']['eli']['voice_id'], 'voice-eli')
        self.assertEqual(episode['characters']['eli']['source'], 'ai_screenplay_extraction')
        record = episode['script']['cast_ai_extraction']
        self.assertEqual(record['created_character_ids'], ['eli'])
        self.assertEqual(record['existing_character_ids'], ['mara'])
        state_rows, state = app.cast_ai_state('test')
        self.assertEqual(state_rows, rows)
        self.assertIn('Review appearance and voice direction', state)

    def test_render_settings_save_and_reload(self):
        self.assertEqual(app.load_workflow('test'), ('768x448', 5, 8))
        status = app.save_workflow('test', '512x288', 4, 6)
        self.assertIn('512x288, profile 4, 6 steps', status)
        self.assertEqual(app.load_workflow('test'), ('512x288', 4, 6))
        with self.assertRaisesRegex(ValueError, 'supported landscape'):
            app.save_workflow('test', '1920x1080', 5, 8)

    def test_dashboard_reports_episode_readiness_and_next_step(self):
        reference = self.root / 'mara.png'
        Image.new('RGB', (96, 96), '#d97706').save(reference)
        app.save_cast('test', 'Mara', 'Green sweater', 'Quiet voice', str(reference), voice_id='voice-mara')
        app.core.save_screenplay('test', 'INT. KITCHEN - NIGHT\n\nMARA\nI kept the letter.')
        app.core.add_shot(self.project, 'first', 'Kitchen', 'dialogue', 'Mara waits.', dialogue='I kept it.', character_ids=['mara'], speaker_id='mara')
        app.core.add_shot(self.project, 'second', 'Hallway', 'reaction', 'Mara turns.', character_ids=['mara'])
        path, ep = app.load('test')
        ep['shots'][0].update(status='rendered', output_path='rendered/first.mp4', review_rating='Keep')
        app.core.save_episode(path, ep)
        markdown, rows, next_step = app.dashboard('test')
        self.assertIn('1/2 rendered', markdown)
        self.assertIn('1 Keep', markdown)
        self.assertTrue(any(row[0] == 'Characters' and '1 reference image' in row[2] for row in rows))
        self.assertTrue(any(row[0] == 'Episode export' and row[1] == 'Waiting on cut' for row in rows))
        self.assertIn('render 1 included shot', next_step)

    def test_dashboard_empty_episode_has_actionable_message(self):
        markdown, rows, next_step = app.dashboard('test')
        self.assertIn('Production dashboard', markdown)
        self.assertEqual(len(rows), 5)
        self.assertIn('add a screenplay', next_step.lower())

    def test_dashboard_resolves_transient_empty_selection_to_startup_episode(self):
        markdown, _, _ = app.dashboard(None)
        self.assertIn('Production dashboard · Test', markdown)

    def test_home_view_has_one_creative_next_action_without_provider_details(self):
        summary, action, stages = app.home_view('test')
        self.assertEqual(action, 'Build episode plan')
        self.assertEqual(app.next_home_workspace('test'), 'create')
        self.assertIn('Next: Build episode plan', summary)
        self.assertIn('Story', stages)
        self.assertIn('Cast &amp; style', stages)
        self.assertNotIn('LM Studio', summary + stages)
        self.assertNotIn('ComfyUI', summary + stages)

    def test_home_view_routes_ready_story_to_cast_and_style(self):
        reference = self.root / 'mara.png'
        Image.new('RGB', (96, 96), '#d97706').save(reference)
        app.core.save_screenplay('test', 'INT. KITCHEN - NIGHT\n\nMARA\nI kept the letter.')
        app.core.add_shot(self.project, 'first', 'Kitchen', 'dialogue', 'Mara waits.', dialogue='I kept it.')
        # Cast entries are drafted (name/description) as part of the story package,
        # before approval -- mirroring what extract_cast_with_ai produces.
        app.save_cast('test', 'Mara', 'Green sweater', '', '')
        _, action, _ = app.home_view('test')
        self.assertEqual(action, 'Review story package')
        self.assertEqual(app.next_home_workspace('test'), 'create')
        app.approve_story_package('test')
        _, action, _ = app.home_view('test')
        self.assertEqual(action, 'Finish cast and style')
        self.assertEqual(app.next_home_workspace('test'), 'characters')
        # Adding the reference image and voice is Cast & Style work (gate 2) and
        # must not re-invalidate the already-approved story package (gate 1).
        app.save_cast('test', 'Mara', 'Green sweater', 'Quiet voice', str(reference), selected='mara', voice_id='voice-mara')
        app.save_visual_bible('test', 'Grounded drama', 'Warm amber', 'Patient medium shots', 'Keep the green sweater.')
        _, action, _ = app.home_view('test')
        self.assertEqual(action, 'Approve cast and style')
        self.assertEqual(app.next_home_workspace('test'), 'characters')
        card, approval_status = app.approve_cast_style('test')
        self.assertIn('APPROVED', card)
        self.assertIn('Next: generate the episode', approval_status)
        _, action, _ = app.home_view('test')
        self.assertEqual(action, 'Generate episode')
        self.assertEqual(app.next_home_workspace('test'), 'create')
        app.save_cast('test', 'Mara', 'New wardrobe', 'Quiet voice', str(reference), selected='mara', voice_id='voice-mara')
        self.assertIn('REVIEW CHANGES', app.cast_style_card_html('test'))
        self.assertEqual(app._episode_stage_snapshot('test')['action'], 'Approve cast and style')

    def test_home_does_not_mark_existing_export_ready_until_cut_is_approved(self):
        app.core.add_shot(self.project, 'keep', 'Kitchen', 'reaction', 'She waits.')
        path, episode = app.load('test')
        source = path / 'rendered' / 'keep.mp4'
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(b'video')
        episode['shots'][0].update(status='rendered', output_path='rendered/keep.mp4', review_rating='Keep')
        final = path / 'exports' / 'keep-final.mp4'
        final.parent.mkdir(parents=True, exist_ok=True)
        final.write_bytes(b'final')
        episode['exports'] = {'final_video': 'exports/keep-final.mp4'}
        app.core.save_episode(path, episode)

        snapshot = app._episode_stage_snapshot('test')
        export_stage = snapshot['stages'][-1]
        self.assertFalse(export_stage[1])
        self.assertEqual(export_stage[2], 'Waiting for approved cut')

        app.approve_cut('test')
        snapshot = app._episode_stage_snapshot('test')
        self.assertTrue(snapshot['stages'][-1][1])

    def test_guided_episode_generation_requires_approvals_and_uses_saved_defaults(self):
        with patch.object(app, '_guided_generation_readiness', return_value=(False, 'Approve cast & style first.', False)):
            with self.assertRaisesRegex(ValueError, 'Approve cast & style'):
                list(app.guided_generate_episode('test'))

        with patch.object(app, '_guided_generation_readiness', return_value=(True, 'Ready.', False)), \
                patch.object(app, 'load_export_settings', return_value=('YouTube landscape · 1080p', app.core.EXPORT_SUBTITLE_MODES[0])), \
                patch.object(app, 'load_comfyui_settings', return_value=('http://127.0.0.1:8188', 'sd_xl_base_1.0.safetensors', 'SDXL baseline')), \
                patch.object(app, 'production_pipeline_live', return_value=iter([('done', None, None)])) as pipeline:
            events = list(app.guided_generate_episode('test'))
        self.assertEqual(events, [('done', None, None)])
        pipeline.assert_called_once_with(
            'test',
            scope='Included cut only',
            generate_dialogue=True,
            export_profile='YouTube landscape · 1080p',
            subtitle_mode=app.core.EXPORT_SUBTITLE_MODES[0],
            scene_filter=app.ALL_SCENES,
            generate_storyboards=False,
            storyboard_scope='Missing storyboard stills',
            storyboard_endpoint='http://127.0.0.1:8188',
            storyboard_checkpoint='sd_xl_base_1.0.safetensors',
            storyboard_identity_mode='SDXL baseline',
            generate_visual_review=False,
            visual_review_scope='Missing AI reviews',
            visual_review_endpoint='http://127.0.0.1:1234',
            visual_review_model='',
            visual_review_focus='Continuity and performance',
        )

    def test_guided_generation_state_only_reveals_the_action_when_ready(self):
        with patch.object(app, '_guided_generation_readiness', return_value=(False, 'Approve the story first.', False)):
            button, status = app.guided_generation_state('test')
        self.assertFalse(button.visible)
        self.assertFalse(status.visible)

        with patch.object(app, '_guided_generation_readiness', return_value=(True, 'Ready to generate.', False)):
            button, status = app.guided_generation_state('test')
        self.assertTrue(button.visible)
        self.assertTrue(button.interactive)
        self.assertTrue(status.visible)
        self.assertEqual(status.value, 'Ready to generate.')

    def test_story_approval_action_only_appears_for_a_ready_package(self):
        button = app.story_package_approval_state('test')
        self.assertFalse(button.visible)
        self.assertFalse(button.interactive)

        app.core.save_screenplay('test', 'INT. KITCHEN - NIGHT\n\nMARA\nI kept the letter.')
        app.core.add_shot(self.project, 'first', 'Kitchen', 'dialogue', 'Mara waits.', dialogue='I kept it.')
        button = app.story_package_approval_state('test')
        self.assertTrue(button.visible)
        self.assertTrue(button.interactive)

        app.approve_story_package('test')
        button = app.story_package_approval_state('test')
        self.assertFalse(button.visible)
        self.assertFalse(button.interactive)

    def test_cast_style_approval_action_only_appears_when_cast_is_ready(self):
        button = app.cast_style_approval_state('test')
        self.assertFalse(button.visible)
        self.assertFalse(button.interactive)

        reference = self.root / 'mara.png'
        Image.new('RGB', (96, 96), '#d97706').save(reference)
        app.save_cast('test', 'Mara', 'Green sweater', 'Quiet voice', str(reference), voice_id='voice-mara')
        app.save_visual_bible('test', 'Grounded drama', 'Warm amber', 'Patient medium shots', 'Keep the green sweater.')
        button = app.cast_style_approval_state('test')
        self.assertTrue(button.visible)
        self.assertTrue(button.interactive)

        app.approve_cast_style('test')
        button = app.cast_style_approval_state('test')
        self.assertFalse(button.visible)
        self.assertFalse(button.interactive)

    def test_guided_generation_options_follow_the_approval_gate(self):
        with patch.object(app, '_guided_generation_readiness', return_value=(False, 'Approve the story first.', False)):
            storyboard, review = app.guided_generation_options_state('test')
        self.assertFalse(storyboard.visible)
        self.assertFalse(review.visible)

        with patch.object(app, '_guided_generation_readiness', return_value=(True, 'Ready.', False)):
            storyboard, review = app.guided_generation_options_state('test')
        self.assertTrue(storyboard.visible)
        self.assertTrue(review.visible)
        self.assertFalse(storyboard.value)
        self.assertFalse(review.value)

    def test_guided_episode_generation_can_enable_local_storyboard_and_review_stages(self):
        with patch.object(app, '_guided_generation_readiness', return_value=(True, 'Ready.', False)), \
                patch.object(app, 'load_export_settings', return_value=('YouTube landscape · 1080p', app.core.EXPORT_SUBTITLE_MODES[0])), \
                patch.object(app, 'load_comfyui_settings', return_value=('http://127.0.0.1:8188', 'sdxl.safetensors', 'SDXL baseline')), \
                patch.object(app, 'load_ai_settings', return_value=('http://127.0.0.1:1234', 'review-qwen3.8-27b')), \
                patch.object(app, 'production_pipeline_live', return_value=iter([('done', None, None)])) as pipeline:
            list(app.guided_generate_episode('test', True, True))
        call = pipeline.call_args.kwargs
        self.assertTrue(call['generate_storyboards'])
        self.assertTrue(call['generate_visual_review'])
        self.assertEqual(call['visual_review_model'], 'review-qwen3.8-27b')

    def test_story_package_preview_keeps_the_guided_path_readable(self):
        app.core.save_screenplay('test', 'INT. KITCHEN - NIGHT\n\nMARA\nI kept the letter.')
        app.core.add_shot(self.project, 'first', 'Kitchen', 'dialogue', 'Mara waits.', dialogue='I kept it.')
        preview = app.story_package_preview_html('test')
        self.assertIn('REVIEW BEFORE APPROVAL', preview)
        self.assertIn('CAST SUGGESTIONS', preview)
        self.assertIn('SHOT PLAN', preview)
        self.assertIn('Mara', preview)
        self.assertNotIn('LM Studio', preview)

    def test_advanced_create_tools_are_hidden_until_explicitly_opened(self):
        self.assertIn('advanced-create-panel', app.advanced_create_tools_style(False))
        self.assertIn('display:none', app.advanced_create_tools_style(False))
        self.assertEqual(app.advanced_create_tools_style(True), '')

    def test_workspace_visibility_helpers_are_backed_by_ui_module(self):
        from ui import visibility

        self.assertIs(app.advanced_create_focus_style, visibility.advanced_create_focus_style)
        self.assertIs(app.advanced_review_tools_visibility_all, visibility.advanced_review_tools_visibility_all)
        self.assertEqual(tuple(app.ADVANCED_CREATE_FOCUSES), tuple(visibility.ADVANCED_CREATE_FOCUSES))

    def test_advanced_create_focus_reveals_one_stage_at_a_time(self):
        hidden = app.advanced_create_focus_style(False, 'None')
        self.assertIn('advanced-create-story', hidden)
        self.assertIn('advanced-create-production', hidden)
        story = app.advanced_create_focus_style(False, 'Story & screenplay')
        self.assertNotIn('.advanced-create-story{display:none!important}', story)
        self.assertIn('.advanced-create-coverage', story)
        self.assertEqual(app.advanced_create_focus_style(True, 'None'), '')

    def test_advanced_create_visibility_keeps_inspector_closed_by_default(self):
        style, panel = app.advanced_create_tools_visibility(False, 'None')
        self.assertIn('advanced-create-story', style)
        self.assertFalse(panel.visible)
        style, panel = app.advanced_create_tools_visibility(False, 'Story & screenplay')
        self.assertTrue(panel.visible)
        self.assertIn('advanced-create-coverage', style)
        style, panel = app.advanced_create_tools_visibility(True, 'None')
        self.assertEqual(style, '')
        self.assertTrue(panel.visible)

    def test_advanced_character_tools_are_hidden_until_explicitly_opened(self):
        self.assertIn('advanced-character-panel', app.advanced_character_tools_style(False))
        self.assertIn('display:none', app.advanced_character_tools_style(False))
        self.assertEqual(app.advanced_character_tools_style(True), '')
        style, panel = app.advanced_character_tools_visibility(False)
        self.assertIn('advanced-character-panel', style)
        self.assertFalse(panel.visible)
        style, panel = app.advanced_character_tools_visibility(True)
        self.assertEqual(style, '')
        self.assertTrue(panel.visible)

    def test_advanced_review_tools_are_hidden_until_explicitly_opened(self):
        self.assertIn('advanced-review-panel', app.advanced_review_tools_style(False))
        self.assertIn('display:none', app.advanced_review_tools_style(False))
        self.assertEqual(app.advanced_review_tools_style(True), '')
        style, shot_panel, labs_panel = app.advanced_review_tools_visibility_all(False)
        self.assertIn('advanced-review-panel', style)
        self.assertFalse(shot_panel.visible)
        self.assertFalse(labs_panel.visible)
        style, shot_panel, labs_panel = app.advanced_review_tools_visibility_all(True)
        self.assertEqual(style, '')
        self.assertTrue(shot_panel.visible)
        self.assertTrue(labs_panel.visible)

    def test_review_issue_queue_surfaces_only_unresolved_included_shots(self):
        app.core.add_shot(self.project, 'keep', 'Kitchen', 'dialogue', 'She waits.', dialogue='Stay.')
        app.core.add_shot(self.project, 'pending', 'Hallway', 'reaction', 'He turns.')
        path, episode = app.load('test')
        output = path / 'rendered' / 'keep.mp4'
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b'video')
        (path / 'rendered' / 'pending.mp4').write_bytes(b'video')
        episode['shots'][0].update(status='rendered', output_path='rendered/keep.mp4', review_rating='Keep')
        episode['shots'][1].update(status='rendered', output_path='rendered/pending.mp4', review_rating='Unrated')
        episode['shots'][1]['visual_review'] = {
            'review': {'score': 'usable', 'issues': [{'severity': 'high', 'issue': 'Face changed', 'fix': 'Regenerate with the saved reference.'}]}
        }
        app.core.save_episode(path, episode)
        issues = app._cut_issue_records('test')
        self.assertTrue(any(item['shot_id'] == 'pending' and item['issue'] == 'This take has no review decision.' for item in issues))
        self.assertTrue(any(item['shot_id'] == 'pending' and item['issue'] == 'Face changed' for item in issues))
        self.assertFalse(any(item['shot_id'] == 'keep' for item in issues))
        queue = app.review_issue_queue_html('test')
        self.assertIn('2 open issue(s)', queue)
        self.assertIn('Face changed', queue)
        self.assertNotIn('keep', queue)

    def test_review_issue_actions_can_accept_or_prepare_a_shot(self):
        app.core.add_shot(self.project, 'flagged', 'Kitchen', 'reaction', 'She looks up.')
        path, episode = app.load('test')
        output = path / 'rendered' / 'flagged.mp4'
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b'video')
        episode['shots'][0].update(status='rendered', output_path='rendered/flagged.mp4', review_rating='Keep')
        episode['shots'][0]['visual_review'] = {
            'output_path': 'rendered/flagged.mp4',
            'review': {'score': 'usable', 'issues': [{'severity': 'medium', 'issue': 'Continuity mismatch', 'fix': 'Check the previous shot.'}]},
        }
        app.core.save_episode(path, episode)
        issue = app._cut_issue_records('test')[0]
        message, selected, _, column = app.resolve_review_issue('test', issue['issue_id'], 'Accept AI issue')
        self.assertEqual(selected, 'flagged')
        self.assertIn('Accepted the AI flag', message)
        self.assertEqual(app._cut_issue_records('test'), [])

        app.core.save_episode(path, app.load('test')[1])
        # A second visual flag can be sent to the regeneration path without
        # deleting the prior media; the renderer will preserve it in take history.
        path, episode = app.load('test')
        episode['shots'][0]['visual_review'] = {
            'output_path': 'rendered/flagged.mp4',
            'review': {'score': 'usable', 'issues': [{'severity': 'medium', 'issue': 'New continuity mismatch', 'fix': 'Regenerate.'}]},
        }
        app.core.save_episode(path, episode)
        issue = app._cut_issue_records('test')[0]
        message, selected, _, _ = app.resolve_review_issue('test', issue['issue_id'], 'Prepare regeneration')
        self.assertEqual(selected, 'flagged')
        self.assertIn('ready to regenerate', message)
        shot = app.load('test')[1]['shots'][0]
        self.assertEqual(shot['status'], 'ready')
        self.assertEqual(shot['output_path'], 'rendered/flagged.mp4')

    def test_cut_approval_persists_and_reopens_when_cut_changes(self):
        button = app.cut_approval_state('test')
        self.assertFalse(button.visible)
        self.assertFalse(button.interactive)

        app.core.add_shot(self.project, 'keep', 'Kitchen', 'reaction', 'She waits.')
        path, episode = app.load('test')
        output = path / 'rendered' / 'keep.mp4'
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b'video')
        episode['shots'][0].update(status='rendered', output_path='rendered/keep.mp4', review_rating='Keep')
        app.core.save_episode(path, episode)
        button = app.cut_approval_state('test')
        self.assertTrue(button.visible)
        self.assertTrue(button.interactive)
        queue, status = app.approve_cut('test')
        self.assertIn('CUT APPROVED', queue)
        self.assertIn('open Export', status)
        self.assertTrue(app._cut_approval(app.load('test')[1])[1])
        button = app.cut_approval_state('test')
        self.assertFalse(button.visible)
        self.assertFalse(button.interactive)
        app.save_take_review('test', 'keep', 'current', 'Keep', 'Stable take.')
        self.assertFalse(app._cut_approval(app.load('test')[1])[1])
        button = app.cut_approval_state('test')
        self.assertTrue(button.visible)
        self.assertTrue(button.interactive)
        self.assertIn('approve the cut again', app.review_issue_queue_html('test').lower())

    def test_advanced_export_tools_are_hidden_until_explicitly_opened(self):
        self.assertIn('advanced-export-panel', app.advanced_export_tools_style(False))
        self.assertIn('display:none', app.advanced_export_tools_style(False))
        self.assertEqual(app.advanced_export_tools_style(True), '')
        style, panel = app.advanced_export_tools_visibility(False)
        self.assertIn('advanced-export-panel', style)
        self.assertFalse(panel.visible)
        style, panel = app.advanced_export_tools_visibility(True)
        self.assertEqual(style, '')
        self.assertTrue(panel.visible)

    def test_shared_job_bar_keeps_technical_model_details_out_of_default_shell(self):
        bar = app.shared_job_bar_html('test')
        self.assertIn('AI production is idle', bar)
        self.assertIn('Your episode is saved', bar)
        self.assertNotIn('LM Studio', bar)
        self.assertNotIn('LTX', bar)

    def test_shared_job_controls_stay_hidden_until_work_needs_attention(self):
        idle = app.shared_job_controls_state('test')
        self.assertFalse(idle[0].visible)

        path, episode = app.load('test')
        episode['batch_runs'] = [{
            'id': 'production-live',
            'kind': 'production_pipeline',
            'status': 'running',
            'stage': 'video_render',
            'shot_ids': ['shot-1'],
            'completed_shots': [],
            'settings': {'scope': 'Included cut only'},
        }]
        app.core.save_episode(path, episode)
        active = app.shared_job_controls_state('test')
        self.assertTrue(active[0].visible)
        self.assertTrue(active[1].visible)
        self.assertFalse(active[2].visible)
        self.assertTrue(active[3].visible)
        self.assertFalse(active[4].visible)

        episode['batch_runs'][0]['status'] = 'interrupted'
        app.core.save_episode(path, episode)
        recovery = app.shared_job_controls_state('test')
        self.assertTrue(recovery[0].visible)
        self.assertTrue(recovery[4].visible)
        self.assertEqual(recovery[4].value, 'Resume production')

    def test_shared_job_bar_reports_parent_stage_and_child_item_progress(self):
        path, episode = app.load('test')
        episode['batch_runs'] = [
            {
                'id': 'production-parent',
                'kind': 'production_pipeline',
                'status': 'running',
                'stage': 'video_render',
                'shot_ids': ['shot-1', 'shot-2', 'shot-3'],
                'completed_shots': [],
                'settings': {'generate_storyboards': False},
                'stage_results': {
                    'dialogue_audio': {'status': 'completed', 'message': 'Dialogue ready.'},
                    'video_render': {'status': 'running', 'message': 'Rendering shots.'},
                },
            },
            {
                'id': 'video-child',
                'kind': 'video_render',
                'status': 'running',
                'stage': 'video_render',
                'shot_ids': ['shot-1', 'shot-2', 'shot-3', 'shot-4'],
                'completed_shots': ['shot-1', 'shot-2'],
                'current_shot': 'shot-3',
            },
        ]
        app.core.save_episode(path, episode)
        bar = app.shared_job_bar_html('test')
        self.assertIn('Video Render', bar)
        self.assertIn('1/3 stages', bar)
        self.assertIn('2/4 items', bar)
        self.assertIn('shot-3', bar)
        self.assertIn('width:', bar)

    def test_shared_job_bar_labels_saved_pipeline_recovery(self):
        path, episode = app.load('test')
        episode['batch_runs'] = [{
            'id': 'production-failed',
            'kind': 'production_pipeline',
            'status': 'interrupted',
            'error': 'The app closed during video rendering.',
            'settings': {'scope': 'Included cut only'},
        }]
        app.core.save_episode(path, episode)
        bar = app.shared_job_bar_html('test')
        self.assertIn('Resume available', bar)
        self.assertIn('closed during video rendering', bar)

    def test_workflow_map_persists_stage_evidence_and_next_actions(self):
        image_path, rows, status = app.workflow_map('test')
        self.assertTrue(Path(image_path).is_file())
        self.assertEqual(len(rows), 8)
        self.assertIn('Workflow map refreshed', status)
        stages = {row[0]: row for row in rows}
        self.assertEqual(stages['Plan'][1], 'Needs work')
        self.assertIn('screenplay', stages['Plan'][3].lower())
        self.assertIn('reference', stages['Cast'][3].lower())
        app.core.save_screenplay('test', 'INT. KITCHEN - NIGHT\n\nMARA\nI kept the letter.')
        app.core.add_shot(self.project, 'first', 'Kitchen', 'dialogue', 'Mara waits.', dialogue='I kept it.')
        image_path, rows, _ = app.workflow_map('test')
        stages = {row[0]: row for row in rows}
        self.assertEqual(stages['Plan'][1], 'Ready')
        self.assertEqual(stages['Render'][1], 'Needs work')
        self.assertTrue(Path(image_path).is_file())

    def test_workflow_canvas_uses_saved_stage_rows(self):
        canvas = app.workflow_canvas_html('test')
        self.assertIn('<svg', canvas)
        self.assertIn('Production graph', canvas)
        self.assertIn('Plan', canvas)
        self.assertIn('Render', canvas)
        self.assertIn('saved episode records', canvas)

    def test_shot_strip_renders_active_shot_cards_and_review_metadata(self):
        app.save_shot('test', None, None, 'She sets down the letter.', 'I kept it.', app.FRAMING[0], app.MOVEMENT[0], app.LIGHTING[0], 'Kitchen & hall', 5, 22, None)
        path, episode = app.load('test')
        episode['shots'][0]['status'] = 'rendered'
        episode['shots'][0]['review_rating'] = 'Keep'
        app.core.save_episode(path, episode)
        strip = app.shot_strip_html('test', episode['shots'][0]['id'])
        self.assertIn('Visual shot strip', strip)
        self.assertIn('shot_', strip)
        self.assertIn('Kitchen &amp; hall', strip)
        self.assertIn('Keep', strip)
        self.assertIn('I kept it.', strip)

    def test_orchestration_handoff_plan_lists_stage_providers(self):
        provider_rows = []
        for model in app.ORCHESTRATOR.models(enabled_only=True):
            provider_rows.append({
                'model_id': model['id'],
                'label': model.get('label', model['id']),
                'role': model.get('role', ''),
                'runtime': model.get('runtime', ''),
                'ready': True,
                'state': 'ready',
                'detail': 'test provider',
            })
        with patch.object(app.ORCHESTRATOR, 'provider_health', return_value={
            'providers': provider_rows,
            'assembly': {'ready': True, 'state': 'ready', 'detail': 'test ffmpeg'},
        }):
            rows, status = app.orchestration_handoff_rows('test')
        self.assertEqual(len(rows), 8)
        self.assertIn('8/8', status)
        stages = {row[0]: row for row in rows}
        self.assertIn('LTX-2.5', stages['Render'][1])
        self.assertIn('Qwen3.8-27B', stages['Review'][1])
        self.assertEqual(stages['Export'][3], 'Ready')

    def test_episode_library_lists_series_status_and_template_source(self):
        rows, status = app.episode_library('test')
        self.assertEqual(rows[0][0], 'S01E01')
        self.assertEqual(rows[0][2], 'Active')
        self.assertEqual(rows[0][6], 'Original')
        self.assertIn('1 episode', status)
        selector, _ = app.create('Second', '', 2, 3, 30)
        rows, status = app.episode_library(selector.value)
        self.assertEqual([row[0] for row in rows], ['S01E01', 'S02E03'])
        self.assertIn('2 episode', status)

    def test_runtime_diagnostics_reports_local_renderer_checks(self):
        rows, status = app.runtime_diagnostics()
        labels = {row[0] for row in rows}
        self.assertTrue({'LTX runtime folder', 'Python environment', 'Wan2GP entrypoint', 'Drama config', 'FFmpeg', 'FFprobe', 'GPU probe'} <= labels)
        self.assertEqual(len(rows), 9)
        self.assertRegex(status, r'Runtime (ready|needs setup)')

    def test_runtime_diagnostics_blocks_critically_low_system_memory(self):
        with patch.object(app, '_system_memory', return_value=(31548, 32060, 512)):
            rows, status = app.runtime_diagnostics()
        memory = next(row for row in rows if row[0] == 'System memory')
        self.assertEqual(memory[1], 'Needs setup')
        self.assertIn('512', memory[2])
        self.assertIn('needs setup', status.lower())

    def test_sample_episode_action_resolves_bundled_story(self):
        with patch.object(app, 'choices', return_value=[('The Letter', 'letter'), ('The Voicemail', 'sample')]):
            self.assertEqual(app.sample_episode_key(), 'sample')
            project, status, tabs, video = app.open_sample_episode()
        self.assertEqual(project.value, 'sample')
        self.assertIn('The Voicemail', status.value)
        self.assertEqual(tabs.selected, 'home')
        self.assertTrue(video.visible)

    def test_shot_preflight_blocks_unassigned_dialogue_and_passes_ambient_shot(self):
        app.core.add_shot(self.project, 'ambient', 'Kitchen', 'reaction', 'Mara waits.')
        rows, status = app.shot_preflight('test', 'ambient')
        self.assertIn('preflight passed', status.lower())
        self.assertTrue(all(row[1] == 'Pass' for row in rows))
        app.core.add_shot(self.project, 'spoken', 'Kitchen', 'dialogue', 'Mara speaks.', dialogue='I knew.', character_ids=['mara'])
        rows, status = app.shot_preflight('test', 'spoken')
        self.assertIn('Dialogue speaker', status)
        self.assertTrue(any(row[0] == 'Dialogue speaker' and row[1] == 'Block' for row in rows))

    def test_queue_preflight_checks_unfinished_shots_in_cut_order(self):
        reference = self.root / 'mara.png'
        Image.new('RGB', (96, 96), '#d97706').save(reference)
        app.save_cast('test', 'Mara', 'Green sweater', 'Soft voice', str(reference), voice_id='voice-mara')
        app.core.add_shot(self.project, 'ambient', 'Kitchen', 'reaction', 'Mara waits.')
        app.core.add_shot(self.project, 'spoken', 'Kitchen', 'dialogue', 'Mara speaks.', dialogue='I knew.', character_ids=['mara'])
        ready_runtime = [
            ['LTX runtime folder', 'Ready', 'runtime'], ['Python environment', 'Ready', 'python'],
            ['Wan2GP entrypoint', 'Ready', 'wgp'], ['Drama config', 'Ready', 'config'],
            ['FFmpeg', 'Ready', 'ffmpeg'], ['FFprobe', 'Ready', 'ffprobe'], ['GPU probe', 'Ready', 'gpu'],
        ]
        with patch.object(app, 'runtime_diagnostics', return_value=(ready_runtime, 'Runtime ready · 7/7 checks passed.')):
            rows, status = app.queue_preflight('test')
        self.assertEqual([row[0] for row in rows], ['01 · ambient', '02 · spoken'])
        self.assertEqual(rows[0][2], 'Ready')
        self.assertEqual(rows[1][2], 'Blocked')
        self.assertIn('Dialogue speaker', rows[1][3])
        self.assertIn('1/2 shot(s) need attention', status)

    def test_batch_scope_can_limit_preflight_and_render_to_errors(self):
        app.core.add_shot(self.project, 'draft', 'Kitchen', 'reaction', 'Wait.')
        app.core.add_shot(self.project, 'failed', 'Hallway', 'reaction', 'Retry.')
        path, episode = app.load('test')
        episode['shots'][1]['status'] = 'error'
        app.core.save_episode(path, episode)
        ready_runtime = [
            ['LTX runtime folder', 'Ready', 'runtime'], ['Python environment', 'Ready', 'python'],
            ['Wan2GP entrypoint', 'Ready', 'wgp'], ['Drama config', 'Ready', 'config'],
            ['FFmpeg', 'Ready', 'ffmpeg'], ['FFprobe', 'Ready', 'ffprobe'], ['GPU probe', 'Ready', 'gpu'],
        ]
        with patch.object(app, 'runtime_diagnostics', return_value=(ready_runtime, 'Runtime ready · 7/7 checks passed.')):
            rows, status = app.queue_preflight('test', 'Errors only')
        self.assertEqual([row[0] for row in rows], ['02 · failed'])
        self.assertIn('errors only', status)
        calls = []

        def renderer(value, key):
            calls.append(key)
            return (f'rendered/{key}.mp4', f'{key} finished')

        with patch.object(app, 'queue_preflight', return_value=([], 'Queue preflight passed')):
            with patch.object(app, 'generate', side_effect=renderer):
                updates = list(app.generate_all_live('test', 'Errors only'))
        self.assertEqual(calls, ['failed'])
        self.assertIn('Batch complete', updates[-1][1])
        run = app.load('test')[1]['batch_runs'][-1]
        self.assertEqual(run['scope'], 'Errors only')

    def test_batch_scene_can_limit_preflight_and_render(self):
        app.core.add_shot(self.project, 'kitchen-one', 'Kitchen', 'reaction', 'Wait.')
        app.core.add_shot(self.project, 'hallway-one', 'Hallway', 'reaction', 'Walk.')
        ready_runtime = [
            ['LTX runtime folder', 'Ready', 'runtime'], ['Python environment', 'Ready', 'python'],
            ['Wan2GP entrypoint', 'Ready', 'wgp'], ['Drama config', 'Ready', 'config'],
            ['FFmpeg', 'Ready', 'ffmpeg'], ['FFprobe', 'Ready', 'ffprobe'], ['GPU probe', 'Ready', 'gpu'],
        ]
        with patch.object(app, 'runtime_diagnostics', return_value=(ready_runtime, 'Runtime ready · 7/7 checks passed.')):
            rows, status = app.queue_preflight('test', 'All unfinished shots', 'Kitchen')
        self.assertEqual([row[0] for row in rows], ['01 · kitchen_one'])
        self.assertIn('kitchen', status.lower())
        calls = []

        def renderer(value, key):
            calls.append(key)
            return (f'rendered/{key}.mp4', f'{key} finished')

        with patch.object(app, 'queue_preflight', return_value=([], 'Queue preflight passed')):
            with patch.object(app, 'generate', side_effect=renderer):
                updates = list(app.generate_all_live('test', 'All unfinished shots', 'Kitchen'))
        self.assertEqual(calls, ['kitchen_one'])
        self.assertIn('Batch complete', updates[-1][1])
        run = app.load('test')[1]['batch_runs'][-1]
        self.assertEqual(run['scope'], 'All unfinished shots · Kitchen')

    def test_batch_render_stops_before_gpu_when_queue_preflight_is_blocked(self):
        app.core.add_shot(self.project, 'first', 'Kitchen', 'reaction', 'Wait.')
        with patch.object(app, 'queue_preflight', return_value=([], 'Queue preflight blocked · 1/1 shot(s) need attention.')):
            with self.assertRaisesRegex(ValueError, 'Queue preflight blocked'):
                list(app.generate_all_live('test'))
        self.assertFalse(app.LOCK.locked())

    def test_inspect_media_records_video_audio_and_file_facts(self):
        media = self.root / 'rendered' / 'shot.mp4'
        media.parent.mkdir(parents=True, exist_ok=True)
        media.write_bytes(b'fake-media')
        probe = self.root / 'ffprobe.exe'
        probe.write_bytes(b'probe')
        payload = json.dumps({'format': {'duration': '5.25'}, 'streams': [
            {'codec_type': 'video', 'codec_name': 'h264', 'width': 768, 'height': 448},
            {'codec_type': 'audio', 'codec_name': 'aac', 'sample_rate': '48000', 'channels': 2},
        ]})
        with patch.object(app.core, 'executable', return_value=probe) as executable:
            with patch.object(app.core.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, payload, '')):
                facts = app.core.inspect_media(media)
        self.assertEqual(facts['duration_seconds'], 5.25)
        self.assertEqual(facts['video']['width'], 768)
        self.assertTrue(facts['has_audio'])
        self.assertEqual(facts['size_bytes'], len(b'fake-media'))
        executable.assert_called_once_with('ffprobe')

    def test_media_summary_surfaces_saved_take_facts(self):
        app.core.add_shot(self.project, 'shot', 'Kitchen', 'dialogue', 'Mara speaks.', dialogue='I knew.')
        path, episode = app.load('test')
        episode['shots'][0].update(status='rendered', output_path='rendered/shot.mp4', render_seconds=42, seed=17, media={
            'duration_seconds': 5.25,
            'size_bytes': 2 * 1024 * 1024,
            'video': {'codec': 'h264', 'width': 768, 'height': 448},
            'audio': {'codec': 'aac', 'sample_rate': '48000', 'channels': 2},
            'has_audio': True,
        })
        app.core.save_episode(path, episode)
        summary = app.media_summary('test', 'shot', 'current')
        self.assertIn('5.25s', summary)
        self.assertIn('768×448', summary)
        self.assertIn('audio', summary)
        self.assertIn('seed 17', summary)

    def test_local_lmstudio_drafts_reviewable_shot_fields(self):
        payload = {'choices': [{'message': {'content': json.dumps({
            'action': 'Mara turns the envelope over beneath the warm kitchen light.',
            'dialogue': 'You knew it was coming.',
            'continuity_notes': 'Keep the green sweater, unopened envelope, and guarded eye line consistent.',
        })}}]}

        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self):
                return json.dumps(payload).encode('utf-8')

        with patch.object(app.urllib.request, 'urlopen', return_value=Response()):
            action, dialogue, notes, status = app.draft_shot_with_ai('test', None, None, 'Kitchen', 'http://127.0.0.1:1234')
        self.assertIn('turns the envelope', action)
        self.assertEqual(dialogue, 'You knew it was coming.')
        self.assertIn('green sweater', notes)
        self.assertIn('Review the fields', status)

    def test_local_lmstudio_drafts_untouched_queue_shots_only(self):
        app.core.add_shot(self.project, 'draft-one', 'Kitchen', 'dialogue', 'Placeholder.', character_ids=[])
        app.core.add_shot(self.project, 'rendered-two', 'Hallway', 'reaction', 'Keep.', character_ids=[])
        path, ep = app.load('test')
        ep['shots'][1].update(status='rendered', output_path='rendered/keep.mp4')
        app.core.save_episode(path, ep)
        response = {
            'choices': [{'message': {'content': json.dumps({
                'action': 'The envelope slides into frame and Mara stops breathing.',
                'dialogue': 'You sent it.',
                'continuity_notes': 'Keep the green sweater, envelope, and guarded eyeline consistent.',
            })}}]
        }

        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self):
                return json.dumps(response).encode('utf-8')

        with patch.object(app.urllib.request, 'urlopen', return_value=Response()) as request:
            status, _, rows, _ = app.draft_queue_with_ai('test', 'http://127.0.0.1:1234')
        self.assertIn('drafted 1 queue shots', status)
        self.assertIn('You sent it.', rows[0][-1])
        self.assertEqual(app.load('test')[1]['shots'][1]['status'], 'rendered')
        request.assert_called_once()

    def test_ai_queue_direction_preflight_and_pass_is_resumable(self):
        app.core.add_shot(self.project, 'direction-one', 'Kitchen', 'dialogue', 'Placeholder one.', character_ids=[])
        app.core.add_shot(self.project, 'direction-two', 'Hallway', 'reaction', 'Placeholder two.', character_ids=[])

        def mark_direction(value, shot_id, endpoint, model=''):
            path, episode = app.load(value)
            shot = next(item for item in episode['shots'] if item['id'] == shot_id)
            shot['ai_draft'] = True
            shot['direction'] = {'action': f'Direction for {shot_id}'}
            app.core.save_episode(path, episode)
            return f'AI direction saved for {shot_id}.', {'id': f'job-{shot_id}'}

        with patch.object(app, '_lmstudio_model_ids', return_value=('http://127.0.0.1:1234', ['writer'])):
            rows, status = app.ai_queue_draft_preflight('test', app.AI_DRAFT_SCOPES[0], 'http://127.0.0.1:1234', 'writer')
            self.assertIn('2/2 draft shot(s) ready', status)
            self.assertEqual([row[2] for row in rows], ['Ready', 'Ready'])
            with patch.object(app, '_draft_single_queue_shot_with_ai', side_effect=mark_direction):
                updates = list(app.generate_all_queue_drafts_live('test', app.AI_DRAFT_SCOPES[0], 'http://127.0.0.1:1234', 'writer'))

            self.assertIn('AI shot-direction pass complete', updates[-1][1])
            self.assertFalse(app.LOCK.locked())
            _, episode = app.load('test')
            self.assertTrue(all(shot.get('ai_draft') for shot in episode['shots']))
            run = episode['batch_runs'][-1]
            self.assertEqual(run['kind'], 'queue_draft')
            self.assertEqual(run['status'], 'completed')
            rows, status = app.ai_queue_draft_preflight('test', app.AI_DRAFT_SCOPES[0], 'http://127.0.0.1:1234', 'writer')
            self.assertIn('all 2 draft shot(s) already have saved AI direction', status)
            self.assertEqual([row[2] for row in rows], ['Existing', 'Existing'])

    def test_render_failure_feedback_releases_write_lock(self):
        with patch.object(app, 'generate', side_effect=RuntimeError('Test rendering failure')):
            updates = list(app.generate_live('test', 'first'))
        self.assertIn('Test rendering failure', updates[-1][1])
        self.assertFalse(app.LOCK.locked())

    def test_take_variant_pass_preserves_each_seeded_take(self):
        app.core.add_shot(self.project, 'variant_shot', 'Kitchen', 'dialogue', 'Placeholder.', character_ids=[], seed=900)

        def fake_generate(value, key):
            path, episode = app.load(value)
            shot = next(item for item in episode['shots'] if item['id'] == key)
            output = f'rendered/{key}-{shot["seed"]}.mp4'
            shot.update(status='rendered', output_path=output, rendered_signature=f'sig-{shot["seed"]}', media={'has_audio': True})
            app.core.save_episode(path, episode)
            return str(path / output), f'Generated seed {shot["seed"]}'

        with patch.object(app, 'generate', side_effect=fake_generate):
            updates = list(app.generate_variants_live('test', 'variant_shot', 3))

        self.assertIn('Take variant pass complete', updates[-1][1])
        self.assertFalse(app.LOCK.locked())
        _, episode = app.load('test')
        shot = episode['shots'][0]
        self.assertEqual(shot['status'], 'rendered')
        self.assertEqual(len(shot['takes']), 2)
        self.assertEqual([take['seed'] for take in shot['takes'] + [shot]], [901, 902, 903])
        run = episode['batch_runs'][-1]
        self.assertEqual(run['kind'], 'shot_variants')
        self.assertEqual(run['status'], 'completed')
        self.assertEqual(len(run['completed_shots']), 3)

    def test_next_queue_render_selects_first_unfinished_shot(self):
        app.core.add_shot(self.project, 'done', 'First', 'establishing', 'Done.')
        app.core.add_shot(self.project, 'next', 'Second', 'dialogue', 'Next.')
        path, ep = app.load('test')
        ep['shots'][0]['status'] = 'rendered'
        ep['shots'][0]['output_path'] = 'rendered/done.mp4'
        app.core.save_episode(path, ep)
        with patch.object(app, 'generate', return_value=('rendered/next.mp4', 'Next finished')) as renderer:
            updates = list(app.generate_next_live('test'))
        renderer.assert_called_once_with('test', 'next')
        self.assertIn('Next finished', updates[-1][1])

    def test_batch_render_follows_cut_order_and_releases_lock(self):
        for key in ('first', 'second', 'third'):
            app.core.add_shot(self.project, key, key, 'reaction', 'Wait.')
        calls = []

        def renderer(value, key):
            calls.append(key)
            return (f'rendered/{key}.mp4', f'{key} finished')

        with patch.object(app, 'generate', side_effect=renderer):
            updates = list(app.generate_all_live('test'))
        self.assertEqual(calls, ['first', 'second', 'third'])
        self.assertIn('Batch complete', updates[-1][1])
        self.assertFalse(app.LOCK.locked())
        runs = app.load('test')[1]['batch_runs']
        self.assertEqual(runs[-1]['status'], 'completed')
        self.assertEqual(runs[-1]['completed_shots'], ['first', 'second', 'third'])

    def test_batch_cancel_stops_after_active_shot_and_leaves_queue_resumable(self):
        for key in ('first', 'second', 'third'):
            app.core.add_shot(self.project, key, key, 'reaction', 'Wait.')
        calls = []

        def renderer(value, key):
            calls.append(key)
            if key == 'first':
                app.BATCH_CANCEL.set()
            return (f'rendered/{key}.mp4', f'{key} finished')

        with patch.object(app, 'generate', side_effect=renderer):
            updates = list(app.generate_all_live('test'))
        self.assertEqual(calls, ['first'])
        self.assertIn('remaining queue is ready to resume', updates[-1][1])
        self.assertFalse(app.LOCK.locked())
        self.assertFalse(app.BATCH_CANCEL.is_set())
        runs = app.load('test')[1]['batch_runs']
        self.assertEqual(runs[-1]['status'], 'stopped')
        self.assertEqual(runs[-1]['completed_shots'], ['first'])
        self.assertTrue(runs[-1]['stop_requested'])

    def test_batch_cancel_button_sets_stop_request(self):
        message = app.request_batch_cancel()
        self.assertIn('active shot will finish', message)
        self.assertTrue(app.BATCH_CANCEL.is_set())

    def test_batch_pause_and_resume_buttons_control_the_shared_pass(self):
        pause_message = app.request_batch_pause()
        self.assertIn('Pause requested', pause_message)
        self.assertTrue(app.BATCH_PAUSE.is_set())
        resume_message = app.request_batch_resume()
        self.assertIn('Resume requested', resume_message)
        self.assertFalse(app.BATCH_PAUSE.is_set())

    def test_batch_pause_waits_at_shot_boundary_then_resumes(self):
        for key in ('first', 'second'):
            app.core.add_shot(self.project, key, key, 'reaction', 'Wait.')
        calls = []

        def renderer(value, key):
            calls.append(key)
            if key == 'first':
                app.request_batch_pause()
            return (f'rendered/{key}.mp4', f'{key} finished')

        with patch.object(app, 'generate', side_effect=renderer):
            stream = app.generate_all_live('test')
            first = next(stream)
            completed = next(stream)
            paused = next(stream)
            self.assertIn('paused', paused[1].lower())
            app.request_batch_resume()
            remaining = list(stream)
        self.assertEqual(calls, ['first', 'second'])
        self.assertIn('Batch complete', remaining[-1][1])
        self.assertFalse(app.BATCH_PAUSE.is_set())

    def test_batch_history_lists_persisted_run_summary(self):
        _, run_id = app.core.begin_batch_run('test', ['first', 'second'])
        app.core.update_batch_run('test', run_id, status='completed', completed_shots=['first', 'second'], finished=True)
        rows, status = app.batch_history('test')
        self.assertIn('1 batch run', status)
        self.assertEqual(rows[0][0], run_id)
        self.assertEqual(rows[0][1], 'Completed')
        self.assertEqual(rows[0][2], '2/2')

    def test_capture_take_frame_adds_provenance_to_cast_reference_board(self):
        app.save_cast('test', 'Mara', 'Green sweater', 'Quiet voice', None, voice_id='voice-mara')
        app.core.add_shot(self.project, 'first', 'Kitchen', 'dialogue', 'She waits.', character_ids=['mara'])
        path, ep = app.load('test')
        output = path / 'rendered' / 'first.mp4'
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b'video')
        ep['shots'][0].update(status='rendered', output_path='rendered/first.mp4')
        app.core.save_episode(path, ep)

        def fake_ffmpeg(args, log_path):
            Image.new('RGB', (96, 54), '#d97706').save(args[-1])
            return subprocess.CompletedProcess(args, 0, '', '')

        with patch.object(app.core, 'ffmpeg_run', side_effect=fake_ffmpeg) as runner:
            status, references = app.capture_take_frame('test', 'first', 'current', ['mara'], 'Last frame')
        self.assertIn('last frame', status)
        self.assertTrue(Path(references[-1]).is_file())
        self.assertEqual(runner.call_args.args[0][1:3], ['-sseof', '-0.15'])
        _, ep = app.load('test')
        character = ep['characters']['mara']
        self.assertEqual(character['reference_image'], references[0])
        self.assertEqual(character['reference_sources'][0]['origin'], 'take_frame')
        self.assertEqual(character['reference_sources'][0]['shot_id'], 'first')
        self.assertEqual(character['reference_sources'][0]['frame'], 'last')

if __name__ == '__main__':
    unittest.main()
