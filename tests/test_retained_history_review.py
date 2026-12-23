"""Candidate read-only recovery projection; synthetic files, no shipping route."""
from contextlib import closing
from importlib.util import find_spec
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from awqm.data_reset_history import clear_core_hang_history
from awqm.hang_store import HangStore
from awqm.storage import Store
from test_hang_store import AP, OTHER, sample

class RetainedHistoryReviewTest(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)/"AWQM"/"desktop"
        (self.root/"data").mkdir(parents=True)
        self.path=self.root/"data"/"core.db"

    def reader(self):
        self.assertIsNotNone(find_spec("awqm.retained_history_review"), "retained operator reader is absent")
        from awqm.retained_history_review import retained_history,RetainedHistoryUnavailable
        return retained_history,RetainedHistoryUnavailable

    def seed_archive(self):
        with closing(Store(self.path.parent,recover=False)) as store:
            hang=HangStore(store,clock=lambda:150)
            hang.record_observation(sample())
            hang.record_observation(sample(run="other",ap_key=OTHER))
            hang.operator_action(dict(request_id="manual-report-secret",action_type="REPORT",ap_key=AP,
                                      symptom_type="DATA_STALL",note="canary-note",last_ok_step="canary-cli",
                                      action_utc=101),actor="canary-actor")
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            clear_core_hang_history(db)
            db.commit()
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            db.execute("PRAGMA journal_mode=DELETE")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reset_retained_actions").fetchone(),(1,))
            self.assertEqual(db.execute("SELECT created FROM reset_retained_actions").fetchone(),(150.0,))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM hang_events").fetchone(),(0,))

    def test_actual_archived_hang_projection_omits_private_fields_and_does_not_modify_source(self):
        self.seed_archive()
        read,_=self.reader()
        before=self.path.read_bytes()
        output=read(self.root,"actions",authorized=lambda:True)
        self.assertEqual(output,{"records":[{"kind":"hang_action","category":"REPORT","at":150}],"more":False})
        result=json.dumps(output)
        for canary in ("canary-note","canary-cli","canary-actor","manual-report-secret",AP):
            self.assertNotIn(canary,result)
        self.assertEqual(self.path.read_bytes(),before)

    def test_missing_archive_is_empty_but_wal_and_reset_fence_are_unavailable(self):
        read,error=self.reader()
        self.assertEqual(read(self.root,"actions",authorized=lambda:True),{"records":[],"more":False})
        self.seed_archive()
        for suffix in ("-wal","-shm","-journal"):
            sibling=self.path.with_name(self.path.name+suffix)
            sibling.write_bytes(b"fixture")
            with self.assertRaises(error):
                read(self.root,"actions",authorized=lambda:True)
            sibling.unlink()
        (self.root/".awqm-reset-pending.json").write_text("{}")
        with self.assertRaises(error):
            read(self.root,"actions",authorized=lambda:True)

    def test_refuses_unauthorized_or_view_and_unexpected_group(self):
        read,error=self.reader()
        for group,auth in (("actions",False),("raw",True)):
            with self.assertRaises(error):
                read(self.root,group,authorized=lambda:auth)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE VIEW reset_retained_actions AS SELECT 'hang' kind,'REPORT' action,42 created")
        before=self.path.read_bytes()
        with self.assertRaises(error):
            read(self.root,"actions",authorized=lambda:True)
        self.assertEqual(self.path.read_bytes(),before)

    def test_refuses_late_revocation_without_touching_archive(self):
        self.seed_archive()
        read,error=self.reader()
        calls=0
        def revoked():
            nonlocal calls
            calls+=1
            return calls < 3
        before=self.path.read_bytes()
        with self.assertRaises(error):
            read(self.root,"actions",authorized=revoked)
        self.assertEqual(self.path.read_bytes(),before)

    def test_bounded_projection_and_unknown_enum_never_escape(self):
        self.seed_archive()
        with closing(sqlite3.connect(self.path)) as db:
            db.executemany("INSERT INTO reset_retained_actions VALUES(?,?,?,?,?,?,?,?,?)",[
                ("rf","private-"+str(i),"fixture","private-target","private-category",
                 "private-actor","private-note",200+i,"{}") for i in range(52)])
            db.commit()
        read,_=self.reader()
        output=read(self.root,"actions",authorized=lambda:True)
        self.assertEqual(len(output["records"]),50)
        self.assertTrue(output["more"])
        self.assertTrue(all(r["category"] is None for r in output["records"]))
        self.assertNotIn("private-",json.dumps(output))
