import tempfile
import unittest
from dataclasses import replace

from awqm.analysis import radio_score
from awqm.aos8 import ControllerSnapshot
from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.quality_ledger import QualityLedger
from awqm.storage import Store


class RfAssessmentTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.now = 2000
        self.store = Store(root.name, mode="diagnostic")
        self.view = DiagnosticView(self.store, lambda: self.now)
        ap = "test:02:00:00:00:00:01"
        self.radio = Radio(ap + ":0", ap, "test", "WLC-1", "5GHz", 44,
                           self.now, 78, 5, -95, source="aos8-cli-unvalidated")

    def publish(self, radio, *, current=True, approval=None, quality=None):
        self.store.save(radio)
        receipt = {"status":"unconfigured", "sample_max_age":90} if approval is None else approval
        self.view.publish({"rf_approvals":{"WLC-1":receipt}},
                          [(radio.radio_id, radio.observed_at)] if current else [], quality=quality)
        return self.view.page(token=self.view.token(radio.radio_id))["rows"][0]

    def test_reference_is_transient_and_uses_shared_balanced_policy(self):
        row = self.publish(self.radio)
        expected = {"metric":"utilization", "level":"danger", "threshold":75, "inclusive":True, "points":50}
        display = row["rf_assessment"]
        self.assertEqual((display["mode"], display["score"], display["dominant"]), ("reference", 50, expected))
        self.assertEqual(display["score"], radio_score(self.radio))
        self.assertEqual((row["quality_score"], row["risk_status"], display["risk_evidence"]), (None, "UNKNOWN", None))
        self.assertEqual(display["approval_status"], "unconfigured")
        self.assertEqual((display["checked_at"], display["valid_until"]), (2000, 2021))
        self.assertEqual(self.store.snapshot()["radios"][0]["score"], None)
        self.assertNotIn("rf_assessment", self.view.page(export=True)["rows"][0])

    def test_input_and_identity_reasons(self):
        for fields, reason, inputs in (
            ({"interference":None, "noise":None}, "metrics_missing", ["interference", "noise"]),
            ({"utilization":101}, "metrics_invalid", ["utilization"]),
            ({"complete":False}, "incomplete", []),
            ({"radio_id":"legacy", "ap_id":"legacy"}, "identity_unconfirmed", []),
        ):
            with self.subTest(fields=fields):
                self.now += 1
                row = self.publish(replace(self.radio, observed_at=self.now, **fields))["rf_assessment"]
                self.assertEqual((row["mode"], row["reason"], row["fields"]), ("withheld", reason, inputs))
                self.assertIsNone(row["score"])

    def test_expired_publication_and_profile_specific_sample_window(self):
        r = replace(self.radio, observed_at=self.now-350)
        self.assertEqual(self.publish(r)["rf_assessment"]["reason"], "stale")
        safe = {"status":"unconfigured", "sample_max_age":360}
        self.assertEqual(self.publish(r, approval=safe)["rf_assessment"]["valid_until"], self.now+11)
        self.now += 11
        self.assertEqual(self.view.page()["rows"][0]["rf_assessment"]["reason"], "stale")
        self.now = 2000
        self.publish(self.radio)
        self.now += 21
        self.assertEqual(self.view.page()["rows"][0]["rf_assessment"]["reason"], "stale")

    def test_attested_count_and_expiry(self):
        approval = {"status":"verified", "valid_until":2010, "identity_until":2008, "sample_max_age":90}
        quality = {self.radio.radio_id: {"score":50, "status":"PERSISTENT", "observed_at":2000,
                   "valid_until":2010, "consecutive_bad":3, "consecutive_good":0}}
        report = self.publish(self.radio, approval=approval, quality=quality)["rf_assessment"]
        self.assertEqual((report["mode"], report["score"], report["valid_until"]), ("attested", 50, 2009))
        self.assertEqual(report["risk_evidence"], {"state":"PERSISTENT","consecutive_bad":3,"consecutive_good":0})
        self.now = 2008.75
        report = self.view.page()["rows"][0]["rf_assessment"]
        self.assertEqual((report["mode"], report["valid_until"]-report["checked_at"]), ("attested", .25))
        self.now = 2009
        report = self.view.page()["rows"][0]["rf_assessment"]
        self.assertEqual((report["mode"], report["approval_status"], report["valid_until"]), ("reference", "identity_pending", 2010))
        self.now = 2011
        report = self.view.page()["rows"][0]["rf_assessment"]
        self.assertEqual((report["mode"], report["approval_status"], report["risk_evidence"]), ("reference", "expired", None))

    def test_thresholds_and_largest_deduction(self):
        for metrics, score, metric, level in (
                ((49.9, 9.9, -90), 100, None, None),
                ((50, 10, -80), 50, "utilization", "warning"),
                ((49, 10, -81), 75, "interference", "warning"),
                ((0, 0, -79.9), 80, "noise", "danger"),
                ((50, 30, -79), 25, "interference", "danger"),
                ((75, 30, -79), 0, "utilization", "danger")):
            with self.subTest(metrics=metrics):
                self.now += 1
                radio = replace(self.radio, observed_at=self.now, utilization=metrics[0],
                                interference=metrics[1], noise=metrics[2])
                report = self.publish(radio)["rf_assessment"]
                self.assertEqual(report["score"], score)
                self.assertEqual(radio_score(radio), score)
                dominant = report["dominant"] or {}
                self.assertEqual((dominant.get("metric"), dominant.get("level")), (metric, level))

    def test_stale_or_uncommitted_observation_cannot_generate_reference_score(self):
        self.assertEqual(self.publish(self.radio, current=False)["rf_assessment"]["reason"], "stale")
        radio = replace(self.radio, observed_at=self.now+1)
        self.assertEqual(self.publish(radio)["rf_assessment"]["reason"], "stale")
        self.now += 1
        self.view.publish({"paused":True}, [(radio.radio_id, radio.observed_at)])
        report = self.view.page()["rows"][0]["rf_assessment"]
        self.assertEqual((report["reason"], report["score"]), ("stale", None))

    def test_stored_counts_survive_replay_and_restart_including_hysteresis(self):
        ledger = QualityLedger(self.store)
        for utilization, state, bad, good in (
                (78, "DETECTED", 1, 0), (78, "DETECTED", 2, 0), (78, "PERSISTENT", 3, 0),
                (68, "PERSISTENT", 0, 0), (40, "RECOVERING", 0, 1),
                (40, "RECOVERING", 0, 2), (40, "RESOLVED", 0, 3)):
            self.now += 10
            radio = replace(self.radio, utilization=utilization, observed_at=self.now)
            self.store.save(radio)
            snapshot = ControllerSnapshot(radio.controller, self.now, [], [], [], field_tag="demo-tag",
                                          field_until=9999, field_connection="fixture")
            args = ([radio], [snapshot], self.now, {radio.radio_id:self.now})
            receipt = ledger.evaluate(*args)
            self.assertEqual(receipt, ledger.evaluate(*args))
            ledger = QualityLedger(self.store)
            replayed = ledger.evaluate(*args)
            for key in ("status", "consecutive_bad", "consecutive_good", "score"):
                self.assertEqual(receipt[radio.radio_id][key], replayed[radio.radio_id][key])
            approval = {"status":"verified", "valid_until":9999, "identity_until":9999}
            self.view.publish({"rf_approvals":{radio.controller:approval}},
                              [(radio.radio_id, self.now)], quality=replayed)
            report = self.view.page()["rows"][0]["rf_assessment"]
            self.assertEqual(report["risk_evidence"], {"state":state, "consecutive_bad":bad, "consecutive_good":good})
