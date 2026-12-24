from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from awqm.ap_focus_history import APFocusHistory
from awqm.data_reset_fence import RecoveryRequired
from awqm.reset_focus_restorable import export_closed_focus, restore_closed_focus


class FocusRestoreTest(unittest.TestCase):
    def test_real_observations_round_trip_with_known_identity_and_no_operator_data(self):
        with TemporaryDirectory() as td:
            path = Path(td)/"ap-focus.db"
            now = [100]
            focus = APFocusHistory(path, lambda: now[0])
            fp = "a"*64
            episode = focus.track(fp, "fixture-secret-label", "fixture-secret-loc", "5GHz",
                                  controller="fixture-secret-host", generation=2, epoch="fixture-secret-epoch")
            focus.note(episode["id"], "fixture-secret-note")
            now[0] = 200
            focus.finish(episode["id"], final={"down": 15.5, "up": 21.5, "at": 180})
            focus.track(fp, "active", "", "5GHz")
            original = path.read_bytes()
            raw = export_closed_focus(path)
            self.assertNotIn(b"fixture-secret", raw)
            self.assertEqual(path.read_bytes(), original)
            with closing(sqlite3.connect("")) as dest:
                proof = restore_closed_focus(raw, dest)
                self.assertEqual(proof["count"], 1)
                self.assertEqual(dest.execute("SELECT episode_id,ap_fingerprint,band,started,ended,"
                    "final_down,final_up,final_at,had_operator_note FROM focus_observations").fetchall(),
                    [(episode["id"],fp,"5GHz",100,200,15.5,21.5,180,1)])
                self.assertEqual(dest.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                with self.assertRaises(RecoveryRequired):
                    restore_closed_focus(raw,dest)
            with closing(sqlite3.connect("")) as dest:
                with self.assertRaises(RecoveryRequired):
                    restore_closed_focus(raw.replace(b"15.5",b"16.5"),dest)
                self.assertEqual(dest.execute("SELECT * FROM sqlite_schema").fetchall(), [])
            with closing(sqlite3.connect(path)) as live:
                with self.assertRaises(RecoveryRequired):
                    restore_closed_focus(raw,live)
