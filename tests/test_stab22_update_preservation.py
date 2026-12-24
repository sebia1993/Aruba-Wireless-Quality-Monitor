"""05-C offline package-switch fixture: a pending observation must block update."""
from contextlib import closing
from dataclasses import replace
import sqlite3
import unittest
from unittest.mock import patch

from awqm.model import Radio
from awqm.storage import Store
from awqm.program_switch import apply
from awqm.package_stage import digest
from awqm.rf_quality_policy import RFQualityPolicy,save_rf_quality_policy,load_rf_quality_policy
from test_update_snapshot import SnapshotTests

class UpdatePreservationTests(unittest.TestCase):
    setUp=SnapshotTests.setUp
    guard=SnapshotTests.guard
    prepare=SnapshotTests.prepare

    def test_staged_observation_recovery_before_offline_switch(self):
        save_rf_quality_policy(self.state,RFQualityPolicy(util_watch=55),now=1001)
        row=Radio("r:0","r","DEMO","w1","5GHz",44,1060,50,5,-94,source="aos8-cli-unvalidated")
        with patch.object(self.store,"recover",side_effect=RuntimeError("synthetic interrupted before recovery")):
            with self.assertRaises(RuntimeError):
                self.store.save_cycle([row])
        self.assertEqual(self.store.pending_count(),1)
        self.store.close()
        # Guarded preparation rejects unacknowledged staged work, no candidate installed.
        with self.assertRaises(RuntimeError):
            self.prepare()
        self.assertFalse(self.dest.exists())
        self.assertEqual((self.installed/"AWQM.exe").read_bytes(),b"old")
        with Store(self.state/"data",mode="diagnostic") as recovered:
            self.assertEqual(recovered.pending_count(),0)
            self.assertEqual(recovered.last_saved_observation(),1060)
        self.prepare()
        result=apply(self.installed,self.state,self.dest,"test",self.archive,digest(self.archive),self.guard)
        self.assertEqual(result["status"],"candidate_installed_service_not_started")
        self.assertEqual((self.installed/"AWQM.exe").read_bytes(),b"new")
        self.assertEqual((self.state/"config/service.json").read_text(),'{"fixture":true}')
        self.assertEqual((self.state/"secrets/fixture.dpapi").read_bytes(),b"synthetic encrypted placeholder")
        self.assertEqual(load_rf_quality_policy(self.state).util_watch,55)
        with Store(self.state/"data",mode="diagnostic") as reopened:
            self.assertEqual(reopened.pending_count(),0)
            self.assertEqual(reopened.last_saved_observation(),1060)
            raw=[]
            for part in reopened.root.glob("radio_*.db"):
                with closing(sqlite3.connect(part)) as db:
                    raw.extend(db.execute("SELECT radio_id,observed_at FROM radio_raw").fetchall())
            self.assertEqual(sorted(raw),[("r:0",1000),("r:0",1060)])
        print("OFFLINE-UPDATE",result["status"],"raw keys",sorted(raw),"policy",55,flush=True)
