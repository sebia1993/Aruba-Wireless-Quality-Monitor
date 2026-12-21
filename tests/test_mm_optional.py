"""Synthetic-only verified MM permissions, queue priority, isolation and projections."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time
from types import SimpleNamespace
import unittest

from awqm import device_monitor as dm
from awqm.cli_command_keys import MM_QUERY, ROLE_PROBE
from awqm.cli_response import CliReply, ReceiveEvidence
from awqm.collector import command
from awqm.device_profiles import DeviceProfile, Profiles
from awqm.device_web import DeviceWeb
from awqm.hang_roles import MD, MM, RoleHeld, RoleGate
from awqm.mm_collection import SWITCHES, VRRP, MMCollection, approved
from awqm.tray_status import _evaluate_device
from test_hang_roles import IP, KEY, OTHER, SLOT, Shell
from test_mm_collection import _OneRound

BUILD = "8.10.0.99"
MANAGED = ["192.0.2.2", "192.0.2.3"]
REPLIES = {
    SWITCHES: "IP Address   Status\n----------   ------\n192.0.2.2   up\n192.0.2.3   down\nTotal Switches: 2",
    VRRP: "VRID State Admin State\n1 MASTER enabled\n2 BACKUP up\n3 INIT disabled\nTotal VRIDs: 3",
}


class Probe:
    scopes = {(IP, KEY): SimpleNamespace(build=BUILD)}
    role = MM

    def confirms_context(self, session, ip, key):
        return (ip, key) in self.scopes

    def __call__(self, shell, ip):
        return self.role, "verified"


class Wire(Shell):
    def __init__(self):
        super().__init__()
        self.bodies = {**self.responses, **REPLIES}

    def run_response(self, name, *, target=None, **kwargs):
        self.calls.append(command(name, target))
        text = self.bodies[name]
        if isinstance(text, Exception):
            raise text
        return CliReply(text, ReceiveEvidence(name, source="ssh", sequence=len(self.calls),
                                              received_bytes=len(text), prompt_status="matched",
                                              echo_status="matched"))


class OptionalMM(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root/"config").mkdir()
        self.gate = RoleGate(self.root / "roles.db", trusted_keys=lambda *_: (KEY,), probe=Probe())
        self.wire = Wire()
        self.session = self.gate.admit(self.wire, self.gate.prepare(SLOT, IP, resource_only=True))
        self.profile = DeviceProfile(SLOT, IP, "fixture")
        self.monitor = dm.DeviceMonitor(role_policy=lambda _: "mm", mm_root=self.root)
        self.monitor._states[SLOT] = dict(running=True, profile=self.profile, observed_at=None)
        self.addCleanup(self.monitor.close)
        self.history = dm._ObservationHistory()
        self.row = dict(ip=IP, fingerprint=KEY, approved_build=BUILD, expires_at=int(time.time()) + 1000,
                        commands={SWITCHES: {"seconds": 180, "members": MANAGED},
                                  VRRP: {"seconds": 300, "members": [1, 2, 3]}})

    def save(self, **replacements):
        data = {"version": 1, "nodes": [{**self.row, **replacements}]}
        (self.root / "config/mm-collection.json").write_text(json.dumps(data), encoding="utf8")

    def tick(self, cpu=20, seconds=60, routine=True):
        return self.monitor._mm_after_base(self.profile, self.session, Event(), self.history, [], cpu,
                                           time.monotonic()+seconds, routine=routine)

    def test_no_grant_no_probe_and_no_implicit_enablement_from_role_authority(self):
        self.monitor._poll(self.profile, self.session, _OneRound(), False)
        self.assertEqual(self.wire.calls, [dm.CPU, dm.MEMORY])
        self.assertEqual(self.monitor.state(SLOT)["mm_config"], "unconfigured")
        for name in (SWITCHES, VRRP):
            for target in (None, "mm", True, {}):
                with self.assertRaises(ValueError):
                    command(name, target)
            self.assertEqual(command(name, MM_QUERY), name)
            with self.assertRaises(RoleHeld):
                self.session.run_response(name, target=ROLE_PROBE)
        with self.assertRaises(ValueError):
            command(VRRP, ROLE_PROBE)
        with self.assertRaises(ValueError):
            command("show roleinfo", MM_QUERY)
        self.assertEqual(command(SWITCHES, ROLE_PROBE), SWITCHES)

    def test_attested_local_mm_role_is_separate_from_approved_members(self):
        self.save()
        status, grants = approved(self.root, self.session, int(time.time()))
        self.assertEqual(status, "enabled")
        grant = next(g for g in grants if g.command == SWITCHES)
        self.assertEqual(grant.members, tuple(MANAGED))
        for role in ("conductor", "standby"):
            with self.subTest(role=role):
                rows = [(IP, role, "up"), (MANAGED[0], "md", "up"),
                        (MANAGED[1], "md", "down")]
                self.wire.bodies[SWITCHES] = "\n".join([
                    "All Switches", "------------",
                    "IP Address          Type          Status",
                    "----------          ----          ------",
                    *(f"{address:20}{kind:14}{status}" for address, kind, status in rows),
                    "Total Switches: 3",
                ])
                mm = MMCollection()
                self.assertEqual(mm.configure(self.root, self.session, int(time.time())), "enabled")
                self.assertFalse(mm.run(grant, self.session))
                detail = mm.details[SWITCHES]
                self.assertEqual(detail["self_status"]["role"], role)
                self.assertEqual(detail["self_status"]["valid_until"],
                                 min(grant.expires, detail["observed_at"] + grant.seconds))
                self.assertEqual(tuple(row["member"] for row in detail["rows"]), tuple(MANAGED))
                self.assertEqual(mm.area_roster["members"], tuple(MANAGED))
                self.assertEqual(mm.area_roster["valid_until"], detail["self_status"]["valid_until"])

    def test_only_fresh_approved_mm_roster_reaches_runtime_sink(self):
        calls = []
        self.monitor._mm_roster_sink = lambda profile, roster, stopped: calls.append((profile, roster))
        self.save()
        self.wire.bodies[SWITCHES] = "\n".join([
            "IP Address          Type          Status",
            "----------          ----          ------",
            f"{IP:20}{'conductor':14}up",
            f"{MANAGED[0]:20}{'MD':14}up",
            f"{MANAGED[1]:20}{'MD':14}down",
            "Total Switches: 3",
        ])
        self.tick()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1]["members"], tuple(MANAGED))
        self.assertEqual(calls[0][1]["approved"], tuple(MANAGED))
        self.assertEqual(calls[0][1]["states"], dict(zip(MANAGED,("UP","DOWN"),strict=True)))
        self.assertEqual(calls[0][1]["source_fingerprint"], KEY)
        self.tick()
        self.assertEqual(len(calls), 1)
        self.history.mm.next_mono[SWITCHES] = 0
        self.wire.bodies[SWITCHES] += "\ninvalid"
        self.tick()
        self.assertEqual(len(calls), 1)
        self.assertIsNone(self.history.mm.area_roster)

    def test_live_roster_is_invalidated_when_next_reply_fails_or_approval_is_removed(self):
        for failure in ("reply","approval"):
            with self.subTest(failure=failure):
                profiles=Profiles(self.root / failure)
                profiles.save(self.profile,"",False)
                profiles.set_device_role(self.profile,"mm")
                wlc=DeviceProfile("WLC-2",MANAGED[0],"fixture")
                profiles.save(wlc,"",False)
                profiles.save(DeviceProfile("WLC-3",MANAGED[1],"fixture"),"",False)
                with profiles._database() as db:
                    db.execute("INSERT INTO ssh_host_keys VALUES(?,22,?)",(IP,KEY))
                stopped = Event()
                self.history = dm._ObservationHistory()
                self.monitor._mm_roster_sink = profiles.record_management_roster
                self.monitor._mm_roster_invalidate = profiles.invalidate_management_roster
                self.save()
                self.wire.bodies[SWITCHES] = "\n".join([
                    "IP Address          Type          Status","----------          ----          ------",
                    f"{IP:20}{'conductor':14}up",
                    f"{MANAGED[0]:20}{'MD':14}up",f"{MANAGED[1]:20}{'MD':14}down","Total Switches: 3",
                ])
                def tick():
                    self.monitor._mm_after_base(self.profile,self.session,stopped,self.history,[],20,
                                                time.monotonic()+60,routine=True)
                tick()
                [before] = profiles.management_overview_groups()
                self.assertEqual(before["state"],"confirmed")
                previous_roster = self.history.mm.area_roster
                self.assertFalse(profiles.invalidate_management_roster(
                    self.profile,{**previous_roster,"observed_at":0},stopped))
                self.assertFalse(profiles.invalidate_management_roster(self.profile,previous_roster,Event()))
                if failure == "approval":
                    self.save(expires_at=1)
                else:
                    self.history.mm.next_mono[SWITCHES] = 0
                    self.wire.bodies[SWITCHES] += "\nsynthetic malformed footer"
                tick()
                self.assertFalse(stopped.is_set())
                [after] = profiles.management_overview_groups()
                self.assertEqual(after["state"],"last_confirmed")
                self.assertEqual(after["confirmed_at"],before["confirmed_at"])
                self.assertEqual(after["manager_proofs"][0]["wlc_states"],{})
                self.assertIsNone(self.monitor.overview_metadata([SLOT])[0]["mm_live_area_at"])

    def test_one_per_spare_round_availability_and_vrid_states(self):
        self.save()
        self.monitor._poll(self.profile, self.session, _OneRound(), False, self.history)
        self.assertEqual(self.wire.calls, [dm.CPU, dm.MEMORY, SWITCHES])
        self.assertEqual(self.monitor.state(SLOT)["observation"], "관측 대기 · VRRP 수집 예정")
        self.tick()
        self.tick()
        self.assertEqual(self.wire.calls, [dm.CPU, dm.MEMORY, SWITCHES, VRRP])
        result = self.monitor.overview_metadata([SLOT])[0]
        self.assertEqual([r["state"] for r in result["mm_details"][SWITCHES]["rows"]], ["UP", "DOWN"])
        self.assertEqual([r["state"] for r in result["mm_details"][VRRP]["rows"]], ["MASTER", "BACKUP", "INIT"])
        self.assertEqual(result["mm_details"][VRRP]["rows"][2]["admin"], "DISABLED")
        self.assertNotIn("mm_details", self.monitor.tray_metadata([SLOT])[0])
        self.assertEqual(self.monitor.tray_state([SLOT])["devices"][0]["command_summary"]["ok"], 2)
        self.assertEqual([self.history.mm.records[c]["period_seconds"] for c in (SWITCHES, VRRP)], [180, 300])

    def test_only_selected_command_changes_denominator(self):
        self.save(commands={VRRP:self.row["commands"][VRRP]})
        self.monitor._poll(self.profile, self.session, _OneRound(), False)
        self.assertEqual(self.wire.calls, [dm.CPU, dm.MEMORY, VRRP])
        result = self.monitor.tray_state([SLOT])["devices"][0]
        self.assertEqual((result["command_summary"]["active"], result["command_summary"]["ok"]), (3, 3))
        self.assertEqual(result["observation"], "정상 관측")

    def test_registered_mm_needs_role_evidence_even_when_both_resource_commands_succeed(self):
        self.save()
        self.gate.allow_passive_unmapped = True
        self.gate.probe = None
        session = self.gate.admit(self.wire, self.gate.prepare(SLOT, IP, resource_only=True))
        profiles = Profiles(self.root)
        profiles.configure_shared("fixture", "fixture-only", False, [IP])
        profiles.set_device_role(self.profile, "mm")
        web = DeviceWeb(profiles, self.monitor)
        self.addCleanup(web.close)
        self.monitor._poll(self.profile, session, _OneRound(), False)
        slot = web._snapshot(SLOT, "장비", 0)["slots"][0]
        self.assertEqual((slot["device_role"], slot["mm_config"]), ("mm", "unverified"))
        self.assertIn("역할 미확인", slot["observation"])
        tray = self.monitor.tray_state([SLOT])["devices"][0]
        self.assertEqual(tray["command_summary"]["ok"], 2)
        self.assertEqual(_evaluate_device(tray, now=time.time(), interval=60, pending=False)[1], "role_unknown")
        self.assertEqual(self.monitor.overview_metadata([SLOT])[0]["collection_role"], "unknown")
        self.assertEqual(self.wire.calls, [dm.CPU, dm.MEMORY])

    def test_optional_failures_have_a_reason_in_the_registration_status_without_extra_wire_reads(self):
        self.save(commands={SWITCHES: self.row["commands"][SWITCHES]})
        for response, reason in (("Permission denied", "권한 부족"), ("% Invalid input", "명령 미지원"),
                                 ("unmapped", "응답 형식 미확인"), (TimeoutError("fixture"), "시간 초과"),
                                 ("IP Address Status\n192.0.2.2 UP", "일부 항목 미확인")):
            with self.subTest(reason=reason):
                self.wire.calls.clear()
                self.wire.bodies[SWITCHES] = response
                self.monitor._poll(self.profile, self.session, _OneRound(), False)
                state = self.monitor.state(SLOT)
                self.assertEqual(state["observation"], "부분 관측 · 관리 WLC "+reason)
                tray = self.monitor.tray_state([SLOT])["devices"][0]
                self.assertEqual(tray["command_summary"]["failed"], 1)
                self.assertEqual(tray["observation"], state["observation"])
                self.assertEqual(self.wire.calls, [dm.CPU, dm.MEMORY, SWITCHES])

    def test_failures_latched_per_command_never_convert_absent_members_to_down(self):
        self.save()
        for text, status in (("Permission denied", "permission_denied"), ("% Invalid input", "unsupported"),
                             ("unmapped", "parse_error"), (TimeoutError("fixture"), "timeout"),
                             ("IP Address Status\n192.0.2.2 Up", "partial"),
                             ("IP Address Status\n192.0.2.2 Up\n192.0.2.2 Down", "parse_error")):
            with self.subTest(status=status):
                self.history.mm = mm = MMCollection()
                self.wire.calls.clear()
                self.wire.bodies[SWITCHES] = text
                self.assertEqual(self.tick(), status == "timeout")
                self.assertEqual(mm.records[SWITCHES]["status"], status)
                self.tick()
                self.assertEqual(mm.records[VRRP]["status"], "parsed")
                self.assertEqual(self.wire.calls, [SWITCHES, VRRP])
                if status == "partial":
                    self.assertEqual(mm.details[SWITCHES]["rows"][1]["state"], "UNKNOWN")
                else:
                    self.assertNotIn(SWITCHES, mm.details)
                    self.assertIsNone(mm.records[SWITCHES]["next_due_at"])
                    self.assertNotEqual(mm.due(time.monotonic() + 1000).command, SWITCHES)

    def test_stale_approval_or_invalid_configuration_cannot_send(self):
        for changes in ({"expires_at":1}, {"ip":"192.0.2.4"}, {"approved_build":"8.10.0.10"},
                        {"fingerprint":OTHER}, {"commands":{"show roleinfo":{}}},
                        {"commands":{VRRP:{"seconds":1, "members":[1]}}}):
            self.save(**changes)
            self.tick()
            self.assertFalse(self.history.mm.records)
        self.save()
        self.gate.revoke_session(SLOT)
        self.tick()
        self.assertEqual(self.wire.calls, [])
        self.assertEqual(approved(self.root, self.session, time.time()), ("unverified", ()))
        self.gate.invalidate(SLOT, IP)
        self.gate.probe.role = MD
        session = self.gate.admit(self.wire, self.gate.prepare(SLOT, IP))
        with self.assertRaises(RoleHeld):
            session.run_response(SWITCHES, target=MM_QUERY)
        self.assertEqual(approved(self.root, session, time.time()), ("unverified", ()))

    def test_cpu_slack_and_slot_limits_are_checked_after_base_publication(self):
        self.save()
        for cpu in (None, 70, 99):
            self.tick(cpu=cpu)
            self.assertEqual(self.history.mm.records[SWITCHES]["status"], "cpu_protection")
        self.tick(seconds=4)
        self.tick(routine=False)
        self.monitor._slots["peer"] = SimpleNamespace(waiting_for_capacity=True)
        try:
            self.tick()
        finally:
            self.monitor._slots.clear()
        self.assertEqual(self.history.mm.records[SWITCHES]["status"], "budget_deferred")
        self.assertEqual(self.wire.calls, [])
        self.tick()
        self.assertEqual(self.wire.calls, [SWITCHES])
