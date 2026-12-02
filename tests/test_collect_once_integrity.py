"""Public trial results and real SQLite observations across incomplete AOS 8 rounds."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import local
import unittest

from awqm.diagnostic import run_trial
from awqm.storage import Store
from tools.fixtures.fixture_session import FixtureSession, table

RADIO = "show ap radio-summary"
INVENTORY = "show ap database long"
ASSOCIATION = "show ap association"
BSS = "show ap bss-table"


def inventory(extra):
    return table("AP Database", ["Name", "IP Address", "Status", "Wired MAC Address"],
                 [["DEMO-AP-002", "192.0.2.12", "Up", "02:00:00:00:00:02"], extra], "Total APs:2")


def empty_table(text, footer):
    return "\n".join([*text.splitlines()[:4], footer])


class TrialIntegrityTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name), mode="diagnostic")
        self.now = 1700000000

    def trial(self, *sessions, wall=None):
        sources = {str(i): session for i, session in enumerate(sessions, 1)}
        return run_trial([("WLC-" + host, host) for host in sources], sources.__getitem__,
                         self.store, wall=wall or (lambda: self.now))

    def persisted(self):
        latest = self.store.snapshot()["radios"]
        histories = {row["radio_id"]: self.store.history(row["radio_id"], 1700000000, 1700001000)
                     for row in latest}
        return latest, histories

    def test_macless_competing_claim_cannot_change_previous_latest_or_history(self):
        self.assertEqual(self.trial(FixtureSession(2))["written"], 2)
        original = self.persisted()
        self.assertEqual([len(rows) for rows in original[1].values()], [1, 1])
        for name, ip, wired in (("DEMO-AP-002", "192.0.2.22", "-"),
                                ("OTHER", "192.0.2.12", ""),
                                ("DEMO-AP-002", "-", "bad-mac")):
            with self.subTest(name=name, ip=ip, wired=wired):
                self.now += 10
                source = FixtureSession(2)
                source.responses[INVENTORY] = inventory([name, ip, "Down", wired])
                result = self.trial(source)
                self.assertEqual((result["merged_radios"], result["written"]), (0, 0))
                self.assertEqual(result["unresolved_radios"], 2)
                self.assertEqual(self.persisted(), original)
                self.assertEqual(result["scopes"]["radio"]["status"], "partial")
                self.assertEqual(result["merged_clients"], 8)
                self.assertEqual(result["controllers"][0]["bss_rows"], 4)

    def test_unrelated_down_row_with_no_ip_or_mac_allows_normal_writes(self):
        source = FixtureSession(2)
        source.responses[INVENTORY] = inventory(["OTHER", "-", "Down", ""])
        result = self.trial(source)
        self.assertEqual((result["merged_radios"], result["written"]), (2, 2))
        self.assertEqual(result["unresolved_radios"], 0)

    def test_bad_radio_preserves_previous_storage_and_current_independent_tables(self):
        self.trial(FixtureSession(2))
        original = self.persisted()
        for failure in ("partial", "permission_denied", "parse_error"):
            with self.subTest(failure=failure):
                self.now += 10
                source = FixtureSession(2)
                raw = source.responses[RADIO]
                source.responses[RADIO] = {"partial": raw.replace("-96/ 24/ 2", "bad/ 24/ 2"),
                                          "permission_denied": "% Permission denied",
                                          "parse_error": raw.removesuffix("Total Radios:2")}[failure]
                result = self.trial(source)
                by_command = {row["command"]: row["status"] for row in result["controllers"][0]["commands"]}
                self.assertEqual(by_command[RADIO], failure)
                self.assertEqual(result["merged_clients"], 8)
                self.assertEqual(result["controllers"][0]["bss_rows"], 4)
                self.assertEqual(result["scopes"]["radio"]["status"], "unavailable")
                self.assertEqual(result["written"], 0)
                self.assertEqual(self.persisted(), original)

    def test_complete_zero_is_distinct_from_missing_or_partial_table(self):
        source = FixtureSession(2)
        for command, footer in ((RADIO, "Total Radios:0"), (ASSOCIATION, "Num Clients:0"), (BSS, "Num APs:0")):
            source.responses[command] = empty_table(source.responses[command], footer)
        result = self.trial(source)
        self.assertEqual(result["merged_clients"], 0)
        self.assertEqual(result["controllers"][0]["bss_rows"], 0)
        for scope in ("radio", "association", "bss"):
            self.assertEqual(result["scopes"][scope]["status"], "complete")
        source = FixtureSession(2)
        source.responses[ASSOCIATION] = source.responses[ASSOCIATION].replace("02:00:00:02:01:04", "bad-client-mac   ")
        source.responses[BSS] = "% Permission denied"
        result = self.trial(source)
        self.assertEqual(result["written"], 2)
        self.assertIsNone(result["merged_clients"])
        self.assertIsNone(result["client_conflicts"])
        self.assertIsNone(result["controllers"][0]["association_rows"])
        self.assertIsNone(result["controllers"][0]["bss_rows"])
        for scope in ("association", "bss"):
            self.assertEqual(result["scopes"][scope]["status"], "unavailable")

    def test_multi_controller_scope_subtotals_exclude_missing_or_unaligned_sources(self):
        times = local()

        class DelayedAssociation(FixtureSession):
            def run(self, name, **kwargs):
                times.now = 1700000050 if name == ASSOCIATION else 1700000000
                return super().run(name, **kwargs)

        first = FixtureSession(2)
        first.responses[RADIO] = "% Permission denied"
        second = DelayedAssociation(3)
        result = self.trial(first, second, wall=lambda: getattr(times, "now", 1700000000))
        self.assertIsNone(result["merged_clients"])
        self.assertIsNone(result["client_conflicts"])
        self.assertEqual(result["scopes"]["association"], dict(status="partial", observed_controllers=1,
                         observed_clients=8, observed_conflicts=0))
        self.assertEqual(result["scopes"]["bss"], dict(status="complete", observed_controllers=2, observed_rows=8))
        self.assertEqual(result["scopes"]["radio"], dict(status="partial", observed_controllers=1, accepted_radios=2))
        self.assertEqual(result["written"], 2)

    def test_high_cpu_has_no_command_coverage_or_verified_zero(self):
        source = FixtureSession(2)
        source.responses["show cpuload"] = "user 72%, system 8%, idle 20%"
        result = self.trial(source)
        self.assertIsNone(result["merged_clients"])
        self.assertEqual(result["written"], 0)
        for scope in result["scopes"].values():
            self.assertEqual((scope["status"], scope["observed_controllers"]), ("unavailable", 0))

    def test_peer_macless_mapping_conflict_only_withholds_the_affected_ap(self):
        for name, address, expected in (("DEMO-AP-002", "192.0.2.22", 2), ("OTHER", "192.0.2.12", 2),
                                        ("DEMO-AP-002", "192.0.2.12", 4), ("DEMO-AP-002", "-", 4)):
            with self.subTest(name=name, address=address):
                self.now += 10
                first, peer = FixtureSession(2), FixtureSession(3)
                peer.responses[INVENTORY] = table("AP Database",
                    ["Name", "IP Address", "Status", "Wired MAC Address"],
                    [["DEMO-AP-003", "192.0.2.13", "Up", "02:00:00:00:00:03"],
                     [name, address, "Down", "-"]], "Total APs:2")
                result = self.trial(first, peer)
                self.assertEqual((result["merged_radios"], result["written"]), (expected, expected))
                if expected == 2:
                    self.assertEqual(result["scopes"]["radio"]["status"], "partial")
                    self.assertTrue(all(row["controller"] == "WLC-2" or row["observed_at"] < self.now
                                        for row in self.store.snapshot()["radios"]))

    def test_incomplete_radio_peer_can_veto_only_from_its_complete_current_identity_tables(self):
        self.assertEqual(self.trial(FixtureSession(2))["written"], 2)
        original = self.persisted()
        for denied in (True, False):
            for claim in ("inventory", "aac", "aac_other_ip"):
                with self.subTest(denied=denied, claim=claim):
                    self.now += 10
                    owner, peer = FixtureSession(2), FixtureSession(3)
                    peer.responses[RADIO] = ("% Permission denied" if denied else
                                             peer.responses[RADIO].replace("-96/ 24/ 2", "bad/ 24/ 2"))
                    if claim == "inventory":
                        peer.responses[INVENTORY] = table("AP Database",
                            ["Name", "IP Address", "Status", "Wired MAC Address"],
                            [["DEMO-AP-002", "192.0.2.22", "Down", "-"]], "Total APs:1")
                        peer.responses["show ap active details"] = "% Permission denied"
                    else:
                        address = "192.0.2.12" if claim == "aac" else "192.0.2.22"
                        peer.responses["show ap active details"] = table("Active AP Table",
                            ["Name", "IP Address", "Cluster Role"], [["DEMO-AP-002", address, "A"]], "Num APs:1")
                        peer.responses[INVENTORY] = "% Permission denied"
                    result = self.trial(owner, peer)
                    self.assertEqual(result["coherent_controllers"], 1)
                    self.assertEqual((result["merged_radios"], result["written"], result["unresolved_radios"]),
                                     (0, 0, 2))
                    self.assertEqual(self.persisted(), original)
                    self.assertEqual(result["merged_clients"], 16)

    def test_veto_uses_each_identity_tables_own_time_and_allows_standby_replicas(self):
        times = local()
        now = self.now

        class OlderInventory(FixtureSession):
            def run(self, name, **kwargs):
                times.now = now - 46 if name == INVENTORY else now
                return super().run(name, **kwargs)

        owner, peer = FixtureSession(2), OlderInventory(3)
        peer.responses[RADIO] = "% Permission denied"
        peer.responses[INVENTORY] = table("AP Database", ["Name", "IP Address", "Status", "Wired MAC Address"],
            [["DEMO-AP-002", "192.0.2.22", "Down", "-"]], "Total APs:1")
        peer.responses["show ap active details"] = table("Active AP Table", ["Name", "IP Address", "Cluster Role"],
            [["DEMO-AP-002", "192.0.2.12", "SA"]], "Num APs:1")
        result = self.trial(owner, peer, wall=lambda: getattr(times, "now", now))
        self.assertEqual((result["coherent_controllers"], result["written"], result["unresolved_radios"]), (1, 2, 0))

    def test_conflicting_claims_for_the_only_client_do_not_report_zero_clients(self):
        first, second = FixtureSession(2), FixtureSession(3)
        for source, name in ((first, "DEMO-AP-002"), (second, "DEMO-AP-003")):
            source.responses[ASSOCIATION] = table("Association Table",
                ["Name", "bssid", "mac", "auth", "assoc", "essid", "Flags"],
                [[name, "02:ff:00:02:00:01", "02:00:00:02:01:04", "y", "y", "DEMO", "A"]], "Num Clients:1")
        result = self.trial(first, second)
        self.assertEqual(result["client_conflicts"], 1)
        self.assertIsNone(result["merged_clients"])
        self.assertEqual(result["scopes"]["association"], dict(status="partial", observed_controllers=2,
                         observed_clients=0, observed_conflicts=1))
