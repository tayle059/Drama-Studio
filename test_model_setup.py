import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import model_setup
import provider_runtime
import drama_studio


class ModelSetupTests(unittest.TestCase):
    def test_episode_data_root_can_move_outside_packaged_code(self):
        with tempfile.TemporaryDirectory() as folder:
            data_root = Path(folder) / 'Drama Studio Data'
            with patch.dict(os.environ, {'DRAMA_STUDIO_DATA_ROOT': str(data_root)}, clear=False):
                relocated = __import__('importlib').reload(drama_studio)
                self.assertEqual(relocated.EPISODES_ROOT, data_root / 'episodes')
                self.assertEqual(relocated.OUTPUT_ROOT, data_root / 'outputs')
            __import__('importlib').reload(drama_studio)

    def test_manifest_paths_relocate_to_configured_runtime(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            saved_runtime = root / 'saved-runtime'
            current_runtime = root / 'current-runtime'
            saved_file = saved_runtime / 'ckpts' / 'video.safetensors'
            current_file = current_runtime / 'ckpts' / 'video.safetensors'
            current_file.parent.mkdir(parents=True)
            current_file.write_bytes(b'weights')
            manifest_path = root / 'model_paths.json'
            manifest_path.write_text(json.dumps({
                'schema_version': 1,
                'runtime_root': str(saved_runtime),
                'models': {
                    'video': {
                        'provider': 'wan2gp',
                        'local_path': str(saved_runtime),
                        'required_files': [str(saved_file)],
                    },
                },
            }), encoding='utf-8')
            with patch.object(model_setup, 'MANIFEST_PATH', manifest_path), patch.dict(
                os.environ, {'WAN2GP_ROOT': str(current_runtime)}, clear=False
            ):
                self.assertEqual(model_setup.model_reference('video'), str(current_runtime))
                row = model_setup.inspect_paths()[0]
                self.assertTrue(row['installed'])
                self.assertEqual(Path(row['local_path']), current_runtime)
                self.assertIn(str(current_file), row['required_paths'])

    def test_wan2gp_health_uses_relocated_required_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            saved_runtime = root / 'saved-runtime'
            current_runtime = root / 'current-runtime'
            (current_runtime / '.venv' / 'Scripts').mkdir(parents=True)
            (current_runtime / '.venv' / 'Scripts' / 'python.exe').write_bytes(b'python')
            (current_runtime / 'wgp.py').write_text('# runtime', encoding='utf-8')
            saved_file = saved_runtime / 'ckpts' / 'video.safetensors'
            current_file = current_runtime / 'ckpts' / 'video.safetensors'
            current_file.parent.mkdir(parents=True)
            current_file.write_bytes(b'weights')
            manifest_path = root / 'model_paths.json'
            manifest_path.write_text(json.dumps({
                'schema_version': 1,
                'runtime_root': str(saved_runtime),
                'models': {'video': {'provider': 'wan2gp', 'required_files': [str(saved_file)]}},
            }), encoding='utf-8')
            model = {'id': 'video', 'label': 'Video', 'role': 'video', 'runtime': 'wan2gp', 'enabled': True}
            with patch.object(model_setup, 'MANIFEST_PATH', manifest_path), patch.dict(
                os.environ, {'WAN2GP_ROOT': str(current_runtime)}, clear=False
            ):
                result = provider_runtime.ProviderRuntime().health(model, render_root=current_runtime)
            self.assertTrue(result['ready'])
            self.assertEqual(result['state'], 'ready')

    def test_python_service_health_uses_relocated_model_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            saved_runtime = root / 'saved-runtime'
            current_runtime = root / 'current-runtime'
            saved_model = saved_runtime / 'models' / 'whisper-large-v3-turbo'
            current_model = current_runtime / 'models' / 'whisper-large-v3-turbo'
            current_model.mkdir(parents=True)
            (current_model / 'config.json').write_text('{}', encoding='utf-8')
            manifest_path = root / 'model_paths.json'
            manifest_path.write_text(json.dumps({
                'schema_version': 1,
                'runtime_root': str(saved_runtime),
                'models': {
                    'speech': {
                        'provider': 'python_service',
                        'local_path': str(saved_model),
                    },
                },
            }), encoding='utf-8')
            model = {'id': 'speech', 'label': 'Speech', 'role': 'speech_recognition', 'runtime': 'python_service', 'enabled': True}
            with patch.object(model_setup, 'MANIFEST_PATH', manifest_path), patch.dict(
                os.environ, {'WAN2GP_ROOT': str(current_runtime)}, clear=False
            ):
                result = provider_runtime.ProviderRuntime().health(model)
            self.assertTrue(result['ready'])
            self.assertEqual(result['state'], 'ready')
            self.assertEqual(Path(result['endpoint']), current_model)


if __name__ == '__main__':
    unittest.main()
