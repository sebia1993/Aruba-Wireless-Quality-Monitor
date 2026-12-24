"""Route parsed worker receipts and committed operator reports through the owning engine."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

from awqm.cli_response import CliReply, ParseContext, ReceiveEvidence
from awqm.engine import Engine
from awqm.hang_detection import PassiveMonitor
from awqm.hang_observations import ACTIVE, ASSOC, INVENTORY, RADIO
from awqm.hang_optional import Approval, FailureRow, FailureTable, OptionalRuntime
from awqm.hang_packets import PacketSample
from awqm.hang_support import DetailSample
from awqm.service_config import HangPolicy
from awqm.storage import Store
from awqm.worker import ControllerWorker, PARSERS
from test_aos8 import sample, table


OWNER = "192.0.2.1"
AP_A = "lab:02:00:00:00:00:10"
AP_B = "lab:02:00:00:00:00:20"
BASE = "show ap debug association-failure"


def both_aps(raw):
    lines = raw.splitlines()
    second = [r.replace("DEMO-AP","DEMO-BP").replace("192.0.2.10","192.0.2.20")
              .replace("02:00:00:00:00:10","02:00:00:00:00:20") for r in lines[4:-1]]
    label,count = lines[-1].rsplit(":",1)
    return "\n".join(lines[:-1] + second + [f"{label}:{2*int(count)}"])


class IntegratedDispatch(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.now = int(time.time())
        self.store = Store(Path(folder),recover=False)
        # The operator report and detector must use the same simulated UTC.
        # A busy Windows runner can otherwise record a report in the fixture future.
        self.store.hang.clock = lambda: self.now
        self.addCleanup(self.store.close)
        self.adapter = Mock()
        self.policy = HangPolicy(enabled=True,allow_targeted_detail=True)
        self.grant = Approval(OWNER,"fixture","8.0.0.1","fixture","r",self.now+86400,
                              bulk=True,targeted=True,bulk_opt_in=True,target_opt_in=True,
                              bulk_syntax=BASE,targeted_syntax=BASE)
        self.adapter.approval.side_effect = lambda owner:self.grant
        self.adapter.verified_build.return_value = self.grant.build
        self.adapter.is_demoted.return_value = False
        self.adapter.open_targets.side_effect = lambda owner:{
            s["ap_key"] for s in self.store.hang.open_states() if s["owner_wlc_ip"] == owner}
        self.adapter.supported_steps.return_value = {"targeted_failure","client_table","crash_info"}
        def permits(worker,incident,ap,step,session):
            s = self.store.hang.ap_summary(ap)
            return s and s["active_incident_id"] == incident and s["session_gen"] == session
        self.adapter.target_permits.side_effect = permits
        self.adapter.current_bssids.return_value = {(AP_A,"0","bss"):True,(AP_B,"0","bss"):True}
        self.adapter.has_prior_packet_activity.side_effect = lambda owner,ap,session:ap == AP_A
        self.adapter.verified_ap_name.return_value = "DEMO-BP"
        self.adapter.cached_crash_markers.side_effect = lambda *_:()
        self.worker = ControllerWorker("W1",Mock(),clock=lambda:self.now,wall=lambda:self.now,mode="standard")
        self.worker.session = Mock()
        self.session = self.worker.instance_id+":0"
        self.enterContext(patch("awqm.hang_roles.confirmed_md",return_value=(OWNER,self.grant.key)))
        self.optional = OptionalRuntime(self.adapter,lambda:self.policy)
        self.worker.hang_optional = self.optional
        for cmd in self.worker.schedule.polls:
            self.worker.schedule.due[cmd] = float("inf")
        self.detector = PassiveMonitor(self.store,{"W1":OWNER},lambda:self.policy,self.optional)
        self.engine = Engine([self.worker],self.store,site="lab",clock=lambda:self.now,wall=lambda:self.now,
                             hang_detector=self.detector)
        self.addCleanup(self.engine.close)
        self.calls = []
        self.adapter.read_verified.side_effect = self.dispatch

    def dispatch(self, worker, step, target, timeout, *, wire_command):
        self.calls.append((step,target))
        run = f"verified-{len(self.calls)}"
        if step in {"bulk_failure","targeted_failure"}:
            rows = ()
            if step == "bulk_failure" and len(self.calls)>1:
                rows = (FailureRow(AP_B,"0","bss","token","fixture","AP_TIMEOUT"),)
            return FailureTable(OWNER,self.session,self.grant.scope,run,self.now,1,32,len(rows),rows,target=target)
        if step == "client_table":
            return PacketSample(OWNER,self.session,target,"0","bss","epoch",run,self.now,self.now,{},True,True)
        self.assertEqual(step,"crash_info")
        return DetailSample(OWNER,self.session,target,step,run,self.now,self.now,"scope",verified=True,crash="Y")

    def accept(self,reading=None):
        self.engine._accept_frame("W1",self.engine.observation_frame(self.worker,reading))
        self.assertFalse(self.engine.hang_errors)

    def turn(self):
        self.worker.schedule.protection.cpu(15,self.now)
        self.accept(self.worker.tick())

    def record(self,cmd,raw):
        reply = CliReply(raw,ReceiveEvidence(cmd,source="ssh",sequence=self.now,prompt_status="matched"))
        ctx = ParseContext.from_reply(reply)
        rows = PARSERS[cmd](raw,context=ctx)
        return self.worker._record(cmd,"success",rows,diagnostics=ctx.diagnostics.to_dict(),
                                   run_id=f"{cmd}-{self.now}")

    def normal_sources(self,count):
        inv,act,rad,_ = sample()
        for cmd,raw in ((INVENTORY,inv),(ACTIVE,act),(RADIO,rad)):
            self.record(cmd,both_aps(raw))
        rows = [["DEMO-AP","02:00:00:00:00:11",f"02:00:00:00:01:{i:02x}","y","y","demo","A"]
                for i in range(count)]
        raw = table("Association Table",["Name","bssid","mac","auth","assoc","essid","Flags"],rows,
                    f"Num Clients:{count}")
        self.accept(self.record(ASSOC,raw))

    def report_b(self):
        return self.store.hang.operator_action(dict(request_id="report-b",action_type="REPORT",
            ap_key=AP_B,symptom_type="CONNECTION_FAILURE"),actor="fixture")

    def test_report_first_crash_preempts_then_resumes_other_ap_h03(self):
        for count in [10,10,10,10,10,2]:
            self.normal_sources(count)
            if count == 10:
                self.now += 120
        self.turn()
        self.assertEqual(self.calls,[("client_table",AP_A)])
        self.assertIsNone(self.store.hang.ap_summary(AP_B)["active_incident_id"])
        incident = self.report_b()["incident_id"]
        self.assertEqual(self.report_b()["incident_id"],incident)
        self.now += 6
        self.accept()
        self.assertEqual([j.ap for j in self.optional.slots.queue[OWNER]],[AP_B])
        def marker(worker,reading,targets):
            if reading.command != INVENTORY:
                return ()
            self.assertIn(AP_B,targets)
            return (DetailSample(OWNER,self.session,AP_B,"crash_marker",reading.run_id,reading.observed_at,
                                 reading.received_mono,"approved-inventory",verified=True,crash=flag),)
        self.adapter.cached_crash_markers.side_effect = marker
        flag = "N"
        self.accept(self.record(INVENTORY,both_aps(sample()[0])))
        self.now += 60
        flag = "Y"
        reading = self.record(INVENTORY,both_aps(sample()[0]))
        self.accept(reading)
        self.accept(reading)
        events=self.store.hang.detail(incident)["events"]
        self.assertEqual(sum(e["event_type"] == "CRASH_EDGE" for e in events),1)
        self.turn()
        self.now += 61
        self.turn()
        self.assertEqual(self.calls,[("client_table",AP_A),("crash_info",AP_B),("client_table",AP_A)])
        self.worker.session_factory.assert_not_called()

    def test_bulk_watch_is_durably_committed_before_targeted_followup(self):
        self.policy=replace(self.policy,allow_bulk_assoc_failure=True)
        self.normal_sources(10)
        self.turn()
        self.now += 61
        self.turn()
        self.assertEqual(self.store.hang.ap_summary(AP_B)["entry_reason"],"WLC_ASSOC_FAILURE")
        self.assertEqual(len(self.optional.slots.queue[OWNER]),1)
        self.now += 61
        self.turn()
        self.assertEqual(self.calls,[("bulk_failure",None),("bulk_failure",None),("targeted_failure",AP_B)])

    def test_report_without_target_opt_in_never_dispatches(self):
        self.grant=replace(self.grant,target_opt_in=False)
        self.normal_sources(10)
        self.report_b()
        self.now += 6
        self.accept()
        self.turn()
        self.assertFalse(self.calls)
        self.assertFalse(self.optional.slots.queue.get(OWNER))

    def test_permission_denial_preserves_incident_and_missing_evidence(self):
        self.normal_sources(10)
        ident = self.report_b()["incident_id"]
        self.now += 6
        self.accept()
        self.adapter.read_verified.side_effect = PermissionError("synthetic")
        self.turn()
        for _ in range(3):
            self.now += 60
            self.turn()
        detail = self.store.hang.detail(ident)
        stops = [event for event in detail["events"]
                 if event["event_type"] == "INVESTIGATION_PERMISSION_DENIED"]
        self.assertEqual([event["source_cmd"] for event in stops], ["targeted_failure"])
        self.assertEqual(self.adapter.read_verified.call_count, 1)
        self.assertIsNone(detail["first_auto_utc"])
        self.assertIsNone(detail["recovered_utc"])

    def test_disabled_and_expired_queued_reports_have_no_false_recovery_or_extra_query(self):
        self.normal_sources(10)
        ident = self.report_b()["incident_id"]
        self.now += 6
        self.accept()
        self.assertTrue(self.optional.slots.queue[OWNER])
        self.now += 900
        self.turn()
        self.assertFalse(self.calls)
        detail = self.store.hang.detail(ident)
        stops = [event["source_cmd"] for event in detail["events"]
                 if event["event_type"] == "INVESTIGATION_EXPIRED"]
        self.assertEqual(stops, ["targeted_failure"])
        self.now += 601
        self.assertTrue(self.optional.slots.enqueue(ident, OWNER, AP_B, self.session,
            self.grant.binding(), self.now, "JOIN", supported={"targeted_failure"}))
        self.policy = replace(self.policy, enabled=False)
        self.accept()
        self.assertFalse(self.optional.slots.queue.get(OWNER))
        self.assertFalse(self.calls)
        detail = self.store.hang.detail(ident)
        latest = max(detail["events"], key=lambda event: event["revision"])
        self.assertEqual((latest["event_type"], latest["source_cmd"]),
                         ("INVESTIGATION_DISABLED", "targeted_failure"))
        self.assertIsNone(detail["closed_utc"])
        self.assertIsNone(detail["recovered_utc"])

    def test_report_retried_when_current_target_scope_is_temporarily_incomplete(self):
        self.normal_sources(10)
        self.report_b()
        checked = self.adapter.target_permits.side_effect
        self.adapter.target_permits.side_effect = lambda *_:False
        self.now += 6
        self.accept()
        self.assertFalse(self.optional.slots.queue.get(OWNER))
        self.adapter.target_permits.side_effect = checked
        self.now += 6
        self.accept()
        self.turn()
        self.assertEqual(self.calls,[("targeted_failure",AP_B)])
