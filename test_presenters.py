import unittest

from presenters.create import render_story_package_card, render_story_package_preview
from presenters.home import render_episode_cards, render_home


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


if __name__ == '__main__':
    unittest.main()
