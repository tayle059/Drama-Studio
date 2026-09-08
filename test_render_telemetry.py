import unittest
from unittest.mock import patch

from render_telemetry import MemorySampler, _gpu_memory


class RenderTelemetryTests(unittest.TestCase):
    def test_gpu_memory_parser_uses_largest_visible_device(self):
        class FakeProcess:
            def communicate(self, timeout):
                return "118, 8151\n2741, 8151\n", ""

        process = FakeProcess()
        with patch("render_telemetry.subprocess.Popen", return_value=process):
            self.assertEqual(_gpu_memory("nvidia-smi"), (2741, 8151))

    def test_sampler_persists_peaks_and_sample_count(self):
        with patch("render_telemetry.shutil.which", return_value=None), \
                patch("render_telemetry._gpu_memory", return_value=(None, None)), \
                patch("render_telemetry._system_memory", return_value=(16000, 32000, 16000)):
            telemetry = MemorySampler(interval_seconds=0.2).start().stop()
        self.assertEqual(telemetry["peak_system_memory_used_mib"], 16000)
        self.assertEqual(telemetry["system_memory_total_mib"], 32000)
        self.assertGreaterEqual(telemetry["sample_count"], 2)


if __name__ == "__main__":
    unittest.main()
