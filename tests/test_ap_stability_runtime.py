"""Synthetic per-command replay. No field role, device, or session is opened."""

from concurrent.futures import Future
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest

from awqm.ap_stability_runtime import ACTIVE, DB, RADIO, StabilityRuntime
from awqm.engine import Engine
from awqm.storage import Store
from awqm.worker import ControllerWorker

T = 1800000000
UID = "lab:02:00:00:00:00:00"


def scope(name, controllers):
    return dict(site="lab", scope=name, controllers=list(controllers), skew=30, uptime_verified=False)


def feed(worker, when, state="UP", count=1, *, owner="a", first=0, failed="", **changes):
    rows, active, radios = [], [], []
    for i in range(first, first + count):
        ident = dict(name=f"ap{i}", ip=f"192.0.{i // 254}.{1 + i % 254}")
        row = dict(
            **ident,
            mac=f"02:00:00:00:{i // 256:02x}:{i % 256:02x}",
            model="535",
            switch_ip=owner,
            group="East",
            state_normalized=state,
            uptime_seconds=500,
            uptime_source="database_status",
            db_flags="",
        )
        row.update(changes)
        rows.append(row)
        if worker.controller == owner and state == "UP":
            active.append(dict(**ident, roles=["A"], active_flags="", radios=[{}]))
            radios.append(dict(**ident, mode="AP", service=True))
    for cmd, data in ((ACTIVE, active), (DB, rows), (RADIO, radios)):
        worker._record(
            cmd,
            (failed if failed and cmd == DB else "success"),
            data,
            observed_at=when,
            run_id=f"{worker.controller}-{cmd}-{when}",
        )
    worker.sync_desktop_observation(
        schedule={cmd: dict(interval=600, next_due_at=when + 600) for cmd in (ACTIVE, DB, RADIO)}
    )


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch(
                "awqm.ap_stability_runtime.confirmed_md_strict",
                side_effect=lambda s: (s, "verified") if s else None,
            )
        )
        self.now = T
        self.workers = {k: ControllerWorker(k, None, wall=lambda: self.now) for k in "abcdef"}
        for k, w in self.workers.items():
            w.session = k
        self.store = self.open()
        self.runtime = StabilityRuntime(self.store)
        self.scopes = [scope("first", "ab")]

    def open(self):
        return self.enterContext(Store(self.enterContext(TemporaryDirectory())))

    def enable(self, store):
        store.stability.configure(
            dict(enabled=True, scopes=self.scopes), version=0, now=T - 1, actor="op", reason="lab"
        )

    def tick(self, t, **kw):
        self.now = T + t
        for name in "ab":
            feed(self.workers[name], self.now, **kw)
        self.runtime.tick(self.workers, self.now)
        with self.store.stability.read() as tx:
            return tx.get("watermarks", UID)

    def test_a06_continuous_verified_down_outlasts_radio_cache(self):
        # The seven-day continuity replay models healthy storage. Host temp
        # free space can cross the real 5 GB protection while replaying it;
        # disk suspension/recovery is exercised independently by B06.
        self.enterContext(patch.object(self.store, "observation_writes_allowed", return_value=True))
        self.enable(self.store)
        self.tick(0)
        for when in range(600, 7 * 86400 + 601, 600):
            mark = self.tick(when, state="DOWN")
        self.assertEqual((mark["state"], mark["severity"]), ("DOWN", "stale"))
        self.assertEqual(mark["first_down"], T + 600)
        # A gap must not renew an expired service classification.
        mark = self.tick(when + 1200, state="DOWN")
        self.assertEqual(mark["state"], "UNKNOWN")

    def test_b06_disk_guard_recovery_with_cached_snapshot_breaks_continuity(self):
        self.enable(self.store)
        self.tick(0)
        with patch.object(self.store, "observation_writes_allowed", return_value=False):
            self.runtime.tick(self.workers, T + 50)
        self.runtime.tick(self.workers, T + 100)
        with self.store.stability.read() as tx:
            self.assertEqual(tx.get("watermarks", UID)["state"], "UNKNOWN")
        mark = self.tick(600, state="DOWN")
        self.assertEqual(mark["metrics"]["60m"]["transitions"], 0)

    def test_a14_a15_b02_peer_gap_transfer_and_replay(self):
        self.enable(self.store)
        self.assertEqual(self.tick(0)["state"], "UP")
        self.now += 600
        feed(self.workers["a"], self.now, "DOWN")
        feed(self.workers["b"], self.now, "UP", owner="b")
        self.runtime.tick(self.workers, self.now)
        with self.store.stability.read() as tx:
            self.assertEqual(tx.get("watermarks", UID)["state"], "UP")
            self.assertEqual(tx.get("watermarks", UID)["controller"], "b")
        self.assertEqual(
            self.tick(1200, state="DOWN", owner="b", failed="parse_error")["state"], "UNKNOWN"
        )
        mark = self.tick(1800, state="DOWN", owner="b")
        self.assertEqual(mark["metrics"]["60m"]["transitions"], 0)
        self.runtime.tick(self.workers, self.now + 1)
        self.runtime.tick(self.workers, self.now + 661)
        with self.store.stability.read() as tx:
            self.assertEqual(tx.get("watermarks", UID)["state"], "UNKNOWN")
            self.assertFalse(tx.rows("events", state="DOWN", limit=1)[0].get("weight"))

    def test_a16_a17_role_identity_scope_mode(self):
        self.enable(self.store)
        self.assertIsNone(self.tick(0, mac=None))
        self.assertTrue(self.tick(600, model="505")["excluded"])
        self.assertEqual(self.tick(1200)["state"], "UP")
        self.workers["a"].session = None
        self.assertEqual(self.tick(1800, state="DOWN")["state"], "UNKNOWN")
        self.workers["a"].session = "a"
        self.assertEqual(self.tick(2400, serial="s1")["state"], "UP")
        self.assertEqual(self.tick(3000, serial="s2")["state"], "UNKNOWN")

    def test_b09_engine_external_and_worker_future_identical(self):
        self.scopes = [scope("first", "a")]
        outcomes = []
        for desktop in (True, False):
            store = self.open()
            self.enable(store)
            w = self.workers["a"]
            engine = Engine([w], store, wall=lambda: self.now)
            engine.next_tick["a"] = float("inf")
            for t, state in enumerate(("UP", "DOWN", "UP", "DOWN", "UP")):
                self.now = T + t * 600
                feed(w, self.now, state)
                frame = (w.outcomes[RADIO], None, None, None, None, {})
                if desktop:
                    engine.pulse(external_frames={"a": frame})
                else:
                    f = Future()
                    f.set_result(frame)
                    engine.inflight["a"] = f
                    engine.pulse()
            with store.stability.read() as tx:
                m = tx.get("watermarks", UID)
                self.assertEqual(m["risk"], "R2")
                self.assertEqual(len(tx.rows("coverage")), 10)
                outcomes.append((m["metrics"], m["incident"], m["inspection"]))
        self.assertEqual(*outcomes)

    def test_b05_tray_consumes_committed_memory_only(self):
        from awqm.device_web import DeviceWeb
        from collections import deque
        from threading import RLock

        web = object.__new__(DeviceWeb)
        web.lock = RLock()
        web.closed = web.handoff_pending = web.alerts_enabled = False
        web.monitored = set()
        web._stability_notices = deque(maxlen=32)
        with patch("sqlite3.connect", side_effect=AssertionError("unexpected DB")):
            self.assertFalse(web._accept_stability_notice("disabled"))
            web.alerts_enabled = True
            self.assertTrue(web._accept_stability_notice("risk"))
            self.assertEqual(web.poll_alerts()[0]["status"], "risk")
            self.assertFalse(any(web.poll_alerts() for _ in range(100)))

    def test_b08_six_controllers_restart_and_incomplete_group(self):
        self.scopes = [scope("first", "abcd"), scope("second", "ef")]
        self.enable(self.store)
        for step in range(4):
            self.now = T + step * 600
            for name, w in self.workers.items():
                other = name in "ef"
                feed(
                    w,
                    self.now,
                    "DOWN" if step in (1, 2) else "UP",
                    count=1000,
                    owner="e" if other else "a",
                    first=1000 if other else 0,
                    failed="cpu_protection" if name == "c" and step == 1 else "",
                )
            self.runtime.tick(self.workers, self.now)
            if step == 1:
                self.runtime = StabilityRuntime(self.store)
                self.runtime.tick(self.workers, self.now)
            with self.store.stability.read() as tx:
                self.assertEqual(len(tx.rows("watermarks")), 2000)
                if step == 1:
                    self.assertEqual(len(tx.rows("watermarks", state="UNKNOWN", scope="first")), 1000)
                    self.assertEqual(len(tx.rows("watermarks", state="DOWN", scope="second")), 1000)
                if step == 3:
                    self.assertEqual(len(tx.rows("watermarks", state="UP")), 2000)
                    self.assertEqual(
                        len([r for r in tx.rows("events") if r["kind"] == "STATE_DOWN"]), 1000
                    )
                    self.assertEqual(len(tx.rows("coverage")), 48)

    def test_a14_a16_scope_conflict_and_withdrawal(self):
        self.scopes = [scope("one", "ab"), scope("two", "cd")]
        self.enable(self.store)
        for t in (0, 600):
            self.now = T + t
            for name in "abcd":
                owner = "a" if name in "ab" else "c"
                feed(self.workers[name], self.now, "DOWN" if owner == "a" and t else "UP", owner=owner)
            self.runtime.tick(self.workers, self.now)
        with self.store.stability.read() as tx:
            mark = tx.get("watermarks", UID)
            self.assertEqual(mark["state"], "UNKNOWN")
            self.assertEqual(mark["metrics"]["60m"]["transitions"], 0)
        self.store.stability.configure(
            dict(scopes=[]), version=1, now=T + 601, actor="op", reason="removed"
        )
        self.runtime.tick(self.workers, T + 602)
        with self.store.stability.read() as tx:
            self.assertTrue(tx.get("watermarks", UID)["excluded"])

    def test_a15_unresolved_positive_never_confirms_down(self):
        self.enable(self.store)
        self.tick(0)
        for t, roles, name in [(600, ["A"], "other"), (1200, [], "ap0"), (1800, "STANDBY", "ap0")]:
            self.now = T + t
            for controller in "ab":
                feed(self.workers[controller], self.now, "DOWN")
            self.workers["a"]._record(
                ACTIVE,
                "success",
                [dict(name=name, ip="192.0.0.1", roles=roles, radios=[{}])],
                observed_at=self.now,
            )
            self.runtime.tick(self.workers, self.now)
            with self.store.stability.read() as tx:
                self.assertEqual(tx.get("watermarks", UID)["state"], "UNKNOWN")
                self.assertFalse(tx.rows("incidents"))

    def test_a14_gap_even_at_same_second_and_after_opt_out(self):
        self.enable(self.store)
        self.tick(0)
        self.store.stability.configure(
            dict(enabled=False), version=1, now=T + 10, actor="op", reason="stop"
        )
        self.store.stability.configure(
            dict(enabled=True), version=2, now=T + 20, actor="op", reason="start"
        )
        row = self.tick(600, state="DOWN")
        self.assertEqual(row["metrics"]["60m"]["occurrences"], 0)
        self.workers["b"]._record(ACTIVE, "parse_error", [], observed_at=self.now, run_id="held")
        self.runtime.tick(self.workers, self.now)
        with self.store.stability.read() as tx:
            self.assertEqual(tx.get("watermarks", UID)["state"], "UNKNOWN")

    def test_a16_a17_peer_maintenance_wips_and_management_address(self):
        self.enable(self.store)
        self.tick(0)
        for i, values in enumerate(
            (dict(model="505"), dict(db_flags="X"), dict(switch_ip="b"), dict(mac=None)), 1
        ):
            self.now = T + i * 600
            state = "DOWN" if i < 3 else "UP"
            feed(self.workers["a"], self.now, state, **(values if i == 3 else {}))
            feed(self.workers["b"], self.now, state, **values)
            self.runtime.tick(self.workers, self.now)
            with self.store.stability.read() as tx:
                self.assertEqual(tx.get("watermarks", UID)["state"], "UNKNOWN")
                self.assertFalse(tx.rows("incidents"))
