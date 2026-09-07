import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import benchmark
import drama_studio as core


class BenchmarkTests(unittest.TestCase):
    def test_benchmark_inspects_rendered_shots_and_writes_report(self):
        with tempfile.TemporaryDirectory(dir=core.PROJECT_ROOT) as folder:
            root = Path(folder)
            with patch.object(core, 'EPISODES_ROOT', root):
                project = core.new_project('Benchmark', 'A test episode', project_name='benchmark')
                core.add_shot(project, 'first', 'Kitchen', 'dialogue', 'She speaks.', dialogue='Stay.', duration_seconds=5)
                path, episode = core.load_episode(project)
                output = path / 'rendered' / 'first.mp4'
                output.write_bytes(b'video')
                episode['shots'][0].update(status='rendered', output_path='rendered/first.mp4', render_seconds=12.5)
                core.save_episode(path, episode)
                facts = {
                    'path': str(output), 'size_bytes': 1234, 'duration_seconds': 5.04,
                    'video': {'codec': 'h264', 'width': 768, 'height': 448},
                    'audio': {'codec': 'aac', 'sample_rate': '48000', 'channels': 2},
                    'has_audio': True, 'probe_status': 'verified',
                }
                with patch.object(benchmark.core, 'inspect_media', return_value=facts):
                    json_path, markdown_path, report = benchmark.write_benchmark_report(project)
                self.assertTrue(json_path.is_file())
                self.assertTrue(markdown_path.is_file())
                self.assertEqual(report['summary']['verified_count'], 1)
                self.assertEqual(report['summary']['audio_count'], 1)
                saved = json.loads(json_path.read_text(encoding='utf-8'))
                self.assertEqual(saved['shots'][0]['media']['duration_seconds'], 5.04)
                updated = json.loads((project / 'episode.json').read_text(encoding='utf-8'))
                self.assertEqual(updated['shots'][0]['media']['probe_status'], 'verified')
                self.assertEqual(updated['benchmarks'][0]['path'], 'benchmarks/benchmark-report.json')

    def test_provider_benchmark_records_every_enabled_provider_and_assembly(self):
        class FakeRuntime:
            def __init__(self, **kwargs):
                self.root = kwargs.get('render_root')

            def health(self, model, **kwargs):
                return {
                    'model_id': model['id'], 'label': model['label'], 'role': model['role'],
                    'runtime': model['runtime'], 'ready': True, 'state': 'ready',
                    'detail': 'fake ready', 'endpoint': 'local', 'loaded_models': [],
                }

            def assembly_health(self, **kwargs):
                return {'ready': True, 'state': 'ready', 'detail': 'fake ffmpeg', 'path': 'ffmpeg'}

        models = [
            {'id': 'writer', 'label': 'Writer', 'role': 'writing', 'runtime': 'lmstudio', 'enabled': True},
            {'id': 'video', 'label': 'Video', 'role': 'video', 'runtime': 'wan2gp', 'enabled': True},
        ]
        with patch.object(benchmark, 'ProviderRuntime', FakeRuntime), \
                patch.object(benchmark.DEFAULT_ORCHESTRATOR, 'models', return_value=models), \
                patch.object(benchmark, '_gpu_snapshot', return_value={'available': True, 'detail': 'RTX test'}):
            report = benchmark.benchmark_providers(render_root=Path.cwd())
        self.assertEqual(report['summary']['ready_provider_count'], 2)
        self.assertTrue(report['summary']['all_ready'])
        self.assertEqual([row['model_id'] for row in report['providers']], ['writer', 'video'])
        self.assertEqual(report['assembly']['state'], 'ready')

    def test_provider_benchmark_report_is_saved_inside_episode(self):
        with tempfile.TemporaryDirectory(dir=core.PROJECT_ROOT) as folder:
            root = Path(folder)
            with patch.object(core, 'EPISODES_ROOT', root):
                project = core.new_project('Provider benchmark', 'A test episode', project_name='providers')
                fake_report = {
                    'schema_version': 1,
                    'created_at': '2026-01-01T00:00:00+00:00',
                    'hardware': {'detail': 'RTX test'},
                    'summary': {'enabled_provider_count': 1, 'ready_provider_count': 1, 'blocked_provider_count': 0, 'all_ready': True, 'total_probe_milliseconds': 1.0},
                    'providers': [{'label': 'Writer', 'role': 'writing', 'runtime': 'lmstudio', 'ready': True, 'state': 'ready', 'probe_milliseconds': 1.0, 'detail': 'ready'}],
                    'assembly': {'ready': True, 'state': 'ready', 'detail': 'ffmpeg', 'probe_milliseconds': 0.1},
                }
                with patch.object(benchmark, 'benchmark_providers', return_value=fake_report):
                    json_path, markdown_path, report = benchmark.write_provider_benchmark_report(project)
                self.assertTrue(json_path.is_file())
                self.assertTrue(markdown_path.is_file())
                self.assertTrue(report['summary']['all_ready'])
                self.assertIn('provider benchmark', markdown_path.read_text(encoding='utf-8').casefold())


if __name__ == '__main__':
    unittest.main()
