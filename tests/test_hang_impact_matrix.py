"""H3/T06: classify comparable evidence, not traffic totals or missing rows."""
from dataclasses import replace
import unittest

from awqm import hang_impact_matrix as matrix


class ImpactMatrixTest(unittest.TestCase):
    def cell(self, radio, band, ssid, state, *clients, context="round-a"):
        return matrix.ImpactCell(radio, band, ssid, state, frozenset(clients), context)

    def test_radio_scope_requires_full_normal_comparison_and_unique_clients(self):
        a=self.cell("radio-1","5GHz","Office","suspected","fixture-a","fixture-b")
        b=self.cell("radio-1","5GHz","Guest","suspected","fixture-b","fixture-c")
        normal=self.cell("radio-2","2.4GHz","Office","normal")
        unknown=self.cell("radio-2","2.4GHz","Guest","unmeasured")
        blocked=matrix.summarize_impact((a,b,normal,unknown),context="round-a")
        self.assertEqual(blocked,{"pattern":"insufficient","affected_clients":None,
                                  "suspected_cells":2,"normal_cells":1,"unknown_cells":1})
        result=matrix.summarize_impact((a,b,normal,replace(unknown,state="normal")),context="round-a")
        self.assertEqual(result, {"pattern":"radio_multiple_ssids","affected_clients":3,
                                  "suspected_cells":2,"normal_cells":2,"unknown_cells":0})
        self.assertNotIn("fixture-a",str(result))
        self.assertIsNone(matrix.summarize_impact((a,b,unknown),context="round-a")["affected_clients"])

    def test_ssid_across_bands_with_comparison_and_conflicting_duplicates(self):
        a=self.cell("r1","5GHz","Office","suspected","fixture-a")
        b=self.cell("r2","2.4GHz","Office","suspected","fixture-b")
        control=self.cell("r1","5GHz","Guest","normal")
        second=self.cell("r2","2.4GHz","Guest","normal")
        self.assertEqual(matrix.summarize_impact((a,b,control,second),context="round-a")["pattern"],
                         "ssid_multiple_bands")
        self.assertEqual(matrix.summarize_impact((a,replace(a,state="normal",clients=frozenset()),
            b,control,second),context="round-a")["pattern"],"insufficient")
        self.assertIsNone(matrix.summarize_impact((a,b,second,replace(control,context="old")),
                                                context="round-a")["affected_clients"])

    def test_shared_service_suppression_and_unmeasured_clients_are_not_zero(self):
        a=self.cell("r1","5GHz","Office","suspected","fixture-a")
        b=replace(a,ssid="Guest",clients=None)
        c=self.cell("r2","2.4GHz","Office","normal")
        result=matrix.summarize_impact((a,b,c,replace(c,ssid="Guest")),context="round-a")
        self.assertEqual(result["pattern"],"radio_multiple_ssids")
        self.assertIsNone(result["affected_clients"])
        shared=matrix.summarize_impact((a,b,c),context="round-a",shared_service=True)
        self.assertEqual(shared["pattern"],"shared_service")
        self.assertIsNone(shared["affected_clients"])

    def test_exact_receipts_do_not_import_other_ap_owner_or_stale_rows(self):
        now = 1000
        origin = matrix.ImpactReceipt("ap-a", "wlc-a", "current-source", 11, 995)
        cell = self.cell("r1", "5GHz", "Office", "suspected", "client-fixture")
        rows = [matrix.ReceivedCell(origin, cell),
                matrix.ReceivedCell(origin, replace(cell, ssid="Guest"))]
        control = replace(cell, radio="r2", band="2.4GHz", state="normal", clients=None)
        for alternate in (replace(origin, owner="wlc-b"), replace(origin, physical_ap="ap-b"),
                          replace(origin, generation=10), replace(origin, at=700),
                          replace(origin, at=1001), replace(origin, source="prior-source")):
            result = matrix.summarize_received_impact(
                [*rows, matrix.ReceivedCell(alternate, control)], receipt=origin, now=now, max_age=30)
            self.assertEqual(result["pattern"], "insufficient")
            self.assertEqual(result["unknown_cells"], 1)
            self.assertIsNone(result["affected_clients"])
        exact = matrix.summarize_received_impact(
            [*rows, matrix.ReceivedCell(origin, control),
             matrix.ReceivedCell(origin, replace(control,ssid="Guest"))], receipt=origin, now=now, max_age=30)
        self.assertEqual(exact["pattern"], "radio_multiple_ssids")
        self.assertEqual(exact["affected_clients"], 1)
        self.assertNotIn("client-fixture", repr(exact))

    def test_same_radio_reported_in_conflicting_bands_cannot_validate_scope(self):
        a=self.cell("r1","5GHz","Office","suspected","synthetic-a")
        b=self.cell("r1","2.4GHz","Office","suspected","synthetic-b")
        target_controls=(self.cell("r1","5GHz","Guest","normal"),
                         self.cell("r1","2.4GHz","Visitors","normal"))
        result=matrix.summarize_impact((a,b,*target_controls),context="round-a")
        self.assertEqual(result,{"pattern":"insufficient","affected_clients":None,
                                 "suspected_cells":0,"normal_cells":0,"unknown_cells":3})

    def test_measurement_only_malformed_receipt_and_expired_frame_stay_unknown(self):
        receipt = matrix.ImpactReceipt("ap-a", "wlc-a", "collection", 3, 100)
        observation = matrix.ReceivedCell(receipt, self.cell("r1", "5GHz", "Office", "observed"))
        valid = matrix.summarize_received_impact([observation], receipt=receipt, now=101, max_age=30)
        self.assertEqual((valid["pattern"], valid["unknown_cells"]), ("insufficient", 1))
        for now, age in ((99, 30), (131, 30), (101, True), (101, 0), (101, 301)):
            state = matrix.summarize_received_impact([observation], receipt=receipt, now=now, max_age=age)
            self.assertEqual(state["pattern"], "insufficient")
            self.assertEqual(state["suspected_cells"], 0)
            self.assertIsNone(state["affected_clients"])

    def test_real_packet_stalls_exact_four_bss_and_normal_controls(self):
        from awqm.hang_packets import PacketSample,PacketStalls
        tracker=PacketStalls()
        bindings=(("r5","5GHz","Office","b1"),("r5","5GHz","Guest","b2"),
                  ("r24","2.4GHz","Office","b3"),("r24","2.4GHz","Guest","b4"))
        for i in range(5):
            for j,(radio,band,ssid,bss) in enumerate(bindings):
                totals={(f"opaque-{j}-{k}","attached"):(100+10*(min(i,1) if j<2 else i),)*2 for k in range(4)}
                tracker.observe(PacketSample("owner","session","ap",radio,bss,"epoch",f"run-{i}",1000+i*60,i*60,totals,True,True),
                                2,independent_radio_error=True)
        args=dict(owner="owner",ap="ap",session="session",run="run-4",at=1240,now=1241,minimum=2)
        result=matrix.packet_impact_projection(tracker,bindings,**args)
        self.assertEqual(result["impact"]["pattern"],"radio_multiple_ssids")
        self.assertEqual(result["impact"]["affected_clients"],8)
        self.assertEqual(result["impact"]["normal_cells"],2)
        self.assertNotIn("opaque-",repr(result));self.assertNotIn("b1",repr(result))
        self.assertIsNone(matrix.packet_impact_projection(tracker,bindings,**{**args,"now":1391}))
        drift=matrix.packet_impact_projection(tracker,bindings,**{**args,"session":"reconnected"})
        self.assertEqual(drift["impact"]["pattern"],"insufficient")
        self.assertIsNone(drift["impact"]["affected_clients"])

    def test_runtime_projection_to_current_grid_and_scope_revocation(self):
        from unittest.mock import Mock,patch
        from awqm.hang_optional import OptionalRuntime,Approval
        from awqm.hang_packets import PacketSample
        from awqm.ap_ssid_radio_grid import attach_packet_impact
        from awqm.service_config import HangPolicy
        from test_ap_ssid_radio_grid import Grid
        bindings=(("r5","5GHz","Office","b1",44),("r5","5GHz","Guest","b2",44),
                  ("r24","2.4GHz","Office","b3",6),("r24","2.4GHz","Guest","b4",6))
        class Adapter:
            def is_demoted(self,*args):return False
            def demote(self,*args):raise AssertionError("no dispatch")
            def supported_steps(self,approval):return {"client_table"}
            def packet_impact_bindings(self,worker,ap):return bindings
        runtime=OptionalRuntime(Adapter(),lambda:HangPolicy(enabled=True,h03_min_active_clients=2))
        approval=Approval("owner","key","build","scope","rev",2000,targeted=True,
                          target_opt_in=True,approved_target_aps=("ap",))
        runtime.bindings["owner"]=approval.binding()
        worker=Mock(instance_id="worker",generation=1)
        worker.wall.return_value=1020
        for i in range(5):
            for j,(radio,band,ssid,bss,ch) in enumerate(bindings):
                stalled=ssid=="Office"
                totals={(f"opaque-{j}-{k}","attached"):(100+10*(min(i,1) if stalled else i),)*2 for k in range(4)}
                runtime.packets.observe(PacketSample("owner","worker:1","ap",radio,bss,"epoch",f"run-{i}",760+i*60,i*60,totals,True,True),
                                        2,independent_radio_error=True)
        with patch("awqm.hang_roles.confirmed_md_strict",return_value=("owner","key")), \
             patch.object(runtime,"target_approval",return_value=approval), \
             patch.object(runtime,"still_allowed",return_value=True):
            projection=runtime.current_packet_impact(worker,"ap")
            self.assertEqual(projection["impact"]["pattern"],"ssid_multiple_bands")
            self.assertEqual(projection["impact"]["affected_clients"],8)
            g=Grid();g.setUp()
            g.bsses.append(dict(g.base,ssid="Guest",band="2.4GHz",channel="6",bssid="02:00:00:00:00:04"))
            grid=attach_packet_impact(g.grid(),projection,now=1020,bss_at=1000)
            self.assertEqual(grid["impact"]["affected_clients"],8)
            self.assertEqual(grid["impact"]["pattern"],"ssid_multiple_bands")
            self.assertNotIn("opaque-",repr(grid))
            stale=attach_packet_impact(g.grid(),projection,now=1151,bss_at=1000)
            self.assertEqual(stale["impact"]["reason"],"measurement_only")
            with patch.object(runtime,"target_approval",return_value=None):
                self.assertIsNone(runtime.current_packet_impact(worker,"ap"))
            with patch.object(runtime.adapter,"supported_steps",return_value=set()):
                self.assertIsNone(runtime.current_packet_impact(worker,"ap"))
