import json
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from awqm.aos8 import ControllerSnapshot, active_details, inventory
from awqm.cli_response import CliReply, ReceiveEvidence
from awqm.cluster import (
    AP_LOAD,
    CLIENT_LOAD,
    MEMBERSHIP,
    ClusterMonitor,
    ap_load,
    client_load,
    group_membership,
    redact_cluster_output,
)
from awqm.cluster_load import verified_active_ap_fallback
from awqm.desktop_operations import DesktopOperations
from awqm.device_profiles import DeviceProfile as Profile
from awqm.diagnostic_view import DiagnosticView
from awqm.engine import Engine
from awqm.local_capture import CaptureStore
from awqm.local_diagnostics import LocalDiagnostics
from awqm.operations_overview import summarize
from awqm.storage import Store
from awqm.worker import ControllerWorker, Reading
from tools.fixtures.fixture_session import FixtureSession


IPS_4 = {
    "WLC-1": "192.0.2.1",
    "WLC-2": "192.0.2.2",
    "WLC-3": "192.0.2.3",
    "WLC-4": "192.0.2.4",
}

IPS_3 = {
    "WLC-1": "192.0.2.1",
    "WLC-2": "192.0.2.2",
    "WLC-3": "192.0.2.3",
}


def make_membership(source, members_ip_map, *, peer_states=None, extra_peers=()):
    peer_states = peer_states or {}
    lines = [
        'Cluster Enabled, Profile Name = "corp-secret-profile"',
        "VRRP Passphrase: TOP-SECRET-VRRP-KEY",
        "Cluster Info Table",
        "------------------",
        "Type IPv4 Address Priority Connection-Type STATUS",
        "---- --------------- -------- --------------- ------",
        f"self {members_ip_map[source]} 128 N/A CONNECTED (Leader)",
    ]
    for name, addr in members_ip_map.items():
        if name == source:
            continue
        state = peer_states.get(name, "CONNECTED")
        lines.append(f"peer {addr} 128 L2-Connected {state} (Member)")
    for extra_addr, extra_state in extra_peers:
        lines.append(f"peer {extra_addr} 128 L2-Connected {extra_state} (Member)")
    return "\n".join(lines) + "\n"


def make_load(source, members_ip_map, kind, counts_map, *, extra_rows=(), bad_total=False):
    lines = [
        f"Cluster Load Distribution for {kind}",
        "------------------",
        f"Type IPv4 Address Active {kind} Standby {kind}",
        "---- --------------- ------ ------",
    ]
    total_a = total_s = 0
    for name, addr in members_ip_map.items():
        role = "self" if name == source else "peer"
        a, s = counts_map[name]
        total_a += a
        total_s += s
        lines.append(f"{role} {addr} {a} {s}")
    for addr, a, s in extra_rows:
        total_a += a
        total_s += s
        lines.append(f"peer {addr} {a} {s}")
    lines.append(f"Total: Active {kind} {total_a + (1 if bad_total else 0)} Standby {kind} {total_s}")
    return "\n".join(lines) + "\n"


def make_cluster_frame(source, members_ip_map, at, *, ap_counts=None, client_counts=None,
                       cpu=20, connected=True, disabled=(), mem_at=None, extra_peers=(), extra_load_rows=()):
    m_at = at if mem_at is None else mem_at
    readings = {
        "show cpuload": Reading("show cpuload", "success", at, cpu),
        MEMBERSHIP: Reading(MEMBERSHIP, "success", m_at, group_membership(make_membership(source, members_ip_map, extra_peers=extra_peers))),
    }
    if ap_counts is not None:
        readings[AP_LOAD] = Reading(
            AP_LOAD, "success", at,
            ap_load(make_load(source, members_ip_map, "APs", ap_counts, extra_rows=extra_load_rows)),
        )
    if client_counts is not None:
        readings[CLIENT_LOAD] = Reading(
            CLIENT_LOAD, "success", at,
            client_load(make_load(source, members_ip_map, "Clients", client_counts, extra_rows=extra_load_rows)),
        )
    return {"connected": connected, "disabled": tuple(disabled), "readings": readings}


class _DesktopClusterShell:
    def __init__(self, responses, *, on_call=None):
        self.responses = dict(responses)
        self.calls = []
        self.on_call = on_call
        self.transport = None

    def run_response(self, command, *, target=None, timeout=30, idle_timeout=10):
        self.calls.append(command)
        if self.on_call is not None:
            self.on_call(command, self.calls)
        raw = self.responses.get(command, "% Invalid input detected at '^' marker.")
        return CliReply(
            raw,
            ReceiveEvidence(command, source="ssh", prompt_status="matched", echo_status="matched"),
        )

    def run(self, command, target=None, timeout=30, idle_timeout=10):
        return self.run_response(command, target=target, timeout=timeout, idle_timeout=idle_timeout).text

    def close(self):
        pass


class ClusterLoadDistributionTests(unittest.TestCase):
    def test_single_4wlc_cluster_paired_service_and_desktop_collection(self):
        ap_counts = {"WLC-1": (40, 20), "WLC-2": (30, 30), "WLC-3": (30, 20), "WLC-4": (0, 30)}
        cl_counts = {"WLC-1": (400, 100), "WLC-2": (300, 200), "WLC-3": (200, 300), "WLC-4": (100, 400)}

        # 1) Service Engine: paired membership-before-load keeps 30s alignment across 120s+ cycles.
        now = [1000]
        clock = lambda: now[0]
        calls = {k: [] for k in IPS_4}
        workers = []
        for idx, name in enumerate(IPS_4, 1):
            s = FixtureSession(idx)
            s.responses.update({
                MEMBERSHIP: make_membership(name, IPS_4),
                AP_LOAD: make_load(name, IPS_4, "APs", ap_counts),
                CLIENT_LOAD: make_load(name, IPS_4, "Clients", cl_counts),
            })
            orig = s.run
            def _run(cmd, *a, src=name, fn=orig, **kw):
                calls[src].append(cmd)
                return fn(cmd, *a, **kw)
            s.run = _run
            workers.append(ControllerWorker(name, lambda s=s: s, clock, clock, mode="standard", enable_cluster=True))

        with tempfile.TemporaryDirectory() as root:
            store = Store(root, mode="diagnostic")
            engine = Engine(workers, store, clock=clock, wall=clock, cluster_monitor=ClusterMonitor(IPS_4))
            try:
                for _ in range(80):
                    engine.pulse()
                    time.sleep(0.01)
                    now[0] += 1
                    cv = engine.cluster_view or {}
                    if (cv.get("load", {}).get("ap", {}).get("active_total") == 100
                            and cv.get("load", {}).get("client", {}).get("active_total") == 1000):
                        break
                self.assertEqual(engine.cluster_view["load"]["ap"]["active_total"], 100)
                self.assertEqual(engine.cluster_view["load"]["ap"]["standby_total"], 100)
                self.assertEqual(engine.cluster_view["load"]["client"]["active_total"], 1000)
                self.assertNotIn("192.0.2.", json.dumps(engine.cluster_view))
                # Only representative WLC-1 ran AP_LOAD / CLIENT_LOAD.
                self.assertIn(AP_LOAD, calls["WLC-1"])
                self.assertIn(CLIENT_LOAD, calls["WLC-1"])
                for non_rep in ("WLC-2", "WLC-3", "WLC-4"):
                    self.assertNotIn(AP_LOAD, calls[non_rep])
                    self.assertNotIn(CLIENT_LOAD, calls[non_rep])

                # Advance 140s so old load/membership approach expiry; paired scheduling must
                # refresh MEMBERSHIP immediately ahead of AP_LOAD/CLIENT_LOAD so alignment stays <=30s.
                first_load_at = engine.cluster_view["load"]["ap"]["observed_at"]
                now[0] += 140
                for _ in range(80):
                    engine.pulse()
                    time.sleep(0.01)
                    now[0] += 1
                    cv = engine.cluster_view or {}
                    ap_l = cv.get("load", {}).get("ap", {})
                    if ap_l.get("observed_at") and ap_l["observed_at"] > first_load_at and ap_l.get("active_total") == 100:
                        break
                ap_l2 = engine.cluster_view["load"]["ap"]
                self.assertEqual(ap_l2["active_total"], 100)
                self.assertLessEqual(abs(ap_l2["observed_at"] - ap_l2["membership_at"]), 30)
            finally:
                engine.close()

        # 2) Desktop LocalDiagnostics.accept(): paired serial ticks complete MEMBERSHIP->AP->CLIENT in Round 1.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "desktop" / "data"
            profiles = [Profile(name, addr, "fixture") for name, addr in IPS_4.items()]
            diag = LocalDiagnostics(root, profiles=lambda: profiles, core_only=False)
            diag.open_writer(profiles[0])
            try:
                shells = {}
                stopped = threading.Event()
                t_wall = int(time.time())
                for p in profiles:
                    shells[p.id] = _DesktopClusterShell({
                        MEMBERSHIP: make_membership(p.id, IPS_4),
                        AP_LOAD: make_load(p.id, IPS_4, "APs", ap_counts),
                        CLIENT_LOAD: make_load(p.id, IPS_4, "Clients", cl_counts),
                    })
                    diag.accept(
                        p.id, shells[p.id],
                        {"show cpuload": 22}, {"show cpuload": t_wall},
                        [{"command": "show cpuload", "status": "parsed"}],
                        [], None, 0,
                        started=time.monotonic(), stopped=stopped, supplemental=True,
                    )
                # Representative WLC-1 ran MEMBERSHIP -> AP_LOAD -> CLIENT_LOAD in Round 1.
                self.assertEqual(shells["WLC-1"].calls, [MEMBERSHIP, AP_LOAD, CLIENT_LOAD])
                for other in ("WLC-2", "WLC-3", "WLC-4"):
                    self.assertEqual(shells[other].calls, [MEMBERSHIP])

                ov = summarize(diag.view(), {}, source="desktop", registered_controllers=tuple(IPS_4))
                ap_ov = ov["load"]["ap"]
                cl_ov = ov["load"]["client"]
                self.assertEqual(ap_ov["data_source"], "cluster_load")
                self.assertTrue(ap_ov["official_cluster_total"])
                self.assertEqual(ap_ov["active_total"], 100)
                self.assertEqual(ap_ov["standby_total"], 100)
                self.assertEqual(ap_ov["active_spread"]["max"], 40)
                self.assertEqual(ap_ov["active_spread"]["min"], 0)
                self.assertEqual(ap_ov["active_spread"]["spread"], 40)
                wlc4 = next(r for r in ap_ov["rows"] if r["controller"] == "WLC-4")
                self.assertEqual(wlc4["active"], 0)
                self.assertEqual(wlc4["active_share_percent"], 0.0)
                self.assertEqual(wlc4["standby"], 30)
                self.assertEqual(wlc4["standby_share_percent"], 30.0)
                self.assertEqual(cl_ov["active_total"], 1000)
                self.assertEqual(cl_ov["active_spread"]["spread"], 300)
                self.assertNotIn("192.0.2.", json.dumps(ov["load"]))
            finally:
                diag.close_writer()

    def test_desktop_budget_splits_ap_and_client_across_rounds_with_deferred_reason_and_paired_retry(self):
        ap_counts = {"WLC-1": (12, 8), "WLC-2": (8, 12)}
        cl_counts = {"WLC-1": (50, 50), "WLC-2": (50, 50)}
        ips2 = {"WLC-1": "192.0.2.1", "WLC-2": "192.0.2.2"}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "desktop" / "data"
            profiles = [Profile(name, addr, "fixture") for name, addr in ips2.items()]
            diag = LocalDiagnostics(root, profiles=lambda: profiles, core_only=False)
            diag.open_writer(profiles[0])
            try:
                # Use a controlled monotonic clock to trigger time-budget stop right after AP_LOAD!
                fake_mono = [1000.0]
                fake_wall = [1700000000.0]

                def on_call(cmd, history):
                    if cmd == MEMBERSHIP:
                        fake_mono[0] += 5.0
                        fake_wall[0] += 5.0
                    elif cmd == AP_LOAD:
                        # Jump close to the 60s round deadline (30s base work + 28.5s supplemental).
                        fake_mono[0] += 23.5
                        fake_wall[0] += 23.5

                w1 = diag._runtime.engine.workers["WLC-1"]
                w1.clock = lambda: fake_mono[0]
                w1.wall = lambda: fake_wall[0]
                w1.schedule.due = {k: fake_mono[0] for k in w1.schedule.polls}
                diag._runtime.engine.clock = lambda: fake_mono[0]
                diag._runtime.engine.wall = lambda: fake_wall[0]
                diag._view.clock = lambda: fake_wall[0]

                shell = _DesktopClusterShell({
                    MEMBERSHIP: make_membership("WLC-1", ips2),
                    AP_LOAD: make_load("WLC-1", ips2, "APs", ap_counts),
                    CLIENT_LOAD: make_load("WLC-1", ips2, "Clients", cl_counts),
                }, on_call=on_call)

                stopped = threading.Event()
                with patch("awqm.local_diagnostics.time.monotonic", side_effect=lambda: fake_mono[0]), \
                     patch("awqm.local_diagnostics.time.time", side_effect=lambda: fake_wall[0]):
                    # Round 1: budget finishes MEMBERSHIP + AP_LOAD, defers CLIENT_LOAD.
                    diag.accept(
                        "WLC-1", shell,
                        {"show cpuload": 20}, {"show cpuload": int(fake_wall[0])},
                        [{"command": "show cpuload", "status": "parsed"}],
                        [], None, 0,
                        started=fake_mono[0] - 30.0, stopped=stopped, supplemental=True,
                        schedule={"show cpuload": {"interval": 60, "next_due_at": int(fake_wall[0] + 60)}},
                    )
                    self.assertEqual(shell.calls, [MEMBERSHIP, AP_LOAD])
                    ov1 = summarize(diag.view(), {}, source="desktop", registered_controllers=tuple(ips2))
                    self.assertEqual(ov1["load"]["ap"]["active_total"], 20)
                    self.assertEqual(ov1["load"]["client"]["status"], "unknown")
                    self.assertEqual(ov1["load"]["client"]["reason"], "budget_deferred")
                    w1_cl_diag = next(d for d in ov1["load"]["client"]["command_diagnostics"] if d["controller"] == "WLC-1")
                    self.assertEqual(w1_cl_diag["reason"], "budget_deferred")
                    self.assertIsNotNone(w1_cl_diag["next_due_at"])

                    # Round 2 (60s later): old MEMBERSHIP is >30s old, so worker MUST pair fresh MEMBERSHIP before CLIENT_LOAD!
                    fake_mono[0] += 60.0
                    fake_wall[0] += 60.0
                    shell.on_call = lambda cmd, _h: (fake_mono.__setitem__(0, fake_mono[0] + 1.0),
                                                     fake_wall.__setitem__(0, fake_wall[0] + 1.0))
                    diag.accept(
                        "WLC-1", shell,
                        {"show cpuload": 20}, {"show cpuload": int(fake_wall[0])},
                        [{"command": "show cpuload", "status": "parsed"}],
                        [], None, 0,
                        started=fake_mono[0], stopped=stopped, supplemental=True,
                    )
                    self.assertEqual(shell.calls, [MEMBERSHIP, AP_LOAD, MEMBERSHIP, CLIENT_LOAD])
                    ov2 = summarize(diag.view(), {}, source="desktop", registered_controllers=tuple(ips2))
                    self.assertEqual(ov2["load"]["client"]["active_total"], 100)
                    self.assertLessEqual(abs(ov2["load"]["client"]["observed_at"] - ov2["load"]["client"]["membership_at"]), 30)
            finally:
                diag.close_writer()

    def test_multi_cluster_2plus2_separate_representatives_and_never_force_summed(self):
        g1 = {"WLC-1": "192.0.2.1", "WLC-2": "192.0.2.2"}
        g2 = {"WLC-3": "192.0.2.3", "WLC-4": "192.0.2.4"}
        ap_g1 = {"WLC-1": (15, 25), "WLC-2": (25, 15)}
        ap_g2 = {"WLC-3": (60, 40), "WLC-4": (40, 60)}
        cl_g1 = {"WLC-1": (120, 80), "WLC-2": (80, 120)}
        cl_g2 = {"WLC-3": (300, 200), "WLC-4": (200, 300)}

        now = [1000]
        clock = lambda: now[0]
        calls = {k: [] for k in IPS_4}
        workers = []
        for idx, name in enumerate(IPS_4, 1):
            grp, ap_c, cl_c = (g1, ap_g1, cl_g1) if name in g1 else (g2, ap_g2, cl_g2)
            s = FixtureSession(idx)
            s.responses.update({
                MEMBERSHIP: make_membership(name, grp),
                AP_LOAD: make_load(name, grp, "APs", ap_c),
                CLIENT_LOAD: make_load(name, grp, "Clients", cl_c),
            })
            orig = s.run
            def _run(cmd, *a, src=name, fn=orig, **kw):
                calls[src].append(cmd)
                return fn(cmd, *a, **kw)
            s.run = _run
            workers.append(ControllerWorker(name, lambda s=s: s, clock, clock, mode="standard", enable_cluster=True))

        with tempfile.TemporaryDirectory() as root:
            store = Store(root, mode="diagnostic")
            cm = ClusterMonitor(IPS_4)
            engine = Engine(workers, store, clock=clock, wall=clock, cluster_monitor=cm)
            try:
                for _ in range(100):
                    engine.pulse()
                    time.sleep(0.01)
                    now[0] += 1
                    cv = engine.cluster_view or {}
                    ap_groups = cv.get("load", {}).get("ap", {}).get("groups") or []
                    if (cv.get("load", {}).get("ap", {}).get("status") == "multi_cluster"
                            and len(ap_groups) == 2
                            and all(g.get("active_total") is not None for g in ap_groups)):
                        break
                self.assertEqual(sorted(cm.representatives), ["WLC-1", "WLC-3"])
                self.assertIn(AP_LOAD, calls["WLC-1"])
                self.assertIn(AP_LOAD, calls["WLC-3"])
                self.assertNotIn(AP_LOAD, calls["WLC-2"])
                self.assertNotIn(AP_LOAD, calls["WLC-4"])

                cv = engine.cluster_view
                self.assertEqual(cv["load"]["ap"]["status"], "multi_cluster")
                self.assertEqual(cv["load"]["ap"]["registration_scope"], "multi_cluster")
                self.assertIsNone(cv["load"]["ap"]["active_total"])
                self.assertIsNone(cv["load"]["ap"]["standby_total"])
                self.assertEqual(cv["load"]["ap"]["rows"], [])
                self.assertEqual(len(cv["load"]["ap"]["groups"]), 2)
                self.assertEqual([g["active_total"] for g in cv["load"]["ap"]["groups"]], [40, 100])
                self.assertNotIn("192.0.2.", json.dumps(cv))

                view = DiagnosticView(store, clock, key=b"s05")
                view.publish(engine.last_result, [])
                ov = summarize(view, {}, source="service", registered_controllers=tuple(IPS_4))
                self.assertEqual(ov["load"]["ap"]["status"], "multi_cluster")
                self.assertFalse(ov["load"]["ap"]["official_cluster_total"])
                self.assertIsNone(ov["load"]["ap"]["active_total"])
                self.assertEqual(len(ov["load"]["ap"]["groups"]), 2)
                self.assertEqual(ov["load"]["ap"]["groups"][0]["active_spread"]["spread"], 10)
                self.assertEqual(ov["load"]["ap"]["groups"][1]["active_spread"]["spread"], 20)
            finally:
                engine.close()

    def test_partial_cluster_registration_validates_total_without_ip_leak_or_fake_full_total(self):
        cm = ClusterMonitor(IPS_3)
        ap_counts = {"WLC-1": (20, 10), "WLC-2": (30, 20), "WLC-3": (10, 30)}
        cl_counts = {"WLC-1": (100, 50), "WLC-2": (200, 100), "WLC-3": (50, 150)}
        extra_peers = [("192.0.2.99", "CONNECTED")]
        extra_ap = [("192.0.2.99", 40, 40)]
        extra_cl = [("192.0.2.99", 150, 200)]
        frames = {
            "WLC-1": make_cluster_frame(
                "WLC-1", IPS_3, 1000, ap_counts=ap_counts, client_counts=cl_counts,
                extra_peers=extra_peers, extra_load_rows=extra_ap,
            ),
        }
        # Override client_load with matching extra client row.
        frames["WLC-1"]["readings"][CLIENT_LOAD] = Reading(
            CLIENT_LOAD, "success", 1000,
            client_load(make_load("WLC-1", IPS_3, "Clients", cl_counts, extra_rows=extra_cl)),
        )
        rep = cm.report(frames, 1000)
        self.assertNotIn("192.0.2.", json.dumps(rep))
        ap_l = rep["load"]["ap"]
        self.assertEqual(ap_l["status"], "single_source")
        self.assertEqual(ap_l["registration_scope"], "partial_cluster_registration")
        self.assertEqual(ap_l["unregistered_member_count"], 1)
        self.assertIsNone(ap_l["active_total"])
        self.assertIsNone(ap_l["standby_total"])
        self.assertEqual(ap_l["registered_active_subtotal"], 60)
        self.assertEqual(ap_l["cluster_total_active"], 100)
        self.assertEqual(len(ap_l["rows"]), 3)

        with tempfile.TemporaryDirectory() as root:
            view = DiagnosticView(Store(root, mode="diagnostic"), lambda: 1000, key=b"s05")
            view.publish({"cluster": rep}, [])
            ov = summarize(view, {}, source="service", registered_controllers=tuple(IPS_3))
            self.assertNotIn("192.0.2.", json.dumps(ov["load"]))
            self.assertFalse(ov["load"]["ap"]["official_cluster_total"])
            self.assertIsNone(ov["load"]["ap"]["active_total"])
            self.assertEqual(ov["load"]["ap"]["registered_active_subtotal"], 60)
            self.assertEqual(ov["load"]["ap"]["cluster_total_active"], 100)
            w1 = next(r for r in ov["load"]["ap"]["rows"] if r["controller"] == "WLC-1")
            self.assertEqual(w1["active_share_percent"], 20.0)  # 20 / 100 cluster total!

    def test_30s_boundary_total_mismatch_conflict_handover_cpu_protection_reconnect_and_last_valid(self):
        ips2 = {"WLC-1": "192.0.2.1", "WLC-2": "192.0.2.2"}
        ap_c1 = {"WLC-1": (15, 25), "WLC-2": (25, 15)}
        ap_c2 = {"WLC-1": (20, 20), "WLC-2": (20, 20)}
        cl_c = {"WLC-1": (100, 200), "WLC-2": (200, 100)}
        cm = ClusterMonitor(ips2)

        # Exact 30s boundary valid -> populates last_valid.
        f30 = {"WLC-1": make_cluster_frame("WLC-1", ips2, 1000, mem_at=970, ap_counts=ap_c1, client_counts=cl_c)}
        r30 = cm.report(f30, 1000)
        self.assertEqual(r30["load"]["ap"]["status"], "single_source")
        self.assertEqual(r30["load"]["ap"]["active_total"], 40)
        self.assertFalse(r30["load"]["ap"]["last_valid"]["stale"])

        # 31s boundary -> time_unaligned, current empty, last_valid preserved with stale=True.
        f31 = {"WLC-1": make_cluster_frame("WLC-1", ips2, 1001, mem_at=970, ap_counts=ap_c1, client_counts=cl_c)}
        r31 = cm.report(f31, 1001)
        self.assertEqual(r31["load"]["ap"]["status"], "time_unaligned")
        self.assertEqual(r31["load"]["ap"]["rows"], [])
        self.assertIsNone(r31["load"]["ap"]["active_total"])
        self.assertTrue(r31["load"]["ap"]["last_valid"]["stale"])
        self.assertEqual(r31["load"]["ap"]["last_valid"]["active_total"], 40)

        # Conflicting sources inside 30s common window -> conflicting_observations, last_valid preserved.
        f_conf = {
            "WLC-1": make_cluster_frame("WLC-1", ips2, 1005, ap_counts=ap_c1, client_counts=cl_c),
            "WLC-2": make_cluster_frame("WLC-2", ips2, 1005, ap_counts=ap_c2, client_counts=cl_c),
        }
        r_conf = cm.report(f_conf, 1005)
        self.assertEqual(r_conf["load"]["ap"]["status"], "conflicting_observations")
        self.assertIsNone(r_conf["load"]["ap"]["active_total"])
        self.assertTrue(r_conf["load"]["ap"]["last_valid"]["stale"])

        # Bad Total footer via worker -> classified as total_mismatch & preserves last_valid.
        s = FixtureSession(1)
        s.responses[MEMBERSHIP] = make_membership("WLC-1", ips2)
        s.responses[AP_LOAD] = make_load("WLC-1", ips2, "APs", ap_c1, bad_total=True)
        s.responses[CLIENT_LOAD] = make_load("WLC-1", ips2, "Clients", cl_c)
        t = [1010]
        w = ControllerWorker("WLC-1", lambda: s, lambda: t[0], lambda: t[0], mode="standard", enable_cluster=True)
        try:
            for _ in range(12):
                w.tick(cluster_load=True)
            cf = w.cluster_frame()
            self.assertEqual(cf["readings"][AP_LOAD].status, "parse_error")
            self.assertEqual(cf["readings"][AP_LOAD].reason, "total_mismatch")
            r_bad = cm.report({"WLC-1": cf}, 1010)
            self.assertEqual(r_bad["load"]["ap"]["status"], "unknown")
            self.assertEqual(r_bad["load"]["ap"]["reason"], "total_mismatch")
            self.assertTrue(r_bad["load"]["ap"]["last_valid"]["stale"])
        finally:
            w.close()

        # Representative handover on CPU >= 70% after 30s tenure, and 120s rotation.
        cm2 = ClusterMonitor(ips2)
        f_base = {k: make_cluster_frame(k, ips2, 1000, cpu=20, ap_counts=ap_c1, client_counts=cl_c) for k in ips2}
        self.assertEqual(cm2.choose(f_base, 1000), "WLC-1")
        f_hi = {
            "WLC-1": make_cluster_frame("WLC-1", ips2, 1031, cpu=75, ap_counts=ap_c1, client_counts=cl_c),
            "WLC-2": make_cluster_frame("WLC-2", ips2, 1031, cpu=20, ap_counts=ap_c1, client_counts=cl_c),
        }
        self.assertEqual(cm2.choose(f_hi, 1031), "WLC-2")
        f_rot = {k: make_cluster_frame(k, ips2, 1152, cpu=20, ap_counts=ap_c1, client_counts=cl_c) for k in ips2}
        self.assertEqual(cm2.choose(f_rot, 1152), "WLC-1")

        # Reconnect invalidates current readings while DiagnosticView preserves last_valid as stale.
        with tempfile.TemporaryDirectory() as root:
            clock_now = [1000]
            view = DiagnosticView(Store(root, mode="diagnostic"), lambda: clock_now[0], key=b"s05")
            view.publish({"cluster": r30}, [])
            ov_live = summarize(view, {}, source="service", registered_controllers=tuple(ips2))
            self.assertEqual(ov_live["load"]["ap"]["active_total"], 40)
            # Simulate reconnect/disconnected frame.
            r_disc = cm.report({"WLC-1": {"connected": False, "readings": {}, "disabled": ()}}, 1005)
            clock_now[0] = 1005
            view.publish({"cluster": r_disc}, [])
            ov_disc = summarize(view, {}, source="service", registered_controllers=tuple(ips2))
            self.assertIsNone(ov_disc["load"]["ap"]["active_total"])
            self.assertEqual(ov_disc["load"]["ap"]["data_source"], "last_valid_cluster_load")
            self.assertTrue(ov_disc["load"]["ap"]["last_valid"]["stale"])
            self.assertEqual(ov_disc["load"]["ap"]["last_valid"]["active_total"], 40)

    def test_redacted_desktop_cluster_capture_strips_vrrp_passphrase_and_zero_extra_ssh(self):
        # Direct unit check of redact_cluster_output including error output without table title.
        raw_mem = make_membership("WLC-1", IPS_3)
        red = redact_cluster_output(MEMBERSHIP, raw_mem)
        self.assertIn("Cluster Info Table", red)
        self.assertNotIn("TOP-SECRET-VRRP-KEY", red)
        self.assertNotIn("corp-secret-profile", red)
        red_err = redact_cluster_output(MEMBERSHIP, "Profile Name = secret-p\nVRRP Passphrase: leak-me\n% Error")
        self.assertNotIn("secret-p", red_err)
        self.assertNotIn("leak-me", red_err)

        # Full LocalDiagnostics + CaptureStore + DesktopOperations integration with zero extra SSH on open.
        ips2 = {"WLC-1": "192.0.2.1", "WLC-2": "192.0.2.2"}
        ap_c = {"WLC-1": (10, 5), "WLC-2": (5, 10)}
        cl_c = {"WLC-1": (40, 20), "WLC-2": (20, 40)}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "desktop" / "data"
            profiles = [Profile(k, v, "fixture") for k, v in ips2.items()]
            captures = CaptureStore()
            self.addCleanup(captures.close)
            diag = LocalDiagnostics(root, profiles=lambda: profiles, core_only=False)
            diag.open_writer(profiles[0])
            try:
                shell = _DesktopClusterShell({
                    MEMBERSHIP: make_membership("WLC-1", ips2),
                    AP_LOAD: make_load("WLC-1", ips2, "APs", ap_c),
                    CLIENT_LOAD: make_load("WLC-1", ips2, "Clients", cl_c),
                })
                t_wall = int(time.time())
                epoch = captures.identity_epoch("WLC-1")
                diag.accept(
                    "WLC-1", shell,
                    {"show cpuload": 18}, {"show cpuload": t_wall},
                    [{"command": "show cpuload", "status": "parsed"}],
                    [], captures, epoch,
                    started=time.monotonic(), stopped=threading.Event(), supplemental=True,
                )
                calls_after_poll = list(shell.calls)
                self.assertEqual(calls_after_poll, [MEMBERSHIP, AP_LOAD, CLIENT_LOAD])

                # Opening and reading all 3 cluster captures requires ZERO extra SSH and strips secrets.
                for cmd in (MEMBERSHIP, AP_LOAD, CLIENT_LOAD):
                    meta = captures.recent_metadata("WLC-1", cmd)
                    self.assertIsNotNone(meta)
                    self.assertEqual(meta.availability, "available")
                    key = ("a" if cmd == MEMBERSHIP else "b" if cmd == AP_LOAD else "c") * 64
                    grant = captures.open_recent("WLC-1", key, meta.snapshot_id)
                    self.assertIsNotNone(grant)
                    payload = captures.read_recent("WLC-1", key, meta.snapshot_id, meta.run_id, cmd)
                    self.assertIsNotNone(payload)
                    serialized = json.dumps(payload)
                    self.assertNotIn("TOP-SECRET-VRRP-KEY", serialized)
                    self.assertNotIn("corp-secret-profile", serialized)
                    self.assertTrue(payload["table"]["blocks"][0]["rows"])
                    captures.discard(key)

                # DesktopOperations overview includes capture sidecars without raw text or extra SSH.
                devices = SimpleNamespace(
                    profiles=SimpleNamespace(root=Path(tmp) / "desktop", list=lambda: profiles),
                    monitor=SimpleNamespace(tray_metadata=lambda ids: ()),
                    lock=threading.RLock(),
                    _registered_ids=tuple(ips2),
                    observation_scope_revision=0,
                    closed=False,
                    handoff_pending=False,
                    captures=captures,
                )
                ops = DesktopOperations(devices, diag)
                ov = ops.overview(diag.view(), {})
                w1_diag = next(d for d in ov["load"]["ap"]["command_diagnostics"] if d["controller"] == "WLC-1")
                self.assertEqual(w1_diag["capture"]["availability"], "available")
                self.assertIsNotNone(w1_diag["capture"]["snapshot_id"])
                self.assertNotIn("Cluster Load Distribution", json.dumps(ov))
                self.assertEqual(shell.calls, calls_after_poll)

                # Owner invalidation revokes cluster captures identically to base captures.
                captures.invalidate_owner("WLC-1")
                self.assertIsNone(captures.recent_metadata("WLC-1", AP_LOAD))
            finally:
                diag.close_writer()

    def test_fallback_active_ap_deduplication_conflict_exclusion_zero_vs_unknown_and_filters(self):
        # Build 4-WLC snapshots with:
        # - AP-1 (unique Active on WLC-1, SA standby on WLC-2)
        # - AP-CONFLICT (competing 'A' claims on BOTH WLC-1 and WLC-2 -> must be excluded!)
        # - WLC-3 has 0 Active APs (exact 0, distinct from unknown!)
        # - AP-4A and AP-4B uniquely Active on WLC-4.
        def _snap(ctrl, anchor_at, inv_rows, act_rows):
            return ControllerSnapshot(
                ctrl, anchor_at, inv_rows, act_rows, [],
                inventory_at=anchor_at, anchor_at=anchor_at,
            )

        inv_shared = [
            {"name": "AP-1", "ip": "198.51.100.1", "mac": "02:00:00:00:00:01"},
            {"name": "AP-CONFLICT", "ip": "198.51.100.2", "mac": "02:00:00:00:00:02"},
            {"name": "AP-4A", "ip": "198.51.100.4", "mac": "02:00:00:00:00:04"},
            {"name": "AP-4B", "ip": "198.51.100.5", "mac": "02:00:00:00:00:05"},
        ]
        snaps = [
            _snap("WLC-1", 2000, inv_shared, [
                {"name": "AP-1", "ip": "198.51.100.1", "roles": {"A"}, "radios": []},
                {"name": "AP-CONFLICT", "ip": "198.51.100.2", "roles": {"A"}, "radios": []},
            ]),
            _snap("WLC-2", 2005, inv_shared, [
                {"name": "AP-1", "ip": "198.51.100.1", "roles": {"SA"}, "radios": []},
                {"name": "AP-CONFLICT", "ip": "198.51.100.2", "roles": {"A"}, "radios": []},
            ]),
            _snap("WLC-3", 2010, inv_shared, []),
            _snap("WLC-4", 2015, inv_shared, [
                {"name": "AP-4A", "ip": "198.51.100.4", "roles": {"A"}, "radios": []},
                {"name": "AP-4B", "ip": "198.51.100.5", "roles": {"A"}, "radios": []},
            ]),
        ]
        fb = verified_active_ap_fallback(snaps, tuple(IPS_4), 2020, site="site", max_skew=30)
        self.assertTrue(fb["available"])
        self.assertFalse(fb["official_cluster_total"])
        self.assertFalse(fb["standby_estimated"])
        self.assertFalse(fb["client_estimated"])
        self.assertTrue(fb["aligned"])
        self.assertEqual(fb["verified_active_total"], 3)
        self.assertEqual(fb["excluded_ambiguous_or_conflicting"], 2)
        self.assertNotIn("198.51.100.", json.dumps(fb))
        self.assertNotIn("02:00:00:00", json.dumps(fb))
        by_ctrl = {r["controller"]: r for r in fb["rows"]}
        self.assertEqual(by_ctrl["WLC-1"]["active"], 1)
        self.assertIsNone(by_ctrl["WLC-1"]["standby"])
        self.assertEqual(by_ctrl["WLC-2"]["active"], 0)
        self.assertIsNone(by_ctrl["WLC-2"]["standby"])
        self.assertEqual(by_ctrl["WLC-3"]["active"], 0)
        self.assertEqual(by_ctrl["WLC-3"]["active_share_percent"], 0.0)
        self.assertEqual(by_ctrl["WLC-4"]["active"], 2)
        self.assertEqual(fb["active_spread"]["spread"], 2)
        self.assertIsNone(fb["standby_spread"]["spread"])

        # Unaligned sources (31s skew > 30s) must withhold combined total!
        snaps_skew = [
            snaps[0], snaps[1], snaps[2],
            replace(snaps[3], anchor_at=2031, observed_at=2031),
        ]
        fb_skew = verified_active_ap_fallback(snaps_skew, tuple(IPS_4), 2035, site="site", max_skew=30)
        self.assertTrue(fb_skew["available"])
        self.assertFalse(fb_skew["aligned"])
        self.assertIsNone(fb_skew["verified_active_total"])
        self.assertEqual(fb_skew["total_withheld_reason"], "time_unaligned_sources")

        # Incomplete coverage (3/4 WLCs) must also withhold combined total!
        fb_part = verified_active_ap_fallback(snaps[:3], tuple(IPS_4), 2020, site="site", max_skew=30)
        self.assertIsNone(fb_part["verified_active_total"])
        self.assertEqual(fb_part["total_withheld_reason"], "incomplete_coverage")

        # Overview wiring: official unavailable -> AP uses fallback, Client NEVER uses fallback; filters respected!
        with tempfile.TemporaryDirectory() as root:
            view = DiagnosticView(Store(root, mode="diagnostic"), lambda: 2020, key=b"s05")
            view.publish({"cluster": ClusterMonitor(IPS_4).report({}, 2020), "active_ap_fallback": fb}, [])
            ov = summarize(view, {}, source="service", registered_controllers=tuple(IPS_4))
            self.assertEqual(ov["load"]["ap"]["data_source"], "active_ap_fallback")
            self.assertFalse(ov["load"]["ap"]["official_cluster_total"])
            self.assertEqual(ov["load"]["ap"]["fallback"]["verified_active_total"], 3)
            self.assertEqual(ov["load"]["client"]["data_source"], "unavailable")
            self.assertIsNone(ov["load"]["client"]["fallback"])

            # Single-controller filter on fallback withholds full total and returns only WLC-4.
            ov_ctrl = summarize(view, {"controller": "WLC-4"}, source="service", registered_controllers=tuple(IPS_4))
            self.assertEqual(ov_ctrl["load"]["ap"]["filter_scope"], "single_controller")
            self.assertIsNone(ov_ctrl["load"]["ap"]["fallback"]["verified_active_total"])
            self.assertEqual([r["controller"] for r in ov_ctrl["load"]["ap"]["fallback"]["rows"]], ["WLC-4"])

            # Population filter (band=5GHz) explicitly refuses misleading cluster load totals.
            ov_band = summarize(view, {"band": "5GHz"}, source="service", registered_controllers=tuple(IPS_4))
            self.assertEqual(ov_band["load"]["ap"]["status"], "scope_unsupported")
            self.assertEqual(ov_band["load"]["ap"]["reason"], "filter_not_supported_for_cluster_load")
            self.assertIsNone(ov_band["load"]["ap"]["fallback"])
            self.assertEqual(ov_band["load"]["client"]["status"], "scope_unsupported")


if __name__ == "__main__":
    unittest.main()
