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
        from awqm.hang_packets import PacketSample,PacketCohort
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
            samples=[]
            for j,(radio,band,ssid,bss,ch) in enumerate(bindings):
                stalled=ssid=="Office"
                totals={(f"opaque-{j}-{k}","attached"):(100+10*(min(i,1) if stalled else i),)*2 for k in range(4)}
                samples.append(PacketSample("owner","worker:1","ap",radio,bss,"epoch",f"run-{i}",760+i*60,i*60,totals,True,True))
            self.assertIsNotNone(runtime.packets.observe_cohort(PacketCohort("owner","worker:1","ap",f"run-{i}",760+i*60,i*60,tuple(samples)),
                frozenset((r[0],r[3]) for r in bindings),2,radio_error=lambda _:True,data_failure=lambda _:False))
        runtime.packet_rosters["owner","ap"]=(approval.binding(),"worker:1",bindings)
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

    def test_actual_idle_turn_admits_complete_cohort_and_rejects_mixed_round(self):
        from unittest.mock import Mock,patch
        from awqm.hang_optional import OptionalRuntime,Approval
        from awqm.hang_packets import PacketSample,PacketCohort
        from awqm.service_config import HangPolicy
        from awqm.worker import ControllerWorker
        bindings=(("r5","5GHz","Office","b1",44),("r5","5GHz","Guest","b2",44),
                  ("r24","2.4GHz","Office","b3",6),("r24","2.4GHz","Guest","b4",6))
        now=[1000]
        grant=Approval("owner","key","build","scope","rev",3000,targeted=True,bulk=True,
                       bulk_opt_in=True,bulk_syntax="show ap debug association-failure",
                       target_opt_in=True,targeted_syntax="show failure",approved_target_aps=("ap",))
        class Adapter:
            def approval(self,owner):return grant
            def verified_build(self,worker):return grant.build
            def is_demoted(self,*args):return False
            def demote(self,*args):raise AssertionError("unexpected demotion")
            def open_targets(self,owner):return {"ap"}
            def supported_steps(self,approval):return {"client_table"}
            def target_permits(self,*args):return True
            def current_bssids(self,worker):return {("ap",r,b):True for r,_,_,b,_ in bindings}
            def packet_impact_bindings(self,worker,ap):return bindings
            def has_verified_radio_error(self,sample):return True
            def has_confirmed_data_failure(self,sample):return False
            def read_verified(self,worker,step,target,timeout,*,wire_command):
                assert (step,target,wire_command)==("client_table","ap",None)
                return envelope[0]
        runtime=OptionalRuntime(Adapter(),lambda:HangPolicy(enabled=True,allow_targeted_detail=True,allow_bulk_assoc_failure=True,h03_min_active_clients=2))
        worker=ControllerWorker("w",Mock(),clock=lambda:now[0],wall=lambda:now[0],mode="standard")
        worker.session=Mock()
        session=f"{worker.instance_id}:{worker.generation}"
        envelope=[None]
        def receipt(i,broken=False):
            rows=[]
            for j,(radio,band,ssid,bss,ch) in enumerate(bindings):
                stopped=ssid=="Office"
                total=100+10*(min(i,1) if stopped else i)
                rows.append(PacketSample("owner",session,"ap",radio,bss,"epoch",f"run-{i}",now[0],now[0],
                   {(f"opaque-{j}-{k}","association"):(total,total) for k in range(4)},True,True))
            if broken:rows[-1]=replace(rows[-1],run="other")
            return PacketCohort("owner",session,"ap",f"run-{i}",now[0],now[0],tuple(rows))
        with patch("awqm.hang_roles.confirmed_md_strict",return_value=("owner","key")):
            # Each enqueue represents a separately approved synthetic investigation;
            # no actual SSH or production device is present.
            for i in range(5):
                runtime.slots.enqueue(f"case-{i}","owner","ap",session,grant.binding(),now[0],"DATA",
                            recent_activity=True,supported={"client_table"})
                worker.schedule.protection.cpu(10,now[0])
                envelope[0]=receipt(i)
                reading=runtime.idle_turn(worker)
                self.assertIsNotNone(reading)
                now[0]+=61
            result=runtime.current_packet_impact(worker,"ap")
            self.assertEqual(result["impact"]["pattern"],"ssid_multiple_bands")
            self.assertEqual(result["impact"]["affected_clients"],8)
            # Independent qualified bulk failures on two APs override the
            # current AP's local pattern without disclosing the AP identity.
            from awqm.hang_optional import FailureRow,FailureTable
            p=runtime.policy()
            current={("ap","r5","b1"):True,("other-ap","radio","other-bss"):True}
            baseline=FailureTable("owner",session,grant.scope,"fail-0",now[0]-61,1,32,0,())
            runtime.failures.ingest(grant,p,("owner","key"),grant.build,baseline,current,{"ap"})
            rows=(FailureRow("ap","r5","b1","a","Office","AAA",stable_id="e1"),
                  FailureRow("other-ap","radio","other-bss","b","Office","AAA",stable_id="e2"))
            guest_rows=tuple(replace(r,ssid="Guest",stable_id=r.stable_id+"-guest") for r in rows)
            guest=replace(baseline,run="guest-1",utc=now[0]-1,rows=guest_rows,row_count=2)
            self.assertEqual(runtime.failures.ingest(grant,p,("owner","key"),grant.build,guest,current,{"ap"})[0]["diag_class"],"COMMON_SERVICE")
            self.assertEqual(runtime.current_packet_impact(worker,"ap")["impact"]["pattern"],"ssid_multiple_bands")
            shared=replace(baseline,run="fail-1",utc=now[0],rows=rows,row_count=2)
            common=runtime.failures.ingest(grant,p,("owner","key"),grant.build,shared,current,{"ap"})
            self.assertEqual(common[0]["diag_class"],"COMMON_SERVICE")
            suppressed=runtime.current_packet_impact(worker,"ap")
            self.assertEqual(suppressed["impact"]["pattern"],"shared_service")
            self.assertIsNone(suppressed["impact"]["affected_clients"])
            # A partial singleton from a cohort-capable adapter must not mutate
            # stored baselines or erase the roster which detects a later remap.
            prior_roster=runtime.packet_rosters["owner","ap"]
            prior_samples=dict(runtime.packets.samples)
            envelope[0]=receipt(5).samples[0]
            worker.schedule.protection.cpu(10,now[0])
            self.assertIsNone(runtime.idle_turn(worker))
            self.assertEqual(runtime.packet_rosters["owner","ap"],prior_roster)
            self.assertEqual(runtime.packets.samples,prior_samples)
            now[0]+=61
            # Same physical BSSID under a changed SSID or channel is not a
            # current comparable receipt and must not relabel old evidence.
            moved=tuple((*r[:4],45) if i==0 else r for i,r in enumerate(bindings))
            with patch.object(runtime.adapter,"packet_impact_bindings",return_value=moved):
                self.assertIsNone(runtime.current_packet_impact(worker,"ap"))
                envelope[0]=receipt(5)
                worker.schedule.protection.cpu(10,now[0])
                self.assertIsNotNone(runtime.idle_turn(worker))
                self.assertIsNone(runtime.current_packet_impact(worker,"ap")["impact"]["affected_clients"])
                self.assertTrue(any(state.get("invalidated") for state in runtime.packets.open.values()))
            now[0]+=61
            before=dict(runtime.packets.samples)
            envelope[0]=receipt(6,broken=True)
            worker.schedule.protection.cpu(10,now[0])
            self.assertIsNone(runtime.idle_turn(worker))
            self.assertEqual(runtime.packets.samples,before)
            self.assertIsNone(runtime.current_packet_impact(worker,"ap"))
            self.assertNotIn("opaque-",repr(result))

    def test_shared_only_scopes_never_block_local_incident_recovery(self):
        from awqm.hang_packets import PacketCohort, PacketSample, PacketStalls
        tracker=PacketStalls();expected=frozenset({('r1','local'),('r2','shared')})
        shared=frozenset({('r2','shared')})
        def feed(i):
            at=1000+i*60
            rows=tuple(PacketSample('owner','session','ap',radio,bss,'epoch',str(i),at,i*60,
                {(f'{bss}-{n}','attach'):(value,value) for n in range(3)},True,True)
                for radio,bss,value in (('r1','local',min(i,1) if i<5 else i),('r2','shared',min(i,1))))
            return tracker.observe_cohort(PacketCohort('owner','session','ap',str(i),at,i*60,rows),
                 expected,3,radio_error=lambda _:True,data_failure=lambda _:False,shared_scopes=shared)
        for i in range(4):self.assertEqual(feed(i),[])
        events=feed(4);self.assertEqual([(e['radio_id'],e['stage']) for e in events],[('r1','SUSPECTED')])
        self.assertNotIn(('owner','ap','r2','shared'),tracker.open)
        self.assertIn(('owner','ap','r2','shared'),tracker.shared)
        for i in (5,6,7):self.assertEqual([e['stage'] for e in feed(i)],['RECOVERING'])
        self.assertEqual([e['stage'] for e in feed(8)],['RECOVERED'])
        self.assertFalse(tracker.open)


    def test_remap_veto_survives_until_verified_new_incident(self):
        from awqm.hang_packets import PacketCohort,PacketSample,PacketStalls
        tracker=PacketStalls()
        expected=frozenset({("r","b")})
        def feed(i,**kw):
            row=PacketSample("owner","session","ap","r","b","epoch",str(i),1000+i*61,i*61,
                             {(str(n),"assoc"):(100+min(i,1),100+min(i,1)) for n in range(3)},True,True)
            return tracker.observe_cohort(PacketCohort("owner","session","ap",row.run,row.utc,row.mono,(row,)),
                expected,3,radio_error=lambda _:True,data_failure=lambda _:False,**kw)
        for i in range(5):feed(i)
        self.assertTrue(tracker.open)
        feed(5,reset_history=True)
        self.assertTrue(next(iter(tracker.open.values()))["invalidated"])
        feed(6)
        self.assertTrue(tracker.open)
        self.assertEqual(feed(7,new_incident=True),[])
        self.assertFalse(tracker.open)
        self.assertEqual(len(tracker.samples),1)

    def test_expired_shared_markers_do_not_starve_fresh_local_cohort(self):
        from awqm.hang_packets import PacketCohort,PacketSample,PacketStalls
        tracker=PacketStalls()
        tracker.shared={("owner","old-ap","r",str(i)):None for i in range(32768)}
        table=PacketSample("owner","session","ap","r","new","epoch","first",2000,2000,
            {("a","attachment"):(10,10)},True,True)
        result=tracker.observe_cohort(PacketCohort("owner","session","ap","first",2000,2000,(table,)),
            frozenset({("r","new")}),1,radio_error=lambda _:False,data_failure=lambda _:False)
        self.assertEqual(result,[])
        self.assertFalse(tracker.shared)
        self.assertFalse(tracker.open)
        self.assertIn(("owner","ap","r","new"),tracker.samples)


class DurablePacketInvestigationTest(unittest.TestCase):
    def test_durable_packet_stall_recovery_and_new_incident(self):
        self._verify_durable_packet_incident("ssid_multiple_bands")

    def test_t06_same_radio_multiple_ssids_through_durable_packet_investigation(self):
        self._verify_durable_packet_incident("radio_multiple_ssids")

    def _verify_durable_packet_incident(self, pattern):
        """Each bounded job uses real incident IDs; recovery requires a later eligible job."""
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock, patch
        from awqm.storage import Store
        from awqm.hang_optional import OptionalRuntime, Approval
        from awqm.hang_packets import PacketSample, PacketCohort
        from awqm.service_config import HangPolicy
        from awqm.worker import ControllerWorker
        from awqm.ap_ssid_radio_grid import attach_packet_impact
        from test_ap_ssid_radio_grid import Grid

        with TemporaryDirectory() as folder, Store(folder,recover=False) as store:
            now=[1000]
            owner="192.0.2.4"
            ap="lab:02:00:00:00:00:01"
            worker=ControllerWorker("w",Mock(),clock=lambda:now[0],wall=lambda:now[0],mode="standard")
            worker.session=Mock()
            session=f"{worker.instance_id}:{worker.generation}"
            bindings=(("r5","5GHz","Office","b1",44),("r5","5GHz","Guest","b2",44),
                      ("r24","2.4GHz","Office","b3",6),("r24","2.4GHz","Guest","b4",6))
            grant=Approval(owner,"key","build","scope","rev",3000,targeted=True,
                target_opt_in=True,targeted_syntax="show failure",approved_target_aps=(ap,))
            reads=[]
            class Adapter:
                def approval(self,selected):return grant if selected==owner else None
                def verified_build(self,worker):return grant.build
                def is_demoted(self,*args):return False
                def demote(self,*args):raise AssertionError("unexpected demotion")
                def open_targets(self,selected):
                    return {r["ap_key"] for r in store.hang.open_states() if r["owner_wlc_ip"]==selected}
                def supported_steps(self,approval):return {"client_table"}
                def has_prior_packet_activity(self,owner,ap,session):return True
                def target_permits(self,worker,incident,target,step,s):
                    return store.hang.packet_incident_transition(owner,target,s,None,incident)
                def packet_incident_transition(self,*args,**kw):
                    return store.hang.packet_incident_transition(*args,**kw)
                def current_bssids(self,worker):return {(ap,r,b):True for r,_,_,b,_ in bindings}
                def packet_impact_bindings(self,worker,target):return bindings if target==ap else ()
                def has_verified_radio_error(self,sample):return True
                def has_confirmed_data_failure(self,sample):return False
                def read_verified(self,worker,step,target,timeout,*,wire_command):
                    assert (step,target,wire_command)==("client_table",ap,None)
                    i=len(reads); reads.append(now[0])
                    rows=[]
                    for j,(radio,band,ssid,bss,ch) in enumerate(bindings):
                        stalls = ssid=="Office" if pattern=="ssid_multiple_bands" else radio=="r5"
                        total=100+10*(min(i,1) if stalls and i<5 else i)
                        rows.append(PacketSample(owner,session,ap,radio,bss,"epoch",f"run-{i}",
                            now[0],now[0],{(f"opaque-{j}-{k}","association"):(total,total)
                            for k in range(4)},True,True))
                    return PacketCohort(owner,session,ap,f"run-{i}",now[0],now[0],tuple(rows))
            policy=HangPolicy(enabled=True,allow_targeted_detail=True,h03_min_active_clients=2)
            runtime=OptionalRuntime(Adapter(),lambda:policy)
            seed=dict(ap_key=ap,owner_wlc_ip=owner,session_gen=session,radio_id="r5",
                source_cmd="association",run_id="initial-watch", observed_utc=now[0],
                observation_quality="OBSERVED",entry_reason="H03_CLIENT_ANOMALY",stage="WATCH",evidence={})
            incident=store.hang.record_observation(seed)
            with patch("awqm.hang_roles.confirmed_md_strict",return_value=(owner,"key")):
                self.assertTrue(runtime.observe_candidate(seed,incident,now[0],worker=worker,proof=(owner,"key")))
                for i in range(5):
                    worker.schedule.protection.cpu(10,now[0])
                    reading=runtime.idle_turn(worker)
                    self.assertIsNotNone(reading,f"missing required same-job receipt {i+1}")
                    if reading.data:
                        self.assertTrue(all(x==incident for x in store.hang.record_observations(reading.data)))
                    if i<4:now[0]+=61
                self.assertEqual(len(reads),5)
                projection=runtime.current_packet_impact(worker,ap)
                self.assertEqual(projection["impact"],dict(pattern=pattern,affected_clients=8,
                    suspected_cells=2,normal_cells=2,unknown_cells=0))
                expected_stalls = ({("2.4GHz","Office"),("5GHz","Office")}
                    if pattern=="ssid_multiple_bands" else {("5GHz","Office"),("5GHz","Guest")})
                self.assertEqual({(cell["band"],cell["ssid"]) for cell in projection["cells"]
                                  if cell["state"]=="suspected"},expected_stalls)
                self.assertEqual(store.hang.ap_summary(ap)["active_incident_id"],incident)
                g=Grid();g.setUp()
                g.bsses.append(dict(g.base,ssid="Guest",band="2.4GHz",channel="6",bssid="02:00:00:00:00:04"))
                from datetime import datetime
                from awqm.ap_ssid_radio_grid import ssid_radio_grid
                for radio in g.radios:radio["observed_at"]=now[0]
                for bss in g.bsses:bss["bss_at"]=datetime.fromtimestamp(now[0]).strftime("%Y-%m-%d %H:%M:%S")
                g.slots["WLC-1"]["sources"][0]["last_success_at"]=now[0]
                grid=ssid_radio_grid(g.radios,g.bsses,g.slots,owner="WLC-1",source="desktop",
                                    current=True,now=now[0])
                grid=attach_packet_impact(grid,projection,now=now[0],bss_at=now[0])
                self.assertEqual(grid["impact"]["affected_clients"],8)
                self.assertNotIn("opaque-",repr(grid))
                now[0]+=61;worker.schedule.protection.cpu(10,now[0])
                self.assertIsNone(runtime.idle_turn(worker))
                self.assertEqual(len(reads),5)

                # A reported fresh candidate is eligible at the ordinary
                # cooldown boundary, not before. No time is spent sleeping.
                now[0]=reads[-1]+599
                runtime.observe_candidate(seed,incident,now[0],worker=worker,proof=(owner,"key"))
                worker.schedule.protection.cpu(10,now[0])
                self.assertIsNone(runtime.idle_turn(worker))
                self.assertEqual(len(reads),5)
                now[0]+=1
                self.assertTrue(runtime.observe_candidate(seed,incident,now[0],worker=worker,proof=(owner,"key")))
                first_bilateral=None
                for i in range(5):
                    worker.schedule.protection.cpu(10,now[0])
                    reading=runtime.idle_turn(worker)
                    self.assertIsNotNone(reading,f"missing recovery receipt {i+1}")
                    if i==1:first_bilateral=now[0]
                    if reading.data:
                        self.assertTrue(all(x==incident for x in store.hang.record_observations(reading.data)))
                    if i<4:
                        self.assertIsNone(store.hang.detail(incident)["closed_utc"])
                        now[0]+=61
                self.assertEqual(len(reads),10)
                self.assertEqual(now[0]-first_bilateral,183)
                recovered=store.hang.detail(incident)
                self.assertEqual(recovered["close_reason"],"RECOVERED_OBSERVED")
                self.assertEqual(recovered["recovered_utc"],now[0])
                self.assertFalse(runtime.packets.open)
                self.assertIsNone(store.hang.ap_summary(ap)["active_incident_id"])

                now[0]+=61
                next_candidate={**seed,"run_id":"next-watch","observed_utc":now[0]}
                next_incident=store.hang.record_observation(next_candidate)
                self.assertNotEqual(next_incident,incident)
                self.assertTrue(runtime.observe_candidate(next_candidate,next_incident,now[0],
                    worker=worker,proof=(owner,"key")))
                worker.schedule.protection.cpu(10,now[0])
                fresh=runtime.idle_turn(worker)
                self.assertIsNotNone(fresh)
                self.assertEqual(fresh.data,[])
                self.assertEqual(runtime.packet_incidents[owner,ap],next_incident)
                self.assertEqual(store.hang.ap_summary(ap)["active_incident_id"],next_incident)
                self.assertTrue(all(not qualified for _,_,qualified in runtime.packets.samples.values()))
                projection=runtime.current_packet_impact(worker,ap)
                self.assertEqual(projection["impact"],dict(pattern="insufficient",affected_clients=None,
                    suspected_cells=0,normal_cells=0,unknown_cells=4))
                self.assertTrue(all(cell["state"]=="unmeasured" for cell in projection["cells"]))
