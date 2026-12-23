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

    def hold(self, owner="owner-context"):
        from awqm.registration_review_hold import ReviewSessionHold
        from unittest.mock import Mock
        release = Mock()
        held = ReviewSessionHold(owner, seconds=30, capacity=len(self.hosts), close_unconfirmed=release)
        self.addCleanup(held.close)
        session = Mock(host_key_fingerprint=self.proof)
        self.assertTrue(held.retain(self.hosts[0], self.proof, "verified_wlc", session))
        return held, session

    def test_only_the_exact_receipt_owner_can_transfer_a_bound_review_hold(self):
        hold, session = self.hold()
        view = self.book.issue(**self.input, entries=self.entries, hold=hold)
        self.assertNotIn("hold", view)
        args = dict(self.input, receipt=view["receipt"])
        self.assertIsNone(self.book.consume_for_collection(**dict(args, owner="other")))
        session.close.assert_not_called()
        self.assertEqual(self.book.consume_for_collection(**args), (self.entries, hold))
        self.assertIsNone(self.book.consume_for_collection(**args))
        session.close.assert_not_called()

    def test_expiry_change_cancel_or_legacy_consume_closes_bound_transport_once(self):
        for reason in ("expired", "changed", "cancelled", "store-only", "superseded"):
            with self.subTest(reason=reason):
                self.now = 10
                hold, session = self.hold()
                view = self.book.issue(**self.input, entries=self.entries, hold=hold)
                args = dict(self.input, receipt=view["receipt"])
                if reason == "expired":
                    self.now = 50
                    self.assertIsNone(self.book.consume_for_collection(**args))
                elif reason == "changed":
                    self.assertIsNone(self.book.consume_for_collection(**dict(args, revision=5)))
                elif reason == "cancelled":
                    self.book.cancel(self.input["owner"])
                    self.assertIsNone(self.book.consume_for_collection(**args))
                elif reason == "store-only":
                    self.assertEqual(self.book.consume(**args), self.entries)
                else:
                    self.book.issue(**self.input, entries=self.entries)
                    self.assertIsNone(self.book.consume_for_collection(**args))
                session.close.assert_called_once_with()

    def test_hold_with_different_owner_or_role_is_not_receipted(self):
        hold, _ = self.hold("other-owner")
        with self.assertRaises(ValueError):
            self.book.issue(**self.input, entries=self.entries, hold=hold)
        hold, _ = self.hold()
        with self.assertRaises(ValueError):
            self.book.issue(**self.input, entries=(("verified_mm",self.proof),self.entries[1]), hold=hold)
