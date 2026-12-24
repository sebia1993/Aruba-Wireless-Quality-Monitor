"""Real manifest, parser and scheduler with synthetic transport on one existing worker."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
import time
from types import SimpleNamespace
from urllib.parse import urlsplit
import unittest
from unittest.mock import Mock, patch

from awqm import hang_web
from awqm.hang_detection import PassiveMonitor
from awqm.cli_response import CliReply, ReceiveEvidence
from awqm.collector import command
from awqm.hang_observations import AP, cluster_peers
from awqm.hang_optional import EligibilityLost, ExecutedTargetTimeout, OptionalRuntime
from awqm.hang_site_failure import (CHECKS, MANIFEST, SiteFailureAdapter, node_demotion,
                                    node_setting, set_node_opt_in)
from awqm.service_config import HangPolicy
from awqm.storage import Store
from awqm.worker import ControllerWorker, Reading
from test_aos8 import table


OWNER = "192.0.2.1"
KEY = "SHA256:" + "A"*43
SITE_AP = "lab:02:00:00:00:00:10"
BSSID = "02:00:00:00:00:11"
BASE = "show ap debug association-failure"


def profile(now):
    return dict(owner=OWNER,fingerprint=KEY,account="fixture_reader",model="fixture",build="8.0.0.1",
                approved_target_aps=[SITE_AP],scope="synthetic-scope",revision="review-1",approved_utc=now-60,expires_utc=now+3600,
                checks=dict.fromkeys(CHECKS,True),physical_aps_compared=2,bulk_syntax=BASE,targeted_syntax=BASE,
                mac_syntax=False,quoted_names=False,idle_recurrence=False,count_recurrence=False,
                title="Synthetic failures",footer_label="Synthetic rows:",columns=dict(ap_name="AP",bssid="BSS",
                client_mac="Client",reason="Reason",ssid="SSID"),reasons={"Synthetic timeout":"AP_TIMEOUT"})


class SiteFailureTests(unittest.TestCase):
    def test_manifest_opt_in_attested_build_counted_parser_and_restart_demotion(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            (root/"config").mkdir()
            store=Store(root/"data",recover=False)
            self.addCleanup(store.close)
            now=[int(time.time())]
            row=profile(now[0])
            policy=HangPolicy(enabled=True,allow_bulk_assoc_failure=True,allow_targeted_detail=True)
            self.assertFalse(node_setting(root,OWNER)["bulk_supported"])
            with self.assertRaises(ValueError):
                set_node_opt_in(root,OWNER,bulk=True,targeted=False)
            (root/MANIFEST).write_text(json.dumps({"version":2,"nodes":[row]}),encoding="utf-8")
            adapter=SiteFailureAdapter(root,store,"lab",{"W1":OWNER},lambda:policy)
            worker=ControllerWorker("W1",Mock(),clock=lambda:now[0],wall=lambda:now[0],mode="standard")
            worker.session=Mock(spec=["transport","no_paging_status","run_response"])
            worker.session.no_paging_status="completed_no_error"
            ssh=worker.session.transport.client.get_transport.return_value
            ssh.is_authenticated.return_value=True
            ssh.get_username.return_value="fixture_reader"
            worker.outcomes["show version"]=Reading("show version","success",now[0],("fixture","8.0.0.1"))
            option=OptionalRuntime(adapter,lambda:policy)
            worker.hang_optional=option
            monitor=PassiveMonitor(store, {"W1":OWNER}, lambda:policy, optional=option)
            engine=SimpleNamespace(workers={"W1":worker}, paused=False, site="lab", wall=lambda:now[0],
                                   hang_detector=monitor)
            for cmd in worker.schedule.polls:
                worker.schedule.due[cmd]=float("inf")
            aps={SITE_AP:AP(members=frozenset({("1",BSSID)}),name="AP1")}
            fields=list(row["columns"].values())
            samples=[[],[["AP1",BSSID,"02:00:00:00:02:01","Synthetic timeout","demo"]]]
            def dispatch(name,*,target,timeout,idle_timeout):
                self.assertEqual(command(name,target),BASE)
                data=samples.pop(0) if samples else None
                body=table(row["title"],fields,data,row["footer_label"]+str(len(data))) if data is not None else "partial"
                return CliReply(body,ReceiveEvidence(BASE,source="ssh",sequence=now[0],prompt_status="matched",
                        no_paging_status="completed_no_error",received_bytes=len(body),elapsed_ms=7))
            worker.session.run_response.side_effect=dispatch
            with patch("awqm.hang_roles.confirmed_md",return_value=(OWNER,KEY)), \
                    patch("awqm.hang_site_failure.confirmed_md",return_value=(OWNER,KEY)), \
                    patch.object(adapter,"_bss",return_value=aps):
                def tick():
                    now[0]+=61
                    worker.schedule.protection.cpu(10,now[0])
                    return worker.tick()
                self.assertIsNone(tick())
                worker.session.run_response.assert_not_called()
                self.assertTrue(set_node_opt_in(root,OWNER,bulk=True,targeted=False)["bulk_opt_in"])
                worker.outcomes["show version"]=replace(worker.outcomes["show version"],data=("fixture","8.0.0.2"))
                self.assertIsNone(tick())
                worker.session.run_response.assert_not_called()
                worker.outcomes["show version"]=replace(worker.outcomes["show version"],data=("fixture","8.0.0.1"))
                self.assertEqual(tick().data,[])
                receipt=tick()
                self.assertTrue(option.still_allowed(worker,receipt.hang_scope))
                event=receipt.data[0]
                self.assertEqual(event["ap_key"],SITE_AP)
                monitor.accept(engine, "W1", receipt)
                incident = store.hang.list_incidents()[0]
                self.assertEqual(incident["entry_reason"],"WLC_ASSOC_FAILURE")
                view=SimpleNamespace(store=store, lock=Lock(), rows=[], ap_index={})
                path=urlsplit("/api/hang/detail?id="+incident["incident_id"])
                for at, expected, why in ((now[0], "OBSERVED", "AP_TIMEOUT"),
                                          (now[0]+661, "UNKNOWN", "EVIDENCE_EXPIRED")):
                    with patch("awqm.hang_web.time.time",return_value=at):
                        status,detail=hang_web.read(path,view,lambda kind:None)
                    self.assertEqual(status,200)
                    self.assertEqual((detail["new_join_quality"],detail["new_join_reason"]),(expected,why))
                    self.assertEqual(detail["packet_stall_quality"],"UNKNOWN")
                    self.assertNotIn("02:00:00:00:02:01",json.dumps(detail))
                self.assertEqual(tick().data,[])
                new=SiteFailureAdapter(root,store,"lab",{"W1":OWNER},lambda:policy)
                self.assertTrue(new.is_demoted(OWNER,new.approval(OWNER).revision))
                self.assertFalse(option.still_allowed(worker,receipt.hang_scope))
                status=node_demotion(root,OWNER)
                self.assertTrue(status["demoted"])
                self.assertEqual(status["reason"],"SCOPE_OR_COST_UNVERIFIED")
                self.assertIsInstance(status["at_utc"],int)
                self.assertIsNone(tick())
                self.assertEqual(worker.session.run_response.call_count,3)
                # On the same demoted MD, a separately opted-in targeted scope
                # may strengthen an existing incident. Its first table baselines.
                self.assertTrue(set_node_opt_in(root,OWNER,bulk=False,targeted=True)["targeted_opt_in"])
                def target_read(name, *, target, timeout, idle_timeout):
                    self.assertEqual(command(name,target),BASE+" ap-name AP1")
                    data=table(row["title"],fields,[],row["footer_label"]+"0")
                    return CliReply(data,ReceiveEvidence(BASE,source="ssh",sequence=now[0],prompt_status="matched",
                                    no_paging_status="completed_no_error",received_bytes=len(data),elapsed_ms=4))
                worker.session.run_response.side_effect=target_read
                incident=store.hang.list_incidents()[0]["incident_id"]
                option.observe_candidate(event,incident,now[0],worker=worker,proof=(OWNER,KEY))
                worker.schedule.protection.cpu(None,now[0]+1)
                self.assertEqual(option.wait_reasons(worker,(OWNER,KEY)),{SITE_AP:"CPU_UNKNOWN"})
                receipt=tick()
                self.assertEqual(receipt.data,[])
                self.assertTrue(option.still_allowed(worker,receipt.hang_scope))
                self.assertEqual(worker.session.run_response.call_count,4)
                self.assertIsNone(tick())
                def revoke_and_read(*args, **kwargs):
                    set_node_opt_in(root,OWNER,bulk=False,targeted=False)
                    set_node_opt_in(root,OWNER,bulk=False,targeted=True)
                    return target_read(*args,**kwargs)
                worker.session.run_response.side_effect=revoke_and_read
                with self.assertRaises(EligibilityLost):
                    adapter.read_verified(worker,"targeted_failure",SITE_AP,5,wire_command=BASE+" ap-name AP1")
                self.assertFalse(option.still_allowed(worker,receipt.hang_scope))
            row["revision"]="new-review"
            (root/MANIFEST).write_text(json.dumps({"version":2,"nodes":[row]}),encoding="utf-8")
            self.assertFalse(node_setting(root,OWNER)["targeted_opt_in"])
            self.assertFalse(node_setting(root,OWNER)["bulk_opt_in"])
            with self.assertRaises(ValueError):
                command(BASE,None)

    def test_only_dispatched_target_receive_deadline_has_a_run(self):
        from test_cli_response import InteractiveChannel
        from test_scheduler import Clock, Transport
        from awqm.ssh_shell import ShellSession
        from types import SimpleNamespace as NS
        policy=HangPolicy(enabled=True,allow_targeted_detail=True)
        with TemporaryDirectory() as folder:
            root=Path(folder)
            (root/"config").mkdir()
            now=int(time.time())
            (root/MANIFEST).write_text(json.dumps({"version":2,"nodes":[profile(now)]}),encoding="utf-8")
            set_node_opt_in(root,OWNER,bulk=False,targeted=True)
            adapter=SiteFailureAdapter(root,SimpleNamespace(hang=SimpleNamespace(ap_summary=lambda ap:dict(
                active_incident_id="fixture",session_gen="fixture:3",owner_wlc_ip=OWNER))),"lab",{"W1":OWNER},lambda:policy)
            wire=BASE+" ap-name AP1"
            with patch("awqm.hang_site_failure.confirmed_md",return_value=(OWNER,KEY)), \
                    patch.object(adapter,"verified_build",return_value="8.0.0.1"), \
                    patch.object(adapter,"open_targets",return_value={SITE_AP}), \
                    patch.object(adapter,"_bss",return_value={SITE_AP:AP(members=frozenset({("1",BSSID)}),name="AP1")}):
                for result in ("deadline","disconnect","closed_before_dispatch","send_failed"):
                    with self.subTest(result=result):
                        ch=InteractiveChannel([b"(LAB) [mynode] # "],{
                            "no paging\n":[b"no paging\r\n(LAB) [mynode] # "],
                            wire+"\n":[b""] if result=="disconnect" else []})
                        clock=Clock()
                        shell=ShellSession(Transport(ch),clock.now,clock.sleep)
                        shell.open()
                        if result=="closed_before_dispatch":
                            shell.close()
                        elif result=="send_failed":
                            ch.sendall=Mock(side_effect=OSError("send failed"))
                        worker=NS(controller="W1",instance_id="fixture",generation=3,session=shell,wall=lambda:now)
                        with self.assertRaises(OSError) as raised:
                            adapter.read_verified(worker,"targeted_failure",SITE_AP,2,wire_command=wire)
                        if result=="deadline":
                            self.assertIsInstance(raised.exception,ExecutedTargetTimeout)
                            self.assertEqual((raised.exception.target,raised.exception.session,raised.exception.run_id),
                                             (SITE_AP,"fixture:3","fixture:3:1"))
                        else:
                            self.assertNotIsInstance(raised.exception,ExecutedTargetTimeout)
                        shell.close()

    def test_cluster_aliases_reconcile_only_fresh_complete_registered_scope(self):
        from awqm.cluster import MEMBERSHIP
        from types import SimpleNamespace as NS
        targets={"W1":OWNER,"W2":"192.0.2.2","OTHER":"192.0.2.3"}
        rows=[{"type":"self","address":"198.51.100.1","state":"CONNECTED"},
              {"type":"peer","address":"198.51.100.2","state":"CONNECTED"}]
        reading=Reading(MEMBERSHIP,"success",100,rows,generation=1)
        source={"connected":True,"readings":{MEMBERSHIP:reading}}
        e=NS(cluster_frames={"W1":source},workers={"W1":NS(generation=1)},
             hang_detector=NS(cluster_aliases={"W1":"198.51.100.1","W2":"198.51.100.2"}))
        self.assertEqual(cluster_peers(e,"W1",targets,100),("192.0.2.2",))
        self.assertIsNone(cluster_peers(e,"W1",targets,10000))
        source["readings"][MEMBERSHIP]=replace(reading,data=rows+[{"type":"peer","address":"198.51.100.6",
                                                                   "state":"CONNECTED"}])
        self.assertIsNone(cluster_peers(e,"W1",targets,100))


class TargetPhysicalApprovalTests(unittest.TestCase):
    def test_legacy_manifest_preserves_bulk_but_never_targeted(self):
        with TemporaryDirectory() as folder:
            root=Path(folder); (root/"config").mkdir()
            now=int(time.time()); row=profile(now); del row["approved_target_aps"]
            (root/MANIFEST).write_text(json.dumps({"version":1,"nodes":[row]}))
            self.assertTrue(node_setting(root,OWNER)["bulk_supported"])
            self.assertFalse(node_setting(root,OWNER)["targeted_supported"])
            self.assertTrue(node_setting(root,OWNER)["targeted_scope_required"])
            with self.assertRaises(ValueError):
                set_node_opt_in(root,OWNER,bulk=False,targeted=True)
            self.assertTrue(set_node_opt_in(root,OWNER,bulk=True,targeted=False)["bulk_opt_in"])

    def test_only_exact_ap_and_compiled_command_can_dispatch(self):
        with TemporaryDirectory() as folder:
            root=Path(folder); (root/"config").mkdir()
            now=int(time.time()); row=profile(now)
            (root/MANIFEST).write_text(json.dumps({"version":2,"nodes":[row]}))
            set_node_opt_in(root,OWNER,bulk=False,targeted=True)
            other="lab:02:00:00:00:00:20"
            policy=HangPolicy(enabled=True,allow_targeted_detail=True)
            incident={"active_incident_id":"pending","session_gen":"fixture:3","owner_wlc_ip":OWNER}
            store=SimpleNamespace(hang=SimpleNamespace(ap_summary=lambda ap:incident,open_states=lambda:[
                dict(ap_key=ap,owner_wlc_ip=OWNER) for ap in (SITE_AP,other)]))
            adapter=SiteFailureAdapter(root,store,"lab",{"W1":OWNER},lambda:policy)
            worker=SimpleNamespace(controller="W1",instance_id="fixture",generation=3,session=Mock(),wall=lambda:now)
            data=table(row["title"],list(row["columns"].values()),[],row["footer_label"]+"0")
            worker.session.run_response.return_value=CliReply(data,ReceiveEvidence(BASE,source="ssh",sequence=1,
               prompt_status="matched",no_paging_status="completed_no_error",received_bytes=len(data),elapsed_ms=4))
            aps={SITE_AP:AP(members=frozenset({("1",BSSID)}),name="AP1"),
                 other:AP(members=frozenset({("1","02:00:00:00:00:21")}),name="AP2")}
            with patch("awqm.hang_site_failure.confirmed_md",return_value=(OWNER,KEY)), \
                 patch.object(adapter,"verified_build",return_value=row["build"]),patch.object(adapter,"_bss",return_value=aps):
                self.assertTrue(adapter.target_permits(worker,"pending",SITE_AP,"targeted_failure","fixture:3"))
                self.assertFalse(adapter.target_permits(worker,"pending",other,"targeted_failure","fixture:3"))
                runtime=OptionalRuntime(adapter,lambda:policy)
                self.assertEqual(runtime.passive_hold_reason(worker,(OWNER,KEY),other),"TARGET_AP_APPROVAL_REQUIRED")
                self.assertIsNone(runtime.passive_hold_reason(worker,(OWNER,KEY),SITE_AP))
                for target,wire in ((other,BASE+" ap-name AP2"),(SITE_AP,BASE+" ap-name AP2")):
                    with self.assertRaises(EligibilityLost):
                        adapter.read_verified(worker,"targeted_failure",target,5,wire_command=wire)
                worker.session.run_response.assert_not_called()
                aps[other]=replace(aps[other],name="AP1")
                with self.assertRaises(EligibilityLost):
                    adapter.read_verified(worker,"targeted_failure",SITE_AP,5,wire_command=BASE+" ap-name AP1")
                worker.session.run_response.assert_not_called()
                aps[other]=replace(aps[other],name="AP2")
                self.assertEqual(adapter.read_verified(worker,"targeted_failure",SITE_AP,5,
                    wire_command=BASE+" ap-name AP1").status,"complete")
                worker.session.run_response.assert_called_once()
                row["approved_target_aps"]=[other]
                (root/MANIFEST).write_text(json.dumps({"version":2,"nodes":[row]}))
                self.assertFalse(node_setting(root,OWNER)["targeted_opt_in"])
                with self.assertRaises(EligibilityLost):
                    adapter.read_verified(worker,"targeted_failure",SITE_AP,5,wire_command=BASE+" ap-name AP1")
                self.assertEqual(worker.session.run_response.call_count,1)

    def test_queued_target_down_is_cancelled_without_cancelling_other_ap(self):
        from awqm.ap_stability_store import digest
        with TemporaryDirectory() as folder:
            root=Path(folder); (root/"config").mkdir()
            now=int(time.time()); row=profile(now)
            other="lab:02:00:00:00:00:20";row["approved_target_aps"].append(other)
            (root/MANIFEST).write_text(json.dumps({"version":2,"nodes":[row]}))
            set_node_opt_in(root,OWNER,bulk=False,targeted=True)
            policy=HangPolicy(enabled=True,allow_targeted_detail=True)
            with Store(root/"data",recover=False) as store:
                worker=ControllerWorker("W1",Mock(),clock=lambda:now,wall=lambda:now,mode="standard")
                worker.session=Mock()
                for cmd in worker.schedule.polls: worker.schedule.due[cmd]=float("inf")
                worker.schedule.protection.cpu(10,now)
                session=f"{worker.instance_id}:{worker.generation}"
                approval=SiteFailureAdapter(root,store,"lab",{"W1":OWNER},lambda:policy)
                runtime=OptionalRuntime(approval,lambda:policy)
                aps={SITE_AP:AP(members=frozenset({("1",BSSID)}),name="AP1"),
                     other:AP(members=frozenset({("1","02:00:00:00:00:21")}),name="AP2")}
                def incident(ap):
                    return {"active_incident_id":"incident-"+ap,"session_gen":session,"owner_wlc_ip":OWNER}
                store.stability.configure(dict(enabled=True,scopes=[dict(site="lab",scope="east",
                    controllers=["W1"],skew=30,uptime_verified=False)]),
                    version=0,actor="fixture",now=now-500,reason="synthetic")
                with patch("awqm.hang_roles.confirmed_md_strict",return_value=(OWNER,KEY)), \
                     patch("awqm.hang_site_failure.confirmed_md",return_value=(OWNER,KEY)), \
                     patch.object(approval,"verified_build",return_value=row["build"]), \
                     patch.object(approval,"_bss",return_value=aps), \
                     patch.object(store.hang,"ap_summary",side_effect=incident), \
                     patch.object(store.hang,"open_states",return_value=[dict(ap_key=ap,owner_wlc_ip=OWNER) for ap in aps]):
                    for ap in aps:
                        candidate=dict(ap_key=ap,owner_wlc_ip=OWNER,session_gen=session,stage="WATCH",
                                       entry_reason="H02_RADIO_BSSID_MISSING")
                        self.assertTrue(runtime.observe_candidate(candidate,"incident-"+ap,now,
                            worker=worker,proof=(OWNER,KEY)))
                    with store.stability.write() as tx:
                        tx.put("watermarks",SITE_AP,dict(uid=SITE_AP,site="lab",scope="east",controller="W1",
                           at=now-20,deadline=now+30,state="DOWN",trusted=True,service="service",generation=session,
                           epoch=digest([OWNER,KEY]),kind="STATE_DOWN",segment="segment",incident="d"*32,
                           first_down=now-20,last_down=now-20))
                        tx.add("events","confirmed-down",dict(uid=SITE_AP,at=now-20,kind="STATE_DOWN",weight=1,
                            controller="W1",incident="d"*32,segment="segment"))
                    self.assertFalse(approval.target_permits(worker,"incident-"+SITE_AP,SITE_AP,
                        "targeted_failure",session))
                    scope=(approval.approval(OWNER).binding(),"targeted_failure",SITE_AP)
                    self.assertFalse(runtime.still_allowed(worker,scope))
                    self.assertEqual(runtime.passive_hold_reason(worker,(OWNER,KEY),SITE_AP),"TARGET_CONNECTION_HOLD")
                    self.assertIsNone(runtime.idle_turn(worker))
                    worker.session.run_response.assert_not_called()
                    self.assertTrue(approval.target_permits(worker,"incident-"+other,other,"targeted_failure",session))
                    # The unrelated AP remains queued, and only its exact command is sent.
                    data=table(row["title"],list(row["columns"].values()),[],row["footer_label"]+"0")
                    worker.session.run_response.return_value=CliReply(data,ReceiveEvidence(BASE,source="ssh",
                       sequence=1,prompt_status="matched",no_paging_status="completed_no_error",received_bytes=len(data),elapsed_ms=4))
                    result=runtime.idle_turn(worker)
                    self.assertIsNotNone(result)
                    worker.session.run_response.assert_called_once()
                    self.assertEqual(command(BASE,worker.session.run_response.call_args.kwargs["target"]),BASE+" ap-name AP2")

    def test_version_two_invalid_scope_is_rejected_without_disclosing_list(self):
        with TemporaryDirectory() as folder:
            root=Path(folder); (root/"config").mkdir()
            now=int(time.time())
            for bad in ([],[SITE_AP,SITE_AP],["lab:02:00:00:00:00:GG"],["lab:01:00:00:00:00:10"],["lab:*"]):
                row=profile(now);row["approved_target_aps"]=bad
                (root/MANIFEST).write_text(json.dumps({"version":2,"nodes":[row]}))
                with self.assertRaisesRegex(ValueError,"HANG_SITE_TARGET_SCOPE_INVALID"):
                    node_setting(root,OWNER)
            (root/MANIFEST).write_text(json.dumps({"version":2,"nodes":[profile(now)]}))
            state=node_setting(root,OWNER)
            self.assertTrue(state["targeted_supported"])
            self.assertNotIn(SITE_AP,json.dumps(state))
