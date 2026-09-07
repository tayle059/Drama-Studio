import tempfile
import unittest
from pathlib import Path

from tts_runtime import QwenTTSRuntime, TTSRuntimeError


class TTSRuntimeTests(unittest.TestCase):
    def test_missing_local_model_is_blocked_without_download_permission(self):
        with tempfile.TemporaryDirectory() as folder:
            missing = Path(folder) / 'missing-model'
            runtime = QwenTTSRuntime(str(missing), allow_download=False)
            with self.assertRaisesRegex(TTSRuntimeError, 'not present'):
                runtime._load()

    def test_empty_model_reference_is_blocked(self):
        with self.assertRaisesRegex(TTSRuntimeError, 'Choose a local'):
            QwenTTSRuntime('')._load()


if __name__ == '__main__':
    unittest.main()
