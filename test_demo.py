import unittest
from demo import decide

class Delivery(unittest.TestCase):
    def test_preview(self):
        r = decide('abbc', {'a'}, slack=True)
        self.assertEqual((r.candidates, r.attempts, r.history), (('b','c'), (), {'a'}))

    def test_primary(self):
        r = decide('bb', {}, preview=False, slack=True, telegram=True)
        self.assertEqual((r.attempts, r.history), (('Slack',), {'b'}))

    def test_fallback_and_repeat(self):
        r = decide('ab', {'a'}, preview=False, telegram=True)
        self.assertEqual((r.attempts, r.history), (('Slack','Telegram'), {'a','b'}))
        self.assertFalse(decide('ab', r.history, preview=False).attempts)

    def test_failure(self):
        r = decide('ab', {'a'}, preview=False)
        self.assertEqual(r.history, {'a'})
        self.assertEqual(decide('ab', r.history).candidates, ('b',))
