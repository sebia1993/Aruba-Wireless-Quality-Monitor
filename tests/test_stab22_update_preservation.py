"""An updated desktop must replay existing observations before any new SSH session."""
from contextlib import closing, ExitStack
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from awqm.diagnostic_runtime import build_diagnostic_runtime
from awqm.model import Radio
from awqm.rf_quality_policy import RFQualityPolicy, save_rf_quality_policy, load_rf_quality_policy
from awqm.service_config import Config, Target
from awqm.storage import Store


class UpdatePreservationTests(unittest.TestCase):
    def test_desktop_reopens_policy_and_replays_interrupted_observation_once(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        state = root / "desktop"
        state.mkdir()
        legacy = root / "legacy" / "data"
        legacy.mkdir(parents=True)
        marker = legacy / "sentinel"
        marker.write_bytes(b"legacy profile")
        save_rf_quality_policy(state, RFQualityPolicy(util_watch=55), now=1001)
        with Store(state / "data", mode="diagnostic") as store:
            store.save(Radio("r:0", "r", "DEMO", "w1", "5GHz", 44, 1000, 80, 5, -94,
                             source="aos8-cli-unvalidated"))
            row = Radio("r:0", "r", "DEMO", "w1", "5GHz", 44, 1060, 50, 5, -94,
                        source="aos8-cli-unvalidated")
            with patch.object(store, "recover", side_effect=RuntimeError("interrupted")):
                with self.assertRaisesRegex(RuntimeError, "interrupted"):
                    store.save_cycle([row])
            self.assertEqual(store.pending_count(), 1)

        target = Target("w1", "192.0.2.1", "fixture")
        cfg = Config(state, "desktop", "desktop", (target,))
        for _ in range(2):
            with ExitStack() as resources:
                runtime = build_diagnostic_runtime(cfg, resources, lambda _: self.fail("unexpected SSH"), Event())
                self.assertEqual(runtime.engine.store.pending_count(), 0)
                self.assertEqual(runtime.engine.store.last_saved_observation(), 1060)
                self.assertEqual(load_rf_quality_policy(state).util_watch, 55)

        raw = []
        for part in (state / "data").glob("radio_*.db"):
            with closing(sqlite3.connect(part)) as db:
                raw.extend(db.execute("SELECT radio_id,observed_at FROM radio_raw").fetchall())
        self.assertEqual(sorted(raw), [("r:0", 1000), ("r:0", 1060)])
        self.assertEqual(marker.read_bytes(), b"legacy profile")
