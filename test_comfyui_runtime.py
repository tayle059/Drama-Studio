import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import comfyui_runtime


class _Response:
    def __init__(self, payload=None, raw=None):
        self.payload = payload
        self.raw = raw

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        if self.raw is not None:
            return self.raw
        return json.dumps(self.payload).encode('utf-8')


class ComfyRuntimeTests(unittest.TestCase):
    def test_sdxl_workflow_uses_standard_api_nodes(self):
        workflow = comfyui_runtime.ComfyUIClient.sdxl_workflow(
            'portrait', 'bad anatomy', checkpoint='sd_xl_base_1.0.safetensors', seed=7
        )
        self.assertEqual(workflow['1']['class_type'], 'CheckpointLoaderSimple')
        self.assertEqual(workflow['1']['inputs']['ckpt_name'], 'sd_xl_base_1.0.safetensors')
        self.assertEqual(workflow['5']['inputs']['seed'], 7)
        self.assertEqual(workflow['7']['inputs']['images'], ['6', 0])

    def test_generate_queues_polls_and_saves_first_image(self):
        responses = [
            _Response({'prompt_id': 'prompt-1'}),
            _Response({'prompt-1': {'status': {'status_str': 'success'}, 'outputs': {'7': {'images': [{'filename': 'out.png', 'subfolder': '', 'type': 'output'}]}}}}),
            _Response(raw=b'PNG bytes'),
        ]
        with tempfile.TemporaryDirectory() as folder, patch.object(comfyui_runtime.urllib.request, 'urlopen', side_effect=responses) as request:
            target, prompt_id, image = comfyui_runtime.ComfyUIClient().generate_sdxl(
                {'7': {'class_type': 'SaveImage'}}, Path(folder) / 'reference.png', timeout=2, poll_seconds=0.01
            )
            saved_bytes = target.read_bytes()
        self.assertEqual(prompt_id, 'prompt-1')
        self.assertEqual(image['filename'], 'out.png')
        self.assertEqual(saved_bytes, b'PNG bytes')
        self.assertEqual(request.call_count, 3)

    def test_checkpoint_discovery_reads_comfy_node_metadata(self):
        payload = {'CheckpointLoaderSimple': {'input': {'required': {'ckpt_name': [['base.safetensors', 'other.safetensors'], {}]}}}}
        with patch.object(comfyui_runtime.urllib.request, 'urlopen', return_value=_Response(payload)):
            names = comfyui_runtime.ComfyUIClient().checkpoints()
        self.assertEqual(names, ['base.safetensors', 'other.safetensors'])

    def test_sdxl_ipadapter_workflow_connects_reference_and_identity_nodes(self):
        workflow = comfyui_runtime.ComfyUIClient.sdxl_ipadapter_workflow(
            'portrait', 'bad anatomy', checkpoint='sdxl.safetensors',
            reference_image='drama_studio/ref.png', seed=11,
        )
        self.assertEqual(workflow['5']['class_type'], 'IPAdapterAdvanced')
        self.assertEqual(workflow['5']['inputs']['model'], ['1', 0])
        self.assertEqual(workflow['5']['inputs']['ipadapter'], ['3', 0])
        self.assertEqual(workflow['5']['inputs']['clip_vision'], ['4', 0])
        self.assertEqual(workflow['9']['inputs']['model'], ['5', 0])

    def test_photomaker_workflow_connects_identity_encoder_to_sdxl(self):
        workflow = comfyui_runtime.ComfyUIClient.photomaker_workflow(
            'cinematic portrait', 'bad anatomy', checkpoint='sdxl.safetensors',
            reference_image='drama_studio/ref.png', seed=12,
        )
        self.assertEqual(workflow['3']['class_type'], 'PhotoMakerLoaderV2')
        self.assertEqual(workflow['4']['class_type'], 'PhotoMakerEncodeV2')
        self.assertEqual(workflow['4']['inputs']['photomakerv2'], ['3', 0])
        self.assertEqual(workflow['4']['inputs']['image'], ['2', 0])
        self.assertIn('photomaker', workflow['4']['inputs']['text'].lower().split())
        self.assertEqual(workflow['7']['inputs']['positive'], ['4', 0])

    def test_flux2_klein_workflow_uses_native_scheduler_and_qwen_encoder(self):
        workflow = comfyui_runtime.ComfyUIClient.flux2_klein_workflow('a dramatic hallway', seed=13, width=512, height=512)
        self.assertEqual(workflow['1']['class_type'], 'UNETLoader')
        self.assertEqual(workflow['2']['inputs']['type'], 'flux2')
        self.assertEqual(workflow['2']['inputs']['clip_name'], 'qwen_3_4b_fp4_flux2.safetensors')
        self.assertEqual(workflow['9']['class_type'], 'Flux2Scheduler')
        self.assertEqual(workflow['11']['inputs']['sigmas'], ['9', 0])

    def test_stage_input_image_copies_into_comfy_input_tree(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'ComfyUI'
            root.mkdir()
            source = Path(folder) / 'reference.png'
            source.write_bytes(b'PNG bytes')
            with patch.object(comfyui_runtime, 'model_manifest', return_value={'comfyui_root': str(root)}):
                name = comfyui_runtime.ComfyUIClient.stage_input_image(source, prefix='cast')
            self.assertTrue((root / 'input' / name).is_file())
            self.assertTrue(name.startswith('drama_studio/'))


if __name__ == '__main__':
    unittest.main()
