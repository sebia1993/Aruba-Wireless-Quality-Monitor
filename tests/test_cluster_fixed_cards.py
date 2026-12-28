"""RE-003 (S04) tests: fixed registered WLC cards, separated state dimensions, and link continuity."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from tools.fixtures.https.auth import Auth, AuthDenied
from awqm.cluster import ClusterMonitor, MEMBERSHIP, group_membership
from awqm.desktop_operations import DesktopOperations
from awqm.device_profiles import DeviceProfile, Profiles
from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.operations_overview import summarize
from awqm.storage import Store
from awqm.worker import Reading


IPS_4 = {
    "WLC-1": "192.0.2.11",
    "WLC-2": "192.0.2.12",
    "WLC-3": "192.0.2.13",
    "WLC-4": "192.0.2.14",
}


def _membership_text(source, targets, *, peer_states=None, extra_peers=()):
    peer_states = peer_states or {}
    lines = [
        'Cluster Enabled, Profile Name = "fixture"',
        "Cluster Info Table",
        "------------------",
        "Type IPv4 Address Priority Connection-Type STATUS",
        "---- --------------- -------- --------------- ------",
        f"self {targets[source]} 128 N/A CONNECTED ({'Leader' if source == 'WLC-1' else 'Member'})",
    ]
    for other, ip in targets.items():
        if other == source:
            continue
        st = peer_states.get(other, "CONNECTED")
        if st is None:
            continue
        lines.append(f"peer {ip} 128 L2-Connected {st} (Member)")
    for ip, st in extra_peers:
        lines.append(f"peer {ip} 128 L2-Connected {st} (Member)")
    return "\n".join(lines)


def _cluster_frame(source, targets, at, *, cpu=20, connected=True, peer_states=None, extra_peers=(),
                   recent_error=None, next_due_at=None, include_membership=True):
    readings = {}
    if cpu is not None:
        readings["show cpuload"] = Reading("show cpuload", "success", at, cpu)
    if include_membership:
        readings[MEMBERSHIP] = Reading(
            MEMBERSHIP, "success", at,
            group_membership(_membership_text(source, targets, peer_states=peer_states, extra_peers=extra_peers)),
        )
    return {
        "connected": connected,
        "disabled": (),
        "collection_timing": {
            "last_success_at": at if (cpu is not None or include_membership) else None,
            "recent_error": recent_error,
            "next_due_at": next_due_at,
        },
        "readings": readings,
    }


def _radio(idx, controller, band, observed_at):
    ap_id = f"site:02:00:00:00:00:{idx:02x}"
    return Radio(
        radio_id=f"{ap_id}:0", ap_id=ap_id, ap_name=f"AP-{idx:02d}",
        controller=controller, band=band, channel=44 if band == "5GHz" else 6,
        observed_at=observed_at, utilization=25, interference=3, noise=-95,
        source="aos8-cli-unvalidated",
    )


class FixedClusterCardsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "data", mode="diagnostic")

    def test_four_registered_wlcs_startup_full_partial_stale_full_stale_and_recovery(self):
        now = 2000
        registered = ("WLC-1", "WLC-2", "WLC-3", "WLC-4")
        monitor = ClusterMonitor(IPS_4)
        view = DiagnosticView(self.store, lambda: now, key=b"s04-lifecycle", selected_controllers=registered)

        # 1) Startup wait (0/4 collected yet): ALL 4 cards present in stable order, NEVER WLC Down.
        view.publish({"expected_controllers": 4, "coherent_controllers": 0, "mapped_radios": 0}, ())
        ov_wait = summarize(view, {}, source="service", registered_controllers=registered)
        self.assertEqual([c["id"] for c in ov_wait["controllers"]], list(registered))
        self.assertEqual(ov_wait["kpis"]["wlcs"], 4)
        self.assertFalse(ov_wait["topology"]["outage_inferred"])
        for card in ov_wait["controllers"]:
            self.assertEqual(card["ssh_connection"]["status"], "waiting")
            self.assertEqual(card["membership"]["state"], "unknown")
            self.assertFalse(card["outage_inferred"])

        # 2) Full 4/4 healthy + reciprocal membership -> 4 cards + 6 confirmed links.
        frames = {k: _cluster_frame(k, IPS_4, now, cpu=18 + i, next_due_at=now + 60)
                  for i, k in enumerate(registered)}
        report_full = monitor.report(frames, now)
        self.assertNotIn("192.0.2.", json.dumps(report_full))
        view.publish({"expected_controllers": 4, "coherent_controllers": 4, "mapped_radios": 0, "cluster": report_full}, ())
        ov_full = summarize(view, {}, source="service", registered_controllers=registered)
        self.assertEqual([c["id"] for c in ov_full["controllers"]], list(registered))
        self.assertEqual(len(ov_full["topology"]["links"]), 6)
        self.assertEqual(ov_full["topology"]["last_confirmed_links"], [])
        self.assertEqual(ov_full["topology"]["withheld_links"], [])
        for card in ov_full["controllers"]:
            self.assertEqual(card["ssh_connection"]["status"], "connected")
            self.assertEqual(card["membership"]["state"], "connected_observed")
            self.assertEqual(card["cross_check"]["status"], "confirmed")

        # 3) Partial stale (t=2130: WLC-1 & WLC-2 refreshed, WLC-3 & WLC-4 membership expired >120s).
        now = 2130
        frames_partial = {
            "WLC-1": _cluster_frame("WLC-1", IPS_4, now, cpu=20),
            "WLC-2": _cluster_frame("WLC-2", IPS_4, now, cpu=21),
            "WLC-3": _cluster_frame("WLC-3", IPS_4, 2000, cpu=22, connected=False, recent_error="transport_error"),
            "WLC-4": _cluster_frame("WLC-4", IPS_4, 2000, cpu=23, connected=False, recent_error="transport_error"),
        }
        report_partial = monitor.report(frames_partial, now)
        view.publish({"expected_controllers": 4, "coherent_controllers": 2, "mapped_radios": 0, "cluster": report_partial}, ())
        ov_part = summarize(view, {}, source="service", registered_controllers=registered)
        self.assertEqual([c["id"] for c in ov_part["controllers"]], list(registered))
        # Only WLC-1 <-> WLC-2 is currently reciprocally confirmed!
        self.assertEqual([(l["from"], l["to"]) for l in ov_part["topology"]["links"]], [("WLC-1", "WLC-2")])
        # Links with WLC-3/WLC-4 are NOT disguised as current confirmed; last_confirmed_at=2000 is preserved!
        non_confirmed = ov_part["topology"]["last_confirmed_links"] + ov_part["topology"]["withheld_links"]
        self.assertEqual(len(non_confirmed), 5)
        for edge in non_confirmed:
            self.assertFalse(edge["current_confirmed"])
            self.assertIsNone(edge["observed_at"])
            self.assertEqual(edge["last_confirmed_at"], 2000)
        w3 = next(c for c in ov_part["controllers"] if c["id"] == "WLC-3")
        self.assertEqual(w3["membership"]["last_success_at"], 2000)
        self.assertFalse(w3["outage_inferred"])

        # 4) Full stale / publication expiry (>20s past published_at=2130):
        #    ALL 4 cards remain fixed; topology.links == []; all 6 pairs preserved in last_confirmed_links!
        now = 2155
        ov_stale = summarize(view, {}, source="service", registered_controllers=registered)
        self.assertFalse(ov_stale["available"])
        self.assertEqual([c["id"] for c in ov_stale["controllers"]], list(registered))
        self.assertEqual(ov_stale["topology"]["links"], [])
        self.assertEqual(len(ov_stale["topology"]["last_confirmed_links"]), 6)
        for edge in ov_stale["topology"]["last_confirmed_links"]:
            self.assertFalse(edge["current_confirmed"])
            self.assertIsNone(edge["observed_at"])
            self.assertEqual(edge["reason"], "publication_expired")
            self.assertIsNotNone(edge["last_confirmed_at"])

        # 5) Recovery back to 4/4 -> all 6 links return to topology.links, 0 stale/withheld links.
        now = 2200
        frames_rec = {k: _cluster_frame(k, IPS_4, now, cpu=15) for k in registered}
        report_rec = monitor.report(frames_rec, now)
        view.publish({"expected_controllers": 4, "coherent_controllers": 4, "mapped_radios": 0, "cluster": report_rec}, ())
        ov_rec = summarize(view, {}, source="service", registered_controllers=registered)
        self.assertEqual([c["id"] for c in ov_rec["controllers"]], list(registered))
        self.assertEqual(len(ov_rec["topology"]["links"]), 6)
        self.assertEqual(ov_rec["topology"]["last_confirmed_links"], [])
        self.assertEqual(ov_rec["topology"]["withheld_links"], [])

    def test_filters_highlight_scope_without_hiding_registered_cards(self):
        now = 2000
        registered = ("WLC-1", "WLC-2", "WLC-3", "WLC-4")
        view = DiagnosticView(self.store, lambda: now, key=b"s04-filters", selected_controllers=registered)
        r1 = _radio(1, "WLC-1", "5GHz", now)
        r2 = _radio(2, "WLC-2", "2.4GHz", now)
        r3_old = _radio(3, "WLC-3", "5GHz", 1500)
        self.store.save_batch([r1, r2, r3_old])
        # Only r1 and r2 are currently observed; WLC-3 is stale, WLC-4 has 0 radios.
        view.publish(
            {"expected_controllers": 4, "coherent_controllers": 2, "mapped_radios": 2},
            [(r1.radio_id, now), (r2.radio_id, now)],
        )

        # Band=5GHz: ALL 4 cards stay present; matches_filter marks WLC-1 and WLC-3 (which has a 5GHz row).
        ov_5g = summarize(view, {"band": "5GHz"}, source="service", registered_controllers=registered)
        self.assertEqual([c["id"] for c in ov_5g["controllers"]], list(registered))
        self.assertTrue(ov_5g["topology"]["filter_active"])
        self.assertEqual(ov_5g["topology"]["matching_controllers"], ["WLC-1", "WLC-3"])
        self.assertEqual(ov_5g["kpis"]["wlcs"], 2)
        self.assertEqual({c["id"]: c["matches_filter"] for c in ov_5g["controllers"]},
                         {"WLC-1": True, "WLC-2": False, "WLC-3": True, "WLC-4": False})

        # Freshness=observed: stale WLC-3 and empty WLC-4 cards are NOT removed!
        ov_obs = summarize(view, {"freshness": "observed"}, source="service", registered_controllers=registered)
        self.assertEqual([c["id"] for c in ov_obs["controllers"]], list(registered))
        self.assertEqual(ov_obs["topology"]["matching_controllers"], ["WLC-1", "WLC-2"])

        # Controller filter WLC-4: ALL 4 cards remain fixed, WLC-4 highlighted.
        ov_w4 = summarize(view, {"controller": "WLC-4"}, source="service", registered_controllers=registered)
        self.assertEqual([c["id"] for c in ov_w4["controllers"]], list(registered))
        self.assertEqual(ov_w4["topology"]["matching_controllers"], ["WLC-4"])
        self.assertEqual(ov_w4["kpis"]["wlcs"], 1)

        # Unmatched query q="NO-MATCH": ALL 4 cards STILL present, matching_controllers == [].
        ov_none = summarize(view, {"q": "NO-MATCH"}, source="service", registered_controllers=registered)
        self.assertEqual([c["id"] for c in ov_none["controllers"]], list(registered))
        self.assertEqual(ov_none["topology"]["matching_controllers"], [])
        self.assertEqual(ov_none["kpis"]["wlcs"], 0)

    def test_explicit_peer_disagreement_time_unaligned_and_unregistered_peer(self):
        now = 2000
        registered = ("WLC-1", "WLC-2", "WLC-3", "WLC-4")
        monitor = ClusterMonitor(IPS_4)
        view = DiagnosticView(self.store, lambda: now, key=b"s04-conflicts", selected_controllers=registered)

        # 1) Explicit peer disagreement (WLC-2 reports WLC-1 DISCONNECTED within 30s)
        #    + time_unaligned (WLC-3 & WLC-4 are 40s apart)
        #    + unregistered peer 192.0.2.99 seen by WLC-1 (MUST NOT be registered or leak IP!).
        frames = {
            "WLC-1": _cluster_frame("WLC-1", IPS_4, 2000, extra_peers=[("192.0.2.99", "CONNECTED")]),
            "WLC-2": _cluster_frame("WLC-2", IPS_4, 2000, peer_states={"WLC-1": "DISCONNECTED"}),
            "WLC-3": _cluster_frame("WLC-3", IPS_4, 2000),
            "WLC-4": _cluster_frame("WLC-4", IPS_4, 1960),  # 40s skew > 30s!
        }
        report = monitor.report(frames, now)
        self.assertNotIn("192.0.2.", json.dumps(report))
        view.publish({"expected_controllers": 4, "coherent_controllers": 4, "mapped_radios": 0, "cluster": report}, ())
        ov = summarize(view, {}, source="service", registered_controllers=registered)

        # Exactly 4 registered cards — unregistered 192.0.2.99 NEVER added!
        self.assertEqual([c["id"] for c in ov["controllers"]], list(registered))
        self.assertEqual(ov["topology"]["unknown_member_observations"], 1)
        self.assertNotIn("192.0.2.99", json.dumps(ov))

        # WLC-1 card shows peer_disagreement explicitly.
        w1 = next(c for c in ov["controllers"] if c["id"] == "WLC-1")
        self.assertEqual(w1["membership"]["state"], "peer_disagreement")
        self.assertEqual(w1["cross_check"]["status"], "peer_disagreement")
        self.assertEqual(w1["membership"]["unknown_peer_count"], 1)

        # WLC-1 <-> WLC-2 MUST be withheld as peer_disagreement (NEVER in topology.links!).
        confirmed_pairs = {(l["from"], l["to"]) for l in ov["topology"]["links"]}
        self.assertNotIn(("WLC-1", "WLC-2"), confirmed_pairs)
        self.assertNotIn(("WLC-3", "WLC-4"), confirmed_pairs)
        withheld_by_pair = {(e["from"], e["to"]): e for e in ov["topology"]["withheld_links"]}
        self.assertEqual(withheld_by_pair[("WLC-1", "WLC-2")]["status"], "withheld_peer_disagreement")
        self.assertEqual(withheld_by_pair[("WLC-1", "WLC-2")]["reason"], "peer_disagreement")
        self.assertFalse(withheld_by_pair[("WLC-1", "WLC-2")]["current_confirmed"])

        # WLC-3 <-> WLC-4 MUST be withheld as time_unaligned (40s > 30s).
        self.assertEqual(withheld_by_pair[("WLC-3", "WLC-4")]["status"], "withheld_time_unaligned")
        self.assertEqual(withheld_by_pair[("WLC-3", "WLC-4")]["reason"], "time_unaligned")
        self.assertFalse(withheld_by_pair[("WLC-3", "WLC-4")]["current_confirmed"])

        # WLC-2 <-> WLC-3 (both aligned at 2000 & CONNECTED) IS reciprocally confirmed!
        self.assertIn(("WLC-2", "WLC-3"), confirmed_pairs)

    def test_desktop_registration_deletion_hostname_ip_and_service_role_ip_scope(self):
        now = 2000
        desk_root = self.root / "desktop"
        profiles = Profiles(desk_root)
        for idx, (cid, ip) in enumerate(IPS_4.items(), start=1):
            profiles.save(DeviceProfile(cid, ip, "readonly"), "fixture-pw", False)
        view = DiagnosticView(self.store, lambda: now, key=b"s04-desktop")
        # Save old DB radio for WLC-4 to ensure deleting WLC-4 removes its card even if DB history remains!
        self.store.save(_radio(4, "WLC-4", "5GHz", now))
        monitor_cluster = ClusterMonitor(IPS_4)
        report = monitor_cluster.report({k: _cluster_frame(k, IPS_4, now) for k in IPS_4}, now)
        view.publish({"expected_controllers": 4, "coherent_controllers": 4, "mapped_radios": 1, "cluster": report},
                     [(_radio(4, "WLC-4", "5GHz", now).radio_id, now)])

        tray = Mock(spec=["tray_metadata"])
        tray.tray_metadata.side_effect = lambda ids: tuple(
            {
                "id": cid, "running": True, "stale": False, "status": "정상 관측",
                "connection": "연결 성공", "hostname": f"aruba-{cid.lower()}",
                "hostname_status": "confirmed", "cpu": 22, "next_poll_at": now + 60,
                "sources": ({"command": "show ap radio-summary", "last_success_at": now},),
            }
            for cid in ids
        )
        devices = SimpleNamespace(
            profiles=profiles, monitor=tray, lock=threading.RLock(),
            _registered_ids=tuple(IPS_4), observation_scope_revision=1,
            closed=False, handoff_pending=False, captures=Mock(spec=["evidence_status"]),
        )
        diagnostics = Mock(spec=["view", "status", "capture_evidence"])
        diagnostics.view.return_value = view
        diagnostics.status.return_value = {}
        ops = DesktopOperations(devices, diagnostics)

        # Desktop shows 4 cards with hostname + allowed management_ip + SSH connection.
        ov4 = ops.overview(view, {})
        self.assertEqual([c["id"] for c in ov4["controllers"]], list(IPS_4))
        self.assertEqual(ov4["controllers"][0]["hostname"], "aruba-wlc-1")
        self.assertEqual(ov4["controllers"][0]["management_ip"], "192.0.2.11")
        self.assertEqual(ov4["controllers"][0]["ssh_connection"]["status"], "connected")
        self.assertEqual(ov4["controllers"][0]["resource_collection"]["memory_status"], "not_collected")
        self.assertEqual(len(ov4["topology"]["links"]), 6)

        # Delete WLC-4 from profiles -> WLC-4 card AND WLC-4 links immediately disappear!
        profiles.remove("WLC-4")
        devices._registered_ids = tuple(p.id for p in profiles.list())
        devices.observation_scope_revision += 1
        ov3 = ops.overview(view, {})
        self.assertEqual([c["id"] for c in ov3["controllers"]], ["WLC-1", "WLC-2", "WLC-3"])
        self.assertEqual(len(ov3["topology"]["links"]), 3)
        self.assertTrue(all("WLC-4" not in (l["from"], l["to"]) for l in ov3["topology"]["links"]))

        # Delete all remaining profiles -> 0 cards.
        for cid in ("WLC-1", "WLC-2", "WLC-3"):
            profiles.remove(cid)
        devices._registered_ids = ()
        devices.observation_scope_revision += 1
        ov0 = ops.overview(view, {})
        self.assertEqual(ov0["controllers"], [])
        self.assertEqual(ov0["topology"]["links"], [])

        # Service role IP scope: non-admin (operator/viewer) NEVER receives management_ip; admin receives it.
        svc_operator = [{"id": cid, "management_ip": None, "connected": True} for cid in IPS_4]
        svc_admin = [{"id": cid, "management_ip": ip, "connected": True} for cid, ip in IPS_4.items()]
        ov_op = summarize(view, {}, source="service", controller_status=svc_operator, registered_controllers=tuple(IPS_4))
        self.assertNotIn("192.0.2.", json.dumps(ov_op))
        self.assertTrue(all(c["management_ip"] is None for c in ov_op["controllers"]))
        ov_adm = summarize(view, {}, source="service", controller_status=svc_admin, registered_controllers=tuple(IPS_4))
        self.assertEqual(ov_adm["controllers"][0]["management_ip"], "192.0.2.11")

    def test_paused_collection_and_session_expiry_preserve_cards_without_fake_down(self):
        now = 2000
        registered = ("WLC-1", "WLC-2", "WLC-3", "WLC-4")
        monitor = ClusterMonitor(IPS_4)
        view = DiagnosticView(self.store, lambda: now, key=b"s04-pause", selected_controllers=registered)

        # Publish healthy 4/4 links first, then pause collection.
        report = monitor.report({k: _cluster_frame(k, IPS_4, now) for k in registered}, now)
        view.publish({"expected_controllers": 4, "coherent_controllers": 4, "mapped_radios": 0, "cluster": report}, ())
        now = 2010
        view.publish({"paused": True, "expected_controllers": 4}, (), available=False)
        ov_paused = summarize(view, {}, source="service", registered_controllers=registered)
        self.assertTrue(ov_paused["paused"])
        self.assertEqual([c["id"] for c in ov_paused["controllers"]], list(registered))
        self.assertEqual(ov_paused["topology"]["links"], [])
        self.assertEqual(len(ov_paused["topology"]["last_confirmed_links"]), 6)
        for card in ov_paused["controllers"]:
            self.assertEqual(card["ssh_connection"]["status"], "paused")
            self.assertFalse(card["outage_inferred"])
        for edge in ov_paused["topology"]["last_confirmed_links"]:
            self.assertEqual(edge["reason"], "paused")
            self.assertFalse(edge["current_confirmed"])

        # Service Auth session expiry fails closed (AuthDenied) without disturbing registered cluster state.
        t_auth = 1000
        auth = Auth({"op": "operator"}, lambda u, p: True, clock=lambda: t_auth)
        token = auth.login("op", "fixture-pw")
        self.assertEqual(auth.session(token).role, "operator")
        t_auth += 1801  # idle timeout expired
        with self.assertRaises(AuthDenied):
            auth.session(token)
        # Underlying registered cards remain intact for next authenticated session.
        self.assertEqual(view.cluster_continuity()[0], registered)


if __name__ == "__main__":
    unittest.main()
