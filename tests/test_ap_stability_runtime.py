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

    def active_only(self, t, *, visible=False, unparsable=False, desktop=True):
        self.now = T + t
        for name in "ab":
            worker = self.workers[name]
            rows = ([dict(name="ap0", ip="192.0.0.1", roles=["A"], radios=[{}])]
                    if visible and name == "a" else [])
            worker._record(ACTIVE, "parse_error" if unparsable and name == "b" else "success",
                           rows, observed_at=self.now, run_id=f"active-{name}-{t}")
            worker.sync_desktop_observation(
                schedule={ACTIVE: dict(interval=120, next_due_at=self.now + 120),
                          DB: dict(interval=600, next_due_at=T + 600),
                          RADIO: dict(interval=60, next_due_at=T + 60)}
            )
            if not desktop:
                worker.desktop_schedule.clear()
        self.runtime.tick(self.workers, self.now)

    def test_short_active_loss_persists_one_non_down_history_across_runtime_restart(self):
        self.enable(self.store)
        self.assertEqual(self.tick(0)["state"], "UP")
        self.active_only(120)
        self.runtime = StabilityRuntime(self.store)
        self.active_only(240)
        self.active_only(360, visible=True)
        self.runtime.tick(self.workers, self.now)
        with self.store.stability.read() as tx:
            losses = tx.rows("events", uid=UID, kind="ACTIVE_MISSING")
            returns = tx.rows("events", uid=UID, kind="ACTIVE_RETURN")
            self.assertEqual([r["at"] for r in losses], [T + 120])
            self.assertEqual([r["at"] for r in returns], [T + 360])
            self.assertEqual(returns[0]["incident"], losses[0]["incident"])
            self.assertTrue(losses[0]["incident"])
            self.assertFalse(tx.rows("events", uid=UID, kind="STATE_DOWN"))
            self.assertFalse(tx.rows("notifications"))

    def test_separate_active_losses_each_open_their_own_history(self):
        self.enable(self.store)
        self.tick(0)
        for t, visible in ((120, False), (240, True), (360, False), (480, True)):
            self.active_only(t, visible=visible)
        with self.store.stability.read() as tx:
            losses = tx.rows("events", uid=UID, kind="ACTIVE_MISSING")
            returns = tx.rows("events", uid=UID, kind="ACTIVE_RETURN")
            self.assertEqual([r["at"] for r in losses], [T + 120, T + 360])
            self.assertEqual([r["at"] for r in returns], [T + 240, T + 480])
            self.assertEqual([r["incident"] for r in losses], [r["incident"] for r in returns])
            self.assertEqual(len({r["incident"] for r in losses}), 2)

    def test_active_loss_without_complete_peer_does_not_start_a_suspicion(self):
        self.enable(self.store)
        self.tick(0)
        self.active_only(120, unparsable=True)
        with self.store.stability.read() as tx:
            self.assertFalse(tx.rows("events", uid=UID, kind="ACTIVE_MISSING"))
            self.assertFalse(tx.rows("events", uid=UID, kind="STATE_DOWN"))
            self.assertEqual(tx.get("watermarks", UID)["state"], "UNKNOWN")

    def test_active_identity_collision_is_not_an_absence(self):
        self.enable(self.store)
        self.tick(0)
        # A different name at the same address is ambiguous, not absence.
        self.now = T + 120
        for name in "ab":
            w = self.workers[name]
            w._record(ACTIVE, "success",
                      [dict(name="alias", ip="192.0.0.1", roles=["A"], radios=[{}])] if name == "a" else [],
                      observed_at=self.now, run_id=f"complete-{name}")
        self.runtime.tick(self.workers, self.now)
        with self.store.stability.read() as tx:
            self.assertFalse(tx.rows("events", uid=UID, kind="ACTIVE_MISSING"))

    def test_expired_active_loss_cannot_be_reopened_until_the_ap_is_seen(self):
        self.enable(self.store)
        self.tick(0)
        self.active_only(120)
        self.active_only(360)
        self.active_only(480)
        with self.store.stability.read() as tx:
            self.assertEqual([r["at"] for r in tx.rows("events", uid=UID, kind="ACTIVE_MISSING")],
                             [T + 120])
            self.assertFalse(tx.rows("events", uid=UID, kind="ACTIVE_RETURN"))
            self.assertTrue(tx.get("watermarks", UID)["active_edge"]["expired"])
        self.active_only(540, visible=True)
        self.active_only(590)
        with self.store.stability.read() as tx:
            self.assertEqual([r["at"] for r in tx.rows("events", uid=UID, kind="ACTIVE_MISSING")],
                             [T + 120, T + 590])
            self.assertFalse(tx.rows("events", uid=UID, kind="ACTIVE_RETURN"))

    def test_confirmed_short_loss_and_return_share_one_connection_episode(self):
        self.enable(self.store)
        self.tick(0)
        self.active_only(120)
        self.tick(180, state="DOWN")
        self.active_only(240)
        self.active_only(360, visible=True)
        for t in (600, 1200, 1800):
            self.tick(t)
        with self.store.stability.read() as tx:
            records = {k: tx.rows("events", uid=UID, kind=k)
                       for k in ("ACTIVE_MISSING","STATE_DOWN","ACTIVE_RETURN","RECOVERED")}
            self.assertTrue(all(len(v) == 1 for v in records.values()), records.keys())
            episode = records["ACTIVE_MISSING"][0]["incident"]
            self.assertEqual(records["ACTIVE_RETURN"][0]["incident"], episode)
            self.assertEqual(records["STATE_DOWN"][0].get("connection_episode"), episode)
            self.assertEqual(records["RECOVERED"][0].get("connection_episode"), episode)
            self.assertEqual(records["RECOVERED"][0]["first_up"], T + 600)
            self.assertEqual(records["RECOVERED"][0]["at"], T + 1800)

    def test_service_coalesces_twenty_missing_aps_into_one_ordinary_slot_per_peer(self):
        self.enable(self.store)
        self.tick(0, count=20)
        for name in "ab":
            worker = self.workers[name]
            worker.clock = lambda: self.now - T
            worker.schedule.protection.cpu(22, 165)
            worker.schedule.due.update({key: float("inf") for key in worker.schedule.polls})
            worker.schedule.due[DB] = 600
        self.active_only(180, desktop=False)
        self.assertEqual(self.runtime.inventory_rechecks["observed_ap_requests"], 20)
        self.assertEqual(self.runtime.inventory_rechecks["scope_requests"], 1)
        self.assertEqual(self.runtime.inventory_rechecks["peer_accepted"], 2)
        self.assertEqual(self.runtime.inventory_rechecks["staged"], 1)
        called = []
        self.now = T + 181
        for name in "ab":
            worker = self.workers[name]
            poll = worker.schedule.next(181)
            if poll is not None:
                called.append((name, poll.name, 181))
                # A synthetic device answers only when the ordinary scheduler
                # elected to run the pre-existing inventory command.
                feed(worker, self.now, state="DOWN", count=20)
                worker.desktop_schedule.clear()
                worker.schedule.finish(182)
            self.assertIsNone(worker.schedule.next(182))
            self.assertIsNone(worker.schedule.next(600))
        self.assertEqual(called, [("a", DB, 181), ("b", DB, 181)])
        self.runtime.tick(self.workers, self.now)
        with self.store.stability.read() as tx:
            self.assertEqual(20, len(tx.rows("events", kind="STATE_DOWN")))
            self.assertEqual(20, len(tx.rows("events", kind="ACTIVE_MISSING")))

    def test_service_counts_an_early_inventory_read_only_when_worker_starts_it(self):
        from awqm.cli_response import CliReply, ReceiveEvidence
        from test_aos8 import sample

        self.enable(self.store)
        self.tick(0)
        for name in "ab":
            worker=self.workers[name]
            worker.clock=lambda:self.now-T
            worker.next_connect=0
            worker.schedule.protection.cpu(22,165)
            worker.schedule.due.update({key:float("inf") for key in worker.schedule.polls})
            worker.schedule.due[DB]=600
        self.active_only(180,desktop=False)
        self.assertEqual(self.runtime.inventory_rechecks["staged"],1)
        for worker in (self.workers["a"],self.workers["b"]):
            self.assertEqual(worker.schedule.inventory_advances_started,0)
        self.now=T+181
        raw=sample()[0]
        with patch("awqm.hang_roles.confirmed_md_strict",side_effect=lambda s:(s,"verified")), \
             patch("awqm.worker.receive_reply",return_value=CliReply(raw,ReceiveEvidence(
                        DB,source="ssh",sequence=1,prompt_status="matched"))) as receive:
            self.assertEqual(self.workers["a"].tick().command,DB)
        receive.assert_called_once()
        self.assertEqual(self.workers["a"].schedule.inventory_advances_started,1)
        self.assertEqual(self.workers["b"].schedule.inventory_advances_started,0)

    def test_service_defers_whole_peer_batch_when_one_cpu_is_protected(self):
        self.enable(self.store)
        self.tick(0, count=20)
        for name in "ab":
            worker = self.workers[name]
            worker.clock = lambda: self.now - T
            worker.schedule.protection.cpu(22 if name == "a" else 85, 165)
            worker.schedule.due.update({key: float("inf") for key in worker.schedule.polls})
            worker.schedule.due[DB] = 600
        self.active_only(180, desktop=False)
        self.assertEqual(self.runtime.inventory_rechecks["protected"], 1)
        for name in "ab":
            scheduler = self.workers[name].schedule
            self.assertIsNone(scheduler.inventory_advance)
            self.assertEqual(600, scheduler.due[DB])
        with self.store.stability.read() as tx:
            self.assertEqual(20, len(tx.rows("events", kind="ACTIVE_MISSING")))
            self.assertFalse(tx.rows("events", kind="STATE_DOWN"))

    def test_service_does_not_dispatch_previously_admitted_recheck_after_scope_or_evidence_loss(self):
        for cause in ("peer_failure", "disk_protection", "scope_replaced"):
            with self.subTest(cause=cause):
                self.store = self.open()
                self.runtime = StabilityRuntime(self.store)
                self.workers = {name: ControllerWorker(name, None, wall=lambda: self.now) for name in "ab"}
                for name, worker in self.workers.items():
                    worker.session = name
                self.enable(self.store)
                self.tick(0, count=20)
                for name in "ab":
                    worker = self.workers[name]
                    worker.clock = lambda: self.now - T
                    worker.schedule.protection.cpu(22, 165)
                    worker.schedule.due.update({key: float("inf") for key in worker.schedule.polls})
                    worker.schedule.due[DB] = 600
                self.active_only(180, desktop=False)
                self.assertEqual(self.runtime.inventory_rechecks["staged"], 1)
                with patch.object(
                        self.store, "observation_writes_allowed", return_value=cause != "disk_protection"):
                    if cause == "peer_failure":
                        self.active_only(181, unparsable=True, desktop=False)
                    elif cause == "scope_replaced":
                        with self.store.stability.read() as tx:
                            version = tx.settings()["version"]
                        self.store.stability.configure(dict(enabled=True, scopes=[scope("replaced","ab")]),
                            version=version, now=T+181, actor="op", reason="lab")
                    self.now = T + 181
                    self.runtime.tick(self.workers, self.now)
                for name in "ab":
                    scheduler = self.workers[name].schedule
                    self.assertIsNone(scheduler.next(181))
                    self.assertEqual(600, scheduler.due[DB])
                    scheduler.protection.cpu(22, 600)
                    self.assertEqual(DB, scheduler.next(600).name)

    def test_desktop_inventory_hint_is_single_use_and_bound_to_the_borrowed_session(self):
        from types import SimpleNamespace

        self.enable(self.store)
        with patch("awqm.ap_stability_runtime.confirmed_md_strict",
                   side_effect=lambda s: (s.label, "verified") if s else None):
            for name in "ab":
                worker = self.workers[name]
                worker.session = SimpleNamespace(label=name, source=object())
                worker.clock = lambda: self.now - T
                worker.schedule.protection.cpu(24, 165)
            self.tick(0, count=20)
            self.active_only(180)
            self.assertEqual(self.runtime.inventory_rechecks["peer_accepted"], 2)
            self.assertEqual(set(self.runtime.desktop_inventory_requests), {"a","b"})
            self.now = T + 230
            w1, w2 = self.workers["a"], self.workers["b"]
            self.assertEqual(self.runtime.desktop_inventory_status(w1, self.now),
                             {"state":"queued", "reason":"active_gap", "scheduled_at":T+600})
            w1.schedule.protection.cpu(82, 230)
            self.assertEqual(self.runtime.desktop_inventory_status(w1, self.now),
                             {"state":"held", "reason":"protected", "scheduled_at":T+600})
            w1.schedule.protection.cpu(24, 231)
            self.now = T + 231
            self.assertIsNone(self.runtime.desktop_inventory_status(w1, self.now+400))
            self.assertEqual(set(self.runtime.desktop_inventory_requests), {"a","b"})
            self.assertTrue(self.runtime.take_desktop_inventory_advance(
                w1, w1.session.source, self.now, T+600, T, 600))
            self.assertFalse(self.runtime.take_desktop_inventory_advance(
                w1, w1.session.source, self.now, T+600, T, 600))
            self.assertFalse(self.runtime.take_desktop_inventory_advance(
                w2, object(), self.now, T+600, T, 600))
            self.assertEqual(self.runtime.inventory_rechecks["desktop_admitted"], 1)
            self.assertEqual(self.runtime.inventory_rechecks["desktop_unavailable"], 1)

    def test_desktop_initial_cpu_hold_is_visible_but_never_dispatches_later(self):
        from types import SimpleNamespace

        self.enable(self.store)
        with patch("awqm.ap_stability_runtime.confirmed_md_strict",
                   side_effect=lambda s: (s.label, "verified") if s else None):
            for name in "ab":
                worker = self.workers[name]
                worker.session = SimpleNamespace(label=name, source=object())
                worker.clock = lambda: self.now - T
                worker.schedule.protection.cpu(24 if name == "a" else 85, 165)
            self.tick(0, count=20)
            self.active_only(180)
            self.assertEqual(self.runtime.inventory_rechecks["protected"], 1)
            self.assertFalse(self.runtime.desktop_inventory_requests)
            for name in "ab":
                worker = self.workers[name]
                self.assertEqual(self.runtime.desktop_inventory_status(worker, self.now),
                    {"state": "held", "reason": "protected", "scheduled_at": T + 600})
                self.assertIsNone(self.runtime.desktop_inventory_status(worker, T + 240))
                worker.schedule.protection.cpu(24, 181)
                self.assertFalse(self.runtime.take_desktop_inventory_advance(
                    worker, worker.session.source, T + 181, T + 600, T, 600))
            self.active_only(182, visible=True)
            self.assertIsNone(self.runtime.desktop_inventory_status(self.workers["a"], self.now))
        with self.store.stability.read() as tx:
            self.assertFalse(tx.rows("events", kind="STATE_DOWN"))

    def test_desktop_initial_hold_is_removed_after_peer_failure_or_scope_suspension(self):
        from types import SimpleNamespace

        self.enable(self.store)
        with patch("awqm.ap_stability_runtime.confirmed_md_strict",
                   side_effect=lambda s: (s.label, "verified") if s else None):
            for name in "ab":
                worker = self.workers[name]
                worker.session = SimpleNamespace(label=name, source=object())
                worker.clock = lambda: self.now - T
                worker.schedule.protection.cpu(85, 165)
            self.tick(0)
            self.active_only(180)
            self.assertIsNotNone(self.runtime.desktop_inventory_status(self.workers["a"], self.now))
            self.active_only(181, unparsable=True)
            self.assertIsNone(self.runtime.desktop_inventory_status(self.workers["a"], self.now))
            self.assertFalse(self.runtime.desktop_inventory_holds)
            self.runtime.suspend_inventory_rechecks()
            self.assertFalse(self.runtime.desktop_inventory_holds)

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
        # The bare tray fixture deliberately has no storage worker or events.
        web._storage_warning_event = lambda: None
        web._last_storage_warning = None
        web._scheduled_backup_event = lambda: None
        web._last_scheduled_backup_event = None
        with patch("sqlite3.connect", side_effect=AssertionError("unexpected DB")):
            self.assertFalse(web._accept_stability_notice("disabled"))
            web.alerts_enabled = True
            self.assertTrue(web._accept_stability_notice("risk"))
            self.assertEqual(web.poll_alerts()[0]["status"], "risk")
            self.assertFalse(any(web.poll_alerts() for _ in range(100)))

    def test_short_gap_and_muted_history_do_not_replay_but_fresh_episode_notifies(self):
        from collections import deque
        from threading import RLock
        from awqm.device_web import DeviceWeb

        web = object.__new__(DeviceWeb)
        web.lock = RLock()
        web.closed = web.handoff_pending = False
        web.alerts_enabled = True
        web.monitored = set()
        web._stability_notices = deque(maxlen=32)
        # The bare tray fixture deliberately has no storage worker or events.
        web._storage_warning_event = lambda: None
        web._last_storage_warning = None
        web._scheduled_backup_event = lambda: None
        web._last_scheduled_backup_event = None

        def settings(**changes):
            with self.store.stability.read() as tx:
                version = tx.settings()["version"]
            self.store.stability.configure(
                changes, version=version, now=self.now, actor="op", reason="synthetic consent test",
            )

        def drain():
            return [event["status"] for event in web.poll_alerts()]

        self.runtime.publish = web._accept_stability_notice
        settings(enabled=True, scopes=self.scopes, shadow=False, tray=True)
        self.tick(0)
        self.active_only(120)
        self.active_only(240, visible=True)
        self.assertEqual(drain(), [])
        settings(tray=False)
        for t in (600, 1200, 1800, 2400):
            self.tick(t, state="DOWN")
        settings(tray=True)
        for t in (3000, 3600, 4200):
            self.tick(t)
        self.assertEqual(drain(), [])
        self.assertIsNotNone(self.tick(4200)["recovered_at"])

        delivered = []
        for t in (4800, 5400, 6000, 6600, 7200, 7800, 8400):
            self.tick(t, state="DOWN")
            delivered.extend(drain())
        self.assertEqual(len(delivered), 1)
        self.assertIn("DOWN 긴급", delivered[0])
        with self.store.stability.read() as tx:
            self.assertEqual(len(tx.rows("notifications", uid=UID, state="sent")), 1)
        self.runtime = StabilityRuntime(self.store)
        self.runtime.publish = web._accept_stability_notice
        for t in (9000, 9600, 10200, 10800, 11400):
            self.tick(t)
            delivered.extend(drain())
        self.assertEqual(len(delivered), 2)
        self.assertIn("복구 확정", delivered[1])
        self.assertEqual(drain(), [])
        with self.store.stability.read() as tx:
            self.assertCountEqual(
                [r["kind"] for r in tx.rows("notifications", uid=UID, state="sent")],
                ["alert", "recovery"],
            )

    def test_t12_same_confirmed_down_does_not_popup_again_when_severity_escalates(self):
        delivered = []
        def publish(text):
            delivered.append(text)
            return True

        self.store.stability.configure(
            dict(enabled=True, scopes=self.scopes, shadow=False, tray=True),
            version=0, now=T-1, actor="fixture", reason="T12 synthetic")
        self.runtime.publish = publish
        self.tick(0)
        self.active_only(120)
        self.assertEqual(delivered, [])
        self.tick(600, state="DOWN")
        self.tick(1200, state="DOWN")
        self.tick(1380, state="DOWN")
        self.assertEqual(len(delivered), 1)
        self.assertIn("DOWN 경고", delivered[0])
        incident = self.tick(1500, state="DOWN")
        self.assertEqual(incident["severity"], "urgent")
        self.assertEqual(len(delivered), 1, "same Down already sent a warning")
        self.runtime = StabilityRuntime(self.store)
        self.runtime.publish = publish
        self.assertEqual(self.tick(1800)["state"], "UP")
        self.assertEqual(len(delivered), 1, "one Up reading is not stable recovery")
        for t in (2100,2400,2700,3000):
            self.tick(t)
        self.assertEqual(len(delivered), 2)
        self.assertIn("복구 확정", delivered[-1])
        with self.store.stability.read() as tx:
            notices = tx.rows("notifications", uid=UID, state="sent")
            self.assertCountEqual([r["kind"] for r in notices], ["alert","recovery"])
            self.assertEqual({r["incident"] for r in notices},{incident["incident"]})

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
