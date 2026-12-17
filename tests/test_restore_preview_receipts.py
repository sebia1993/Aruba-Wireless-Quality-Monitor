import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from awqm.restore_preview_receipts import RestorePreviewError, RestorePreviewReceipts


class RestorePreviewReceiptTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.store = RestorePreviewReceipts(clock=lambda: self.now, ttl=5)
        self.scope = ("desktop", "lab-view")
        self.raw = b'{"settings": 1}'
        self.sections = ["areas", "rf_policy"]
        self.revision = "lab-revision-a"
        self.writes = 0

    def issue(self):
        return self.store.issue(self.scope, self.raw, "merge", self.sections, self.revision)

    def write(self):
        self.writes += 1
        return {"ok": True, "applied": ["areas"]}

    def apply(self, token, **changes):
        args = {"scope": self.scope, "raw": self.raw, "mode": "merge", "sections": self.sections,
                "current_revision": lambda: self.revision, "perform": self.write}
        args.update(changes)
        return self.store.apply(token, **args)

    def test_digest_mode_sections_and_session_have_to_match(self):
        token = self.issue()
        for changed in ({"raw": b'{"settings":1}'}, {"mode": "replace"}, {"sections": ["areas"]},
                        {"scope": ("desktop", "other-view")}, {"scope": ("service", "lab-view")}):
            with self.subTest(changed=changed), self.assertRaises(RestorePreviewError):
                self.apply(token, **changed)
        self.assertEqual(self.writes, 0)
        self.assertEqual(self.apply(token, sections=list(reversed(self.sections)))["applied"], ["areas"])

    def test_changed_revision_and_expired_preview_do_not_write(self):
        stale = self.issue()
        self.revision = "lab-revision-b"
        with self.assertRaisesRegex(RestorePreviewError, "restore_preview_stale"):
            self.apply(stale)
        expired = self.issue()
        self.now += 5
        with self.assertRaisesRegex(RestorePreviewError, "restore_preview_required"):
            self.apply(expired)
        self.assertEqual(self.writes, 0)

    def test_retry_returns_first_receipt_without_writing_twice(self):
        token = self.issue()
        result = self.apply(token)
        result["applied"].append("untrusted-mutation")
        self.revision = "changed-by-the-first-write"
        repeated = self.apply(token)
        self.assertEqual(repeated["applied"], ["areas"])
        self.assertEqual(self.writes, 1)

    def test_ambiguous_write_failure_is_never_retried(self):
        token = self.issue()
        def partial():
            self.writes += 1
            raise RuntimeError("test interruption")
        with self.assertRaisesRegex(RuntimeError, "test interruption"):
            self.apply(token, perform=partial)
        with self.assertRaisesRegex(RestorePreviewError, "restore_preview_already_attempted"):
            self.apply(token)
        self.assertEqual(self.writes, 1)

    def test_simultaneous_identical_apply_is_single_write(self):
        token = self.issue()
        entered, release = threading.Event(), threading.Event()
        def blocking():
            entered.set()
            if not release.wait(2):
                raise RuntimeError("test barrier timed out")
            return self.write()
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.apply, token, perform=blocking)
            self.assertTrue(entered.wait(2))
            second = pool.submit(self.apply, token)
            release.set()
            self.assertEqual(first.result(2), second.result(2))
        self.assertEqual(self.writes, 1)

    def test_empty_or_duplicate_selections_not_previewable(self):
        for selections in ([], ["areas", "areas"], "areas"):
            with self.subTest(selections=selections), self.assertRaises(RestorePreviewError):
                self.store.issue(self.scope, self.raw, "merge", selections, self.revision)
