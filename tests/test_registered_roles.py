"""Only authenticated, role-matching sessions may cross the registration boundary."""
from collections import deque
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from awqm.device_monitor import CPU, RADIO, DeviceMonitor
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb, _LoginBatch
from awqm.hang_roles import (MD, MM, UNKNOWN, UNTRUSTED, RoleGate, RoleHeld,
                             confirmed_md, confirmed_md_strict, confirmed_mm)
from awqm.hang_role_scope import FieldRoleProbe
from test_hang_roles import IP, KEY, OTHER, Shell


class RegisteredRoles(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.profiles = Profiles(self.root)
        self.profiles.configure_shared("fixture", "fixture", False, [IP, "192.0.2.2"])
        self.target, self.peer = self.profiles.list()
        self.id = self.target.id
        self.probe = Mock(return_value=(MM, "verified"))
        self.gate = RoleGate(self.root / "roles.db", trusted_keys=lambda *_: (KEY,),
                             probe=self.probe, clock=lambda: 1999)
        self.shells = []

        def connect(*args, **kwargs):
            self.shells.append(Shell())
            return self.shells[-1]

        self.monitor = DeviceMonitor(connect, role_gate=self.gate, role_policy=self.profiles.device_role)
        self.web = DeviceWeb(self.profiles, self.monitor)
        self.addCleanup(self.web.close)

    def check(self):
        return self.monitor.start(self.target, "fixture", once=True, probe=True, preflight=True).result(5)

    def switch(self, role, host=IP):
        return self.web.dispatch({"action": "device_role", "id": self.id, "host": host, "role": role})

    def test_wlc_registered_mm_suggests_switch_without_repeated_probe_or_wireless(self):
        self.assertEqual(self.check(), "role_held")
        for _ in range(3):
            slot = self.web._snapshot(self.id, "장비", 0)["slots"][0]
            self.assertEqual(slot["role_check"], dict(observed="mm", checked_at=1999, mismatch=True,
                                                       reason="verified"))
            self.assertNotIn(KEY, str(slot))
        self.assertEqual(self.check(), "role_held")
        self.assertEqual(len(self.shells), 1)
        self.assertEqual(self.shells[0].calls, [])
        self.switch("mm")
        self.assertEqual(self.check(), "success")
        self.assertEqual(self.shells[-1].calls, ["show hostname", CPU])
        self.assertFalse(self.monitor.state(self.id)["role_check"]["mismatch"])
        self.assertEqual(self.probe.call_count, 1)

    def test_mm_registered_md_stays_held_until_selected_registration_matches(self):
        self.switch("mm")
        self.probe.return_value = MD, "verified"
        self.assertEqual(self.check(), "role_held")
        self.assertEqual(self.monitor.state(self.id)["collection_role"], "unknown")
        self.assertEqual(self.shells[0].calls, [])
        self.assertEqual(self.check(), "role_held")
        self.assertEqual(len(self.shells), 1)
        self.switch("wlc")
        self.assertEqual(self.check(), "success")
        self.assertIn(RADIO, self.shells[-1].calls)
        self.assertEqual(self.probe.call_count, 1)

    def test_mm_never_becomes_md_or_grants_generic_wireless_or_role_queries(self):
        ticket = self.gate.prepare(self.id, IP, resource_only=True)
        session = self.gate.admit(Shell(), ticket)
        self.assertIsNone(confirmed_md(session))
        self.assertIsNone(confirmed_md_strict(session))
        self.assertEqual(confirmed_mm(session), (IP, KEY))
        self.assertTrue(session.run(CPU))
        for command in (RADIO, "show switches", "show roleinfo", "show vrrp"):
            with self.assertRaises(RoleHeld):
                session.run(command)
        self.gate.revoke_session(self.id)
        self.assertIsNone(confirmed_mm(session))
        with self.assertRaises(RoleHeld):
            session.run(CPU)
        with self.assertRaises(RoleHeld):
            self.gate.admit(Shell(), ticket)

    def test_switch_revokes_target_and_cancels_only_its_pending_work(self):
        self.probe.return_value = MD, "verified"
        session = self.gate.admit(Shell(), self.gate.prepare(self.id, IP))
        self.web._paused_targets = self.target, self.peer
        self.web.batch = _LoginBatch(deque((self.target, self.peer)), False)
        self.web.monitored.update((self.id, self.peer.id))
        self.web.checks.update({self.id:"success", self.peer.id:"success"})
        self.monitor._continuous_requests = {(self.id, IP), (self.peer.id, self.peer.host)}
        self.monitor._histories[self.id] = (None, object())
        with self.assertRaises(ValueError):
            self.switch("mm", self.peer.host)
        self.switch("wlc")
        self.assertEqual(confirmed_md(session), (IP, KEY))
        self.switch("mm")
        self.assertEqual(self.web.observation_scope_revision, 1)
        self.assertIsNone(confirmed_md(session))
        self.assertEqual(self.web._paused_targets, (self.peer,))
        self.assertEqual(tuple(self.web.batch.remaining), (self.peer,))
        self.assertEqual(self.web.monitored, {self.peer.id})
        self.assertEqual(self.web.checks, {self.peer.id:"success"})
        self.assertEqual(self.monitor._continuous_requests, {(self.peer.id, self.peer.host)})
        self.assertNotIn(self.id, self.monitor._histories)

    def test_unavailable_mapping_cannot_grant_optional_mm_or_mask_a_conflicting_key(self):
        self.gate.allow_passive_unmapped = True
        self.gate.probe = None
        session = self.gate.admit(Shell(), self.gate.prepare(self.id, IP, resource_only=True))
        self.assertIsNone(confirmed_md(session))
        self.assertIsNone(confirmed_mm(session))
        self.assertTrue(session.run(CPU))
        self.gate.probe = FieldRoleProbe({(IP, OTHER): object()})
        with self.assertRaises(RoleHeld) as exc:
            self.gate.prepare(self.id, IP)
        self.assertEqual(exc.exception.role, UNTRUSTED)
        with self.assertRaises(RoleHeld):
            session.run(CPU)
        self.gate.probe = FieldRoleProbe({(self.peer.host, KEY): object()})
        with self.assertRaises(RoleHeld) as moved:
            self.gate.prepare(self.id, IP)
        self.assertEqual(moved.exception.role, UNTRUSTED)

    def test_conflicting_role_remains_held_when_registration_is_changed(self):
        self.probe.return_value = UNKNOWN, "conflict"
        self.assertEqual(self.check(), "role_held")
        self.switch("mm")
        self.assertEqual(self.check(), "role_held")
        self.assertEqual(len(self.shells), 1)
        self.assertEqual(self.shells[0].calls, [])
        self.assertEqual(self.probe.call_count, 1)
