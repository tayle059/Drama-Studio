import unittest

from ui.job_controls import job_controls_decision


class JobControlsDecisionTests(unittest.TestCase):
    def test_idle_runs_keep_controls_hidden(self):
        state = job_controls_decision([])
        self.assertFalse(state['visible'])
        self.assertFalse(state['fix'])

    def test_active_run_exposes_only_safe_runtime_actions(self):
        state = job_controls_decision([{'kind': 'production_pipeline', 'status': 'running'}])
        self.assertTrue(state['visible'])
        self.assertTrue(state['pause'])
        self.assertFalse(state['resume'])
        self.assertTrue(state['stop'])
        self.assertFalse(state['fix'])

    def test_paused_run_exposes_resume_and_stop(self):
        state = job_controls_decision([{'kind': 'production_pipeline', 'status': 'paused'}])
        self.assertFalse(state['pause'])
        self.assertTrue(state['resume'])
        self.assertTrue(state['stop'])

    def test_stale_parent_becomes_recovery(self):
        state = job_controls_decision(
            [{'kind': 'production_pipeline', 'status': 'running', 'started_at': '2026-09-08T01:00:00'}],
            parent_run_live=False,
            resumable_production=True,
        )
        self.assertTrue(state['fix'])
        self.assertEqual(state['fix_label'], 'Resume production')
        self.assertFalse(state['stop'])

    def test_provider_job_without_parent_still_has_stop(self):
        state = job_controls_decision([], active_provider_job=True)
        self.assertTrue(state['visible'])
        self.assertTrue(state['pause'])
        self.assertTrue(state['stop'])


if __name__ == '__main__':
    unittest.main()
