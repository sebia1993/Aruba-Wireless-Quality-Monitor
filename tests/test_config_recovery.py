import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from awqm.device_profiles import Profiles
from awqm.internal_diagnostics import reset_suppressed_exceptions, suppressed_exception_snapshot


class DisplayConfigRecovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "devices.sqlite3"
        self.profiles = Profiles(self.root)
        reset_suppressed_exceptions()
        self.addCleanup(reset_suppressed_exceptions)

    def _corrupt(self, value):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE display_preferences SET preferences=? WHERE id=1", (value,))

    def test_corrupt_state_uses_latest_verified_cosmetic_preferences(self):
        self.profiles.set_display_preferences({"theme": "light", "collapsed": True})
        broken = "{not readable and never returned"
        self._corrupt(broken)
        self.assertEqual(Profiles(self.root).display_preferences(), {"theme": "light", "collapsed": True})
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT preferences FROM display_preferences").fetchone()[0], broken)
        entries = suppressed_exception_snapshot()["entries"]
        self.assertIn("display_settings.preferences_last_good", {e["location"] for e in entries})
        self.assertNotIn(broken, str(entries))
        self.profiles.set_display_preferences({"collapsed": False})
        self.assertEqual(self.profiles.display_preferences(), {"theme": "light", "collapsed": False})

    def test_fallback_never_replays_unknown_or_security_fields(self):
        self.profiles.set_display_preferences({"theme": "light"})
        self._corrupt("invalid")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE display_preferences_last_good SET preferences=?", (json.dumps({
                "theme": "light", "known_hosts": "not a display field"
            }),))
        self.assertEqual(Profiles(self.root).display_preferences(), {})

    def test_missing_current_row_is_not_restored_implicitly(self):
        self.profiles.set_display_preferences({"theme": "light"})
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM display_preferences")
        self.assertEqual(Profiles(self.root).display_preferences(), {})
