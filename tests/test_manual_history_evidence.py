"""Actual guarded backup and RF-dependency reads using temporary stores."""
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from awqm.maintenance import verified_backup
from awqm.manual_history_evidence import inspect_aggregate_deletion_evidence
from awqm.storage import AGG_SCHEMA, Store, day_start
from awqm.quality_ledger import QualityLedger


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.directory=Path(self.enterContext(TemporaryDirectory()))
        self.live=self.directory/"live"
        self.snapshot=self.directory/"snapshot"
        self.day="20261111"
        self.epoch=day_start(self.day)
        with Store(self.live,mode="diagnostic") as store:
            QualityLedger(store)
            with closing(sqlite3.connect(self.live/"radio_1h_202611.db")) as db:
                db.execute(AGG_SCHEMA)
                db.execute("INSERT INTO radio_aggregate VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (self.epoch,"radio","epoch","5",36,"fixture",1,1,0,2.,2.,2.,2.,2.,2.,None,None,None,0))
                db.commit()
            with store._db(self.live/"core.db") as db:
                db.execute("INSERT INTO aggregate_manifest VALUES (?,1,1,1,1)",(self.day,))
            verified_backup(store,self.snapshot,include_aggregates=True,usage=lambda p:SimpleNamespace(total=10**12,free=10**11))
        for path in list(self.live.glob("*.db")):
            with closing(sqlite3.connect(path)) as db:
                db.execute("PRAGMA journal_mode=DELETE").fetchone()

    def inspect(self, **kwargs):
        return inspect_aggregate_deletion_evidence(self.live,self.snapshot,self.day,"hourly",
            expected_rows=1,authorized=kwargs.pop("authorized",lambda:True),**kwargs)

    def test_exact_readback_matches_but_is_not_writer_or_all_incident_authority(self):
        evidence=self.inspect()
        self.assertTrue(evidence.exact_backup)
        self.assertTrue(evidence.no_pending)
        self.assertTrue(evidence.no_rebuild)
        self.assertTrue(evidence.no_rf_dependency)
        self.assertFalse(hasattr(evidence,"no_incident_dependency"))

    def test_matches_count_but_not_values_no_longer_valid_backup_for_selected_day(self):
        with closing(sqlite3.connect(self.live/"radio_1h_202611.db")) as db:
            db.execute("UPDATE radio_aggregate SET utilization_sum=42");db.commit()
        self.assertFalse(self.inspect().exact_backup)

    def test_verified_backup_hash_tamper_or_revoked_authority_never_admitted(self):
        self.assertFalse(self.inspect(authorized=lambda:False).exact_backup)
        with (self.snapshot/"radio_1h_202611.db").open("ab") as out:
            out.write(b"tamper")
        self.assertFalse(self.inspect().exact_backup)

    def test_raw_data_or_missing_retirement_evidence_blocks_no_rebuild_proof(self):
        (self.live/f"radio_{self.day}.db").touch()
        self.assertFalse(self.inspect().no_rebuild)
        (self.live/f"radio_{self.day}.db").unlink()
        with closing(sqlite3.connect(self.live/"core.db")) as db:
            db.execute("UPDATE aggregate_manifest SET retired=0");db.commit()
        self.assertFalse(self.inspect().no_rebuild)

    def test_exact_closed_empty_raw_shard_after_retirement_is_not_rebuild_source(self):
        from awqm.storage import RAW_SCHEMA
        raw=self.live/f"radio_{self.day}.db"
        with closing(sqlite3.connect(raw)) as db:
            db.execute(RAW_SCHEMA);db.commit()
        self.assertTrue(self.inspect().no_rebuild)
        with closing(sqlite3.connect(raw)) as db:
            db.execute("INSERT INTO radio_raw VALUES(?,?,?)",("fixture",self.epoch,"{}"));db.commit()
        self.assertFalse(self.inspect().no_rebuild)

    def test_independent_incident_overlap_holds_even_if_backup_rows_match(self):
        with closing(sqlite3.connect(self.live/"core.db")) as db:
            db.execute("INSERT INTO rf_incidents VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("fixture","r","scope","ap","wlc","5",self.epoch,self.epoch+30,
                 None,None,"DETECTED",1,"{}"))
            db.commit()
        evidence=self.inspect()
        self.assertTrue(evidence.exact_backup)
        self.assertFalse(evidence.no_rf_dependency)

    def test_pending_writes_deny_even_when_exact_backup_matches(self):
        with closing(sqlite3.connect(self.live/"core.db")) as db:
            db.execute("INSERT INTO pending VALUES (?,?,?,?)",("fixture",self.epoch,"{}",self.day))
            db.commit()
        evidence=self.inspect()
        self.assertTrue(evidence.exact_backup)
        self.assertFalse(evidence.no_pending)
