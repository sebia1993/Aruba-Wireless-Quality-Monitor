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
                scope="synthetic-scope",revision="review-1",approved_utc=now-60,expires_utc=now+3600,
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
            (root/MANIFEST).write_text(json.dumps({"version":1,"nodes":[row]}),encoding="utf-8")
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
            (root/MANIFEST).write_text(json.dumps({"version":1,"nodes":[row]}),encoding="utf-8")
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
            (root/MANIFEST).write_text(json.dumps({"version":1,"nodes":[profile(now)]}),encoding="utf-8")
            set_node_opt_in(root,OWNER,bulk=False,targeted=True)
            adapter=SiteFailureAdapter(root,None,"fixture",{"W1":OWNER},lambda:policy)
            wire=BASE+" ap-name AP1"
            with patch("awqm.hang_site_failure.confirmed_md",return_value=(OWNER,KEY)), \
                    patch.object(adapter,"verified_build",return_value="8.0.0.1"), \
                    patch.object(adapter,"open_targets",return_value={SITE_AP}), \
                    patch.object(adapter,"_bss",return_value={SITE_AP:object()}):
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
