import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from awqm.restore_resume_offer import RestoreResumeOffer


class RestoreResumeOfferTests(TestCase):
    def test_only_successful_restore_publishes_one_use_fresh_review(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp); root.joinpath('config').mkdir()
            old=RestoreResumeOffer(root,binding=lambda:'owner-a',revision=lambda:1,profile_binding=lambda ids:'scope-a')
            self.assertEqual(old.capture('session-a',('WLC-1','WLC-3')),2)
            self.assertIsNone(old.status())
            self.assertFalse(old.publish('other-session',2))
            self.assertTrue(old.publish('session-a',2))
            self.assertIsNone(old.status()) # not a post-restart selection yet
            fresh=RestoreResumeOffer(root,binding=lambda:'owner-a',revision=lambda:2,profile_binding=lambda ids:'scope-a')
            offer=fresh.status()
            self.assertEqual(offer['targets'],['WLC-1','WLC-3'])
            self.assertFalse(offer['start_automatically'])
            self.assertIsNone(fresh.consume(offer['receipt'],approved=False))
            self.assertEqual(fresh.consume(offer['receipt'],approved=True),['WLC-1','WLC-3'])
            self.assertIsNone(fresh.status())
            self.assertIsNone(fresh.consume(offer['receipt'],approved=True))

    def test_wrong_revision_owner_scope_and_cancellation_never_offer(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp); root.joinpath('config').mkdir()
            old=RestoreResumeOffer(root,binding=lambda:'owner-a',revision=lambda:1,profile_binding=lambda ids:'scope-a')
            old.capture('session-a',('WLC-1',)); old.cancel('session-a')
            self.assertFalse(old.publish('session-a',2))
            old.capture('session-a',('WLC-1',)); self.assertTrue(old.publish('session-a',2))
            for owner,revision,scope in [('owner-b',2,'scope-a'),('owner-a',3,'scope-a'),('owner-a',2,'scope-b')]:
                fresh=RestoreResumeOffer(root,binding=lambda:owner,revision=lambda:revision,profile_binding=lambda ids:scope)
                self.assertIsNone(fresh.status())
            payload=json.loads((root/'config/restore-resume-offer.json').read_text())
            self.assertEqual(set(payload),{'version','owner','revision','targets','scope','receipt'})
