"""Synthetic role admission at the store, desktop monitor and service worker boundaries."""
import base64
import hashlib
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import DeviceProfile
from awqm.hang_roles import MD, MM, PENDING, UNKNOWN, UNTRUSTED, RoleGate, RoleHeld, confirmed_md
from awqm.worker import ControllerWorker
from tools.fixtures.fixture_session import FixtureSession

SLOT, IP = "WLC-1", "192.0.2.1"
KEY = "SHA256:" + base64.b64encode(hashlib.sha256(b"fixture-key").digest()).decode().rstrip("=")
OTHER = "SHA256:" + base64.b64encode(hashlib.sha256(b"second-key").digest()).decode().rstrip("=")


class Shell(FixtureSession):
    def __init__(self, key=KEY):
        super().__init__(1)
        self.host_key_fingerprint = key
        self.calls = []

    def open(self):
        pass

    def run(self, name, **kw):
        self.calls.append(name)
        return super().run(name, **kw)


class Roles(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "controller-roles.sqlite3"
        self.pins = {IP: (KEY,)}
        self.role = MD
        self.probes = 0

    def probe(self, shell, ip):
        self.probes += 1
        return self.role, "verified"

    def test_admission_receipt_belongs_to_one_current_transport(self):
        gate=self.gate()
        old=gate.admit(Shell(),gate.prepare(SLOT,IP))
        fresh=gate.admit(Shell(),gate.prepare(SLOT,IP))
        self.assertIsNone(confirmed_md(old))
        old.close()
        self.assertEqual(confirmed_md(fresh),(IP,KEY))
        fresh.close()
        self.assertIsNone(confirmed_md(fresh))

    def gate(self, use_probe=True):
        return RoleGate(self.path, trusted_keys=lambda slot,ip:self.pins.get(ip,()),
                        probe=self.probe if use_probe else None)

    def test_journal_error_holds_selected_target_without_repolling_its_peer(self):
        self.pins["192.0.2.2"]=(KEY,)
        gate=self.gate()
        peer=gate.admit(Shell(),gate.prepare("WLC-2","192.0.2.2"))
        with patch.object(gate,"_db",side_effect=sqlite3.OperationalError("fixture")):
            with self.assertRaises(RoleHeld):
                gate.prepare(SLOT,IP)
        with self.assertRaises(RoleHeld) as held:
            gate.prepare(SLOT,IP)
        self.assertEqual(held.exception.reason,"role_store_unavailable")
        self.assertEqual(gate.status(SLOT,IP)["role"],UNKNOWN)
        self.assertEqual(confirmed_md(peer),("192.0.2.2",KEY))
        self.assertEqual(self.probes,1)
        gate.invalidate(SLOT,IP)
        gate.admit(Shell(),gate.prepare(SLOT,IP))
        self.assertEqual(self.probes,2)

    def test_no_field_mapping_no_connection_or_role_cli(self):
        gate = self.gate(False)
        self.assertEqual(gate.status(SLOT,IP)["role"],PENDING)
        with self.assertRaises(RoleHeld) as caught:
            gate.prepare(SLOT,IP)
        self.assertEqual(caught.exception.reason,"mapping_unavailable")
        self.assertEqual(self.gate().status(SLOT,IP)["role"],UNKNOWN)
        with self.assertRaises(RoleHeld):
            self.gate().prepare(SLOT,IP)
        self.assertEqual(self.probes,0)

    def test_cached_key_reused_across_process_restart(self):
        for _ in range(3):
            gate = self.gate()
            session = gate.admit(Shell(),gate.prepare(SLOT,IP))
            self.assertEqual(confirmed_md(SimpleNamespace(source=session)),(IP,KEY))
        self.assertEqual(self.probes,1)

    def test_unknown_key_and_key_rotation_suspend_before_connection(self):
        gate = self.gate()
        prior = gate.admit(Shell(),gate.prepare(SLOT,IP))
        self.pins[IP] = (OTHER,)
        with self.assertRaises(RoleHeld) as caught:
            gate.prepare(SLOT,IP)
        self.assertEqual(caught.exception.role,UNTRUSTED)
        self.assertIsNone(confirmed_md(prior))
        self.assertEqual(self.probes,1)
        gate.invalidate(SLOT,IP)
        self.role = MM
        with self.assertRaises(RoleHeld):
            gate.admit(Shell(OTHER),gate.prepare(SLOT,IP))
        with self.assertRaises(RoleHeld) as mm:
            self.gate().prepare(SLOT,IP)
        self.assertEqual(mm.exception.role,MM)
        self.assertEqual(self.probes,2)

    def test_inflight_probe_cannot_restore_removed_or_changed_address(self):
        gate = self.gate()
        arrived,go = Event(),Event()
        def delayed(shell,ip):
            arrived.set()
            self.assertTrue(go.wait(2))
            return MD,"verified"
        gate.probe = delayed
        ticket = gate.prepare(SLOT,IP)
        errors = []
        def work():
            try:
                gate.admit(Shell(),ticket)
            except RoleHeld as exc:
                errors.append(exc.reason)
        thread = Thread(target=work)
        thread.start()
        self.assertTrue(arrived.wait(2))
        with self.assertRaises(RoleHeld):
            gate.prepare(SLOT,IP)
        gate.invalidate(SLOT,"192.0.2.2")
        go.set()
        thread.join(2)
        self.assertEqual(errors,["approval_revoked"])

    def test_role_recheck_revokes_queued_cli_and_keeps_denial_across_restart(self):
        gate=self.gate()
        shell=Shell()
        session=gate.admit(shell,gate.prepare(SLOT,IP))
        queued=session.run
        gate.invalidate(SLOT,IP)
        with self.assertRaises(RoleHeld):
            queued("show hostname")
        self.assertEqual(shell.calls,[])
        gate.probe=lambda *_:(UNKNOWN,"permission_denied")
        with self.assertRaises(RoleHeld):
            gate.admit(shell,gate.prepare(SLOT,IP))
        with self.assertRaises(RoleHeld) as denied:
            self.gate().prepare(SLOT,IP)
        self.assertEqual(denied.exception.reason,"permission_denied")

    def test_service_filters_mm_before_collection_and_other_md_can_run(self):
        gate=self.gate()
        self.role=MM
        w=ControllerWorker(SLOT,lambda: self.fail("unscoped connect"))
        shells = []
        def connect(keys):
            self.assertEqual(keys,(KEY,))
            shells.append(Shell())
            return shells[-1]
        w.role_gate,w.role_ip,w.role_connect=gate,IP,connect
        w.tick()
        w.tick()
        self.assertEqual(w.blocked,MM)
        self.assertEqual(shells[0].calls,[])
        self.assertEqual(len(shells),1)
        self.role=MD
        w.recheck_role()
        w.tick()
        self.assertEqual(confirmed_md(w.session),(IP,KEY))
        self.assertEqual(len(shells),2)
        self.assertEqual(self.probes,2)
        w.close()

    def test_desktop_probe_and_periodic_start_share_same_saved_decision(self):
        gate=self.gate()
        dev=DeviceProfile(SLOT,IP,"fixture")
        calls=[]
        def factory(target, password, *,stopped):
            calls.append(target.fingerprint)
            return Shell()
        m=DeviceMonitor(session_factory=factory,role_gate=gate)
        self.addCleanup(m.close)
        self.assertEqual(m.start(dev,"fixture",once=True,probe=True).result(4),"success")
        self.assertEqual(m.start(dev,"fixture",once=True,probe=True).result(4),"success")
        self.assertEqual(self.probes,1)
        self.role=MM
        self.assertEqual(m.recheck_role(dev,"fixture").result(4),"role_held")
        self.assertEqual(m.start(dev,"fixture",once=True,probe=True).result(4),"role_held")
        self.assertEqual(calls,[KEY,KEY,KEY])
        self.assertEqual(self.probes,2)

    def test_untrusted_profile_keeps_desktop_factory_unreached(self):
        self.pins.clear()
        m=DeviceMonitor(session_factory=lambda *a,**k:self.fail("credentials sent"),role_gate=self.gate())
        self.addCleanup(m.close)
        result=m.start(DeviceProfile(SLOT,IP,"fixture"),"fixture",once=True,probe=True).result(4)
        self.assertEqual(result,"role_held")
        self.assertEqual(m.state(SLOT)["device_role"],UNTRUSTED)
