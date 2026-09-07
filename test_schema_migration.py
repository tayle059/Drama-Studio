import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import drama_studio as core


class EpisodeSchemaMigrationTests(unittest.TestCase):
    def setUp(self):
        self.original_root = core.EPISODES_ROOT
        self.temp_root = Path(tempfile.mkdtemp(prefix="drama-studio-schema-"))
        core.EPISODES_ROOT = self.temp_root

    def tearDown(self):
        core.EPISODES_ROOT = self.original_root

    def test_legacy_episode_is_normalized_and_saved_at_current_schema(self):
        project = core.new_project("Legacy migration test", project_name="legacy")
        path = project / "episode.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload = {
            "schema_version": 1,
            "metadata": {"title": "Legacy migration test"},
            "workflow": {"fps": 24},
            "shots": [{"id": "legacy-shot", "duration_seconds": 3}],
        }
        path.write_text(json.dumps(payload), encoding="utf-8")

        loaded_path, migrated = core.load_episode("legacy")

        self.assertEqual(loaded_path, project)
        self.assertEqual(migrated["schema_version"], core.CURRENT_SCHEMA_VERSION)
        self.assertEqual(migrated["shots"][0]["transition_in"], "cut")
        self.assertIsInstance(migrated["shots"][0]["sound_effect"], dict)
        self.assertEqual(migrated["shots"][0]["source_signature"], "")
        self.assertEqual(migrated["shots"][0]["rendered_signature"], "")
        self.assertEqual(migrated["shots"][0]["frames"], 73)
        self.assertEqual(migrated["migration_history"][0]["from_version"], 1)

        core.save_episode(project, migrated)
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["schema_version"], core.CURRENT_SCHEMA_VERSION)
        self.assertIn("migration_history", saved)

    def test_future_episode_schema_is_refused(self):
        project = core.new_project("Future schema test", project_name="future")
        path = project / "episode.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["schema_version"] = core.CURRENT_SCHEMA_VERSION + 100
        path.write_text(json.dumps(payload), encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "newer build"):
            core.load_episode("future")

    def test_episode_revisions_can_be_listed_and_restored(self):
        project = core.new_project("Revision test", project_name="revisions")
        _, episode = core.load_episode("revisions")
        episode["metadata"]["logline"] = "First saved change"
        core.save_episode(project, episode)
        _, episode = core.load_episode("revisions")
        episode["metadata"]["logline"] = "Second saved change"
        core.save_episode(project, episode)

        revisions = core.list_episode_revisions("revisions")
        self.assertGreaterEqual(len(revisions), 2)
        _, restored = core.restore_episode_revision("revisions", revisions[-1]["name"])
        self.assertEqual(restored["metadata"]["logline"], "")
        self.assertEqual(restored["revision_history"][-1]["action"], "restore")

    def test_revision_restore_rejects_paths_outside_revision_folder(self):
        project = core.new_project("Revision safety", project_name="revision-safety")
        with self.assertRaisesRegex(ValueError, "revision"):
            core.restore_episode_revision(project, "..\\episode.json")

    def test_concurrent_episode_writes_leave_valid_json_without_shared_tmp_file(self):
        project = core.new_project("Concurrent writes", project_name="concurrent-writes")
        target = project / "episode.json"

        def write(index):
            payload = {"schema_version": 3, "writer": index, "nested": {"value": index}}
            core.atomic_write_json(target, payload)

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(write, range(24)))
        saved = json.loads(target.read_text(encoding="utf-8"))
        self.assertIn(saved["writer"], range(24))
        self.assertFalse(list(project.glob(".episode.json.*.tmp")))


if __name__ == "__main__":
    unittest.main()
