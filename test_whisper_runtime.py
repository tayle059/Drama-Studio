import tempfile
import unittest
from pathlib import Path

from whisper_runtime import WhisperRuntime, WhisperRuntimeError


class WhisperRuntimeTests(unittest.TestCase):
    def test_missing_local_model_is_blocked_without_download_permission(self):
        with tempfile.TemporaryDirectory() as folder:
            missing = Path(folder) / 'missing-model'
            runtime = WhisperRuntime(str(missing), allow_download=False)
            with self.assertRaisesRegex(WhisperRuntimeError, 'not present'):
                runtime._load()

    def test_empty_model_reference_is_blocked(self):
        with self.assertRaisesRegex(WhisperRuntimeError, 'Choose a local'):
            WhisperRuntime('')._load()


if __name__ == '__main__':
    unittest.main()
