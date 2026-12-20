from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from awqm.cli_response import CliReply,ParseContext,ReceiveEvidence
from awqm.hang_detection import PassiveRules
from awqm.hang_observations import ACTIVE,INVENTORY,RADIO,source_frame
from awqm.hang_optional import FailureEvidence,FailureTable
from awqm.storage import Store
from awqm.worker import ControllerWorker,PARSERS
from test_aos8 import sample, table
from test_hang_optional import AP,GREEN,OTHER,OWNER,POLICY,row


class SharedScopes(unittest.TestCase):
    def test_night_departure_stays_visible_without_inflating_suspected_hangs(self):
        from awqm.hang_observations import AP as PhysicalAP,ASSOC,Frame
        with TemporaryDirectory() as folder,Store(Path(folder),recover=False) as store:
            rules=PassiveRules()
            midnight=1797001200
            for i,(left,right) in enumerate([(10,0)]*5+[(0,10)]*4):
                aps={ap:PhysicalAP((("0","5GHz",44),),clients=n) for ap,n in ((AP,left),(OTHER,right))}
                frame=Frame(OWNER,"g",ASSOC,str(i),midnight-360+i*120,i*120,120,aps,True,())
                store.hang.record_observations(rules.evaluate(frame,POLICY))
            self.assertEqual(store.hang.ap_summary(AP)["stage"],"SUSTAINED")
            self.assertEqual(store.hang.summary()[0]["suspected"],0)
            self.assertIsNone(store.hang.page_status([AP])[AP]["badge"])
            item=dict(ap_key=AP,owner_wlc_ip=OWNER,session_gen="g",run_id="packet",
                      observed_utc=frame.utc+1,observation_quality="OBSERVED",radio_id="0",
                      source_cmd="verified-client-table",entry_reason="H03_CLIENT_ANOMALY",stage="SUSPECTED",
                      evidence={"reason":"RECENT_ACTIVE_BIDIRECTIONAL_STALL","independent_radio_error":True,
                                "distinct_clients":3,"consecutive_intervals":3})
            store.hang.record_observation(item)
            self.assertEqual(store.hang.summary()[0]["suspected"],1)
            self.assertIn(store.hang.page_status([AP])[AP]["badge"], {"SUSPECTED", "SUSTAINED"})
            next_frame=replace(frame,run="later",utc=frame.utc+120,mono=frame.mono+120)
            store.hang.record_observations(rules.evaluate(next_frame,POLICY))
            self.assertEqual(store.hang.ap_summary(AP)["stage"],"SUSTAINED")
            self.assertEqual(store.hang.summary()[0]["suspected"],1)
            self.assertIn(store.hang.page_status([AP])[AP]["badge"], {"SUSPECTED", "SUSTAINED"})

    def test_common_event_is_stable_after_anchor_replacement_and_separate_from_physical_reports(self):
        with TemporaryDirectory() as folder,Store(Path(folder),recover=False) as store:
            decoder=FailureEvidence(lambda *_:False,lambda *_:self.fail("unexpected demotion"))
            third="test:02:00:00:00:00:33"
            def batch(at,aps,reason="AAA",ssid="wireless"):
                rows=tuple(replace(row(ap,client=f"{at}-{i}",reason=reason),ssid=ssid) for i,ap in enumerate(aps))
                table=FailureTable(OWNER,"g",GREEN.scope,str(at),1000+at,1,64,len(rows),rows)
                events=decoder.ingest(GREEN,POLICY,(OWNER,GREEN.key),GREEN.build,table,
                                      {(r.ap,r.radio,r.bssid):True for r in rows},set())
                return store.hang.record_observations(events)
            self.assertEqual(batch(0,()),[])
            original,=batch(60,(AP,OTHER))
            self.assertEqual(batch(120,(OTHER,AP)),[original])
            self.assertEqual(batch(180,(OTHER,third)),[original])
            self.assertIsNone(store.hang.ap_summary(AP))
            self.assertIsNone(store.hang.ap_summary(third))
            report=store.hang.operator_action(dict(request_id="report",action_type="REPORT",ap_key=AP,
                symptom_type="CONNECTION_FAILURE"),actor="fixture")
            self.assertNotEqual(report["incident_id"],original)
            self.assertEqual(store.hang.detail(original)["current_revision"],3)
            self.assertEqual(len(set([original,report["incident_id"],
                *batch(240,(AP,third),reason="DNS"),*batch(300,(AP,third),ssid="second")])),4)
            self.assertEqual(store.hang.ap_summary(AP)["active_incident_id"],report["incident_id"])
            self.assertFalse(any(r["ap_key"].startswith("service-group:") for r in store.hang.open_states()))

    def test_complete_nonservice_radio_reclassification_clears_old_signal(self):
        for mode in ("AM", "Monitor", "Spectrum"):
            with self.subTest(mode=mode):
                now=[100]
                worker=ControllerWorker("fixture",Mock(),clock=lambda:now[0],wall=lambda:now[0],mode="standard")
                rules=PassiveRules()
                inv,active,radio,_=sample()
                def submit(raw):
                    result=None
                    for command, body in ((INVENTORY,inv),(ACTIVE,active),(RADIO,raw)):
                        ctx=ParseContext.from_reply(CliReply(body,ReceiveEvidence(command,source="ssh",
                            sequence=now[0],prompt_status="matched")))
                        result=worker._record(command,"success",PARSERS[command](body,context=ctx),
                                             diagnostics=ctx.diagnostics.to_dict(),run_id=str(now[0]))
                    parsed=source_frame("test",OWNER,worker,result,POLICY,now[0],())
                    self.assertTrue(parsed.complete)
                    rows=rules.evaluate(parsed,POLICY)
                    now[0]+=60
                    return rows
                submit(radio); submit(radio)
                one="\n".join(radio.splitlines()[:-2]+["Total Radios:1"])
                self.assertEqual(submit(one)[0]["entry_reason"],"H02_RADIO_BSSID_MISSING")
                excluded=table("APs Radios information",
                    ["Name","Group","AP Type","IP Address","Band","Mode","EIRP/MaxEIRP","NF/U/I","TD","TM","TC"],
                    [["DEMO-AP","demo","535","192.0.2.10",band,mode+":"+channel,"18/24","-94/ 91/ 5",
                      "1/2/3/4/5/6","0/0/0/0/0/0","0/0/0/0/0/0"]
                     for band,channel in (("5","44+"),("2.4","6"))], "Total Radios:2")
                suppressed,=submit(excluded)
                self.assertEqual(suppressed["observation_quality"],"SUPPRESSED")
                self.assertEqual(suppressed["snapshot"]["reason"],"EXCLUDED_POLICY")
                self.assertEqual(suppressed["snapshot"]["passive_signals"],[])
                self.assertFalse(any("entry_reason" in item for item in submit(one)))
                worker.session_factory.assert_not_called()

    def test_am_does_not_mask_a_different_physical_radio(self):
        now=[100]
        w=ControllerWorker("fixture",Mock(),clock=lambda:now[0],wall=lambda:now[0],mode="standard")
        rules=PassiveRules()
        def receipt(cmd,raw):
            ctx=ParseContext.from_reply(CliReply(raw,ReceiveEvidence(cmd,source="ssh",sequence=now[0],
                                                                      prompt_status="matched")))
            data=PARSERS[cmd](raw,context=ctx)
            return w._record(cmd,"success",data,diagnostics=ctx.diagnostics.to_dict(),run_id=str(now[0]))
        def read(radio):
            inv,active,_,_=sample()
            for name,raw in ((INVENTORY,inv),(ACTIVE,active),(RADIO,radio)):
                r=receipt(name,raw)
            frame=source_frame("test",OWNER,w,r,POLICY,now[0],())
            return frame,rules.evaluate(frame,POLICY)
        radio=sample()[2]
        read(radio)
        now[0]+=60
        read(radio)
        now[0]+=60
        mixed=radio.replace("AP:44+","AM:44+")
        frame,events=read(mixed)
        self.assertEqual(next(iter(frame.aps.values())).members,frozenset({("1","")}))
        self.assertFalse(any(x.get("entry_reason") for x in events))
        now[0]+=60
        lines=mixed.splitlines()
        # One positively excluded 5-GHz radio. The expected 2.4-GHz service radio is now missing.
        frame,events=read("\n".join(lines[:-2]+["Total Radios:1"]))
        self.assertEqual([(x.get("entry_reason"),x["radio_id"]) for x in events],[("H02_RADIO_BSSID_MISSING","1")])
