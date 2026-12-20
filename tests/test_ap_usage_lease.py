import unittest
from awqm.ap_detail_cycle import DetailCycle, PollPolicy
from awqm.ap_detail_evidence import AP

class TemporaryUsageLeaseTests(unittest.TestCase):
    def setUp(self):
        self.now=100
        self.ap=AP("cluster","physical")
        self.c=DetailCycle(PollPolicy(1,2,60,180,3600,30,10,120),None,
                           lambda:self.now,permitted=lambda ap,c:c=="wlc")

    def test_temporary_reuses_the_job_without_extending_and_requires_owner(self):
        generation,owned=self.c.designate_usage(self.ap,"wlc","session:owner")
        self.assertTrue(owned)
        for now in range(120,201,20):
            self.now=now
            self.c.read_usage(self.ap,"wlc",generation,"session:owner",100,400)
        self.assertEqual(self.c.designate_usage(self.ap,"wlc","session:other"),(generation,False))
        self.assertFalse(self.c.cancel_usage(self.ap,"wlc",generation,"session:other"))
        self.assertFalse(self.c.extend(self.ap,generation))
        for now in range(220,400,20):
            self.now=now
            self.c.read_usage(self.ap,"wlc",generation,"session:owner",100,400)
        self.now=399
        self.assertTrue(self.c.current(self.ap,"wlc",generation))
        self.now=400
        self.assertFalse(self.c.current(self.ap,"wlc",generation))

    def test_existing_manual_job_can_be_viewed_but_not_cancelled(self):
        generation=self.c.designate(self.ap,"wlc","manual")
        self.assertEqual(self.c.designate_usage(self.ap,"wlc","session:owner"),(generation,False))
        self.assertFalse(self.c.cancel_usage(self.ap,"wlc",generation,"session:owner"))
        self.now=400
        self.assertTrue(self.c.current(self.ap,"wlc",generation))
