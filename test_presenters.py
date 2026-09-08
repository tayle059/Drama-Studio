import unittest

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


if __name__ == '__main__':
    unittest.main()
