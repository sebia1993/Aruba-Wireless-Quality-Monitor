from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase

from awqm.ap_focus_history import APFocusHistory, FocusConflict


class APFocusHistoryTests(TestCase):
    def test_cross_band_one_run_notes_latest_edit_and_local_reopen(self):
        with TemporaryDirectory() as folder:
            now = [100]
            path = Path(folder)/"focus.db"
            clock = lambda: now[0]
            h=APFocusHistory(path,clock)
            a=h.track("a"*64,"TEST-AP","회의실","5GHz")
            self.assertEqual(h.track("a"*64,"TEST-AP","회의실","2.4GHz"),a)
            after=h.note(a["id"],"first","affected")
            h.note(a["id"],"corrected","resolved",note_id=after["notes"][0]["id"])
            self.assertEqual(h.note(a["id"],"later note")["impact"],"resolved")
            now[0]+=60
            ended=h.finish(a["id"],final={"down":0,"up":0,"at":now[0]})
            self.assertEqual(ended["final_down"],0)
            with self.assertRaises(FocusConflict):
                h.finish(a["id"])
            restored=APFocusHistory(path,clock)
            article=restored.note(a["id"],"postmortem")
            self.assertEqual(article["notes"][-1]["impact"],"resolved")
            self.assertEqual([r["id"] for r in restored.list(ended=True,query="POSTMORTEM",impact="resolved")["rows"]],[a["id"]])
            self.assertEqual(restored.list(ended=True,query="회의실")["rows"][0]["band"],"5GHz")
            self.assertEqual(restored.list()["rows"],[])

    def test_controller_filter_and_legacy_db_migration(self):
        with TemporaryDirectory() as folder:
            now = [200]
            path = Path(folder) / "legacy_focus.db"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute(
                    "CREATE TABLE episode("
                    "id INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL, label TEXT NOT NULL, location TEXT NOT NULL,"
                    "band TEXT NOT NULL, started INTEGER NOT NULL, ended INTEGER,"
                    "provider_generation INTEGER, provider_epoch TEXT, final_down REAL, final_up REAL, final_at INTEGER)"
                )
                db.execute(
                    "INSERT INTO episode(fingerprint,label,location,band,started) VALUES(?,?,?,?,?)",
                    ("b" * 64, "OLD-AP", "G0", "5GHz", 100),
                )
            h = APFocusHistory(path, lambda: now[0])
            a = h.track("c" * 64, "AP-1", "G1", "5GHz", controller="WLC-A")
            b = h.track("d" * 64, "AP-2", "G2", "2.4GHz", controller="WLC-B")
            self.assertEqual(a["controller"], "WLC-A")
            self.assertEqual(b["controller"], "WLC-B")
            self.assertEqual([r["id"] for r in h.list(controller="WLC-A")["rows"]], [a["id"]])
            self.assertEqual([r["id"] for r in h.list(controller="WLC-B")["rows"]], [b["id"]])
            self.assertEqual(len(h.list()["rows"]), 3)
            h.finish(a["id"])
            self.assertEqual([r["id"] for r in h.list(ended=True, controller="WLC-A")["rows"]], [a["id"]])
            self.assertEqual(h.list(ended=True, controller="WLC-B")["rows"], [])

