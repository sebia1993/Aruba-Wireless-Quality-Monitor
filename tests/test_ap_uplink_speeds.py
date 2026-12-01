import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from awqm.ap_detail_target import binding_from_physical_id
from awqm.cause_candidates import (
    AttestedCauseInputProvider, CAUSE_INPUT_CONTRACT, CAUSE_INPUT_DOMAIN_CHECKS,
    ServiceCauseInputAdapter, load_cause_input_approvals,
)
from test_incidents import observation, snap


class UplinkSpeedTests(unittest.TestCase):
    def setUp(self):
        self.cfg=SimpleNamespace(root=Path(self.enterContext(TemporaryDirectory())),site="demo")
        self.path=self.cfg.root/"config"/"cause-input-validation.json"
        self.path.parent.mkdir()
        radio=observation(1360)
        self.radio=replace(radio,ap_id=radio.radio_id.rsplit(":",1)[0])
        self.binding=binding_from_physical_id(self.radio.ap_id)
        self.target=(self.radio.ap_name,self.binding)
        self.radios={"w1":SimpleNamespace(tag="tag",approved_at=800,valid_until=3000)}
        self.entry={"ap_name":self.radio.ap_name,"wired_mac":self.radio.ap_id.split(":",1)[1],"ports":[0,1]}

    def load(self,entry):
        domain={"checks":dict.fromkeys(CAUSE_INPUT_DOMAIN_CHECKS["ap02"],True),"uplink_ports":[entry]}
        item={"controller":"w1","radio_tag":"tag","reviewed_by":"fixture","approved_at":900,
              "valid_until":2000,"domains":{"ap02":domain}}
        self.path.write_text(json.dumps({"version":1,"enabled":True,"site":"demo",
            "contract":CAUSE_INPUT_CONTRACT,"controllers":[item]}),encoding="utf-8")
        return load_cause_input_approvals(self.cfg,self.radios,now=1360)

    def resolve(self,provider,previous,current):
        quality={"status":"PERSISTENT","incident_id":"demo","incident_first_at":1240}
        obs={"ap_name":self.radio.ap_name,"ap_binding":self.binding,
             "approved_until":2000,"radio_tag":"tag","connection":"session",
             "previous_received_at":1240,"received_at":1360,"previous_ports":previous,"ports":current}
        frame={"controller":"w1","connection":"session","radio_tag":"tag","d07":{self.target:obs}}
        return provider.resolve(self.radio,quality,snapshot=snap(1360),detail_frame=frame,now=1360)["ap02"]

    def test_port_specific_targets_and_one_way_scope_reduction(self):
        entry={**self.entry,"expected_speed_mbps":1000,
               "port_speed_targets":[{"port":0,"expected_speed_mbps":2500}]}
        approvals=self.load(entry)
        original=approvals["w1"].expected_uplink_speeds
        self.assertEqual(original,{(*self.target,0):2500,(*self.target,1):1000})
        provider=AttestedCauseInputProvider(approvals,manifest_cfg=self.cfg,radio_approvals=self.radios)
        self.load({**self.entry,"expected_speed_mbps":1000})
        provider.check_manifest_revocation(1361)
        narrowed=provider.approvals["w1"]
        self.assertEqual(narrowed.expected_uplink_speeds,{(*self.target,1):1000})
        self.load(entry)
        provider.check_manifest_revocation(1362)
        self.assertEqual(provider.approvals["w1"].expected_uplink_speeds,narrowed.expected_uplink_speeds)
        self.load({**self.entry,"ports":[0]})
        provider.check_manifest_revocation(1363)
        self.assertEqual(provider.approvals["w1"].expected_uplink_speeds,{})
        self.assertEqual(provider.approvals["w1"].uplink_ports[self.target],{0})

    def test_invalid_port_targets_cannot_be_loaded(self):
        for targets in ([],{},[{"port":3,"expected_speed_mbps":1000}],
                        [{"port":1,"expected_speed_mbps":True}],[{"port":False,"expected_speed_mbps":1000}],
                        [{"port":0,"expected_speed_mbps":0}],[{"port":0,"expected_speed_mbps":100001}],
                        [{"port":1,"expected_speed_mbps":1000}]*2,[{"port":1,"speed":1000}]):
            with self.subTest(targets=targets),self.assertRaises(ValueError):
                self.load({**self.entry,"port_speed_targets":targets})

    def test_each_port_uses_its_approved_target_and_not_the_model_maximum(self):
        entry={**self.entry,"expected_speed_mbps":1000,
               "port_speed_targets":[{"port":0,"expected_speed_mbps":2500}]}
        provider=AttestedCauseInputProvider(self.load(entry),collector_adapter=ServiceCauseInputAdapter())
        def rows(first,second):
            return [dict(port=i,speed_mbps=speed,admin="enabled",oper="up",duplex="full")
                    for i,speed in enumerate((first,second))]
        for speeds,degraded in (((2500,1000),False),((1000,1000),True),((5000,100),True)):
            pair=rows(*speeds)
            self.assertEqual(self.resolve(provider,pair,pair)["speed_degraded"],degraded)
        unrated=AttestedCauseInputProvider(self.load(self.entry),collector_adapter=ServiceCauseInputAdapter())
        baseline=rows(100,1000)
        self.assertFalse(self.resolve(unrated,baseline,baseline)["speed_degraded"])

    def test_resolver_uses_only_comparable_live_links_and_approved_ports(self):
        approvals=self.load({**self.entry,"expected_speed_mbps":1000})
        provider=AttestedCauseInputProvider(approvals,collector_adapter=ServiceCauseInputAdapter())
        def row(speed,admin="enabled",oper="up",duplex="full",port=1):
            return dict(port=port,speed_mbps=speed,admin=admin,oper=oper,duplex=duplex)
        for previous,current,expected in (
                ([row(2500)],row(1000),(True,False,False)),
                ([row(1000)],row(1000),(False,False,False)),
                ([row(100)],row(100,duplex="half"),(True,True,False)),
                ([],row(1000),(False,False,False)),
                ([row(2500)],row(100,admin="disabled",duplex="half"),(False,False,False)),
                ([row(2500,oper="down")],row(1000),(False,False,False)),
                ([row(2500)],row(100,oper="down",duplex="half"),(False,False,True)),
                ([row(2500)],row(None,duplex=None),(False,False,False)),
                ([row(2500,port=2)],row(100,duplex="half",port=2),(False,False,False))):
            with self.subTest(previous=previous,current=current):
                data=self.resolve(provider,previous,[current])
                self.assertEqual((data["speed_degraded"],data["duplex_mismatch_or_half"],data["oper_down"]),expected)
        from awqm.cause_candidates import evaluate_ap02
        previous=row(1000)
        current=dict(previous,counter_boundary_hint="reported_decrease")
        data=self.resolve(provider,[previous],[current])
        risk={"radio_id":self.radio.radio_id,"status":"PERSISTENT","observed_at":1360}
        self.assertEqual(evaluate_ap02(data,risk)["basis"],["ap_port_counter_decrease"])
