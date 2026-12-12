"""Real manifest, parser and scheduler with synthetic transport on one existing worker."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

from awqm.cli_response import CliReply, ReceiveEvidence
from awqm.collector import command
from awqm.hang_observations import AP, cluster_peers
from awqm.hang_optional import OptionalRuntime
from awqm.hang_site_failure import CHECKS, MANIFEST, SiteFailureAdapter, node_setting, set_node_opt_in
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
            policy=HangPolicy(enabled=True,allow_bulk_assoc_failure=True)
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
                event=tick().data[0]
                self.assertEqual(event["ap_key"],SITE_AP)
                store.hang.record_observation(event)
                self.assertEqual(store.hang.list_incidents()[0]["entry_reason"],"WLC_ASSOC_FAILURE")
                self.assertEqual(tick().data,[])
                new=SiteFailureAdapter(root,store,"lab",{"W1":OWNER},lambda:policy)
                self.assertTrue(new.is_demoted(OWNER,new.approval(OWNER).revision))
                self.assertIsNone(tick())
                self.assertEqual(worker.session.run_response.call_count,3)
            self.assertTrue(set_node_opt_in(root,OWNER,bulk=False,targeted=True)["targeted_opt_in"])
            row["revision"]="new-review"
            (root/MANIFEST).write_text(json.dumps({"version":1,"nodes":[row]}),encoding="utf-8")
            self.assertFalse(node_setting(root,OWNER)["targeted_opt_in"])
            self.assertFalse(node_setting(root,OWNER)["bulk_opt_in"])
            with self.assertRaises(ValueError):
                command(BASE,None)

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
