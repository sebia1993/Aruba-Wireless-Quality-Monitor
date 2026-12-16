"""Synthetic evidence for UI 3.0. Use the actual shared JS grouping function."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from awqm.diagnostic_view import DiagnosticView
from awqm.operations_overview import summarize
from awqm.storage import Store

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
RUN = """
global.document={body:{dataset:{}}};global.window={};global.location={hash:""};
require("./awqm/static/unified.js");
const data=JSON.parse(require("fs").readFileSync(0,"utf8"));
const groups=window.AwqmUnified.controllerGroups(data);
process.stdout.write(JSON.stringify(groups));
"""


def row(cid, role="member", ha=None):
    item = {"id": cid, "status": "connected_observed", "membership": {"role": role, "state": "connected_observed"}}
    if ha:
        item["display_group"] = {"type": "ha", "id": "p", "name": "Pair", "role": ha}
    return item


def link(a, b):
    return {"from": a, "to": b, "state": "connected_observed", "observed_at": 100}


@unittest.skipUnless(NODE, "Node.js is required for the production topology module")
class TopologyTests(unittest.TestCase):
    def groups(self, rows, links=(), withheld=(), previous=(), available=True):
        data = {"controllers": rows, "available": available,
                "topology": {"links": links, "withheld_links": withheld, "last_confirmed_links": previous}}
        result = subprocess.run([NODE, "-e", RUN], cwd=ROOT, input=json.dumps(data),
                                text=True, capture_output=True, encoding="utf-8", check=True, timeout=10)
        groups = json.loads(result.stdout)
        rendered = [x["id"] for g in groups for x in g["rows"]]
        self.assertCountEqual(rendered, {x["id"] for x in rows if x["id"].strip()})
        return groups

    def test_inventory_and_confirmed_edges_are_unique_and_bounded(self):
        self.assertFalse(self.groups([]))
        rows = [row("a"), row("b", "leader"), row("a"), row(""), row("c")]
        edges = [link("b", "a"), link("a", "b"), link("a", "a"), link("c", "unregistered"),
                 {**link("b", "c"), "state": "candidate"}, {**link("a", "c"), "observed_at": None}]
        g, single = self.groups(rows, edges)
        self.assertEqual((g["type"], g["confirmed"], g["possible"]), ("cluster", 1, 1))
        self.assertEqual([x["id"] for x in g["rows"]], ["a", "b"])
        self.assertEqual(g["rows"][1]["membership"]["role"], "leader")
        self.assertEqual(single["type"], "single")
        self.assertTrue(all(not x["confirmed"] for x in self.groups(rows, edges, available=False)))

    def test_withheld_and_prior_links_cannot_join_confirmed_components(self):
        rows = [row("a", "leader"), row("b"), row("c", "leader"), row("d"), row("e")]
        edges = [link("a", "b"), link("c", "d")]
        groups = self.groups(rows, edges, [{"from": "b", "to": "d", "reason": "time_unaligned"}],
                             [{"from": "a", "to": "e", "last_confirmed_at": 20}])
        self.assertEqual([(g["confirmed"], g["held"]) for g in groups], [(1, 1), (1, 1), (0, 0)])
        self.assertEqual(groups[-1]["type"], "single")

    def test_recently_confirmed_delayed_member_stays_without_confirming_link(self):
        rows = [row(x, "leader" if x in "ae" else "member") for x in "abcdef"]
        edges = [link("a", "b"), link("b", "c"), link("e", "f")]
        delayed = {"from": "a", "to": "d", "reason": "time_unaligned",
                   "retain_display_membership": True}
        groups = self.groups(rows, edges, [delayed])
        cluster = next(g for g in groups if g["id"] == "a")
        self.assertEqual([r["id"] for r in cluster["rows"]], list("abcd"))
        self.assertEqual(cluster["confirmed"], 2)
        conflicting = {"from": "e", "to": "d", "reason": "peer_disagreement"}
        groups = self.groups(rows, edges, [delayed, conflicting])
        self.assertNotIn("d", [r["id"] for r in next(g for g in groups if g["id"] == "a")["rows"]])
        ambiguous = {**delayed, "from": "e"}
        groups = self.groups(rows, edges, [delayed, ambiguous])
        self.assertTrue(any(g["type"] == "single" and g["id"] == "d" for g in groups))

    def test_only_server_display_grace_keeps_a_fully_stale_group(self):
        rows = [row("b"), row("a", "leader")]
        previous = {"from": "b", "to": "a", "reason": "membership_stale_or_unconfirmed"}
        pending, = self.groups(rows, previous=[{**previous, "retain_display_membership": True}])
        self.assertEqual((pending["type"], pending["confirmed"]), ("cluster", 0))
        self.assertEqual([g["type"] for g in self.groups(rows, previous=[previous])], ["single", "single"])

    def test_partial_group_and_unconfirmed_candidate_never_imply_full_mesh(self):
        rows = [row(x, "leader" if x == "a" else "member") for x in "abcde"]
        groups = self.groups(rows, [link("a", "b"), link("b", "c")],
                             [{"from": "d", "to": "e", "reason": "peer_disagreement"}])
        cluster, candidate = groups
        self.assertEqual((cluster["confirmed"], cluster["possible"], cluster["missing"]), (2, 3, 1))
        self.assertEqual((candidate["type"], candidate["confirmed"], candidate["conflicts"]), ("candidate", 0, 1))
        self.assertTrue(all(g["review"] for g in groups))

    def test_connected_errors_or_role_change_never_move_a_card(self):
        rows = [row("z"), row("b"), row("a", "leader"), row("c")]
        links = [link("b", "a")]
        for failure in (None, "auth_blocked", "disconnected", "reconnecting"):
            rows[1]["ssh_connection"] = {"status": failure}
            single, cluster, last = self.groups(rows, links)
            self.assertEqual([single["id"], cluster["id"], last["id"]], ["z", "a", "c"])
            self.assertEqual([r["id"] for r in cluster["rows"]], ["b", "a"])
            if failure:
                self.assertTrue(cluster["review"])
            rows[1]["membership"]["role"] = "leader"
            rows[2]["membership"]["role"] = "member"

    def test_role_uncertainty_and_ha_review(self):
        for roles in [("leader", "leader"), ("member", "member"), (None, "member"), ("leader", None)]:
            group, = self.groups([row("a", roles[0]), row("b", roles[1])], [link("a", "b")])
            self.assertTrue(group["roleIssue"])
            self.assertTrue(group["review"])
        for roles in [("Active",), ("Active", "Active"), ("Standby", "Active", "Standby")]:
            group, = self.groups([row(str(i), None, role) for i, role in enumerate(roles)])
            self.assertTrue(group["configIssue"])
        rows = [row("z", None, "Active"), row("a", None, "Standby")]
        group, = self.groups(rows)
        self.assertEqual(group["type"], "ha")
        self.assertEqual([x["id"] for x in group["rows"]], ["z", "a"])
        self.assertFalse(group["configIssue"])
        self.assertEqual(group["confirmed"], 0)

    def test_observation_precedes_conflicting_ha_and_name_does_not_infer_ha(self):
        rows = [row("a", "leader", "Active"), row("b"), row("c", None, "Standby"), row("ha-backup")]
        groups = self.groups(rows, [link("a", "b")])
        cluster = next(g for g in groups if g["type"] == "cluster")
        self.assertTrue(cluster["configIssue"])
        self.assertEqual([x["id"] for x in cluster["rows"]], ["a", "b"])
        self.assertEqual(groups[-1]["type"], "single")

    def test_explicit_cluster_label_requires_matching_observed_members(self):
        cfg = {"type": "cluster", "id": "g1", "name": "North"}
        rows = [{**row("a", "leader"), "display_group": cfg}, {**row("b"), "display_group": cfg}]
        self.assertEqual(self.groups(rows, [link("a", "b")])[0]["name"], "North")
        mismatch = self.groups(rows + [{**row("c"), "display_group": cfg}], [link("a", "b")])
        self.assertTrue(all(g["configIssue"] and g["name"] != "North" for g in mismatch))


class StaleResourceTests(unittest.TestCase):
    def test_stale_cached_cpu_is_not_a_current_observation(self):
        with tempfile.TemporaryDirectory() as root:
            store = Store(Path(root), mode="diagnostic")
            view = DiagnosticView(store, lambda: 2000, key=b"ui3-topology")
            view.publish({"expected_controllers": 1, "coherent_controllers": 1, "mapped_radios": 0}, ())
            for stale in (True, False):
                data = summarize(view, {}, source="desktop", registered_controllers=["w"],
                                 controller_status=[{"id": "w", "cpu": 0, "stale": stale}])
                resource = data["controllers"][0]["resource_collection"]
                self.assertEqual(resource["cpu_status"], "stale" if stale else "observed")
                self.assertEqual(resource["cpu"], 0)
                self.assertEqual(resource["memory_status"], "not_collected")

    def test_expired_memory_retains_reason_not_value(self):
        with tempfile.TemporaryDirectory() as root:
            view = DiagnosticView(Store(Path(root), mode="diagnostic"), lambda: 2000, key=b"ui3-memory")
            memory = {"observed_at": 1590, "status": "observed", "valid_until": 2500,
                      "data": {"reported_used_percent": 34}}
            view.publish({"expected_controllers": 1, "cluster": {"nodes": [
                {"controller": "w", "resources": {"memory": memory}}]}}, ())
            resource = summarize(view, {}, source="service", registered_controllers=["w"])["controllers"][0]["resource_collection"]
            self.assertIsNone(resource["memory"])
            self.assertEqual(resource["memory_status"], "stale")


class DesktopConnectionDisplayTests(unittest.TestCase):
    def test_live_authenticated_transport_is_distinct_from_closed_and_blocked(self):
        from awqm.operations_overview import _ssh_connection_state

        for label, status in (("SSH 인증 성공", "connected"), ("SSH 인증 성공 · 연결 종료", "disconnected"),
                              ("인증 보류", "auth_blocked"), ("SSH 인증 실패", "auth_blocked")):
            with self.subTest(status=status, label=label):
                self.assertEqual(_ssh_connection_state({"connection": label}, {}, {}),
                                 {"status": status, "label": label})


class PublicationBoundaryTests(unittest.TestCase):
    """Exercise parser → coordinator → published API while the snapshot itself is fresh."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = 1000
        self.view = DiagnosticView(Store(Path(folder.name), mode="diagnostic"), lambda: self.now,
                                   key=b"ui3-publication")
        self.targets = {"w1": "192.0.2.1", "w2": "192.0.2.2"}

    def publish(self, *, at=1000, peer_role="Member", other_at=None, cpu_at=1000):
        from awqm.cluster import ClusterMonitor, MEMBERSHIP, group_membership
        from awqm.worker import Reading

        frames = {}
        for cid, other, own, reported, stamp in (
            ("w1", "w2", "Leader", peer_role, at), ("w2", "w1", "Member", "Leader", other_at or at)
        ):
            text = ("Cluster Info Table\n------------------\nType IPv4 Address Priority Connection-Type STATUS\n"
                    "---- --------------- -------- --------------- ------\n"
                    f"self {self.targets[cid]} 128 N/A CONNECTED ({own})\n"
                    f"peer {self.targets[other]} 128 L2-Connected CONNECTED ({reported})\n")
            frames[cid] = {"connected": True, "readings": {
                MEMBERSHIP: Reading(MEMBERSHIP, "success", stamp, group_membership(text)),
                "show cpuload": Reading("show cpuload", "success", cpu_at, 20),
            }}
        report = ClusterMonitor(self.targets).report(frames, self.now)
        self.view.publish({"expected_controllers": 2, "coherent_controllers": 2,
                           "mapped_radios": 0, "cluster": report}, ())

    def read(self, seconds=0, registered=("w1", "w2")):
        self.now = 1000 + seconds
        data = summarize(self.view, {}, source="service", registered_controllers=registered)
        self.assertTrue(data["available"])
        return data

    def test_aligned_role_disagreement_is_separate_from_reciprocal_connectivity(self):
        for role, offset, conflict in (("Member", 0, False), ("Leader", 0, True),
                                       ("Leader", 30, True), ("Leader", 31, False)):
            with self.subTest(role=role, offset=offset):
                self.publish(peer_role=role, other_at=1000-offset)
                data = self.read()
                self.assertEqual(len(data["topology"]["links"]), int(offset <= 30))
                member = data["controllers"][1]["membership"]
                self.assertEqual(member["role"], "member")
                expected = [{"observer": "w1", "role": "leader", "observed_at": 1000}] if conflict else []
                self.assertEqual(member.get("role_conflicts", []), expected)
                self.assertFalse(data["controllers"][1]["outage_inferred"])
                self.assertFalse(self.read(registered=("w2",))["controllers"][0]["membership"].get("role_conflicts"))

    def test_confirmed_link_expires_to_history_without_a_new_publication(self):
        self.publish(at=885, peer_role="Leader")
        self.assertEqual(len(self.read(5)["topology"]["links"]), 1)
        expired = self.read(6)
        topo = expired["topology"]
        self.assertFalse(topo["links"])
        self.assertFalse(topo["withheld_links"])
        edge, = topo["last_confirmed_links"]
        self.assertEqual(edge["last_confirmed_at"], 885)
        self.assertEqual(edge["reason"], "membership_stale_or_unconfirmed")
        self.assertFalse(edge["current_confirmed"])
        for row in expired["controllers"]:
            self.assertEqual(row["membership"]["state"], "stale")
            self.assertIsNone(row["membership"]["role"])
            self.assertFalse(row["membership"]["role_conflicts"])
            self.assertNotEqual(row["cross_check"]["status"], "confirmed")

    def test_old_peer_cannot_keep_the_fresher_endpoint_cross_checked(self):
        self.publish(at=885, other_at=900)
        self.assertEqual(self.read(5)["controllers"][1]["cross_check"]["status"], "confirmed")
        data = self.read(6)
        self.assertEqual(len(data["topology"]["last_confirmed_links"]), 1)
        newer = data["controllers"][1]
        self.assertEqual(newer["membership"]["role"], "member")
        self.assertEqual(newer["membership"]["state"], "self_only")
        self.assertEqual(newer["membership"]["aligned_peer_observations"], 0)
        self.assertEqual(newer["cross_check"]["status"], "self_only")

    def test_display_alignment_window_never_promotes_to_current(self):
        for skew, retained in ((31, True), (90, True), (91, False)):
            with self.subTest(skew=skew):
                self.publish(at=1000, other_at=1000-skew)
                data = self.read()
                self.assertFalse(data["topology"]["links"])
                edge, = data["topology"]["withheld_links"]
                self.assertEqual(edge.get("retain_display_membership", False), retained)

    def test_display_grace_does_not_turn_previous_membership_into_confirmed_link(self):
        self.publish(at=885, other_at=900)
        edge, = self.read(6)["topology"]["last_confirmed_links"]
        self.assertIs(edge["retain_display_membership"], True)
        self.assertIs(edge["current_confirmed"], False)

    def test_cpu_expires_independently_of_membership_and_publication(self):
        self.publish(cpu_at=824)
        for elapsed, status in ((4, "observed"), (5, "stale"), (8, "stale")):
            data = self.read(elapsed)
            self.assertEqual(len(data["topology"]["links"]), 1)
            resource = data["controllers"][0]["resource_collection"]
            self.assertEqual(resource["cpu_status"], status)
        self.assertEqual(resource.get("cpu_observed_at"), 824)

    def test_desktop_cpu_fallback_uses_its_own_timestamp_not_latest_radio(self):
        self.view.publish({"expected_controllers": 1, "coherent_controllers": 1, "mapped_radios": 0}, ())
        for stamp, status in ((700, "observed"), (699, "stale"), (1010, "stale")):
            data = summarize(self.view, {}, source="desktop", registered_controllers=["w1"],
                             controller_status=[{"id": "w1", "cpu": 0, "cpu_observed_at": stamp,
                                                 "last_success_at": 1000, "cpu_interval_seconds": 120}])
            self.assertEqual(data["controllers"][0]["resource_collection"]["cpu_status"], status)


    def test_wlc_card_only_publishes_current_scalar_timing(self):
        self.view.publish({"expected_controllers": 1, "coherent_controllers": 1, "mapped_radios": 0}, ())
        status = {"id":"w1", "connection":"SSH 인증 성공", "cpu":0, "cpu_observed_at":990,
                  "cpu_reply_ms":125, "cpu_reply_at":990, "next_due_at":1030}
        def read(**changes):
            return summarize(self.view, {}, source="desktop", registered_controllers=["w1"],
                             controller_status=[{**status, **changes}])["controllers"][0]["card_timing"]
        self.assertEqual(read(), {"cpu_reply_ms":125, "cpu_reply_valid_until":1170, "next_due_at":1030})
        self.assertEqual(read(connection="인증 실패"), {})
        self.assertEqual(read(paused=True), {})
        for invalid in (True, -1, 90001, "100"):
            self.assertNotIn("cpu_reply_ms", read(cpu_reply_ms=invalid))
        self.assertNotIn("cpu_reply_ms", read(cpu_reply_at=1001))
        self.assertNotIn("cpu_reply_ms", read(cpu_reply_at=800))
        self.assertNotIn("cpu_reply_ms", read(cpu_observed_at=800))
        self.assertNotIn("next_due_at", read(next_due_at=float("inf")))
