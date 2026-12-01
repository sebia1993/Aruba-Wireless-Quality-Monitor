"""ATG-03 mixed selected-detail CLI fairness tests (AP 5 paths + C08/C09/C11 + D09)."""
import unittest
from types import SimpleNamespace

from awqm.aos8 import Radio
from awqm.client_trail import COMMAND as CLIENT_TRAIL
from awqm.cluster_history import COMMAND as CLUSTER_HISTORY
from awqm.cluster_peer_observations import HEARTBEAT as HEARTBEAT_COMMAND, VLAN_PROBE as VLAN_PROBE_COMMAND
from awqm.live_client_trail import ClientTrailApproval
from awqm.live_cluster_peer import ClusterPeerApproval
from awqm.worker import ControllerWorker, Reading

from test_cluster_history import A as HIST_A, fixture as history_fixture
CLUSTER_HIST_SAMPLE = history_fixture(HIST_A)

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFakeKeyFixture"
MAC = "02:aa:bb:cc:dd:ee"

HEARTBEAT_SAMPLE = """Heartbeat Counters
------------------
Peer IP        RES   RSR   MIS   Dead
-------        ---   ---   ---   ----
198.51.100.2   10    10    0     0
"""

VLAN_PROBE_SAMPLE = """VLAN Probe Status
-----------------
Peer IP        VLAN  Connection  START  STOP
-------        ----  ----------  -----  ----
198.51.100.2   10    L2          1      0
"""

CLIENT_TRAIL_SAMPLE = f"""Client Trail Info
-----------------
MAC                BSSID              ESSID      AP Name   Status
---                -----              -----      -------   ------
{MAC}  02:11:22:33:44:55  Corp-WiFi  AP-01     Associated

Deauth Reason
-------------
Timestamp                  Reason
---------                  ------
Mon Nov 30 12:00:01 2026   Deauth-Test

Alert
-----
Timestamp                  Alert
---------                  -----
Mon Nov 30 12:00:02 2026   Alert-Test

Mobility Trail
--------------
Timestamp                  Event
---------                  -----
Mon Nov 30 12:00:03 2026   Roam-Test
"""


class _FakeClock:
    def __init__(self, start=1000.0):
        self.t = float(start)

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


class _FakeSession:
    def __init__(self, responses):
        self.responses = dict(responses)
        self.calls = []
        self.host_key = KEY

    def run(self, cmd, target=None, timeout=10, idle_timeout=10):
        self.calls.append((cmd, target))
        val = self.responses.get(cmd, "")
        return val(target) if callable(val) else val

    def close(self):
        pass


class _StubApPath:
    def __init__(self, command, interval=180):
        self.command = command
        self.interval = interval
        self.next_round = float("-inf")
        self.calls = 0

    def select(self, worker, key, wall, now):
        if now < self.next_round or self.command in worker.detail_disabled:
            return None
        target = ("AP-01", "02:00:00:00:00:01", 0) if self.command == "show ap debug radio-stats" else ("AP-01", "02:00:00:00:00:01")
        return (target, "ctx")

    def begin(self, target, now):
        self.next_round = now + self.interval
        self.calls += 1

    def context(self, worker, target, key, at):
        return "ctx"

    def record(self, target, context, at, value):
        pass

    def clear(self):
        pass


def _seed_fresh(w, clock):
    now = int(clock())
    w.schedule.protection.cpu(20, clock())
    ver = Reading("show version", "success", now, ("7210", "8.10.0.24"), generation=1)
    w.latest["show version"] = ver
    w.outcomes["show version"] = ver
    mem = Reading("show lc-cluster group-membership", "success", now, {"peers": 2}, generation=1)
    w.latest["show lc-cluster group-membership"] = mem
    w.outcomes["show lc-cluster group-membership"] = mem


def _make_worker(clock, session, *, cluster_approval=None, trail_approval=None):
    radio_approval = SimpleNamespace(
        tag="radio-tag-1",
        permits=lambda *_a, **_kw: True,
    )
    w = ControllerWorker(
        "w1",
        lambda: session,
        clock=clock,
        wall=clock,
        mode="standard",
        field_approval=radio_approval,
        enable_cluster=True,
        live_detail=True,
        cluster_peer_approval=cluster_approval,
        client_trail_approval=trail_approval,
    )
    w.session = session
    w.generation = 1
    _seed_fresh(w, clock)
    return w


class TestSelectedDetailFairness(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        p = patch("awqm.worker.fingerprint", return_value=KEY)
        self.addCleanup(p.stop)
        p.start()

    def test_cluster_plus_d09_no_starvation_and_historical_client_preserved(self):
        clock = _FakeClock(1000.0)
        session = _FakeSession({
            CLUSTER_HISTORY: CLUSTER_HIST_SAMPLE,
            HEARTBEAT_COMMAND: HEARTBEAT_SAMPLE,
            VLAN_PROBE_COMMAND: VLAN_PROBE_SAMPLE,
            CLIENT_TRAIL: CLIENT_TRAIL_SAMPLE,
        })
        cluster_app = ClusterPeerApproval(
            controller="w1",
            radio_tag="radio-tag-1",
            approved_at=900,
            valid_until=5000,
            commands=(CLUSTER_HISTORY, HEARTBEAT_COMMAND, VLAN_PROBE_COMMAND),
        )
        trail_app = ClientTrailApproval(
            controller="w1",
            radio_tag="radio-tag-1",
            approved_at=900,
            valid_until=5000,
            targets=(MAC,),
        )
        w = _make_worker(clock, session, cluster_approval=cluster_app, trail_approval=trail_app)

        executed = []
        for _ in range(6):
            _seed_fresh(w, clock)
            res = w._selected_detail_tick()
            self.assertIsNotNone(res)
            executed.append(res.command)
            clock.advance(60.0)

        # D09 must NOT be starved by C08/C09/C11; it must run within the first 2 ticks.
        self.assertIn(CLIENT_TRAIL, executed[:2])
        self.assertIn(CLUSTER_HISTORY, executed)
        self.assertIn(HEARTBEAT_COMMAND, executed)
        self.assertIn(VLAN_PROBE_COMMAND, executed)

        # Verify 1-per-60s WLC cooldown is still strictly enforced.
        clock.advance(-30.0)
        self.assertIsNone(w._selected_detail_tick())

    def test_stub_attempt_order_across_seven_paths_and_overload_visibility(self):
        """Unit test for attempt-order fairness & overload count using _StubApPath (not live parse success)."""
        clock = _FakeClock(2000.0)
        session = _FakeSession({
            CLUSTER_HISTORY: CLUSTER_HIST_SAMPLE,
            HEARTBEAT_COMMAND: HEARTBEAT_SAMPLE,
            VLAN_PROBE_COMMAND: VLAN_PROBE_SAMPLE,
            CLIENT_TRAIL: CLIENT_TRAIL_SAMPLE,
        })
        cluster_app = ClusterPeerApproval(
            controller="w1",
            radio_tag="radio-tag-1",
            approved_at=1900,
            valid_until=9000,
            commands=(CLUSTER_HISTORY, HEARTBEAT_COMMAND, VLAN_PROBE_COMMAND),
        )
        trail_app = ClientTrailApproval(
            controller="w1",
            radio_tag="radio-tag-1",
            approved_at=1900,
            valid_until=9000,
            targets=(MAC,),
        )
        w = _make_worker(clock, session, cluster_approval=cluster_app, trail_approval=trail_app)
        w.ap_ports = _StubApPath("show ap port status", interval=60)
        w.rf_summary = _StubApPath("show ap arm rf-summary", interval=60)
        w.arm_history = _StubApPath("show ap arm history", interval=60)
        w.radio_stats = _StubApPath("show ap debug radio-stats", interval=60)
        w.monitor_ap_list = _StubApPath("show ap monitor ap-list", interval=60)

        seen = []
        deferred_counts = []
        for _ in range(7):
            _seed_fresh(w, clock)
            res = w._selected_detail_tick()
            self.assertIsNotNone(res)
            seen.append(res.command)
            deferred_counts.append(w.selected_detail_deferred)
            clock.advance(60.0)

        # Every single one of the 7 paths (5 AP + cluster + D09) executes within 7 ticks!
        self.assertEqual(len(set(seen)), 7)
        self.assertIn(CLIENT_TRAIL, seen)
        self.assertIn("show ap port status", seen)
        self.assertIn("show ap monitor ap-list", seen)
        # Overload visibility: first tick sees 6 other eligible paths deferred.
        self.assertEqual(deferred_counts[0], 6)

    def test_d09_permission_denied_latches_without_blocking_cluster(self):
        clock = _FakeClock(3000.0)
        session = _FakeSession({
            CLUSTER_HISTORY: CLUSTER_HIST_SAMPLE,
            CLIENT_TRAIL: "% Not authorized to execute command",
        })
        cluster_app = ClusterPeerApproval(
            controller="w1",
            radio_tag="radio-tag-1",
            approved_at=2900,
            valid_until=9000,
            commands=(CLUSTER_HISTORY,),
        )
        trail_app = ClientTrailApproval(
            controller="w1",
            radio_tag="radio-tag-1",
            approved_at=2900,
            valid_until=9000,
            targets=(MAC,),
        )
        w = _make_worker(clock, session, cluster_approval=cluster_app, trail_approval=trail_app)
        # Force D09 to go first by marking cluster already run.
        w._selected_last_run["cluster_peer"] = 2950.0
        res1 = w._selected_detail_tick()
        self.assertEqual(res1.command, CLIENT_TRAIL)
        self.assertEqual(res1.status, "permission_denied")
        self.assertIn(CLIENT_TRAIL, w.detail_disabled)

        clock.advance(60.0)
        _seed_fresh(w, clock)
        res2 = w._selected_detail_tick()
        self.assertEqual(res2.command, CLUSTER_HISTORY)
        self.assertEqual(res2.status, "success")

    def test_real_worker_tick_mixed_collection_success_and_high_cpu_protection(self):
        from unittest.mock import patch
        from test_client_trail import MAC as TRAIL_MAC, fixture as trail_fixture
        from test_cluster import membership
        from test_cluster_peer_observations import HB_ROW, VP_ROW, hb, vp
        from test_live_ap_ports import KEY as REAL_KEY, Session, radio_approval

        now = [1000.0]
        session = Session()
        session.responses["show lc-cluster group-membership"] = membership("w1")
        session.responses[CLUSTER_HISTORY] = CLUSTER_HIST_SAMPLE
        session.responses[HEARTBEAT_COMMAND] = hb(HB_ROW)
        session.responses[VLAN_PROBE_COMMAND] = vp(VP_ROW)
        session.responses[CLIENT_TRAIL] = trail_fixture()

        cluster_app = ClusterPeerApproval(
            controller="w1",
            radio_tag=radio_approval().tag,
            approved_at=950,
            valid_until=5000,
            commands=(CLUSTER_HISTORY, HEARTBEAT_COMMAND, VLAN_PROBE_COMMAND),
        )
        trail_app = ClientTrailApproval(
            controller="w1",
            radio_tag=radio_approval().tag,
            approved_at=950,
            valid_until=5000,
            targets=(TRAIL_MAC,),
        )
        with patch("awqm.worker.fingerprint", return_value=REAL_KEY):
            w = ControllerWorker(
                "w1",
                lambda: session,
                clock=lambda: now[0],
                wall=lambda: now[0],
                mode="standard",
                field_approval=radio_approval(),
                enable_cluster=True,
                live_detail=True,
                cluster_peer_approval=cluster_app,
                client_trail_approval=trail_app,
            )
            self.addCleanup(w.close)

            # Drive real worker.tick() across 60s intervals so base polling runs
            # first, then C08/C09/C11 and D09 all execute cleanly with
            # status=='success' (zero parse_error) and populate redacted projections.
            selected_success = []
            base_success = 0
            selected_cmds = {CLUSTER_HISTORY, HEARTBEAT_COMMAND, VLAN_PROBE_COMMAND, CLIENT_TRAIL}
            for _ in range(6):
                for _step in range(len(w.schedule.polls) + 3):
                    r = w.tick()
                    if r is None:
                        break
                    self.assertEqual(r.status, "success", (r.command, r.status))
                    if r.command in selected_cmds:
                        selected_success.append(r.command)
                        break
                    base_success += 1
                now[0] += 60.0

            self.assertGreaterEqual(base_success, 5)
            self.assertIn(CLIENT_TRAIL, selected_success[:2])
            self.assertTrue(selected_cmds.issubset(set(selected_success)), selected_success)
            frame = w.protection_frame()
            self.assertGreaterEqual(len(frame["cluster_peer_evidence"]["observations"]), 1)
            self.assertEqual(frame["client_trail_evidence"]["observed_targets"], 1)

            # High CPU (>=85%) must withhold selected-detail commands while preserving base polling.
            w.schedule.protection.cpu(92, now[0])
            self.assertIsNone(w._selected_detail_tick())

    def test_real_worker_tick_all_five_ap_cluster_and_d09_mixed_success_and_cpu_critical(self):
        """R3 real integration: AP 5 paths + C08/C09/C11 + D09 via worker.tick() with valid fixtures."""
        from unittest.mock import patch
        from awqm.ap_port_status import COMMAND as PORT_CMD
        from awqm.arm_rf_summary import COMMAND as RF_CMD
        from awqm.live_arm_history import COMMAND as ARM_CMD
        from awqm.live_radio_stats import COMMAND as STATS_CMD
        from awqm.monitor_ap_list import COMMAND as MONITOR_CMD
        from test_arm_history import LEGACY as ARM_FIXTURE
        from test_live_rf_summary import fixture as rf_fixture
        from test_client_trail import MAC as TRAIL_MAC, fixture as trail_fixture
        from test_cluster import membership
        from test_cluster_peer_observations import HB_ROW, VP_ROW, hb, vp
        from test_live_ap_ports import KEY as REAL_KEY, Session, approval as ap_approval, radio_approval
        from test_live_monitor_ap import fixture as monitor_fixture
        from test_radio_stats import FIXTURE as STATS_FIXTURE

        now = [1000.0]
        session = Session()
        session.responses["show lc-cluster group-membership"] = membership("w1")
        session.responses[RF_CMD] = rf_fixture()
        session.responses[ARM_CMD] = ARM_FIXTURE
        session.responses[STATS_CMD] = STATS_FIXTURE.replace("TX Timeouts 4", "TX Timeouts 18446744073709551615")
        session.responses[MONITOR_CMD] = monitor_fixture()
        session.responses[CLUSTER_HISTORY] = CLUSTER_HIST_SAMPLE
        session.responses[HEARTBEAT_COMMAND] = hb(HB_ROW)
        session.responses[VLAN_PROBE_COMMAND] = vp(VP_ROW)
        session.responses[CLIENT_TRAIL] = trail_fixture()

        ap_app = ap_approval()
        cluster_app = ClusterPeerApproval(
            controller="w1",
            radio_tag=radio_approval().tag,
            approved_at=950,
            valid_until=9000,
            commands=(CLUSTER_HISTORY, HEARTBEAT_COMMAND, VLAN_PROBE_COMMAND),
        )
        trail_app = ClientTrailApproval(
            controller="w1",
            radio_tag=radio_approval().tag,
            approved_at=950,
            valid_until=9000,
            targets=(TRAIL_MAC,),
        )
        with patch("awqm.worker.fingerprint", return_value=REAL_KEY):
            w = ControllerWorker(
                "w1",
                lambda: session,
                clock=lambda: now[0],
                wall=lambda: now[0],
                mode="standard",
                field_approval=radio_approval(),
                enable_cluster=True,
                live_detail=True,
                port_approval=ap_app,
                rf_approval=ap_app,
                arm_approval=ap_app,
                stats_approval=ap_app,
                monitor_approval=ap_app,
                cluster_peer_approval=cluster_app,
                client_trail_approval=trail_app,
            )
            self.addCleanup(w.close)

            # Drive real worker.tick() across 60s intervals so base polling AND
            # all 5 AP paths + C08/C09/C11 + D09 execute cleanly with status=='success'.
            all_selected = {
                PORT_CMD, RF_CMD, ARM_CMD, STATS_CMD, MONITOR_CMD,
                CLUSTER_HISTORY, HEARTBEAT_COMMAND, VLAN_PROBE_COMMAND, CLIENT_TRAIL,
            }
            succeeded = []
            for _ in range(21):
                for _step in range(len(w.schedule.polls) + 3):
                    r = w.tick()
                    if r is None:
                        break
                    self.assertEqual(r.status, "success", (r.command, r.status))
                    if r.command in all_selected:
                        succeeded.append(r.command)
                        break
                now[0] += 60.0

            # Every one of the 9 selected commands must have succeeded (zero parse_error).
            self.assertEqual(set(succeeded), all_selected, f"missing: {all_selected - set(succeeded)}")
            # Verify generated redacted observation projections exist.
            frame = w.protection_frame()
            self.assertTrue(frame["ap_port_evidence"]["configured"])
            self.assertTrue(frame["rf_summary_evidence"]["configured"])
            self.assertTrue(frame["arm_history_evidence"]["configured"])
            self.assertTrue(frame["radio_stats_evidence"]["configured"])
            self.assertTrue(frame["monitor_ap_list_evidence"]["configured"])
            self.assertGreaterEqual(len(frame["cluster_peer_evidence"]["observations"]), 1)
            self.assertEqual(frame["client_trail_evidence"]["observed_targets"], 1)

            # Under CPU critical (92%), selected detail collection is blocked,
            # while minimum allowed base polling (show cpuload, show lc-cluster group-membership)
            # continues via worker.tick().
            w.schedule.protection.cpu(92, now[0])
            self.assertIsNone(w._selected_detail_tick())
            now[0] += 65.0
            minimal_ran = set()
            for _ in range(len(w.schedule.polls) + 2):
                r = w.tick()
                if r is None:
                    break
                self.assertNotIn(r.command, all_selected)
                minimal_ran.add(r.command)
            self.assertIn("show cpuload", minimal_ran)
            self.assertIn("show lc-cluster group-membership", minimal_ran)


if __name__ == "__main__":
    unittest.main()
