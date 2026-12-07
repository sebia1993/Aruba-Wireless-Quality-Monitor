from pathlib import Path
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
