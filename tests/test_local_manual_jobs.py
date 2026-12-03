"""Current-user reservation integration with the actual slot parser, ledger and audit."""
from contextlib import closing
import hashlib
import base64
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest

from awqm.cli_response import CliReply, ReceiveEvidence
from awqm.desktop_operations import DesktopOperations
from awqm.device_profiles import DeviceProfile, Profiles
from awqm.diagnostic import collect_readings
from awqm.field_validation import CHECKS, load_approvals
from awqm.live_clients import CHECKS as CLIENT_CHECKS
from awqm.local_diagnostics import LocalDiagnostics
from awqm.manual_jobs import COMMAND, POLICY, ReservationRejected
from awqm.service_config import Config, Target
from tools.fixtures.fixture_session import FixtureSession


class Shell(FixtureSession):
    def __init__(self):
        super().__init__(1)
        key = b"local-manual-fixture"
        self.transport = SimpleNamespace(client=SimpleNamespace(get_transport=lambda: SimpleNamespace(
            is_authenticated=lambda:True,get_remote_server_key=lambda:SimpleNamespace(asbytes=lambda:key))))
        self.fingerprint = "SHA256:"+base64.b64encode(hashlib.sha256(key).digest()).decode().rstrip("=")
        self.calls = []

    def run_response(self,name,*,target=None,timeout=30,idle_timeout=10,capture=None):
        self.calls.append((name,target))
        if name=="show version":
            raw = "ArubaOS (MODEL: Fixture), Version 8.10.0.0"
        elif name.startswith("show lc-cluster"):
            raw = "Invalid input"
        else:
            raw = self.run(name,target=target)
        return CliReply(raw,ReceiveEvidence(name,source="ssh",prompt_status="matched",echo_status="matched"))


class LocalManualJobsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/"desktop"
        self.profile = DeviceProfile("WLC-1","192.0.2.1","fixture-reader")
        self.shell = Shell()
        self.now = int(time.time())-8
        self.config = self.root/"config"
        self.config.mkdir(parents=True)
        def write(name,payload):
            (self.config/name).write_text(json.dumps(payload),encoding="utf8")
        write("manual-detail.json",POLICY)
        write("radio-validation.json",{"version":1,"enabled":True,"contract":"aos8-radio-v1","site":"desktop",
              "controllers":[dict(controller=self.profile.id,ip=self.profile.host,model="Fixture",firmware="8.10.0.0",
                              host_key=self.shell.fingerprint,approved_at=self.now-60,valid_until=self.now+3600,
                              reviewed_by="synthetic",checks=dict.fromkeys(CHECKS,True))]})
        cfg = Config(self.root,"desktop","desktop",self.root/"unused",
                     (Target(self.profile.id,self.profile.host,self.profile.username,self.root/"unused"),))
        tag = load_approvals(cfg)[self.profile.id].tag
        write("client-validation.json",{"version":1,"enabled":True,"contract":"aos8-client-table-v1","site":"desktop",
              "controllers":[dict(controller=self.profile.id,radio_tag=tag,approved_at=self.now-60,
                                  valid_until=self.now+3600,automatic=False,reviewed_by="synthetic",
                                  checks=dict.fromkeys(CLIENT_CHECKS,True))]})
        self.diagnostic = LocalDiagnostics(self.root/"data",profiles=lambda:[self.profile])
        self.addCleanup(self.diagnostic.close_writer)
        self.active = False
        self.host = SimpleNamespace(closed=False,handoff_pending=False,lock=threading.RLock(),profiles=Profiles(self.root),
                                    _ownership=lambda:"active" if self.active else "idle")
        self.api = DesktopOperations(self.host,self.diagnostic)

    def start(self):
        self.active = True
        self.diagnostic.open_writer(self.profile)
        engine = self.diagnostic._runtime.engine
        engine.wall = engine.workers[self.profile.id].wall = lambda:self.now
        self.diagnostic.view().clock = lambda:self.now
        for _ in range(4):
            self.round()
        radios = self.diagnostic.view().page()["rows"]
        return next(r["id"] for r in radios if r["risk_status"]=="PERSISTENT")

    def round(self):
        self.now += 1
        started = time.monotonic()
        readings,at,attempted = collect_readings(self.shell,wall=lambda:self.now,continue_on_denied=True)
        self.diagnostic.accept(self.profile.id,self.shell,readings,at,attempted,[],None,0,started=started,
                               stopped=threading.Event(),supplemental=True)

    def request(self, action="", **fields):
        request = {"source":"/api/manual-jobs"+("/"+action if action else "")}
        if action:
            request["fields"]=fields
        result = self.api.dispatch(request)
        self.assertEqual(result[0],200)
        return result[1]

    def test_reserve_uses_existing_slot_after_cpu_and_records_actor(self):
        self.assertFalse(self.request()["enabled"])
        self.assertFalse((self.root/"data").exists())
        token = self.start()
        epoch = self.request()["epoch"]
        before = self.shell.calls.copy()
        job = self.request("reserve",epoch=epoch,id=token,request_id="desktop-manual-0001")
        self.assertEqual(job["status"],"queued")
        again = self.request("reserve",epoch=epoch,id=token,request_id="desktop-manual-0001")
        self.assertEqual(again["receipt_id"],job["receipt_id"])
        self.assertEqual(self.request()["rows"][0]["receipt_id"],job["receipt_id"])
        self.assertEqual(before,self.shell.calls)
        self.round()
        names = [c[0] for c in self.shell.calls[len(before):]]
        self.assertEqual(names[0],"show cpuload")
        self.assertEqual(names[-1],COMMAND)
        self.assertEqual(names.count(COMMAND),1)
        self.assertEqual(self.request()["rows"][0]["status"],"completed")
        with closing(sqlite3.connect(self.root/"logs"/"web-audit.db")) as db:
            self.assertEqual(db.execute("SELECT username,event FROM audit").fetchall(),[("desktop-user","manual_job_request")])
        self.diagnostic.close_writer()
        self.assertFalse(self.request()["enabled"])

    def test_cancel_and_revoked_policy_never_dispatch(self):
        token = self.start()
        epoch = self.request()["epoch"]
        before = self.shell.calls.copy()
        job = self.request("reserve",epoch=epoch,id=token,request_id="desktop-manual-0002")
        cancelled = self.request("cancel",epoch=epoch,receipt_id=job["receipt_id"])
        self.assertEqual(cancelled["status"],"cancelled")
        self.assertEqual(before,self.shell.calls)
        (self.config/"manual-detail.json").unlink()
        self.assertFalse(self.request()["enabled"])
        with self.assertRaisesRegex(ReservationRejected,"manual_detail_disabled"):
            self.request("reserve",epoch=epoch,id=token,request_id="desktop-manual-0003")
        self.round()
        self.assertNotIn(COMMAND,[name for name,_ in self.shell.calls])
        with closing(sqlite3.connect(self.root/"logs"/"web-audit.db")) as db:
            self.assertEqual(db.execute("SELECT event FROM audit ORDER BY id").fetchall(),
                             [("manual_job_request",),("manual_job_cancel",)])

    def test_dispatch_rechecks_client_approval_and_handoff(self):
        token = self.start()
        epoch = self.request()["epoch"]
        self.host.handoff_pending = True
        with self.assertRaisesRegex(ReservationRejected,"manual_detail_disabled"):
            self.request("reserve",epoch=epoch,id=token,request_id="desktop-manual-0004")
        self.host.handoff_pending = False
        self.request("reserve",epoch=epoch,id=token,request_id="desktop-manual-0004")
        (self.config/"client-validation.json").unlink()
        self.round()
        row = self.request()["rows"][0]
        self.assertEqual((row["status"],row["reason"]),("skipped","approval_changed"))
        self.assertNotIn(COMMAND,[name for name,_ in self.shell.calls])

    def test_missing_client_approval_refuses_admission(self):
        (self.config/"client-validation.json").unlink()
        token = self.start()
        epoch = self.request()["epoch"]
        with self.assertRaisesRegex(ReservationRejected,"client_attestation_unavailable"):
            self.request("reserve",epoch=epoch,id=token,request_id="desktop-manual-0005")
        self.assertEqual(self.request()["total"],0)
        self.assertNotIn(COMMAND,[name for name,_ in self.shell.calls])

    def test_pending_manual_cannot_override_cpu_gate_or_restart(self):
        token = self.start()
        epoch = self.request()["epoch"]
        self.request("reserve",epoch=epoch,id=token,request_id="desktop-manual-0006")
        self.shell.responses["show cpuload"] = "user 80%, system 10%, idle 10%"
        before = self.shell.calls.copy()
        self.round()
        self.assertEqual(self.shell.calls[len(before):],[("show cpuload",None)])
        self.diagnostic.close_writer()
        with self.assertRaisesRegex(ReservationRejected,"manual_detail_disabled"):
            self.request("reserve",epoch=epoch,id=token,request_id="desktop-manual-0007")
        self.diagnostic.open_writer(self.profile)
        after = self.request()
        self.assertNotEqual(epoch,after["epoch"])
        self.assertEqual(after["rows"][0]["reason"],"restart_context_lost")
        with self.assertRaisesRegex(ReservationRejected,"service_instance_changed"):
            self.request("reserve",epoch=epoch,id=token,request_id="desktop-manual-0007")
        self.assertNotIn(COMMAND,[name for name,_ in self.shell.calls])
