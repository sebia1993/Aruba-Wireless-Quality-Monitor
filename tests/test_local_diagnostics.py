import base64
import hashlib
import json
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from awqm.cli_response import CliReply, ReceiveEvidence
from awqm.field_validation import CHECKS
from awqm.device_monitor import DeviceMonitor
from awqm.local_diagnostics import LocalDiagnostics
from tests.test_device_monitor import Session, profile, until


class LocalDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "desktop" / "data"
        self.diag = LocalDiagnostics(self.root, profiles=lambda: [profile()])

    def test_owned_collection_restores_history_with_no_extra_login(self):
        held = []
        logs = []
        @contextmanager
        def lease():
            self.assertFalse(self.root.exists())
            held.append(True)
            try:
                yield
            finally:
                self.assertFalse(self.diag.status()["writer_active"])
                held.pop()
        def session(*args, **kwargs):
            self.assertTrue(held and self.diag.status()["writer_active"])
            logs.append(Session())
            return logs[-1]
        monitor = DeviceMonitor(session, owner_factory=lease, diagnostics=self.diag)
        self.addCleanup(monitor.close)
        self.assertEqual(self.diag.view().page()["total"], 0)
        self.assertFalse(self.root.exists())
        monitor.start(profile(), "synthetic", once=True)
        until(lambda: monitor.ownership_state() == "idle")
        view = self.diag.view()
        page = view.page()
        self.assertGreater(page["total"], 0)
        first = page["rows"][0]
        self.assertEqual(first["freshness"], "stale_or_unconfirmed")
        self.assertIsNone(first["quality_score"])
        last = int(time.time())+1
        self.assertTrue(view.history(first["id"], last-120, last)["rows"])
        restored = LocalDiagnostics(self.root, profiles=lambda: [profile()])
        self.assertEqual(restored.view().page()["total"], page["total"])
        self.assertFalse(restored.status()["writer_active"])
        self.assertEqual(len(logs), 1)
        self.assertTrue(logs[0].closed)
        self.assertTrue(monitor.state(profile().id)["tables"]["Radio"][1])
        rid = view.resolve_radio(first["id"])[0]
        self.assertIsNone(restored.capture_evidence(rid, first["observed_at"]))

    def test_critical_disk_prevents_ssh_and_database_creation(self):
        self.diag = LocalDiagnostics(self.root, profiles=lambda: [profile()],
                                     usage=lambda _: SimpleNamespace(free=1,total=100))
        monitor = DeviceMonitor(lambda *a,**k:self.fail("unexpected SSH"), diagnostics=self.diag)
        with self.assertRaises(RuntimeError):
            monitor.start(profile(), "synthetic")
        self.assertFalse(self.root.exists())
        self.assertEqual(monitor.ownership_state(), "idle")
        self.assertEqual(self.diag.status()["disk_level"], "critical")

    def test_exact_attestation_with_same_authenticated_transport_and_capture(self):
        key = b"synthetic key"
        finger = "SHA256:"+base64.b64encode(hashlib.sha256(key).digest()).decode().rstrip("=")
        now = int(time.time())
        controller = profile()
        conf = self.root.parent / "config"
        conf.mkdir(parents=True)
        (conf / "radio-validation.json").write_text(json.dumps({
            "version":1, "enabled":True, "contract":"aos8-radio-v1","site":"desktop",
            "controllers":[dict(controller=controller.id,ip=controller.host,model="Fixture",firmware="8.10.0.0",
                                host_key=finger, approved_at=now-1800, valid_until=now+3600,
                                reviewed_by="fixture", checks=dict.fromkeys(CHECKS,True))]
        }),encoding="utf8")
        class Shell(Session):
            transport = SimpleNamespace(client=SimpleNamespace(get_transport=lambda:SimpleNamespace(
                is_authenticated=lambda:True,get_remote_server_key=lambda:SimpleNamespace(asbytes=lambda:key))))
            def run_response(self, command, *, target=None, timeout=30, idle_timeout=10, capture=None):
                self.calls.append(command)
                raw = self.responses.get(command, "Unsupported command")
                if capture:
                    capture.receive(command,raw=raw.encode(),normalized=raw,status="complete",
                                    page_transitions=0,prompt_seen=True)
                return CliReply(raw,ReceiveEvidence(command,source="ssh",prompt_status="matched",echo_status="matched"))
        shell = Shell()
        shell.responses["show version"] = "ArubaOS (MODEL: Fixture), Version 8.10.0.0"
        monitor = DeviceMonitor(lambda *a,**k:shell,interval=.1,diagnostics=self.diag)
        self.addCleanup(monitor.close)
        monitor.start(profile(),"synthetic")
        until(lambda: bool(self.diag._bindings))
        with self.diag._lock:
            binding, rows = self.diag._bindings[controller.id]
            rid = next(iter(rows))
            evidence = self.diag.capture_evidence(rid, binding["observed_at"])
            self.assertEqual(evidence["context"],rows[rid])
            self.assertEqual(evidence["slot_id"],controller.id)
            self.assertEqual(evidence["command"],"show ap radio-summary")
            self.assertIsNone(self.diag.capture_evidence(rid,binding["observed_at"]-1))
            # Replace the raw capture with a new run in exactly the same observation second.
            # The engine already committed this Radio; the new snapshot is not its provenance.
            captures = monitor.captures
            epoch = captures.identity_epoch(controller.id)
            cmd = evidence["command"]
            run = captures.begin_recent(controller.id,epoch,"synthetic-second-run")
            raw = shell.responses[cmd]
            diag = {"source_kind":"ssh","prompt_status":"matched","command_key":cmd}
            run.receive(cmd,raw=raw.encode(),normalized=raw,status="complete",page_transitions=0,prompt_seen=True)
            run.finish(cmd,raw,{"blocks":[]},diag,status="parsed")
            captures.publish_recent(run)
            source = dict(command=cmd,status="parsed",run_id=run.run_id,diagnostics=diag,
                          capture=captures.source_sidecar(controller.id,cmd,source_run_id=run.run_id,source_status="parsed"))
            self.assertEqual(source["capture"]["availability"],"available")
            self.assertNotEqual(source["capture"]["snapshot_id"],binding["snapshot_id"])
            worker = self.diag._runtime.engine.workers[controller.id]
            self.diag.accept(controller.id,shell,{cmd:worker.latest[cmd].data},{cmd:binding["observed_at"]},
                             [source],[source],captures,epoch,started=time.monotonic(),stopped=threading.Event(),
                             supplemental=False)
            self.assertEqual(self.diag._bindings[controller.id][0]["snapshot_id"],binding["snapshot_id"])
            self.assertIsNone(self.diag.capture_evidence(rid,binding["observed_at"]))
            monitor.captures.invalidate_owner(controller.id)
            self.assertIsNone(self.diag.capture_evidence(rid,binding["observed_at"]))
        monitor.stop(controller.id)
        until(lambda: monitor.ownership_state() == "idle")
        self.assertTrue(shell.closed)
        with self.assertRaises(RuntimeError):
            self.diag.review("fake",1,"request","actor","unknown","",None)
