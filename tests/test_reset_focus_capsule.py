from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase

from awqm.ap_focus_history import APFocusHistory
from awqm.data_reset import Mode,preview
from awqm.data_reset_fence import RecoveryRequired
from awqm.reset_focus_capsule import FOCUS_HISTORY,decode_focus_observation_capsule,render_focus_observation_capsule
from awqm.reset_backup_logical import review_reset_backup_coverage
from awqm.windows_reset_backup import _approved_sources


class APFocusBackupCapsuleTests(TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))/"AWQM"/"desktop"
        (self.root/"data").mkdir(parents=True)
        self.path=self.root/FOCUS_HISTORY
        APFocusHistory(self.path,lambda:10)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO episode VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (10,"raw-ap-private","operator fixture label","private site","5GHz","192.0.2.12",
                        100,200,4,"raw-provider",12.5,15,190))
            db.execute("INSERT INTO episode VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (20,"other-private","other title","other private site","2.4GHz","192.0.2.13",
                        200,None,None,None,None,None,None))
            db.execute("INSERT INTO note VALUES (?,?,?,?,?,?)",(1,10,"private fixture note","affected",110,None))
            db.execute("INSERT INTO ap_location VALUES (?,?)",("raw-ap-private","private secret place"))

    def test_actual_app_schema_projects_observations_only_and_preserves_operator_relations(self):
        before=self.path.read_bytes()
        doc=render_focus_observation_capsule(self.path)
        self.assertEqual(decode_focus_observation_capsule(doc)["observations"],
                        [[1,2,"5GHz",100,200,4,1,12.5,15.0,190,True],
                         [2,1,"2.4GHz",200,None,None,None,None,None,None,False]])
        for secret in (b"raw-ap-private", b"raw-provider", b"operator fixture label", b"private site",
                       b"192.0.2.",b"fixture note",b"private secret place"):
            self.assertNotIn(secret,doc)
        self.assertEqual(self.path.read_bytes(),before)
        self.assertEqual(render_focus_observation_capsule(self.path),doc)
        with self.assertRaises(RecoveryRequired):
            decode_focus_observation_capsule(doc.replace(b"12.5",b"99.0"))

    def test_preview_excludes_notes_and_native_backed_reset_still_refuses_mixed(self):
        plan=preview(self.root,"desktop",Mode.HISTORY)
        coverage=review_reset_backup_coverage(plan)
        self.assertTrue(coverage.public()["focus_observations_exclude_notes"])
        self.assertEqual(coverage.public()["focus_observations_restore"],"offline_review_only")
        self.assertEqual(tuple(x[0] for x in _approved_sources(
            plan,allow_registry_projection=True)),(FOCUS_HISTORY,))
        with self.assertRaises(RecoveryRequired):
            _approved_sources(plan)
        (self.root/"data"/"core.db").write_bytes(b"unsupported mixed core")
        from awqm.reset_core_hang_capsule import CORE_HISTORY, render_core_hang_capsule
        with self.assertRaises(RecoveryRequired):
            render_core_hang_capsule(self.root/CORE_HISTORY, CORE_HISTORY)

    def test_unknown_schema_blocks_without_opening_other_fields(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE episode ADD COLUMN unexpected TEXT")
        with self.assertRaises(RecoveryRequired):
            render_focus_observation_capsule(self.path)
