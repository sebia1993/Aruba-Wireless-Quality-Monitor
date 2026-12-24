"""Surgical history clearing leaves authored notes and no active old values."""
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from awqm.ap_focus_history import APFocusHistory
from awqm.data_reset_history import clear_focus_history
from awqm.uninstall_scope import ScopeUnsafe


class FocusMixedLedger(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"ap-focus.db"
        APFocusHistory(self.path,lambda:100)
        db=sqlite3.connect(self.path)
        self.db=db
        self.addCleanup(db.close)
        db.execute("PRAGMA foreign_keys=ON")
        for n in (1,2):
            db.execute("""INSERT INTO episode(id,fingerprint,label,location,band,started,provider_generation,
                provider_epoch,final_down,final_up,final_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (n,f"AP-{n}",f"fixture-{n}","site","5GHz",42,2,"epoch",29.,44.,88))
        db.execute("INSERT INTO note(episode_id,text,impact,created) VALUES(1,'synthetic note','unknown',66)")
        db.execute("INSERT INTO ap_location VALUES('AP-1','kept')")
        db.commit()

    def test_notes_and_location_survive_but_no_old_provider_or_stats_remain(self):
        db=self.db
        db.execute("BEGIN IMMEDIATE")
        clear_focus_history(db)
        clear_focus_history(db)
        db.commit()
        self.assertEqual(db.execute("SELECT id,ended,provider_generation,provider_epoch,final_down,final_up,final_at FROM episode").fetchall(),
                         [(1,42,None,None,None,None,None)])
        self.assertEqual(db.execute("SELECT text FROM note").fetchall(),[("synthetic note",)])
        self.assertEqual(db.execute("SELECT location FROM ap_location").fetchall(),[("kept",)])
        self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(),[])

    def test_unreviewed_trigger_fails_closed_before_changes(self):
        db=self.db
        db.execute("CREATE TRIGGER future AFTER UPDATE ON episode BEGIN DELETE FROM ap_location; END")
        db.execute("BEGIN IMMEDIATE")
        with self.assertRaises(ScopeUnsafe):
            clear_focus_history(db)
        db.rollback()
        self.assertEqual(db.execute("SELECT COUNT(*) FROM episode").fetchone()[0],2)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM ap_location").fetchone()[0],1)
