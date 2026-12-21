"""Keep pre-save registration evidence tied to a single confirmed app action."""
import unittest

from awqm.registration_preview import RegistrationPreviewReceipts


class PreviewReceipt(unittest.TestCase):
    def setUp(self):
        self.now=10.
        self.book=RegistrationPreviewReceipts(clock=lambda:self.now,ttl=30)
        self.hosts=("192.0.2.1","2001:db8::1")
        self.proof="SHA256:"+"A"*43
        self.entries=(("verified_wlc",self.proof),("not_attempted",None))
        self.input=dict(owner="owner-context",revision=4,account_revision=b"fixture-0",
                        hosts=self.hosts,username="fixture",password="fixture-not-real",remember=False)

    def test_status_view_is_redacted_and_consume_preserves_only_verified_proof(self):
        view=self.book.issue(**self.input,entries=self.entries)
        self.assertEqual(view["statuses"],["verified_wlc","not_attempted"])
        self.assertNotIn(self.proof,repr(view))
        self.assertNotIn(self.input["password"],repr(view))
        self.assertIsNone(self.book.consume(**{**self.input,"owner":"second-context"},receipt=view["receipt"]))
        self.assertEqual(self.book.consume(**self.input,receipt=view["receipt"]),self.entries)
        self.assertIsNone(self.book.consume(**self.input,receipt=view["receipt"]))

    def test_changed_registration_intent_invalidates_preview(self):
        for key,value in {"hosts":self.hosts[::-1],"revision":5,"username":"alternate",
                          "password":"changed-fixture","remember":True,"account_revision":b"fixture-1"}.items():
            with self.subTest(field=key):
                receipt=self.book.issue(**self.input,entries=self.entries)["receipt"]
                self.assertIsNone(self.book.consume(**{**self.input,key:value},receipt=receipt))
                self.assertIsNone(self.book.consume(**self.input,receipt=receipt))

    def test_expiry_replacement_and_cancellation_do_not_reuse_old_evidence(self):
        receipt=self.book.issue(**self.input,entries=self.entries)["receipt"]
        self.now=40.
        self.assertIsNone(self.book.consume(**self.input,receipt=receipt))
        older=self.book.issue(**self.input,entries=self.entries)["receipt"]
        newer=self.book.issue(**self.input,entries=self.entries)["receipt"]
        self.assertIsNone(self.book.consume(**self.input,receipt=older))
        self.book.cancel("owner-context")
        self.assertIsNone(self.book.consume(**self.input,receipt=newer))

    def test_only_freshly_authenticated_entries_may_keep_a_fingerprint(self):
        for entries in ((("verified_wlc",None),("not_attempted",None)),
                        (("auth_failed",self.proof),("not_attempted",None)),
                        (("internal-raw-error",None),("not_attempted",None))):
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                self.book.issue(**self.input,entries=entries)

    def test_display_identity_receipt_does_not_promote_it_to_field_verified(self):
        entries=(("identified_mm",self.proof),("identified_wlc",self.proof))
        view=self.book.issue(**self.input,entries=entries)
        self.assertEqual(view["statuses"],["identified_mm","identified_wlc"])
        self.assertNotIn(self.proof,repr(view))
        self.assertEqual(self.book.consume(**self.input,receipt=view["receipt"]),entries)
