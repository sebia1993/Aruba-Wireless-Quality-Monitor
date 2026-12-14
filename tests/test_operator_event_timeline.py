import unittest

from awqm.operator_event_timeline import TimelineEvent, TimelineSource, operator_event_timeline

NOW=1797228000
DAY=86400
AP="lab:02:00:00:00:aa:01"
OTHER="lab:02:00:00:00:aa:02"
WLC="WLC-1"


def event(kind="ap_flap",at=NOW-10,*,target=AP,controller=WLC,command="",before=""):
    return TimelineEvent(kind,at,controller,target,command,before)


def assemble(sources, **kw):
    return operator_event_timeline(now=NOW, sources=sources, controllers={WLC,"WLC-2"},
                                   labels={AP:"Fixture AP",OTHER:"Duplicate name AP"},**kw)


class OperatorEventTimelineTests(unittest.TestCase):
    def test_union_time_scope_and_fixed_disclosure(self):
        timeline=assemble({
            "inventory":TimelineSource("available",NOW-DAY,[
                event(at=NOW-DAY),event(at=NOW-DAY-1),event(at=NOW+1),event(controller="Other"),
                event(at=NOW-15,target=OTHER),
            ]),
            "command":TimelineSource("partial",NOW-600,[
                event("command_delay",NOW-20,target="",command="show ap radio-summary"),
                event("command_isolation",NOW-16,target="",command="echo password"),
            ]),
            "policy": TimelineSource("available",NOW-600,[event("rf_congestion",NOW-18)]),
        })
        self.assertEqual([r["kind"] for r in timeline["events"]],
                         ["ap_flap","rf_congestion","command_delay","ap_flap"])
        self.assertEqual([r["at"] for r in timeline["events"]],[NOW-15,NOW-18,NOW-20,NOW-DAY])
        self.assertEqual(timeline["events"][0]["target"],"Duplicate name AP")
        self.assertEqual(timeline["events"][2]["target_kind"],"wlc")
        self.assertNotIn(AP,str(timeline))
        self.assertNotIn("echo password",str(timeline))
        self.assertFalse(timeline["field_validated"])
        self.assertEqual(timeline["sources"]["command"]["state"],"partial")
        self.assertEqual(timeline["sources"]["owner"]["state"],"unavailable")

    def test_ap_only_and_exact_wlc_filters_plus_failover_scope(self):
        readings=[
            event("ap_owner_change",NOW-5,before="Other"),
            event("ap_owner_change",NOW-4,before="WLC-2"),
            event("ap_owner_change",NOW-3,before="WLC-2",target=OTHER),
        ]
        sources={"owner":TimelineSource("available",NOW-100,readings),
                 "command":TimelineSource("available",NOW-200,[
                     event("firmware_change",NOW-2,target=""),
                     event("firmware_change",NOW-1,target="",controller="WLC-2"),
                 ])}
        ap=assemble(sources, target_ap=AP)
        self.assertEqual([(r["kind"],r["from_controller"]) for r in ap["events"]],[("ap_owner_change","WLC-2")])
        wlc=assemble(sources, target_controller="WLC-2")
        self.assertEqual([r["kind"] for r in wlc["events"]],["firmware_change","ap_owner_change","ap_owner_change"])
        with self.assertRaises(ValueError):
            assemble(sources,target_controller="Other")

    def test_duplicates_type_confusion_and_cap(self):
        item=event(at=NOW-10)
        sources={"inventory":TimelineSource("partial",NOW-300,[item,item,event(True),event(at=NOW-11)]),
                 "command":TimelineSource("available",NOW-200,[item])}
        result=assemble(sources,limit=1)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["events"][0]["at"],NOW-10)
        self.assertEqual(result["observed_count"],2)

    def test_missing_sources_do_not_become_verified_clean(self):
        scope=assemble({})
        self.assertEqual(scope["events"],[])
        self.assertEqual(scope["status"],"unavailable")
        with self.assertRaises(ValueError):
            assemble({},target_ap="untrusted")
        result=assemble({"inventory":TimelineSource("partial",NOW-60,[])})
        self.assertEqual(result["status"],"limited_observation")
        self.assertEqual(result["observed_count"],0)
        result=assemble({"inventory":TimelineSource("partial",NOW-5,[event(at=NOW-6)])})
        self.assertEqual(result["events"],[])
        result=assemble({"inventory":TimelineSource("available",NOW-DAY,None)})
        self.assertEqual(result["status"],"unavailable")


class OperatorEventEvidenceTests(unittest.TestCase):
    @staticmethod
    def record(physical=AP, *, slot=WLC, name="FixtureAP", move=None):
        return {
            "physical_id": physical, "identity_verified": True, "ap_name": name,
            "controller": slot, "_loss_owner": slot, "_wlc_move_reference": move,
        }

    def test_projects_observed_flap_and_down_without_expanding_or_inventing_events(self):
        from awqm.observations_view import operator_ap_event_evidence

        mac=AP.partition(":")[2]
        sources,labels=operator_ap_event_evidence(
            [self.record()], {WLC}, now=NOW,
            flap_events=lambda slot: ((mac,"FixtureAP",(3,NOW-7)),),
            down_events=lambda slot: ((mac,"FixtureAP",(None,0,1,NOW-4,None)),),
        )
        response=operator_event_timeline(now=NOW,sources=sources,labels=labels,controllers={WLC})
        self.assertEqual([(r["kind"],r["at"]) for r in response["events"]],
                         [("ap_down_observed",NOW-4),("ap_flap",NOW-7)])
        self.assertEqual(response["sources"]["inventory"],{"state":"partial","observed_since":None})
        self.assertNotIn(mac,str(response))

    def test_withholds_wrong_owner_ambiguous_mac_invalid_reference_and_untrusted_label(self):
        from awqm.observations_view import operator_ap_event_evidence

        mac=AP.partition(":")[2]
        other_mac=OTHER.partition(":")[2]
        records=[self.record(), self.record("other:"+mac), self.record(OTHER,name="AnotherAP")]
        def flap(slot):
            return ((mac,"FixtureAP",(3,NOW-3)),(other_mac,"not-the-current-name",(3,NOW-4)))
        def down(slot):
            affected=1 if slot=="WLC-2" else 2
            return ((other_mac,"AnotherAP",(None,0,affected,NOW-5,None)),)
        partial,labels=operator_ap_event_evidence(records,{WLC,"WLC-2"},now=NOW,
                                                  flap_events=flap,down_events=down)
        response=operator_event_timeline(now=NOW,sources=partial,labels=labels,controllers={WLC,"WLC-2"})
        self.assertEqual(response["events"],[])
        self.assertEqual(response["sources"]["owner"]["state"],"unavailable")

    def test_move_requires_same_attested_destination_and_both_authorized_sources(self):
        from awqm.observations_view import operator_ap_event_evidence

        verified={"from":"WLC-2","to":WLC,"observed_at":NOW-500,"reference_only":True}
        sources,labels=operator_ap_event_evidence(
            [self.record(move=verified),self.record(OTHER,move={**verified,"to":"WLC-3"})],
            {WLC,"WLC-2","WLC-3"},now=NOW,
        )
        timeline=operator_event_timeline(now=NOW,sources=sources,labels=labels,
                                         controllers={WLC,"WLC-2","WLC-3"},target_ap=AP)
        self.assertEqual([(r["controller"],r["from_controller"]) for r in timeline["events"]],[(WLC,"WLC-2")])
        narrow,_=operator_ap_event_evidence([self.record(move=verified)],{WLC},now=NOW)
        self.assertEqual(tuple(narrow["owner"].readings),())
        self.assertEqual(narrow["owner"].state,"unavailable")


class WLCCommandHistoryTests(unittest.TestCase):
    def test_retains_only_positive_transition_facts_with_fixed_fields(self):
        from awqm.operator_event_timeline import WLCCommandHistory

        history=WLCCommandHistory()
        history.record("command_delay",NOW-5,"show ap database long")
        history.record("command_delay",NOW-5,"show ap database long")
        history.record("command_delay",NOW-1,"show arbitrary secret")
        history.record("command_isolation",NOW-2,"show ap radio-summary")
        history.record("firmware_change",NOW-3,"8.10.0.24")
        history.record("firmware_change",NOW-4)
        history.record("command_delay",NOW+1,"show cpuload")
        result=assemble({"command":history.source(WLC,now=NOW)})
        self.assertEqual([r["kind"] for r in result["events"]],
                         ["command_isolation","firmware_change","command_delay"])
        self.assertNotIn("command",result["events"][1])
        self.assertNotIn("8.10",str(result))

    def test_memory_limit_expiry_and_observation_not_proof_of_absence(self):
        from awqm.operator_event_timeline import WLCCommandHistory

        history=WLCCommandHistory()
        for second in range(90):
            history.record("firmware_change",NOW-90+second)
        self.assertEqual(len(history.source(WLC,now=NOW).readings),64)
        self.assertEqual(history.source(WLC,now=NOW).readings[-1].at,NOW-64)
        self.assertEqual(history.source(WLC,now=NOW+DAY).readings,())
        self.assertEqual(history.source(WLC,now=NOW+DAY).state,"partial")

    def test_delay_tracker_edge_only_without_changing_the_existing_warning(self):
        from awqm.collection_success import CommandDelayTracker

        tracker=CommandDelayTracker()
        command="show ap radio-summary"
        for _ in range(10):
            tracker.record(command,{"status":"success","diagnostics":{"elapsed_ms":900}})
        self.assertFalse(tracker.entered)
        warnings,edges=[],[]
        for elapsed in (6000,6000,6000,900,6000,6000):
            warnings.append(tracker.record(command,{"status":"success","diagnostics":{"elapsed_ms":elapsed}}))
            edges.append(tracker.entered)
        self.assertEqual(warnings,[False,True,True,False,False,True])
        self.assertEqual(edges,[False,True,False,False,False,True])
        self.assertFalse(tracker.record(command,{"status":"cpu_protection"}))
        self.assertFalse(tracker.entered)


class TimelineQueryTests(unittest.TestCase):
    def view(self):
        from types import SimpleNamespace
        from threading import Lock
        return SimpleNamespace(
            lock=Lock(), clock=lambda: NOW,
            meta={"available":True,"published_at":NOW-5,"paused":False},
            rows=[{"id":"r1","controller":WLC,"ap_name":"FixtureAP","freshness":"observed"},
                  {"id":"r2","controller":"WLC-2","ap_name":"OtherAP","freshness":"observed"}],
            ap_index={"r1":AP,"r2":OTHER},
            _ap_owner_refs={AP:("WLC-2",WLC,NOW-12)},
            token=lambda value: ("a" if value.endswith(AP) else "b")*32,
        )

    def query(self, text, **kwargs):
        from urllib.parse import urlsplit
        from awqm.operations_queries import operator_timeline_response
        return operator_timeline_response(urlsplit("/api/observations/event-timeline?"+text), **kwargs)

    def test_exact_wlc_or_opaque_ap_query_never_looks_up_other_targets(self):
        view, calls = self.view(), []
        def command(slot,*,now):
            calls.append(("command",slot))
            return TimelineSource("partial",None,(event("firmware_change",now-5,target="",controller=slot),))
        def flap(slot):
            calls.append(("inventory",slot))
            return ((AP.partition(":")[2],"FixtureAP",(3,NOW-2)),)
        settings=dict(view=view,slots=(WLC,"WLC-2"),commands=command,flap_events=flap)
        status,data=self.query("wlc=WLC-1",**settings)
        self.assertEqual(status,200)
        self.assertEqual(calls,[("inventory",WLC),("command",WLC)])
        self.assertEqual([row["kind"] for row in data["events"]],["ap_flap","firmware_change","ap_owner_change"])
        calls.clear()
        status,data=self.query("ap="+"a"*32,**settings)
        self.assertEqual(status,200)
        self.assertEqual(calls,[("inventory",WLC)])
        self.assertEqual([row["kind"] for row in data["events"]],["ap_flap","ap_owner_change"])
        self.assertNotIn(AP,str(data))
        self.assertNotIn("a"*32,str(data))
        for malformed in ("", "wlc=WLC-1&ap="+"a"*32, "wlc=WLC-1&wlc=WLC-2", "ap="+AP,
                          "wlc=WLC-1&start=0"):
            with self.assertRaises(ValueError):
                self.query(malformed,**settings)
        self.assertEqual(self.query("wlc=Unknown",**settings)[0],404)

    def test_radio_anchor_resolves_same_current_physical_ap_without_display_name_fallback(self):
        view=self.view()
        anchor="c"*32
        view.rows[0]["id"]=anchor
        view.ap_index[anchor]=view.ap_index.pop("r1")
        view.rows[1]["ap_name"]="FixtureAP"
        calls=[]
        def flap(slot):
            calls.append(slot)
            return ((AP.partition(":")[2],"FixtureAP",(3,NOW-1)),
                    (OTHER.partition(":")[2],"FixtureAP",(3,NOW-2)))
        context=[]
        def command(slot,*,now):
            context.append(slot)
            return TimelineSource("partial",None,(
                event("command_delay",NOW-3,target="",command="show cpuload"),
                event("command_delay",NOW-4,target="",controller="WLC-2",command="show cpuload"),
                event("firmware_change",NOW-5,target=""),
            ))
        def incident(ident, radio_id, owner, band, *,start,end):
            self.assertEqual((ident,radio_id,owner,band,start,end),
                             ("e"*32,AP+":0",WLC,"5GHz",NOW-DAY,NOW))
            return NOW-9
        view.rows[0].update(incident_id="e"*32,band="5GHz")
        view.index={anchor:AP+":0"}
        view.incidents=type("Incidents",(),{"timeline_congestion_time":staticmethod(incident)})()
        settings=dict(view=view,slots=(WLC,"WLC-2"),commands=command,flap_events=flap)
        path="radio="+anchor
        status,data=self.query(path,**settings)
        self.assertEqual(status,200)
        self.assertEqual(calls,[WLC])
        self.assertEqual([(r["kind"],r["at"]) for r in data["events"]],
                         [("ap_flap",NOW-1),("ap_owner_change",NOW-12)])
        self.assertNotIn(AP,str(data))
        self.assertNotIn(anchor,str(data))
        self.assertNotIn("e"*32,str(data))
        self.assertEqual(context,[WLC])
        self.assertEqual([(r["kind"],r["scope"],r["at"]) for r in data["chart_context"]],
                         [("command_delay","wlc",NOW-3),("rf_congestion","radio",NOW-9)])
        # A fresh sibling Radio does not refresh a stale selected anchor.
        view.rows[0]["freshness"]="stale_or_unconfirmed"
        view.rows.append({**view.rows[0],"id":"r3","freshness":"observed"})
        view.ap_index["r3"]=AP
        self.assertEqual(self.query(path,**settings)[0],404)
        self.assertEqual(calls,[WLC])
        self.assertEqual(self.query("radio="+"d"*32,**settings)[0],404)
        with self.assertRaises(ValueError):
            self.query(path+"&wlc=WLC-1",**settings)

    def test_racing_publication_paused_and_conflicting_owner_are_withheld(self):
        view = self.view()
        opts=dict(view=view,slots=(WLC,"WLC-2"))
        path="ap="+"a"*32
        def replace(slot):
            view.rows=list(view.rows)
            return ()
        self.assertEqual(self.query(path,flap_events=replace,**opts)[0],409)
        view.rows += [{"id":"r3","controller":"Restricted","ap_name":"FixtureAP","freshness":"observed"}]
        view.ap_index["r3"]=AP
        self.assertEqual(self.query(path,**opts)[0],404)
        view.rows.pop()
        view.ap_index.pop("r3")
        view.meta["paused"]=True
        self.assertEqual(self.query(path,**opts)[0],404)
        status,data=self.query("wlc=WLC-1",**opts)
        self.assertEqual(status,200)
        self.assertEqual(data["status"],"unavailable")


class TimelineWarningGroupingTests(unittest.TestCase):
    def test_groups_only_adjacent_same_physical_ap_warning_not_duplicate_label(self):
        rows=[
            event(at=NOW-1), event(at=NOW-2),
            event(at=NOW-3,target=OTHER), event(at=NOW-4),
            event("ap_down_observed",NOW-5), event("ap_down_observed",NOW-6),
            event("ap_recovered",NOW-7), event("ap_down_observed",NOW-8),
        ]
        result=operator_event_timeline(now=NOW, sources={"inventory":TimelineSource("partial",None,rows)},
                                      controllers={WLC},labels={AP:"Duplicate",OTHER:"Duplicate"})
        self.assertEqual(result["warning_groups"],[{"first":0,"count":2},{"first":4,"count":2}])
        self.assertEqual(result["observed_count"],8)
        self.assertEqual(len(result["events"]),8)
        self.assertNotIn(AP,str(result))
        self.assertNotIn(OTHER,str(result))

    def test_time_span_owner_and_deduplication_bound_groups(self):
        record=event(at=NOW-10)
        result=assemble({
            "inventory":TimelineSource("partial",None,[
                record,record,event(at=NOW-1810),event(at=NOW-1811),
                event(at=NOW-1812,controller="WLC-2"),event(at=NOW-1813,controller="WLC-2"),
                event(at=NOW-3620,controller="WLC-2"),
            ])
        },limit=5)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["warning_groups"],[{"first":0,"count":2},{"first":3,"count":2}])
        self.assertEqual(result["observed_count"],6)

    def test_source_truncation_withholds_groups_when_order_is_incomplete(self):
        records=[event(at=NOW-second-1) for second in range(514)]
        result=assemble({"inventory":TimelineSource("partial",None,records)})
        self.assertTrue(result["truncated"])
        self.assertEqual(result["warning_groups"],[])


class TimelineWarningFrequencyTests(unittest.TestCase):
    def test_counts_exact_kst_hours_before_display_cap_and_grouping(self):
        midnight=NOW-(NOW+9*3600)%DAY
        one=event(at=midnight+5)
        timeline=assemble({
            "inventory":TimelineSource("partial",None,[one,one,event(at=midnight+10),
                event("ap_down_observed",midnight-1),event("ap_recovered",midnight+15),
                event(at=midnight+3601,controller="unrelated")]),
            "command":TimelineSource("partial",None,[
                event("command_delay",midnight+3600,target="",command="show cpuload"),
                event("firmware_change",midnight+600,target=""),
            ]),
            "owner":TimelineSource("partial",None,[event("ap_owner_change",midnight+610,before="WLC-2")]),
        },limit=1)
        self.assertEqual(len(timeline["events"]),1)
        self.assertEqual(timeline["warning_frequency"],{
            "state":"partial","observed_count":4,
            "rank":[{"hour":0,"count":2},{"hour":1,"count":1},{"hour":23,"count":1}],
        })

    def test_no_source_zero_truncation_and_scope_are_distinct(self):
        self.assertEqual(assemble({})["warning_frequency"],{
            "state":"unavailable","observed_count":None,"rank":[],
        })
        self.assertEqual(assemble({"inventory":TimelineSource("partial",None,[])})["warning_frequency"],{
            "state":"partial","observed_count":0,"rank":[],
        })
        records=[event(at=NOW-second-1) for second in range(514)]
        self.assertEqual(assemble({"inventory":TimelineSource("partial",None,records)})["warning_frequency"],{
            "state":"withheld","observed_count":None,"rank":[],
        })
        result=assemble({"inventory":TimelineSource("partial",None,[
            event(target=OTHER),event(at=NOW-11,target=AP),event(at=NOW-12,target=AP,controller="WLC-2"),
        ])},target_ap=AP,target_controller=WLC)
        self.assertEqual(result["warning_frequency"]["observed_count"],1)
