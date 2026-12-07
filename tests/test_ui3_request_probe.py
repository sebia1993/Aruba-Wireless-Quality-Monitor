import unittest
from tools.ui3_request_probe import RequestProbe


class CutoffTests(unittest.TestCase):
    def setUp(self):
        self.now=0
        self.p=RequestProbe(lambda:self.now)

    def test_new_periodic_poll_does_not_substitute_for_old_response(self):
        self.p.start("before","/api/operations/overview")
        cutoff=self.p.outstanding_at_boundary()
        self.now=1
        self.p.start("after","/api/state")
        self.assertEqual(self.p.waiting(cutoff),{"before"})
        self.p.end("before")
        self.assertFalse(self.p.waiting(cutoff))
        self.assertEqual(set(self.p.live),{"after"})
        self.assertEqual(self.p.peak,2)

    def test_old_request_really_remains_pending_and_age_is_visible(self):
        self.p.start("held","/api/operations/overview")
        self.now=2
        cutoff=self.p.outstanding_at_boundary()
        self.p.start("other","/api/state")
        self.p.end("other")
        self.now=7
        self.assertEqual(self.p.waiting(cutoff),{"held"})
        self.assertEqual(self.p.oldest(),7)
        self.assertEqual(self.p.describe(self.p.waiting(cutoff)),{"/api/operations/overview":7})
        self.p.end("held")
        self.assertEqual(self.p.longest,7)
