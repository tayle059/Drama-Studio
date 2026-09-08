import unittest

from presenters.characters import render_cast_style_card, render_character_board
from presenters.camera import camera_physics, render_camera_preview
from presenters.create import render_story_package_card, render_story_package_preview
from presenters.export import render_export_delivery_card
from presenters.home import render_episode_cards, render_home
from presenters.job import render_job_bar
from presenters.review import render_review_issue_queue
from presenters.shot_strip import render_shot_strip
from presenters.workflow import render_workflow_canvas


class HomePresenterTests(unittest.TestCase):
    def test_render_home_escapes_creative_text(self):
        summary, action, rail = render_home({
            'title': '<Episode>',
            'subtitle': 'A & B',
            'action': 'Review <cut>',
            'progress': 42,
            'stages': [('Story', True, 'Ready & saved')],
        })
        self.assertIn('&lt;Episode&gt;', summary)
        self.assertEqual(action, 'Review <cut>')
        self.assertIn('Ready &amp; saved', rail)

    def test_render_episode_cards_marks_requested_episode_active(self):
        html = render_episode_cards([
            ['S01E01', 'Pilot', 'Complete', '3/3', '3/3', '1.0 / 1.0 min', 'Original', '2026-01-01'],
            ['S01E02', 'The Voicemail', 'In progress', '3/36', '3/14', '1.2 / 1.0 min', 'Original', '2026-01-02'],
        ], active_code='S01E02')
        self.assertIn('The Voicemail', html)
        self.assertIn('class="episode-card is-active"', html)
        self.assertIn('3/36 rendered', html)

    def test_render_episode_cards_has_empty_guidance(self):
        html = render_episode_cards([])
        self.assertIn('No episodes yet', html)
        self.assertIn('Start a new episode', html)


class CreatePresenterTests(unittest.TestCase):
    def test_story_card_escapes_workflow_text_and_reports_counts(self):
        html = render_story_package_card(
            {
                'story_plan': {'beats': [{'summary': 'Beat'}]},
                'script': {'scenes': [{'heading': 'INT. <KITCHEN>', 'dialogue': 'Hi'}]},
                'characters': {'mara': {'name': '<Mara>', 'description': 'Adult lead'}},
                'visual_bible': {'tone': 'Grounded'},
                'shots': [{'shot_type': 'dialogue', 'archived': False}, {'shot_type': 'insert', 'archived': True}],
            },
            approval={'approved_at': '2026-01-01T00:00:00Z'},
            approved=False,
        )
        self.assertIn('REVIEW CHANGES', html)
        self.assertIn('1 beats · 1 scenes · 1 characters · 1 shots · 1/4 look fields', html)
        self.assertNotIn('<KITCHEN>', html)

    def test_story_preview_ignores_archived_shots_and_escapes_details(self):
        html = render_story_package_preview({
            'story_plan': {'beats': [{'summary': 'Beat'}]},
            'script': {'scenes': [{'heading': 'Scene', 'dialogue': 'A & B'}]},
            'characters': {'mara': {'name': 'Mara', 'description': '<lead>'}},
            'visual_bible': {'camera_language': 'Slow push-in'},
            'shots': [
                {'shot_type': 'dialogue', 'prompt': '<quiet line>', 'archived': False},
                {'shot_type': 'insert', 'prompt': 'old', 'archived': True},
            ],
        })
        self.assertIn('1 beats · 1 scenes · 1 characters · 1 shots', html)
        self.assertIn('&lt;quiet line&gt;', html)
        self.assertNotIn('old', html)

    def test_story_preview_has_empty_guidance(self):
        self.assertIn('Build an episode plan', render_story_package_preview(None))


class CharactersPresenterTests(unittest.TestCase):
    def test_cast_style_card_reports_missing_setup_without_storage(self):
        html = render_cast_style_card({
            'ready': False,
            'missing_references': ['<Mara>'],
            'character_count': 1,
            'reference_count': 0,
            'voice_sample_count': 0,
            'look_fields': 2,
            'location_count': 1,
            'prop_count': 2,
        })
        self.assertIn('NEEDS SETUP', html)
        self.assertIn('&lt;Mara&gt;', html)
        self.assertIn('1 character(s)', html)

    def test_character_board_renders_normalized_cards_and_escapes_markup(self):
        html = render_character_board({
            'characters': [{
                'id': 'mara',
                'name': '<Mara>',
                'thumbnail': 'data:image/png;base64,abc',
                'reference_ready': True,
                'description': 'Adult lead',
                'voice_direction': 'Quiet & restrained',
                'voice_state': 'Direction saved',
                'active_shot_count': 2,
                'scene_count': 1,
                'locations': "Mara's kitchen",
                'props': 'Unopened letter',
            }],
            'locations': [{'name': "Mara's kitchen", 'description': 'Galley', 'continuity_notes': 'Keep mug', 'reference_count': 1, 'use_count': 2}],
            'props': [],
            'location_count': 1,
            'prop_count': 0,
            'visual_language': [{'label': 'Tone', 'value': 'Grounded & intimate'}],
        })
        self.assertIn('CHARACTER BUILDER', html)
        self.assertIn('&lt;Mara&gt;', html)
        self.assertIn('DIRECTION SAVED', html)
        self.assertIn('Mara&#x27;s kitchen', html)
        self.assertIn('2 active shot(s)', html)
        self.assertIn('Grounded &amp; intimate', html)


class ReviewPresenterTests(unittest.TestCase):
    def test_review_queue_renders_only_supplied_exceptions_and_escapes_text(self):
        html = render_review_issue_queue([
            {'shot_id': 'shot-01', 'scene': '<Kitchen>', 'severity': 'high', 'issue': 'Face & timing', 'fix': 'Try a new take.'},
            {'shot_id': 'shot-02', 'scene': 'Hall', 'severity': 'low', 'issue': 'Optional note', 'fix': 'Review it.'},
        ])
        self.assertIn('REVIEW BY EXCEPTION', html)
        self.assertIn('2 open issue(s)', html)
        self.assertIn('&lt;Kitchen&gt;', html)
        self.assertIn('Face &amp; timing', html)

    def test_review_queue_states_are_plain_language(self):
        self.assertIn('Create an episode first', render_review_issue_queue(None, empty=True))
        self.assertIn('CUT APPROVED', render_review_issue_queue([], approved=True))
        self.assertIn('Approve the cut again', render_review_issue_queue([], approval={'approved_at': 'now'}, approved=False))
        self.assertIn('Approve the cut when ready', render_review_issue_queue([]))


class ExportPresenterTests(unittest.TestCase):
    def test_export_card_reports_blockers_and_escapes_details(self):
        html = render_export_delivery_card(
            [['shot-01', 'rendered', 'Blocked', '<missing>']],
            preflight_status='Export preflight blocked · 1 item(s) need attention.',
            profile='YouTube <landscape>',
            subtitles='Sidecar SRT',
        )
        self.assertIn('DELIVERY · BLOCKED', html)
        self.assertIn('Fix 1 item(s) before export', html)
        self.assertIn('&lt;missing&gt;', html)

    def test_export_card_covers_review_ready_and_saved_states(self):
        self.assertIn('Create an episode first', render_export_delivery_card(None, empty=True))
        self.assertIn('Approve the cut before delivery', render_export_delivery_card([], cut_approved=False))
        self.assertIn('Export the approved episode', render_export_delivery_card([], cut_approved=True))
        self.assertIn('latest YouTube package is saved', render_export_delivery_card([], cut_approved=True, final_filename='episode.mp4', final_exists=True))


class JobPresenterTests(unittest.TestCase):
    def test_job_bar_renders_working_progress_and_escapes_text(self):
        html = render_job_bar({
            'variant': 'working',
            'title': 'Video <render>',
            'detail': 'Scene & shot',
            'percent': 42,
            'state_label': 'Running',
        })
        self.assertIn('is-working', html)
        self.assertIn('Video &lt;render&gt;', html)
        self.assertIn('Scene &amp; shot', html)
        self.assertIn('width:42%', html)

    def test_job_bar_renders_warning_and_idle_states(self):
        self.assertIn('Resume available', render_job_bar({'variant': 'warning', 'title': 'Restart recovery available', 'detail': 'Resume it.' , 'state_label': 'Resume available'}))
        self.assertIn('AI production is ready', render_job_bar({'title': 'AI production is ready', 'detail': 'Create an episode to begin.'}))


class ShotStripPresenterTests(unittest.TestCase):
    def test_shot_strip_renders_selected_card_and_media_facts(self):
        html = render_shot_strip([
            {'id': 'shot-01', 'status': 'rendered', 'scene': '<Kitchen>', 'duration_seconds': 5, 'include_in_cut': True, 'review_rating': 'Keep', 'dialogue': 'I kept it.', 'thumbnail': 'data:image/png;base64,abc'},
            {'id': 'shot-02', 'status': 'ready', 'scene': 'Hall', 'duration_seconds': 'bad', 'include_in_cut': False, 'dialogue': ''},
        ], selected='shot-01')
        self.assertIn('Visual shot strip', html)
        self.assertIn('1/2 rendered', html)
        self.assertIn('&lt;Kitchen&gt;', html)
        self.assertIn('I kept it.', html)
        self.assertIn('border:2px solid', html)
        self.assertIn('data:image/png;base64,abc', html)

    def test_shot_strip_empty_states_are_guiding(self):
        self.assertIn('Choose an episode', render_shot_strip([], empty_message='Choose an episode to view its shot strip.'))
        self.assertIn('No active shots', render_shot_strip([]))


class WorkflowPresenterTests(unittest.TestCase):
    def test_workflow_canvas_escapes_rows_and_status(self):
        html = render_workflow_canvas([
            ['Plan', 'Ready', '<scene>', 'Save & review'],
            ['Render', 'Needs work', '2 shots', 'Render them'],
        ], status='Status & details')
        self.assertIn('Production graph', html)
        self.assertIn('&lt;scene&gt;', html)
        self.assertIn('Save &amp; review', html)
        self.assertIn('Status &amp; details', html)
        self.assertIn('<svg', html)

    def test_workflow_canvas_empty_guidance(self):
        self.assertIn('Choose or create an episode', render_workflow_canvas([]))


class CameraPresenterTests(unittest.TestCase):
    def test_camera_physics_is_reproducible(self):
        physics = camera_physics('24mm wide', 'Wide establishing shot', 'Deep focus', 'Eye level', 'Deep focus', 'f/5.6')
        self.assertEqual(physics['focal_length_mm'], 24.0)
        self.assertGreater(physics['horizontal_fov_deg'], 70)
        self.assertEqual(physics['subject_distance_m'], 8.0)

    def test_camera_preview_escapes_recipe_text(self):
        preview = render_camera_preview(
            'Close-up', '85mm <portrait>', 'Shallow depth of field',
            'Shoulder & height', 'Subject lock', 'f/1.8',
            'Slow push in', 'Moody low key lighting',
        )
        self.assertIn('<svg', preview)
        self.assertIn('85mm &lt;portrait&gt;', preview)
        self.assertIn('Shoulder &amp; height', preview)
        self.assertIn('Slow push in', preview)


if __name__ == '__main__':
    unittest.main()
