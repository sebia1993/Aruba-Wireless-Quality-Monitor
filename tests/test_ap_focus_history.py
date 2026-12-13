from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase

from awqm.ap_focus_history import APFocusHistory, FocusConflict


class APFocusHistoryTests(TestCase):
    def test_desktop_alias_backup_keeps_old_labels_and_rechecks_exact_scope(self):
        import hashlib
        import hmac
        from awqm.ap_alias_backup import decode_alias_backup, encode_alias_backup
        with TemporaryDirectory() as folder:
            h=APFocusHistory(Path(folder)/"focus.db",lambda:100)
            raw_a,raw_b,raw_c=("a"*64,"b"*64,"c"*64)
            ref_a,ref_b,ref_c=("1"*64,"2"*64,"3"*64)
            current={ref_a:raw_a,ref_b:raw_b,ref_c:raw_c}
            sign=lambda proof:hmac.digest(b"private test key",proof,hashlib.sha256).hex()
            h.set_location(raw_a,"북관")
            h.set_location(raw_b,"legacy/private/location")
            h.set_location(raw_c,"유지")
            active=h.track(raw_a,"AP-A","북관","5GHz")
            raw,unsafe=h.export_location_backup(lambda:current)
            self.assertEqual(unsafe,1)
            self.assertEqual(decode_alias_backup(raw),{ref_a:"북관",ref_c:"유지"})
            self.assertNotIn(raw_a.encode(),raw)
            incoming=encode_alias_backup({ref_a:"새 북관",ref_b:"새 남관"})
            plan=h.preview_location_backup(lambda:current,sign,incoming,"replace")
            self.assertEqual((plan["changes"],plan["unavailable"]),(1,1))
            self.assertEqual(h.preview_location_backup(lambda:current,sign,incoming,"merge")["changes"],0)
            with self.assertRaisesRegex(FocusConflict,"stale_ap_alias_backup"):
                h.restore_location_backup(lambda:{ref_a:raw_c,ref_b:raw_b},sign,incoming,"replace",plan["revision"])
            self.assertEqual(h.current(raw_a)["location"],"북관")
            h.set_location(raw_a,"동시 변경")
            with self.assertRaisesRegex(FocusConflict,"stale_ap_alias_backup"):
                h.restore_location_backup(lambda:current,sign,incoming,"replace",plan["revision"])
            fresh=h.preview_location_backup(lambda:current,sign,incoming,"replace")
            self.assertEqual(h.restore_location_backup(lambda:current,sign,incoming,"replace",fresh["revision"]),
                             {"changed":1,"unavailable":1})
            self.assertEqual(h.detail(active["id"])["location"],"새 북관")
            self.assertEqual(h.locations()[raw_b],"legacy/private/location")
            self.assertEqual(h.locations()[raw_c],"유지")

    def test_preview_location_subset_reads_only_requested_fingerprints(self):
        with TemporaryDirectory() as folder:
            h = APFocusHistory(Path(folder)/"focus.db", lambda: 100)
            a, b, c = ("a"*64, "b"*64, "c"*64)
            h.set_location(a, "1층")
            h.set_location(b, "2층")
            self.assertEqual(h.locations_for((b,b,c)), {b:"2층"})
            self.assertEqual(h.locations_for(()), {})
            with self.assertRaises(ValueError):
                h.locations_for(("malformed",))
            with self.assertRaises(ValueError):
                h.locations_for(tuple(f"{i:064x}" for i in range(201)))
            h.set_location(b, "")
            self.assertEqual(h.locations_for((b,)), {})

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

