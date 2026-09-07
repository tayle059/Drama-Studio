import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import provider_runtime


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return json.dumps(self.payload).encode('utf-8')


class ProviderRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.runtime = provider_runtime.ProviderRuntime()

    def test_lmstudio_probe_reports_loaded_models(self):
        model = {'id': 'writer', 'label': 'Writer', 'role': 'writing', 'runtime': 'lmstudio', 'enabled': True}
        with patch.object(provider_runtime.urllib.request, 'urlopen', return_value=_Response({'data': [{'id': 'local-writer'}]})):
            result = self.runtime.health(model, lmstudio_endpoint='http://127.0.0.1:1234')
        self.assertTrue(result['ready'])
        self.assertEqual(result['state'], 'ready')
        self.assertEqual(result['loaded_models'], ['local-writer'])

    def test_lmstudio_probe_requires_expected_model_when_recorded(self):
        model = {
            'id': 'writer',
            'label': 'Writer',
            'role': 'writing',
            'runtime': 'lmstudio',
            'enabled': True,
            'local_model_id': 'required-writer',
        }
        with patch.object(provider_runtime.urllib.request, 'urlopen', return_value=_Response({'data': [{'id': 'other-model'}]})):
            result = self.runtime.health(model, lmstudio_endpoint='http://127.0.0.1:1234')
        self.assertFalse(result['ready'])
        self.assertEqual(result['state'], 'model-missing')

        with patch.object(provider_runtime.urllib.request, 'urlopen', return_value=_Response({'data': [{'id': 'required-writer'}]})):
            result = self.runtime.health(model, lmstudio_endpoint='http://127.0.0.1:1234')
        self.assertTrue(result['ready'])
        self.assertEqual(result['state'], 'ready')

    def test_wan2gp_probe_requires_entrypoint_and_venv(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'wgp.py').write_text('# test', encoding='utf-8')
            checkpoint = root / 'ckpts' / 'ltx-distilled.safetensors'
            model = {
                'id': 'video', 'label': 'Video', 'role': 'video', 'runtime': 'wan2gp', 'enabled': True,
                'required_files': [str(checkpoint)],
            }
            missing = self.runtime.health(model, render_root=root)
            self.assertFalse(missing['ready'])
            (root / '.venv' / 'Scripts').mkdir(parents=True)
            (root / '.venv' / 'Scripts' / 'python.exe').write_bytes(b'python')
            missing_checkpoint = self.runtime.health(model, render_root=root)
            self.assertFalse(missing_checkpoint['ready'])
            checkpoint.parent.mkdir(parents=True, exist_ok=True)
            checkpoint.write_bytes(b'weights')
            ready = self.runtime.health(model, render_root=root)
            self.assertTrue(ready['ready'])

    def test_staged_model_is_not_reported_ready(self):
        model = {'id': 'sound', 'label': 'Sound', 'role': 'sound_effects', 'runtime': 'python_service', 'enabled': False, 'deferred_reason': 'deferred'}
        result = self.runtime.health(model)
        self.assertEqual(result['state'], 'staged')
        self.assertFalse(result['ready'])

    def test_assembly_probe_finds_runtime_ffmpeg(self):
        with tempfile.TemporaryDirectory() as folder:
            ffmpeg = Path(folder) / 'ffmpeg_bins' / 'ffmpeg.exe'
            ffmpeg.parent.mkdir(parents=True)
            ffmpeg.write_bytes(b'ffmpeg')
            result = self.runtime.assembly_health(render_root=folder)
        self.assertTrue(result['ready'])
        self.assertEqual(Path(result['path']), ffmpeg)


if __name__ == '__main__':
    unittest.main()
