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
        self.assertEqual([x["id"] for x in g["rows"]], ["b", "a"])
        self.assertEqual(single["type"], "single")
        self.assertTrue(all(not x["confirmed"] for x in self.groups(rows, edges, available=False)))

    def test_withheld_and_prior_links_cannot_join_confirmed_components(self):
        rows = [row("a", "leader"), row("b"), row("c", "leader"), row("d"), row("e")]
        edges = [link("a", "b"), link("c", "d")]
        groups = self.groups(rows, edges, [{"from": "b", "to": "d", "reason": "time_unaligned"}],
                             [{"from": "a", "to": "e", "last_confirmed_at": 20}])
        self.assertEqual([(g["confirmed"], g["held"]) for g in groups], [(1, 1), (1, 1), (0, 0)])
        self.assertEqual(groups[-1]["type"], "single")

    def test_partial_group_and_unconfirmed_candidate_never_imply_full_mesh(self):
        rows = [row(x, "leader" if x == "a" else "member") for x in "abcde"]
        groups = self.groups(rows, [link("a", "b"), link("b", "c")],
                             [{"from": "d", "to": "e", "reason": "peer_disagreement"}])
        cluster, candidate = groups
        self.assertEqual((cluster["confirmed"], cluster["possible"], cluster["missing"]), (2, 3, 1))
        self.assertEqual((candidate["type"], candidate["confirmed"], candidate["conflicts"]), ("candidate", 0, 1))
        self.assertTrue(all(g["review"] for g in groups))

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
