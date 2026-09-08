import json
from collections import namedtuple
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator import Orchestrator, OrchestratorBusy, REGISTRY_PATH, license_metadata_check, recovery_recommendation


DiskUsage = namedtuple('DiskUsage', 'total used free')


class OrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.orchestrator = Orchestrator(self.root, REGISTRY_PATH)
        # Keep orchestration unit tests independent of the developer machine's
        # current free space; the production preflight still enforces the
        # registry's 25 GB reserve.
        self.disk_usage = patch(
            'orchestrator.shutil.disk_usage',
            return_value=DiskUsage(100 * 1024**3, 50 * 1024**3, 50 * 1024**3),
        )
        self.disk_usage.start()

    def tearDown(self):
        self.disk_usage.stop()
        self.temp.cleanup()

    def test_registry_license_gate_and_recovery_recommendations(self):
        model = self.orchestrator.model('video-ltx2.5-distilled-nvfp4')
        ok, detail = license_metadata_check(model)
        self.assertTrue(ok)
        self.assertIn('License recorded', detail)
        self.assertIn('512×288', recovery_recommendation('CUDA out of memory'))
        self.assertIn('Retry selected job', recovery_recommendation('renderer crashed'))

    def test_registry_contains_planned_local_roles(self):
        ids = {item['id'] for item in self.orchestrator.models()}
        self.assertTrue({
            'writer-qwen3.8-9b-uncensored',
            'image-sdxl-1.0',
            'image-flux2-klein-4b-fp8',
            'identity-photomaker-v2',
            'identity-ip-adapter',
            'video-ltx2.5-distilled-nvfp4',
            'voice-qwen3-tts-0.6b-base',
            'voice-qwen3-tts-1.7b-voicedesign',
            'speech-whisper-large-v3-turbo',
            'review-qwen3.5-9b',
            'sound-moss-soundeffect-v2',
        }.issubset(ids))
        self.assertEqual(self.orchestrator.registry['resource_policy']['max_concurrent_heavy_jobs'], 1)

    def test_job_writes_manifest_artifact_and_completion(self):
        project = self.root / 'episode'
        with self.orchestrator.job(
            project,
            role='video',
            model_id='video-ltx2.5-distilled-nvfp4',
            kind='video_render',
            payload={'shot_id': 'shot_001', 'seed': 42},
        ) as job:
            self.assertEqual(job['status'], 'running')
            output = project / 'rendered' / 'shot_001.mp4'
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(b'video')
            self.orchestrator.record_artifact(project, job['id'], output, kind='video')

        saved = json.loads((project / 'jobs' / f"{job['id']}.json").read_text(encoding='utf-8'))
        manifest = json.loads((project / 'orchestration.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['status'], 'completed')
        self.assertEqual(saved['artifacts'][0]['kind'], 'video')
        self.assertEqual(manifest['artifacts'][0]['job_id'], job['id'])
        self.assertFalse(self.orchestrator.status()['busy'])

    def test_second_heavy_job_is_blocked_until_first_releases(self):
        first = self.orchestrator.job(self.root / 'one', role='video', model_id='video-ltx2.5-distilled-nvfp4')
        first_job = first.__enter__()
        try:
            with self.assertRaises(OrchestratorBusy):
                with self.orchestrator.job(self.root / 'two', role='image_generation', model_id='image-sdxl-1.0'):
                    pass
            self.assertTrue(self.orchestrator.status()['busy'])
        finally:
            first.__exit__(None, None, None)
        self.assertFalse(self.orchestrator.status()['busy'])
        self.assertEqual(first_job['role'], 'video')

    def test_comfyui_release_uses_job_endpoint(self):
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self):
                return b'{}'

        with patch('orchestrator.urllib.request.urlopen', return_value=Response()) as request:
            ok, detail = self.orchestrator._free_comfyui('http://custom-comfy:8188')
        self.assertTrue(ok)
        self.assertIn('released cached models', detail)
        self.assertEqual(request.call_args.args[0].full_url, 'http://custom-comfy:8188/free')

    def test_ensure_comfyui_starts_the_saved_local_runtime(self):
        runtime_root = self.root / 'runtime'
        comfy_root = self.root / 'comfy'
        python = runtime_root / '.venv' / 'Scripts' / 'python.exe'
        entrypoint = comfy_root / 'main.py'
        python.parent.mkdir(parents=True, exist_ok=True)
        comfy_root.mkdir(parents=True, exist_ok=True)
        python.write_bytes(b'python')
        entrypoint.write_text('# test entrypoint\n', encoding='utf-8')
        (self.root / 'model_paths.json').write_text(json.dumps({
            'runtime_root': str(runtime_root),
            'comfyui_root': str(comfy_root),
        }), encoding='utf-8')

        class FakeProcess:
            def poll(self):
                return None

        with patch.object(self.orchestrator, '_comfyui_endpoint_ready', side_effect=[False, True]) as ready, \
                patch('orchestrator.subprocess.Popen', return_value=FakeProcess()) as popen, \
                patch('orchestrator.time.sleep'):
            result = self.orchestrator.ensure_comfyui('http://127.0.0.1:8188', timeout=5)

        self.assertTrue(result['ready'])
        self.assertTrue(result['started'])
        self.assertIn('started at http://127.0.0.1:8188', result['detail'])
        self.assertEqual(ready.call_count, 2)
        command = popen.call_args.args[0]
        self.assertEqual(command[:2], [str(python), 'main.py'])
        self.assertIn('--disable-auto-launch', command)
        self.assertEqual(popen.call_args.kwargs['cwd'], str(comfy_root))

    def test_ensure_comfyui_refuses_automatic_remote_startup(self):
        with patch.object(self.orchestrator, '_comfyui_endpoint_ready', return_value=False), \
                patch('orchestrator.subprocess.Popen') as popen:
            with self.assertRaisesRegex(RuntimeError, 'limited to the local computer'):
                self.orchestrator.ensure_comfyui('http://example.invalid:8188', timeout=1)
        popen.assert_not_called()

    def test_image_job_persists_comfyui_startup_note(self):
        with patch.object(self.orchestrator, 'prepare_provider', return_value=[]), \
                patch.object(
                    self.orchestrator,
                    'ensure_comfyui',
                    return_value={
                        'ready': True,
                        'started': True,
                        'endpoint': 'http://127.0.0.1:8188',
                        'detail': 'ComfyUI started at http://127.0.0.1:8188.',
                    },
                ) as ensure:
            with self.orchestrator.job(
                self.root / 'episode',
                role='image_generation',
                model_id='image-sdxl-1.0',
                kind='storyboard_generation',
            ) as job:
                self.assertEqual(job['status'], 'running')

        ensure.assert_called_once_with('')
        saved = json.loads((self.root / 'episode' / 'jobs' / f"{job['id']}.json").read_text(encoding='utf-8'))
        self.assertIn('ComfyUI started at http://127.0.0.1:8188.', saved['preparation'])

    def test_video_provider_uses_explicit_comfyui_endpoint_when_lmstudio_is_also_configured(self):
        with patch.object(self.orchestrator, '_free_comfyui', return_value=(True, 'ComfyUI released cached models.')) as free, \
                patch.object(self.orchestrator, '_lmstudio_loaded_models', return_value=[]), \
                patch.object(self.orchestrator, '_lms_executable', return_value=None):
            notes = self.orchestrator.prepare_provider(
                'video',
                endpoint='http://127.0.0.1:1234',
                comfyui_endpoint='http://127.0.0.1:8188',
            )
        free.assert_called_once_with('http://127.0.0.1:8188')
        self.assertEqual(notes, ['ComfyUI released cached models.', 'LM Studio unload was not automatic: LM Studio CLI (lms) was not found on PATH.'])

    def test_lmstudio_switches_writer_when_api_reports_no_loaded_models(self):
        with patch.object(self.orchestrator, '_lmstudio_active_models', return_value=[]), \
                patch.object(self.orchestrator, '_lms_executable', return_value='lms'), \
                patch.object(self.orchestrator, '_run_lms', return_value=(True, 'loaded')) as run:
            notes = self.orchestrator.prepare_provider(
                'writing', endpoint='http://127.0.0.1:1234', current_model='writer-local'
            )
        self.assertEqual(notes, ['Loaded the selected LM Studio writer model.'])
        run.assert_called_once_with(['load', 'writer-local', '--gpu', 'max'])

    def test_lmstudio_switches_review_model_and_reports_failure(self):
        with patch.object(self.orchestrator, '_lmstudio_active_models', return_value=['writer-local']), \
                patch.object(self.orchestrator, '_lms_executable', return_value='lms'), \
                patch.object(self.orchestrator, '_run_lms', side_effect=[(True, 'unloaded'), (False, 'not installed')]) as run:
            notes = self.orchestrator.prepare_provider(
                'review', endpoint='http://127.0.0.1:1234', current_model='qwen/qwen3.8-27b'
            )
        self.assertEqual(notes, [
            'Unloaded competing LM Studio models before the selected job.',
            'Review model load needs attention: not installed',
        ])
        self.assertEqual(run.call_args_list[0].args[0], ['unload', '--all'])
        self.assertEqual(run.call_args_list[1].args[0], ['load', 'qwen/qwen3.8-27b', '--gpu', 'max'])

    def test_failed_review_restores_suspended_writer_model(self):
        with patch.object(self.orchestrator, '_lmstudio_active_models', return_value=['writer-local']), \
                patch.object(self.orchestrator, '_lms_executable', return_value='lms'), \
                patch.object(self.orchestrator, '_run_lms', side_effect=[(True, 'unloaded'), (True, 'loaded'), (True, 'restored')]) as run:
            with self.assertRaisesRegex(RuntimeError, 'review failed'):
                with self.orchestrator.job(
                    self.root / 'episode',
                    role='review',
                    model_id='review-qwen3.5-9b',
                    endpoint='http://127.0.0.1:1234',
                    current_model='qwen/qwen3.8-27b',
                ):
                    raise RuntimeError('review failed')
        self.assertEqual(run.call_args_list[0].args[0], ['unload', '--all'])
        self.assertEqual(run.call_args_list[1].args[0], ['load', 'qwen/qwen3.8-27b', '--gpu', 'max'])
        self.assertEqual(run.call_args_list[2].args[0], ['load', 'writer-local', '--gpu', 'max'])

    def test_lmstudio_active_models_parses_cli_runtime_rows(self):
        import subprocess

        completed = subprocess.CompletedProcess(
            ['lms', 'ps'], 0,
            'IDENTIFIER MODEL STATUS SIZE CONTEXT PARALLEL DEVICE TTL\nwriter-local writer-local IDLE 6.5 GB 8192 4 Local\n',
            '',
        )
        with patch.object(self.orchestrator, '_lms_executable', return_value='lms'), \
                patch('orchestrator.subprocess.run', return_value=completed) as run:
            active = self.orchestrator._lmstudio_active_models()
        self.assertEqual(active, ['writer-local'])
        self.assertEqual(run.call_args.args[0], ['lms', 'ps'])

    def test_failed_job_is_persisted_for_retry_and_recovery(self):
        with self.assertRaisesRegex(RuntimeError, 'renderer crashed'):
            with self.orchestrator.job(self.root / 'episode', role='video', model_id='video-ltx2.5-distilled-nvfp4') as job:
                raise RuntimeError('renderer crashed')
        saved = json.loads((self.root / 'episode' / 'jobs' / f"{job['id']}.json").read_text(encoding='utf-8'))
        self.assertEqual(saved['status'], 'failed')
        self.assertIn('renderer crashed', saved['error'])
        self.assertIn('Retry selected job', saved['recovery'])
        self.assertEqual(saved['model_license'], self.orchestrator.model('video-ltx2.5-distilled-nvfp4')['license'])

        state = self.root / '.cache' / 'orchestrator' / 'state.json'
        state_payload = json.loads(state.read_text(encoding='utf-8'))
        state_payload['active_job'] = {'id': 'job-orphaned', 'role': 'video', 'model_id': 'video-ltx2.5-distilled-nvfp4'}
        state.write_text(json.dumps(state_payload), encoding='utf-8')
        restarted = Orchestrator(self.root, REGISTRY_PATH)
        recovered = json.loads(state.read_text(encoding='utf-8'))
        self.assertIsNone(recovered['active_job'])
        self.assertEqual(recovered['history'][-1]['status'], 'orphaned')
        self.assertFalse(restarted.status()['busy'])

    def test_keyboard_interrupt_persists_failed_job_and_releases_gpu(self):
        with self.assertRaises(KeyboardInterrupt):
            with self.orchestrator.job(self.root / 'episode', role='video', model_id='video-ltx2.5-distilled-nvfp4') as job:
                raise KeyboardInterrupt()
        saved = json.loads((self.root / 'episode' / 'jobs' / f"{job['id']}.json").read_text(encoding='utf-8'))
        self.assertEqual(saved['status'], 'failed')
        self.assertIn('Inspect the saved job log', saved['recovery'])
        self.assertFalse(self.orchestrator.status()['busy'])

    def test_queue_controls_cancel_retry_and_recover(self):
        project = self.root / 'episode'
        queued = self.orchestrator.start_job(
            project,
            role='writing',
            model_id='writer-qwen3.8-9b-uncensored',
            kind='screenplay_draft',
            payload={'prompt': 'draft'},
        )
        cancelled = self.orchestrator.cancel_job(project, queued['id'])
        self.assertEqual(cancelled['status'], 'cancelled')
        retry = self.orchestrator.retry_job(project, queued['id'])
        self.assertEqual(retry['status'], 'queued')
        self.assertEqual(retry['payload']['retry_of'], queued['id'])

        active = self.orchestrator.start_job(project, role='video', model_id='video-ltx2.5-distilled-nvfp4')
        self.orchestrator._update_job(project, active['id'], status='running', started_at=active['queued_at'])
        recovered = self.orchestrator.recover_jobs(project)
        self.assertEqual(recovered, [active['id']])
        self.assertEqual(self.orchestrator.get_job(project, active['id'])['status'], 'orphaned')


if __name__ == '__main__':
    unittest.main()
