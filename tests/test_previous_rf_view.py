import json
import tempfile
import unittest
from unittest.mock import patch

from awqm.diagnostic_view import DiagnosticView
from awqm.local_diagnostics import _ReadStore
from awqm.model import Radio
from awqm.radio_observation_status import RADIO_COMMAND
from awqm.search_filters import maintenance_id
from awqm.storage import Store, day_start

NOW = day_start("20261214")+10*3600  # Monday, 10:00 KST.
AP = "site:02:00:00:77:00:01"
RID = AP+":0"
OWNER = "WLC-A"


class PreviousRfView(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(root)
        self.addCleanup(self.store.close)
        self.now = NOW
        self.view = DiagnosticView(self.store, lambda: self.now, selected_controllers=(OWNER,))
        self.token = self.view.token(RID)
        self.store.save_batch([self.radio(NOW-86400, 20), self.radio(NOW-3*86400, 10), self.radio(NOW, 0)])
        self.publish()

    def radio(self, at, utilization):
        return Radio(RID, AP, "AP fixture", OWNER, "5GHz", 44, at,
                     utilization, 2, -94, 0, source="aos8-cli-unvalidated")

    def publish(self, *, blocked=False, excluded=False):
        state = {"radio_observation":{"controllers":{OWNER:{
            "strict_fresh":True,"identified_count":1,"unidentified_count":0,"raw_service_count":1,
            "db_status":"committed","last_db_commit_at":NOW,
            "pipeline":{"connected":True,"blocked":blocked,"generation":1,"radio_worker_instance":"fixture",
                        "commands":{RADIO_COMMAND:{"status":"success","last_success_at":NOW,
                                    "last_success_generation":1,"sample_interval":60,"scheduled_interval":60}}}}}}}
        if excluded:
            state["wips_ap_ids"] = [AP]
        self.view.publish(state, [(RID,NOW)])

    def read(self, **overrides):
        options = {"controller_scope":(OWNER,), "grant":"service-read:fixture-session"}
        return self.view.previous_rf(self.token, **(options | overrides))

    def test_explicit_exact_zero_and_two_comparison_policies(self):
        with patch.object(self.store, "rf_reference_rows", wraps=self.store.rf_reference_rows) as raw:
            self.view.page()
            raw.assert_not_called()
            result = self.read()
            self.assertEqual(result["status"], "observed")
            self.assertEqual(result["metrics"]["utilization"], {"previous":20, "current":0, "delta":-20})
            self.assertEqual(result["baseline_at"], NOW-86400)
            self.assertNotIn(RID, json.dumps(result))
            self.assertNotIn(OWNER, json.dumps(result))
            self.assertEqual(self.read(), result)
            self.assertEqual(raw.call_count, 2)
            self.assertEqual(self.read(previous_weekday=True)["baseline_at"], NOW-3*86400)
            self.assertEqual(self.read(grant="service-read:other-session"), result)
            self.assertEqual(raw.call_count, 6)

    def test_hidden_or_expired_sample_never_uses_cached_result(self):
        self.read()
        with patch.object(self.store, "rf_reference_rows", side_effect=AssertionError("no visible Radio")):
            self.assertEqual(self.read(controller_scope=("WLC-other",))["status"], "current_unavailable")
            self.assertEqual(self.read(maintenance=maintenance_id(self.view, AP))["status"], "current_unavailable")
            self.now += 21
            self.assertEqual(self.read()["status"], "current_unavailable")
            self.now = NOW
            self.publish(blocked=True)
            self.assertEqual(self.read()["status"], "current_unavailable")
            self.publish(excluded=True)
            self.assertEqual(self.read()["status"], "current_unavailable")

    def test_pending_read_is_withheld_and_retryable(self):
        self.view.store = _ReadStore(self.store.root)
        with patch.object(self.view.store, "rf_reference_pending", side_effect=(False, True)):
            self.assertEqual(self.read()["status"], "storage_busy")
        self.assertEqual(self.read()["status"], "observed")

    def test_indexed_pending_ignores_unrelated_receipt_but_withholds_matching_time(self):
        row = self.radio(NOW-86400+1, 26)
        rid, at, payload, day = self.store._encode(row)
        with self.store._db(self.store.root/"core.db") as db:
            db.execute("INSERT INTO pending VALUES(?,?,?,?)", ("different-radio",at,payload,day))
        self.assertEqual(self.read()["status"], "observed")
        with self.store._db(self.store.root/"core.db") as db:
            db.execute("INSERT INTO pending VALUES(?,?,?,?)", (rid,at,payload,day))
        self.assertEqual(self.read(grant="new:session")["status"], "storage_busy")

    def test_context_revoked_while_storage_is_read(self):
        original = self.store.rf_reference_rows

        def revoke(*args):
            result = original(*args)
            self.view.reset_operator_daily_peaks()
            return result

        with patch.object(self.store, "rf_reference_rows", side_effect=revoke):
            self.assertNotEqual(self.read()["status"], "observed")
        self.assertEqual(self.read()["status"], "current_unavailable")

    def test_path_reparse_guard_in_dedicated_reader(self):
        actual = self.store.root/"radio_20261213.db"
        moved = actual.with_name("retired.db")
        actual.rename(moved)
        try:
            actual.symlink_to(moved)
        except (OSError, NotImplementedError):
            self.skipTest("symlink fixture not supported")
        with self.assertRaisesRegex(ValueError, "reparse"):
            self.store.rf_reference_rows(RID, OWNER, NOW-86400, NOW-86400+1)
