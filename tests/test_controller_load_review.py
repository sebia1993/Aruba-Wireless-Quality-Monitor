import json,tempfile,unittest
from dataclasses import replace
from awqm.aos8 import ControllerSnapshot
from awqm.controller_load_review import ControllerLoadHistory,review_controller_load,review_common_groups,CPU
from awqm.controller_resources import DATAPATH
from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.storage import Store
from awqm.worker import Reading

class ControllerLoadReviewTests(unittest.TestCase):
    def setUp(self):
        self.now=1000;self.tag="fixture-approval-tag"
        self.snapshot=ControllerSnapshot("w1",1000,[],[],[],field_tag=self.tag,field_until=1100,field_connection="fixture:3")
        self.frame={"connected":True,"_field_connection":"fixture:3","_resource_radio_tag":self.tag,
            "resource_validation":{"valid":True,"approved_at":900,"until":1100,"cpu_ids":(0,)},
            "readings":{CPU:Reading(CPU,"success",970,70,generation=3),
                DATAPATH:Reading(DATAPATH,"success",1000,{"rows":[{"id":0,"type":"FP","percent_1s":25,"percent_4s":20}]},generation=3)}}
        self.radios=[self.radio(1,0),self.radio(1,1),self.radio(2,0)]
        self.quality={r.radio_id:{"scope":"local_operator_attested_radio","status":"PERSISTENT","incident_id":"private",
            "observed_at":1000,"approval":self.tag[:12],"valid_until":1100} for r in self.radios}
    def radio(self,ap,physical):
        key=f"site:00:11:22:33:44:{ap:02x}"
        return Radio(key+":"+str(physical),key,"private-ap","w1","5GHz",44,1000,90,30,-90,
            source="aos8-cli-unvalidated")
    def review(self,radios=None):
        return review_controller_load("w1",self.frame,self.snapshot,self.radios if radios is None else radios,self.quality,self.now)
    def test_distinct_physical_aps_and_exact_window(self):
        r=self.review()
        self.assertEqual((r["code"],r["confidence"],r["ap_count"],r["radio_count"]),("CL01","low",2,3))
        self.assertEqual((r["cpu_percent"],r["datapath_max_4s_percent"],r["baseline"]),(70,20,"unavailable"))
        self.assertFalse(r["verified"]);self.assertEqual(r["service_impact"],"unverified")
        self.assertNotIn("private",json.dumps(r));self.assertNotIn("00:11",json.dumps(r))
        self.assertEqual(self.review(self.radios[:2])["reason"],"distinct_persistent_aps_required")
        self.frame["readings"][CPU]=replace(self.frame["readings"][CPU],observed_at=969)
        self.assertEqual(self.review()["reason"],"time_unaligned")
        self.frame["readings"][CPU]=replace(self.frame["readings"][CPU],observed_at=970,data=69)
        self.assertEqual(self.review()["reason"],"cpu_screen_not_met")
    def test_common_group_requires_complete_disjoint_component_and_global_window(self):
        a,b,c,d,e=(f"{i:032x}" for i in range(1,6))
        def pair(x,y,start=970,end=1000):
            return {"incident_ids":sorted((x,y)),"window_start":start,"window_end":end}
        triangle=[pair(a,b),pair(b,c),pair(a,c)]
        separate=pair(d,e)
        expected={"groups":[{"incident_ids":[a,b,c],"pair_count":3,
                              "window_start":970,"window_end":1000},
                             {"incident_ids":[d,e],"pair_count":1,
                              "window_start":970,"window_end":1000}],
                  "withheld_components":0}
        self.assertEqual(review_common_groups(triangle+[separate]),expected)
        self.assertEqual(review_common_groups(list(reversed(triangle+[separate]))),expected)
        for pairs in ([pair(a,b),pair(b,c)],
                      triangle+[pair(c,d)],
                      [pair(a,b,970,990),pair(b,c,980,1000),pair(a,c,985,1001)]):
            with self.subTest(pairs=pairs):
                self.assertEqual(review_common_groups(pairs),
                                 {"groups":[],"withheld_components":1})
        self.assertEqual(review_common_groups([pair(a,b),pair(b,c),separate]),
                         {"groups":[expected["groups"][1]],"withheld_components":1})
        self.assertEqual(review_common_groups([]),{"groups":[],"withheld_components":0})

    def test_common_incident_pair_requires_reciprocal_aligned_evidence(self):
        a,b=self.radios[0],self.radios[-1]
        for i,r in enumerate(self.radios):
            self.quality[r.radio_id].update(incident_id=f"{i+1:032x}",incident_first_at=800)
        def edge(target,**changes):
            return dict(target_id=target.radio_id,target_context="fixture:3",target_radio_at=1000,
                candidate="RF05",confidence="medium",discovery="active",relation="same_block",
                band=target.band,channel=target.channel,width=40,overlap_mhz=40,
                neighbor_at=990,target_until=1010) | changes
        def publication(rows):
            return dict(radio_at=1000,context="fixture:3",observed_at=1000,
                        until=1100,truncated=False,rows=rows)
        views={a.radio_id:publication([edge(b)]),b.radio_id:publication([edge(a)])}
        def evaluate(v):
            return review_controller_load("w1",self.frame,self.snapshot,self.radios,self.quality,
                                          self.now,neighbor_views=v)
        result=evaluate(views)
        common=result["common_incident_review"]
        self.assertEqual(common["status"],"review_pairs")
        self.assertEqual(common["pairs"],[{"incident_ids":[self.quality[a.radio_id]["incident_id"],
            self.quality[b.radio_id]["incident_id"]],"rf_candidate":"RF05","overlap_mhz":40,
            "window_start":970,"window_end":1000}])
        self.assertEqual(common["group_review"],{"groups":[{"incident_ids":common["pairs"][0]["incident_ids"],
            "pair_count":1,"window_start":970,"window_end":1000}],"withheld_components":0})
        self.assertEqual(common["valid_until"],1010)
        self.assertNotIn(a.radio_id,json.dumps(common))
        self.assertNotIn("fixture:3",json.dumps(common))
        for changes in ({"neighbor_at":969},{"candidate":None},{"target_context":"other"},
                        {"target_until":1000},{"width":20},{"discovery":"passive"}):
            with self.subTest(changes=changes):
                bad={**views,b.radio_id:publication([edge(a,**changes)])}
                self.assertEqual(evaluate(bad)["common_incident_review"]["status"],"not_evaluated")
        self.assertEqual(evaluate({a.radio_id:views[a.radio_id]})["common_incident_review"]["status"],"not_evaluated")
        bad={**views,b.radio_id:publication([edge(a),edge(a,overlap_mhz=20)])}
        self.assertEqual(evaluate(bad)["common_incident_review"]["status"],"not_evaluated")
        self.quality[b.radio_id]["incident_first_at"]=831
        self.assertEqual(evaluate(views)["common_incident_review"]["status"],"not_evaluated")
        self.quality[b.radio_id]["incident_first_at"]=800
        with tempfile.TemporaryDirectory() as root:
            clock=[1000]
            view=DiagnosticView(Store(root,mode="diagnostic"),lambda:clock[0])
            view.publish({"cluster":{"nodes":[{"controller":"w1","load_review":result}]}},[])
            public=view.page()["cluster"]["nodes"][0]["load_review"]
            self.assertEqual(public["common_incident_review"]["pairs"],common["pairs"])
            self.assertEqual(public["common_incident_review"]["group_review"],common["group_review"])
            self.assertNotIn("valid_until",public["common_incident_review"])
            clock[0]=1010
            public=view.page()["cluster"]["nodes"][0]["load_review"]
            self.assertEqual(public["status"],"review_candidate")
            self.assertEqual(public["common_incident_review"],{"status":"not_evaluated","reason":"stale_or_paused"})
            self.assertEqual(common["valid_until"],1010)

    def test_common_pair_from_live_neighbor_and_committed_ledger(self):
        from awqm.quality_ledger import QualityLedger
        from awqm.live_neighbors import LiveNeighbors,NeighborApproval,COMMAND
        from awqm.rf_neighbors import ChannelBlock
        from datetime import datetime,timezone
        a,b=self.radios[0],self.radios[-1]
        a=replace(a,ap_name="AP1",epoch="w1:5GHz:AP:44+")
        b=replace(b,ap_name="AP2",channel=48,epoch="w1:5GHz:AP:48-")
        blocks={("5GHz","44+"):ChannelBlock("5GHz",44,(44,48),True),
                ("5GHz","48-"):ChannelBlock("5GHz",48,(44,48),True)}
        with tempfile.TemporaryDirectory() as root:
            store=Store(root,mode="diagnostic")
            ledger=QualityLedger(store)
            for t in (1000,1180,1360):
                radios=[replace(r,observed_at=t) for r in (a,b)]
                snap=ControllerSnapshot("w1",t,[],[
                    {"name":"AP1","ip":"192.0.2.1","roles":["A"]},
                    {"name":"AP2","ip":"192.0.2.2","roles":["A"]}],[],
                    field_tag=self.tag,field_until=2000,field_connection="fixture:3")
                store.save_batch(radios)
                quality=ledger.evaluate(radios,[snap],t,{r.radio_id:t for r in radios})
            self.assertTrue(all(q["status"]=="PERSISTENT" for q in quality.values()))
            bss=("02:ff:00:01:00:01","02:ff:00:02:00:01")
            frames={"w1":(snap,Reading("show ap bss-table","success",1360,[
                {"bssid":mac,"ap_name":r.ap_name,"ip":f"192.0.2.{i+1}",
                 "band":r.band,"channel":r.channel,"width":"40MHz","service":True}
                for i,(r,mac) in enumerate(zip(radios,bss))],generation=3))}
            neighbors=LiveNeighbors({"w1":NeighborApproval(self.tag,900,1900,True,0,blocks)},
                                    ledger.incidents,key=b"fixture")
            index=neighbors.index(radios,[snap],frames,1360)
            self.assertEqual(set(index),set(bss))
            stamp=datetime.fromtimestamp(1360,timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            for i in (0,1):
                j=1-i;target=radios[j]
                data=[{"bssid":bss[j],"band":target.band,"primary_channel":target.channel,
                       "width_candidate":40,"channel_raw":target.epoch.rsplit(":",1)[-1],
                       "snr":35,"discovery":"active","last_update_raw":stamp}]
                reading=Reading(COMMAND,"success",1365,data,generation=3,target=bss[i])
                neighbors.ingest(reading,"w1",snap,index,quality,1365)
            views=neighbors.publish(radios,[snap],quality,1365)
            self.frame["resource_validation"].update(approved_at=100,until=1900)
            history=ControllerLoadHistory()
            prior_radios=[replace(r,observed_at=400,utilization=20,interference=2,noise=-95) for r in radios]
            prior_quality={r.radio_id:dict(quality[r.radio_id],observed_at=400,status="NORMAL",
                incident_id=None,valid_until=2000) for r in prior_radios}
            self.frame["readings"][CPU]=replace(self.frame["readings"][CPU],observed_at=380,data=42)
            self.frame["readings"][DATAPATH]=replace(self.frame["readings"][DATAPATH],observed_at=400)
            self.assertEqual(review_controller_load("w1",self.frame,replace(snap,observed_at=400),
                prior_radios,prior_quality,400,history)["reason"],"cpu_screen_not_met")
            self.frame["readings"][CPU]=replace(self.frame["readings"][CPU],observed_at=1335,data=70)
            self.frame["readings"][DATAPATH]=replace(self.frame["readings"][DATAPATH],observed_at=1360)
            result=review_controller_load("w1",self.frame,snap,radios,quality,1365,history,
                                          neighbor_views=views)
            self.assertEqual((result["baseline"],result["rf_baseline"]),("observed","observed"))
            common=result["common_incident_review"]
            self.assertEqual(common["status"],"review_pairs")
            ids=sorted(q["incident_id"] for q in quality.values())
            self.assertEqual(common["pairs"][0]["incident_ids"],ids)
            view=DiagnosticView(store,lambda:1365,incidents=ledger.incidents)
            view.publish({"cluster":{"nodes":[{"controller":"w1","load_review":result}]}},
                         [(r.radio_id,r.observed_at) for r in radios],quality=quality,
                         neighbor_views=views,neighbor_enabled=True)
            page=view.page()
            self.assertEqual(page["cluster"]["nodes"][0]["load_review"]["common_incident_review"]["pairs"],
                             common["pairs"])
            self.assertNotIn("fixture:3",json.dumps(page))
            self.assertNotIn(a.radio_id,json.dumps(page))
            self.assertNotIn("fixture:3",json.dumps(view.neighbors(view.token(a.radio_id))))
            group=page["cluster"]["nodes"][0]["load_review"]["common_incident_review"]["group_review"]
            self.assertEqual(group,{"groups":[{"incident_ids":ids,"pair_count":1,
                "window_start":1335,"window_end":1365}],"withheld_components":0})
            for ident in ids:
                self.assertEqual(ledger.incidents.detail(ident)["state"],"PERSISTENT")
            # Exercise the real validated pair -> immutable SQLite parent path.
            from awqm.common_incidents import CommonIncidents,validate_links,backup_matches,held_children
            from awqm.maintenance import verified_backup,restore_new
            from awqm.retention import _incident_reference_holds,readonly
            from pathlib import Path
            from copy import deepcopy
            with tempfile.TemporaryDirectory() as dst:
                p=Path(dst)
                before=verified_backup(store,p/"before",include_aggregates=False)
                self.assertEqual(view.incident_list(1,"all",0,1366,query="parent:"+"f"*32)["total"],0)
                # Reciprocal RF evidence already references both children.
                # Preflight must preserve those existing holds, not erase them.
                with store.lock,store._db(store.root/"core.db") as db:
                    self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='rf_common_incidents'").fetchone())
                    self.assertEqual(held_children(db,set(ids)),set())
                    original_holds=_incident_reference_holds(db,set(ids))
                    self.assertEqual(original_holds,set(ids))
                    original_core=tuple(db.iterdump())
                def assert_preflight_read_only():
                    with store.lock,store._db(store.root/"core.db") as db:
                        self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='rf_common_incidents'").fetchone())
                        self.assertEqual(held_children(db,set(ids)),set())
                        self.assertEqual(_incident_reference_holds(db,set(ids)),original_holds)
                        self.assertEqual(tuple(db.iterdump()),original_core)
                previewer=CommonIncidents(store,initialize=False)
                expected_preview={"status":"checked","evaluated_at":1365,"group_count":1,
                    "eligible_new_groups":1,"existing_groups":0,"withheld_groups":0}
                self.assertEqual(previewer.preview_initial("w1",result,1365),expected_preview)
                self.assertEqual(previewer.preview_initial("w2",result,1365),
                    dict(expected_preview,eligible_new_groups=0,withheld_groups=1))
                self.assertIsNone(previewer.preview_initial("w1",result,common["valid_until"]))
                assert_preflight_read_only()
                # Same operational coordinator path; one bounded preflight per
                # exact observation and no persistence or new retention hold.
                from awqm.engine import Engine
                from unittest.mock import Mock,patch
                preflight_engine=Engine([Mock(controller="w1")],store,quality_ledger=ledger)
                try:
                    self.assertEqual(preflight_engine._preview_common_initial("w1",result,1365),expected_preview)
                    with patch.object(CommonIncidents,"preview_initial",side_effect=AssertionError("duplicate query")):
                        self.assertEqual(preflight_engine._preview_common_initial("w1",result,1365),expected_preview)
                    assert_preflight_read_only()
                    preflight_engine.paused=True
                    self.assertIsNone(preflight_engine._preview_common_initial("w1",result,1365))
                    self.assertEqual(preflight_engine.common_initial_previews,{})
                    preflight_engine.paused=False
                    with patch.object(CommonIncidents,"preview_initial",side_effect=OSError("fixture")):
                        self.assertIsNone(preflight_engine._preview_common_initial("w1",result,1365))
                    self.assertEqual(preflight_engine.error,"OSError")
                    preflight_engine.recover_storage()
                    public=deepcopy(result)
                    public["common_incident_review"]["capture_preview"]=preflight_engine._preview_common_initial("w1",result,1365)
                    preview_view=DiagnosticView(store,lambda:1365,incidents=ledger.incidents)
                    meta={"cluster":{"nodes":[{"controller":"w1","load_review":public}]}}
                    preview_view.publish(meta,[(r.radio_id,r.observed_at) for r in radios],quality=quality)
                    exposed=preview_view.page()["cluster"]["nodes"][0]["load_review"]["common_incident_review"]["capture_preview"]
                    self.assertEqual(exposed,expected_preview)
                    self.assertNotIn(a.radio_id,json.dumps(exposed))
                    preview_view.publish(dict(meta,paused=True),[(r.radio_id,r.observed_at) for r in radios],quality=quality)
                    self.assertEqual(preview_view.page()["cluster"]["nodes"][0]["load_review"],
                                     {"status":"not_evaluated","reason":"stale_or_paused"})
                finally:preflight_engine.close()
                parents=CommonIncidents(store)
                invalid=deepcopy(result)
                invalid["common_incident_review"]["group_review"]["groups"][0]["pair_count"]=2
                self.assertEqual(parents.capture("w1",invalid,1365),[])
                self.assertIsNone(previewer.preview_initial("w1",invalid,1365))
                self.assertEqual(parents.capture("w2",result,1365),[])
                self.assertEqual(parents.capture("w1",result,result["common_incident_review"]["valid_until"]),[])
                # Neighbor evidence is committed five seconds after the
                # Radio observation, at the exact end of the shared window.
                # A revision outside that window or about an older sample
                # must still be rejected, even when capture itself is later.
                with store.lock,store._db(store.root/"core.db") as db:
                    row=db.execute("""SELECT e.revision,e.at,e.evidence FROM rf_incident_events e
                        JOIN rf_incidents i ON i.incident_id=e.incident_id
                        AND i.evidence_rev=e.revision WHERE i.incident_id=?""",(ids[0],)).fetchone()
                    rev,event_at,payload=row
                    self.assertEqual(event_at,1365)
                    self.assertEqual(json.loads(payload)["observed_at"],1360)
                    db.execute("UPDATE rf_incident_events SET at=1366 WHERE incident_id=? AND revision=?",(ids[0],rev))
                self.assertEqual(parents.capture("w1",result,1366),[])
                self.assertEqual(previewer.preview_initial("w1",result,1366),
                    dict(expected_preview,evaluated_at=1366,eligible_new_groups=0,withheld_groups=1))
                with store.lock,store._db(store.root/"core.db") as db:
                    db.execute("UPDATE rf_incident_events SET at=1359 WHERE incident_id=? AND revision=?",(ids[0],rev))
                self.assertEqual(parents.capture("w1",result,1365),[])
                with store.lock,store._db(store.root/"core.db") as db:
                    stale=json.dumps(dict(json.loads(payload),observed_at=1359),sort_keys=True)
                    db.execute("UPDATE rf_incident_events SET at=?,evidence=? WHERE incident_id=? AND revision=?",
                               (event_at,stale,ids[0],rev))
                    db.execute("UPDATE rf_incidents SET evidence=? WHERE incident_id=?",(stale,ids[0]))
                self.assertEqual(parents.capture("w1",result,1365),[])
                with store.lock,store._db(store.root/"core.db") as db:
                    db.execute("UPDATE rf_incident_events SET evidence=? WHERE incident_id=? AND revision=?",(payload,ids[0],rev))
                    db.execute("UPDATE rf_incidents SET evidence=? WHERE incident_id=?",(payload,ids[0]))
                # Valid latest evidence does not establish that the whole
                # prospective member ledger can be restored. Exercise both
                # preflight and the actual capture transaction before a hold
                # is created, then restore the synthetic fixture.
                self.assertGreater(rev,1)
                withheld=dict(expected_preview,eligible_new_groups=0,withheld_groups=1)
                # A matching timestamp and reciprocal RF evidence cannot make
                # a mixed-controller child set a supported durable parent.
                with store.lock,store._db(store.root/"core.db") as db:
                    db.execute("UPDATE rf_incidents SET controller='w2' WHERE incident_id=?", (ids[0],))
                self.assertEqual(previewer.preview_initial("w1", result, 1365), withheld)
                self.assertEqual(parents.capture("w1", result, 1365), [])
                with store.lock,store._db(store.root/"core.db") as db:
                    self.assertEqual(held_children(db, set(ids)), set())
                    db.execute("UPDATE rf_incidents SET controller='w1' WHERE incident_id=?", (ids[0],))
                    db.execute("UPDATE rf_incident_events SET revision=? WHERE incident_id=? AND revision=1",
                               (rev+1,ids[0]))
                self.assertEqual(previewer.preview_initial("w1",result,1365),withheld)
                self.assertEqual(parents.capture("w1",result,1365),[])
                with store.lock,store._db(store.root/"core.db") as db:
                    self.assertEqual(held_children(db,set(ids)),set())
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM rf_common_incidents").fetchone(),(0,))
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM rf_common_incident_children").fetchone(),(0,))
                    db.execute("UPDATE rf_incident_events SET revision=1 WHERE incident_id=? AND revision=?",
                               (ids[0],rev+1))
                    db.execute("INSERT INTO rf_incident_reviews VALUES(?,?,?,?,?,?,?,?)",
                               ("synthetic-preflight",ids[0],rev+1,"fixture",1365,"unknown","fixture","CL01"))
                self.assertEqual(previewer.preview_initial("w1",result,1365),withheld)
                self.assertEqual(parents.capture("w1",result,1365),[])
                with store.lock,store._db(store.root/"core.db") as db:
                    self.assertEqual(held_children(db,set(ids)),set())
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM rf_common_incidents").fetchone(),(0,))
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM rf_common_incident_children").fetchone(),(0,))
                    db.execute("DELETE FROM rf_incident_reviews WHERE request_id=?",("synthetic-preflight",))
                self.assertEqual(previewer.preview_initial("w1",result,1365),expected_preview)
                created=parents.capture("w1",result,1365)
                self.assertEqual(len(created),1)
                self.assertEqual(previewer.preview_initial("w1",result,1365),
                    dict(expected_preview,eligible_new_groups=0,existing_groups=1))
                self.assertEqual(parents.capture("w1",result,1365),created)
                self.assertEqual(CommonIncidents(store).capture("w1",result,1365),created)
                # The authenticated list uses exact verified membership and
                # preserves ordinary time, state and pagination filters.
                query="parent:"+created[0]
                matches=view.incident_list(1,"all",0,1366,query=query,size=1)
                second=view.incident_list(2,"all",0,1366,query=query.upper(),size=1)
                self.assertEqual((matches["total"],second["total"]),(2,2))
                self.assertEqual(sorted([matches["rows"][0]["incident_id"],
                    second["rows"][0]["incident_id"]]),ids)
                self.assertEqual(view.incident_list(1,"closed",0,1366,query=query)["total"],0)
                self.assertEqual(view.incident_list(1,"open",0,1366,query=query)["total"],2)
                self.assertEqual(view.incident_list(1,"all",1361,1366,query=query)["total"],0)
                self.assertEqual(view.incident_list(1,"all",0,1366,query=ids[0])["total"],1)
                self.assertNotIn(a.radio_id,json.dumps(matches))
                for bad in ("parent:","parent:"+created[0][:-1],"parent:' OR 1=1"):
                    with self.assertRaises(ValueError):
                        view.incident_list(1,"all",0,1366,query=bad)
                with store.lock,store._db(store.root/"core.db") as db,readonly(before/"core.db") as old:
                    validate_links(db)
                    self.assertFalse(backup_matches(db,old,ids[0]))
                    self.assertEqual(_incident_reference_holds(db,set(ids)),set(ids))
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM rf_common_incidents").fetchone(),(1,))
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM rf_common_incident_children").fetchone(),(2,))
                    db.execute("UPDATE rf_incident_events SET at=1366 WHERE incident_id=? AND revision=?",(ids[0],rev))
                    with self.assertRaisesRegex(ValueError,"common incident child revision unavailable"):
                        validate_links(db)
                    db.execute("UPDATE rf_incident_events SET at=? WHERE incident_id=? AND revision=?",(event_at,ids[0],rev))
                    validate_links(db)
                # Historical reads and retention/restore must revalidate the
                # original capture contract, not merely trust matching JSON.
                with store.lock,store._db(store.root/"core.db") as db:
                    original=db.execute("SELECT evidence FROM rf_common_incidents WHERE parent_id=?",(created[0],)).fetchone()[0]
                    for changes in ({"cpu_percent":69},{"cpu_percent":True},
                                    {"datapath_max_1s_percent":101},{"datapath_at":1366},
                                    {"cpu_at":1334}):
                        with self.subTest(resource=changes):
                            bad=json.dumps(dict(json.loads(original),**changes),sort_keys=True)
                            db.execute("UPDATE rf_common_incidents SET evidence=? WHERE parent_id=?",(bad,created[0]))
                            with self.assertRaisesRegex(ValueError,"common incident resource evidence invalid"):
                                validate_links(db)
                    db.execute("UPDATE rf_common_incidents SET evidence=? WHERE parent_id=?",(original,created[0]))
                    original_child=db.execute("SELECT radio_id,controller,first_at FROM rf_incidents WHERE incident_id=?",(ids[1],)).fetchone()
                    other_radio=db.execute("SELECT radio_id FROM rf_incidents WHERE incident_id=?",(ids[0],)).fetchone()[0]
                    duplicate_ap=other_radio.rsplit(":",1)[0]+":99"
                    for radio,controller,first in ((duplicate_ap,original_child[1],original_child[2]),
                            (original_child[0],"other-controller",original_child[2]),
                            (original_child[0],original_child[1],0)):
                        with self.subTest(identity=(radio,controller,first)):
                            db.execute("UPDATE rf_incidents SET radio_id=?,controller=?,first_at=? WHERE incident_id=?",
                                       (radio,controller,first,ids[1]))
                            with self.assertRaisesRegex(ValueError,"common incident child identity mismatch"):
                                validate_links(db)
                            db.execute("UPDATE rf_incidents SET radio_id=?,controller=?,first_at=? WHERE incident_id=?",
                                       (*original_child,ids[1]))
                    validate_links(db)
                    bad=json.dumps(dict(json.loads(original),cpu_percent=69),sort_keys=True)
                    db.execute("UPDATE rf_common_incidents SET evidence=? WHERE parent_id=?",(bad,created[0]))
                self.assertEqual(parents.capture("w1",result,1365),[])
                self.assertEqual(previewer.preview_initial("w1",result,1365),
                    dict(expected_preview,eligible_new_groups=0,withheld_groups=1))
                self.assertEqual(view.incident_detail(ids[0])["common_incident_lifecycle"]["status"],"unavailable")
                with self.assertRaisesRegex(RuntimeError,"common incident search unavailable"):
                    view.incident_list(1,"all",0,1366,query=query)
                invalid_backup=verified_backup(store,p/"invalid-resource",include_aggregates=False)
                with store.lock,store._db(store.root/"core.db") as db,readonly(invalid_backup/"core.db") as copy:
                    self.assertFalse(backup_matches(db,copy,ids[0]))
                    db.execute("UPDATE rf_common_incidents SET evidence=? WHERE parent_id=?",(original,created[0]))
                with self.assertRaisesRegex(ValueError,"common incident resource evidence invalid"):
                    restore_new(invalid_backup,p/"invalid-resource-restore")
                self.assertFalse((p/"invalid-resource-restore").exists())
                self.assertEqual(parents.capture("w1",result,1365),created)
                # The authenticated detail path only reports recorded child
                # recovery. It never promotes an open or missing observation.
                def lifecycle():
                    return view.incident_detail(ids[0])["common_incident_lifecycle"]
                self.assertEqual(lifecycle()["status"],"not_all_resolved_observed")
                self.assertEqual(lifecycle()["resolved_count"],0)
                self.assertEqual(lifecycle()["retention"],{"status":"held","recheck_not_before":None})
                self.assertEqual(lifecycle()["parent_id"],created[0])
                expected_prior={"resource":result["baseline_observation"],"rf":result["rf_baseline_observation"]}
                self.assertEqual(lifecycle()["pre_risk_observation"],expected_prior)
                self.assertEqual(view.incident_detail(ids[1])["common_incident_lifecycle"]["pre_risk_observation"],expected_prior)
                # Stored comparisons may not be replayed from a different
                # group or outside the original pre-risk interval.
                with store.lock,store._db(store.root/"core.db") as db:
                    original_prior=db.execute("SELECT evidence FROM rf_common_incidents WHERE parent_id=?",
                                              (created[0],)).fetchone()[0]
                    bad=json.loads(original_prior)
                    bad["pre_risk"]["rf"]["radio_count"]=3
                    db.execute("UPDATE rf_common_incidents SET evidence=? WHERE parent_id=?",
                               (json.dumps(bad),created[0]))
                    with self.assertRaisesRegex(ValueError,"common incident pre-risk comparison invalid"):
                        validate_links(db)
                self.assertIsNone(lifecycle()["pre_risk_observation"])
                with store.lock,store._db(store.root/"core.db") as db:
                    # Legacy parents without the optional comparison remain valid.
                    legacy=json.loads(original_prior)
                    del legacy["pre_risk"]
                    db.execute("UPDATE rf_common_incidents SET evidence=? WHERE parent_id=?",
                               (json.dumps(legacy),created[0]))
                    validate_links(db)
                self.assertIsNone(lifecycle()["pre_risk_observation"])
                with store.lock,store._db(store.root/"core.db") as db:
                    db.execute("UPDATE rf_common_incidents SET evidence=? WHERE parent_id=?",
                               (original_prior,created[0]))
                initial=lifecycle()["initial_observation"]
                self.assertEqual(initial,dict(code="CL01",confidence="low",radio_at=1360,
                    window_start=1335,window_end=1365,pairs=common["pairs"],
                    **{k:result[k] for k in ("cpu_at","cpu_percent","datapath_at",
                        "datapath_max_1s_percent","datapath_max_4s_percent")}))
                self.assertEqual(view.incident_detail(ids[1])["common_incident_lifecycle"]["initial_observation"],initial)
                from awqm.common_incidents import project_initial_observation
                self.assertEqual(project_initial_observation(dict(initial,private="fixture:3"),ids),initial)
                for change in ({"cpu_percent":True},{"window_end":1366},{"pairs":[]},{"radio_at":1366}):
                    self.assertIsNone(project_initial_observation(dict(initial,**change),ids))
                self.assertIsNone(project_initial_observation(initial,ids[:1]))
                with store.lock,store._db(store.root/"core.db") as db:
                    expected_members=[{"incident_id":i,"initial_revision":rev,"resolved_at":None}
                        for i,rev in db.execute("""SELECT child_id,evidence_rev FROM rf_common_incident_children
                            WHERE parent_id=? ORDER BY child_id""",(created[0],))]
                self.assertEqual([m["incident_id"] for m in expected_members],ids)
                self.assertEqual(lifecycle()["members"],expected_members)
                self.assertEqual(view.incident_detail(ids[1])["common_incident_lifecycle"]["members"],expected_members)
                for t in (1420,1480,1540,1600,1660,1720,1780):
                    current=[replace(a,observed_at=t,utilization=20,interference=2,noise=-95),
                             replace(b,observed_at=t,utilization=20 if t>=1600 else 90,
                                     interference=2 if t>=1600 else 30,noise=-95)]
                    store.save_batch(current)
                    current_snap=replace(snap,observed_at=t)
                    current_quality=ledger.evaluate(current,[current_snap],t,
                                    {r.radio_id:t for r in current})
                    self.frame["readings"][CPU]=replace(self.frame["readings"][CPU],observed_at=t-10,data=40)
                    self.frame["readings"][DATAPATH]=replace(self.frame["readings"][DATAPATH],observed_at=t)
                    recovery=review_controller_load("w1",self.frame,current_snap,current,current_quality,t,history)
                    if t<1780:
                        self.assertFalse(parents.capture_recovery("w1",created[0],history,t))
                    if t==1540:
                        partial=lifecycle()
                        self.assertEqual((partial["status"],partial["resolved_count"]),
                                         ("not_all_resolved_observed",1))
                        self.assertEqual(partial["last_resolved_at"],1540)
                        self.assertEqual(sorted(m["resolved_at"] for m in partial["members"]
                                                if m["resolved_at"] is not None),[1540])
                        self.assertEqual([m["initial_revision"] for m in partial["members"]],
                                         [m["initial_revision"] for m in expected_members])
                self.assertEqual(recovery["status"],"recovery_observation")
                # A terminal context change is not RF recovery. Exercise a
                # mixed cohort in this isolated synthetic ledger before the
                # post-recovery comparison is appended, then restore it.
                with store.lock,store._db(store.root/"core.db") as db:
                    child=ids[0]
                    last,end,rev,payload=db.execute("""SELECT last_at,ended_at,evidence_rev,evidence
                        FROM rf_incidents WHERE incident_id=?""",(child,)).fetchone()
                    previous=db.execute("""SELECT evidence FROM rf_incident_events
                        WHERE incident_id=? AND revision=?""",(child,rev-1)).fetchone()[0]
                    lost=json.loads(previous)
                    lost["reason"]="observation_context_changed"
                    lost_payload=json.dumps(lost,sort_keys=True,allow_nan=False)
                    db.execute("""UPDATE rf_incidents SET last_at=?,state='CONTEXT_LOST',evidence=?
                        WHERE incident_id=?""",(lost["observed_at"],lost_payload,child))
                    db.execute("""UPDATE rf_incident_events SET state='CONTEXT_LOST',evidence=?
                        WHERE incident_id=? AND revision=?""",(lost_payload,child,rev))
                mixed=lifecycle()
                self.assertEqual((mixed["status"],mixed["resolved_count"]),("not_all_resolved_observed",1))
                self.assertEqual(mixed["terminal_observation"],{"closed_count":2,
                    "context_lost_count":1,"last_closed_at":1720})
                self.assertEqual(mixed["retention"],{"status":"held","recheck_not_before":1720+365*86400+1})
                from awqm.incident_reports import summary,incident_csv
                import csv,io
                mixed_report=view.incident_detail(ids[0])
                self.assertIn("관측 조건 변경 1개 (정상화 아님)",summary(mixed_report))
                group_row=next(r for r in csv.DictReader(io.StringIO(incident_csv(mixed_report).decode("utf-8-sig")))
                               if r["record_type"]=="common_group")
                self.assertEqual((group_row["common_closed_count"],group_row["common_context_lost_count"],
                                  group_row["common_resolved_count"]),("2","1","1"))
                with store.lock,store._db(store.root/"core.db") as db:
                    self.assertEqual(held_children(db,ids),set(ids))
                    db.execute("UPDATE rf_incident_events SET at=? WHERE incident_id=? AND revision=?",
                               (end+1,child,rev))
                self.assertEqual(lifecycle()["status"],"unavailable")
                with store.lock,store._db(store.root/"core.db") as db:
                    db.execute("""UPDATE rf_incidents SET last_at=?,state='RESOLVED',evidence=?
                        WHERE incident_id=?""",(last,payload,child))
                    db.execute("""UPDATE rf_incident_events SET at=?,state='RESOLVED',evidence=?
                        WHERE incident_id=? AND revision=?""",(end,payload,child,rev))
                self.assertFalse(parents.capture_recovery("w2",created[0],history,1780))
                self.assertFalse(parents.capture_recovery("w1",created[0],history,1781))
                original_cohort=dict(history.recovery["cohort"])
                key=next(iter(original_cohort))
                ctx,_=history.recovery["cohort"][key]
                history.recovery["cohort"][key]=(ctx,"f"*32)
                self.assertFalse(parents.capture_recovery("w1",created[0],history,1780))
                self.assertFalse(CommonIncidents.capture_existing_recovery(store,"w1",history,1780))
                history.recovery["cohort"]=original_cohort
                # The actual coordinator uses the exact private accepted frame,
                # not a caller-selected parent or browser payload.
                from awqm.engine import Engine
                from unittest.mock import Mock,patch
                engine=Engine([Mock(controller="w1")],store,quality_ledger=ledger)
                try:
                    engine.controller_load_history["w1"]=history
                    engine.paused=True
                    self.assertFalse(engine._capture_common_recovery("w1",recovery,1780))
                    engine.paused=False
                    self.assertFalse(engine._capture_common_recovery("w1",dict(recovery,cpu_percent=99),1780))
                    self.assertFalse(engine._capture_common_recovery("w1",recovery,1781))
                    with patch.object(CommonIncidents,"capture_existing_recovery",side_effect=OSError("fixture")):
                        self.assertFalse(engine._capture_common_recovery("w1",recovery,1780))
                    self.assertEqual(engine.error,"OSError")
                    self.assertEqual(engine.common_recovery_attempts,{})
                    self.assertIsNone(lifecycle()["post_recovery_observation"])
                    engine.recover_storage()
                    self.assertTrue(engine._capture_common_recovery("w1",recovery,1780))
                    with patch.object(CommonIncidents,"capture_existing_recovery",side_effect=AssertionError("duplicate write")):
                        self.assertFalse(engine._capture_common_recovery("w1",recovery,1780))
                finally:engine.close()
                self.assertFalse(parents.capture_recovery("w1",created[0],history,1780))
                # Fresh stores must not acquire a new parent table as a side
                # effect of an operational recovery observation.
                with tempfile.TemporaryDirectory() as empty_root:
                    empty=Store(empty_root,mode="diagnostic")
                    self.assertFalse(CommonIncidents.capture_existing_recovery(empty,"w1",history,1780))
                    with empty.lock,empty._db(empty.root/"core.db") as db:
                        self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='rf_common_incidents'").fetchone())
                post=lifecycle()["post_recovery_observation"]
                self.assertEqual((post["first_resolved_at"],post["resolved_at"],post["radio_at"],
                                  post["cpu_percent"]),(1540,1720,1780,40))
                self.assertEqual(CommonIncidents(store).store.root,store.root)
                self.assertEqual(view.incident_detail(ids[1])["common_incident_lifecycle"]["post_recovery_observation"],post)
                with store.lock,store._db(store.root/"core.db") as db:
                    validate_links(db)
                    original_post=db.execute("SELECT evidence FROM rf_common_incidents WHERE parent_id=?",
                                             (created[0],)).fetchone()[0]
                    bad=json.loads(original_post)
                    bad["post_recovery"]["terminal"][0][1]+=1
                    db.execute("UPDATE rf_common_incidents SET evidence=? WHERE parent_id=?",
                               (json.dumps(bad),created[0]))
                    with self.assertRaisesRegex(ValueError,"common incident post-recovery comparison invalid"):
                        validate_links(db)
                self.assertIsNone(lifecycle()["post_recovery_observation"])
                bad_post=verified_backup(store,p/"invalid-post",include_aggregates=False)
                with self.assertRaisesRegex(ValueError,"common incident post-recovery comparison invalid"):
                    restore_new(bad_post,p/"invalid-post-restore")
                with store.lock,store._db(store.root/"core.db") as db:
                    db.execute("UPDATE rf_common_incidents SET evidence=? WHERE parent_id=?",
                               (original_post,created[0]))
                self.assertEqual(lifecycle()["post_recovery_observation"],post)
                from awqm.incident_reports import summary,incident_csv,incident_html
                from awqm.reporting import timestamp
                import csv,io
                def report_rows():
                    return list(csv.DictReader(io.StringIO(incident_csv(
                        view.incident_detail(ids[0])).decode("utf-8-sig"))))
                done=lifecycle()
                self.assertEqual((done["status"],done["child_count"],done["resolved_count"]),
                                 ("all_children_resolved_observed",2,2))
                self.assertEqual((done["first_resolved_at"],done["last_resolved_at"]),(1540,1720))
                self.assertEqual(sorted(m["resolved_at"] for m in done["members"]),[1540,1720])
                self.assertEqual(view.incident_detail(ids[1])["common_incident_lifecycle"],done)
                self.assertEqual(view.incident_list(1,"closed",0,1721,query=query)["total"],2)
                self.assertEqual(view.incident_list(1,"open",0,1721,query=query)["total"],0)
                self.assertEqual(done["terminal_observation"],{"closed_count":2,
                    "context_lost_count":0,"last_closed_at":1720})
                self.assertEqual(done["retention"],{"status":"held","recheck_not_before":1780+365*86400+1})
                self.assertEqual(done["initial_observation"],initial)
                self.assertEqual(done["pre_risk_observation"],expected_prior)
                # A newer operator review extends the minimum boundary;
                # a broken reference cannot establish it. No holds released.
                with store.lock,store._db(store.root/"core.db") as db:
                    terminal_rev=db.execute("SELECT evidence_rev FROM rf_incidents WHERE incident_id=?",
                                            (ids[0],)).fetchone()[0]
                    db.execute("INSERT INTO rf_incident_reviews VALUES(?,?,?,?,?,?,?,?)",
                               ("retention-fixture",ids[0],terminal_rev,"fixture",1800,"inconclusive","other","UNKNOWN"))
                self.assertEqual(lifecycle()["retention"],{"status":"held","recheck_not_before":1800+365*86400+1})
                with store.lock,store._db(store.root/"core.db") as db:
                    db.execute("UPDATE rf_incident_reviews SET evidence_rev=999999 WHERE request_id='retention-fixture'")
                self.assertEqual(lifecycle()["retention"],{"status":"held","recheck_not_before":None})
                with store.lock,store._db(store.root/"core.db") as db:
                    self.assertEqual(_incident_reference_holds(db,set(ids)),set(ids))
                    db.execute("DELETE FROM rf_incident_reviews WHERE request_id='retention-fixture'")
                self.assertEqual(lifecycle(),done)
                report=view.incident_detail(ids[0])
                records=report_rows()
                group_row=next(r for r in records if r["record_type"]=="common_group")
                self.assertEqual(group_row["common_parent_id"],created[0])
                self.assertEqual(group_row["common_resolved_count"],"2")
                self.assertEqual(group_row["common_last_resolved_at_kst"],timestamp(1720))
                members=[r for r in records if r["record_type"]=="common_member"]
                self.assertEqual([r["common_member_id"] for r in members],ids)
                self.assertEqual({r["common_member_resolved_at_kst"] for r in members},
                                 {timestamp(1540),timestamp(1720)})
                self.assertTrue(all(not r["ap_name"] and not r["utilization_percent"]
                                    and r["service_impact"]=="unverified" for r in members))
                comparisons=[r for r in records if r["record_type"]=="common_cl01_comparison"]
                self.assertEqual([r["common_cl01_stage"] for r in comparisons],
                                 ["pre_risk","initial","post_recovery"])
                self.assertTrue(all(r["common_cl01_status"]=="historical_observation"
                                    and r["common_parent_id"]==created[0]
                                    and r["service_impact"]=="unverified"
                                    and not r["ap_name"] and not r["utilization_percent"]
                                    for r in comparisons))
                self.assertEqual(float(comparisons[0]["common_cpu_percent"]),
                                 expected_prior["resource"]["cpu_percent"])
                self.assertEqual(float(comparisons[1]["common_cpu_percent"]),initial["cpu_percent"])
                self.assertEqual(float(comparisons[2]["common_cpu_percent"]),40)
                self.assertEqual(comparisons[2]["common_radio_at_kst"],timestamp(1780))
                self.assertIn("CL01 RF 정상화 이후 과거 관측",summary(report))
                self.assertIn("common_cl01_comparison",incident_html(report).decode("utf-8"))
                from copy import deepcopy
                invalid=deepcopy(report)
                invalid["common_incident_lifecycle"]["post_recovery_observation"]["terminal"][0][2]+=1
                invalid_rows=list(csv.DictReader(io.StringIO(incident_csv(invalid).decode("utf-8-sig"))))
                invalid_post=next(r for r in invalid_rows if r["common_cl01_stage"]=="post_recovery")
                self.assertEqual(invalid_post["common_cl01_status"],"unavailable")
                self.assertFalse(invalid_post["common_cpu_percent"])
                self.assertIn("CL01 RF 정상화 이후 비교 : 미확인",summary(invalid))
                self.assertIn("삭제 승인 아님",summary(report))
                self.assertIn(created[0],incident_html(report).decode("utf-8"))
                for forbidden in (a.radio_id,b.radio_id,"fixture:3"):
                    self.assertNotIn(forbidden,incident_csv(report).decode("utf-8-sig"))
                    self.assertNotIn(forbidden,incident_html(report).decode("utf-8"))
                self.assertEqual(done["service_impact"],"unverified")
                self.assertFalse(done["verified"])
                self.assertNotIn(a.radio_id,json.dumps(done))
                self.assertNotIn(b.radio_id,json.dumps(done))
                self.assertNotIn("fixture:3",json.dumps(done))
                # Even a RESOLVED snapshot cannot prove recovery if its
                # exact terminal event is missing or inconsistent.
                with store.lock,store._db(store.root/"core.db") as db:
                    terminal=db.execute("SELECT evidence_rev,ended_at FROM rf_incidents WHERE incident_id=?",
                                        (ids[0],)).fetchone()
                    db.execute("UPDATE rf_incident_events SET at=? WHERE incident_id=? AND revision=?",
                               (terminal[1]+1,ids[0],terminal[0]))
                self.assertEqual(lifecycle()["status"],"unavailable")
                self.assertIsNone(lifecycle()["resolved_count"])
                self.assertIsNone(lifecycle()["members"])
                self.assertIsNone(lifecycle()["initial_observation"])
                failed_rows=[r for r in report_rows() if r["record_type"].startswith("common_")]
                self.assertEqual(len(failed_rows),1)
                self.assertEqual(failed_rows[0]["common_status"],"unavailable")
                self.assertEqual(failed_rows[0]["common_parent_id"],"")
                self.assertIn("구성원 및 정상화 이력 미표시",summary(view.incident_detail(ids[0])))
                with store.lock,store._db(store.root/"core.db") as db:
                    db.execute("UPDATE rf_incident_events SET at=? WHERE incident_id=? AND revision=?",
                               (terminal[1],ids[0],terminal[0]))
                    self.assertEqual(_incident_reference_holds(db,set(ids)),set(ids))
                    validate_links(db)
                self.assertEqual(lifecycle(),done)
                saved=verified_backup(store,p/"core-saved",include_aggregates=False)
                # Review requires the whole cohort's age, absence of retained
                # raw days and exact backup. Even a match must retain holds.
                from awqm.retention import _common_retirement_reviews,Retention
                boundary=1780+365*86400+1
                def outcome(db,copy,now,days,reason):
                    review=_common_retirement_reviews(db,copy,ids,days,now,1)
                    self.assertEqual(review,{"status":"checked","checked":1,
                        "outcomes":{reason:1},"truncated":False,"retirement_authorized":False})
                with store.lock,store._db(store.root/"core.db") as db,readonly(saved/"core.db") as copy,readonly(before/"core.db") as old:
                    original_dump=tuple(db.iterdump())
                    outcome(db,copy,boundary-1,[],"minimum_age_or_terminal_unconfirmed")
                    outcome(db,copy,boundary,[0],"raw_evidence_present")
                    outcome(db,None,boundary,[],"verified_backup_required")
                    outcome(db,old,boundary,[],"cohort_backup_mismatch")
                    outcome(db,copy,boundary,[],"age_and_backup_matched")
                    self.assertEqual(tuple(db.iterdump()),original_dump)
                    self.assertEqual(held_children(db,ids),set(ids))
                # Actual protected retention pass: no aggregate backup is
                # supplied, so raw evidence and parent records must stay held.
                review_run=Retention(store,p).run(boundary,common_backup_name=saved.name)
                self.assertEqual(review_run["common_parent_review"]["outcomes"],{"raw_evidence_present":1})
                self.assertFalse(review_run["common_parent_review"]["retirement_authorized"])
                self.assertEqual(review_run["incidents_deleted"],0)
                self.assertEqual(review_run["raw_deleted"],[])
                restored=restore_new(saved,p/"restored")
                with store.lock,store._db(store.root/"core.db") as db,readonly(restored/"core.db") as copy:
                    validate_links(copy)
                    self.assertTrue(backup_matches(db,copy,ids[0]))
                # A separately valid restored copy can have different child
                # evidence at exactly the same referenced revision. Matching
                # parent bytes, member IDs and logical validation are not
                # sufficient to prove the raw-day evidence was preserved.
                from awqm.retention import _incident_evidence
                with store.lock,store._db(store.root/"core.db") as db,store._db(restored/"core.db") as copy:
                    peer=ids[1]
                    initial_rev=copy.execute("SELECT evidence_rev FROM rf_common_incident_children WHERE child_id=?",
                                             (peer,)).fetchone()[0]
                    terminal_rev=copy.execute("SELECT evidence_rev FROM rf_incidents WHERE incident_id=?",
                                              (peer,)).fetchone()[0]
                    self.assertNotEqual(initial_rev,terminal_rev)
                    for revision in (initial_rev,terminal_rev):
                        with self.subTest(backup_revision=revision):
                            original=copy.execute("SELECT evidence FROM rf_incident_events WHERE incident_id=? AND revision=?",
                                                  (peer,revision)).fetchone()[0]
                            changed=json.dumps(dict(json.loads(original),backup_fixture_disagreement=True),sort_keys=True)
                            copy.execute("UPDATE rf_incident_events SET evidence=? WHERE incident_id=? AND revision=?",
                                         (changed,peer,revision))
                            if revision==terminal_rev:
                                copy.execute("UPDATE rf_incidents SET evidence=? WHERE incident_id=?",(changed,peer))
                            validate_links(copy)
                            self.assertFalse(backup_matches(db,copy,ids[0]))
                            self.assertFalse(backup_matches(db,copy,peer))
                            self.assertEqual(_incident_evidence(db,copy,1000,1800),"common_incident_backup_mismatch")
                            copy.execute("UPDATE rf_incident_events SET evidence=? WHERE incident_id=? AND revision=?",
                                         (original,peer,revision))
                            if revision==terminal_rev:
                                copy.execute("UPDATE rf_incidents SET evidence=? WHERE incident_id=?",(original,peer))
                            self.assertTrue(backup_matches(db,copy,ids[0]))
                    old_context=copy.execute("SELECT context FROM rf_incidents WHERE incident_id=?",(peer,)).fetchone()[0]
                    copy.execute("UPDATE rf_incidents SET context=? WHERE incident_id=?",("backup-fixture-context",peer))
                    validate_links(copy)
                    self.assertFalse(backup_matches(db,copy,ids[0]))
                    copy.execute("UPDATE rf_incidents SET context=? WHERE incident_id=?",(old_context,peer))
                    self.assertTrue(backup_matches(db,copy,ids[0]))
                    # Even an unreviewed intermediate revision on the peer
                    # is part of the cohort's complete evidence. Neither
                    # matching parent bytes nor an identical damaged ledger
                    # can establish preservation.
                    orphan_rev=1
                    self.assertNotIn(orphan_rev,(initial_rev,terminal_rev))
                    orphan=copy.execute("SELECT * FROM rf_incident_events WHERE incident_id=? AND revision=?",
                                        (peer,orphan_rev)).fetchone()
                    changed=json.dumps(dict(json.loads(orphan[4]),unreviewed_fixture=True),sort_keys=True)
                    copy.execute("UPDATE rf_incident_events SET evidence=? WHERE incident_id=? AND revision=?",
                                 (changed,peer,orphan_rev))
                    validate_links(copy)
                    self.assertFalse(backup_matches(db,copy,ids[0]))
                    self.assertEqual(_incident_evidence(db,copy,1000,1800),"common_incident_backup_mismatch")
                    copy.execute("UPDATE rf_incident_events SET evidence=? WHERE incident_id=? AND revision=?",
                                 (orphan[4],peer,orphan_rev))
                    self.assertTrue(backup_matches(db,copy,ids[0]))
                    for connection in (db,copy):
                        connection.execute("DELETE FROM rf_incident_events WHERE incident_id=? AND revision=?",
                                           (peer,orphan_rev))
                    self.assertFalse(backup_matches(db,copy,ids[0]))
                    for connection in (db,copy):
                        connection.execute("INSERT INTO rf_incident_events VALUES(?,?,?,?,?)",orphan)
                    self.assertTrue(backup_matches(db,copy,ids[0]))
                    # Snapshot drift without changing any parent reference.
                    old_name=copy.execute("SELECT ap_name FROM rf_incidents WHERE incident_id=?",(peer,)).fetchone()[0]
                    copy.execute("UPDATE rf_incidents SET ap_name='fixture-renamed' WHERE incident_id=?",(peer,))
                    self.assertFalse(backup_matches(db,copy,ids[0]))
                    copy.execute("UPDATE rf_incidents SET ap_name=? WHERE incident_id=?",(old_name,peer))
                    self.assertTrue(backup_matches(db,copy,ids[0]))
                    # A review of a non-parent revision on the other child
                    # is also evidence. An unchanged parent or revision count
                    # must not conceal a missing, altered or invalid review.
                    reviewed_rev=1
                    self.assertNotIn(reviewed_rev,(initial_rev,terminal_rev))
                    review=("cohort-review-fixture",peer,reviewed_rev,"fixture",1900,
                            "inconclusive","other_evidence","UNKNOWN")
                    insert="INSERT INTO rf_incident_reviews VALUES(?,?,?,?,?,?,?,?)"
                    db.execute(insert,review)
                    self.assertFalse(backup_matches(db,copy,ids[0]))
                    self.assertFalse(backup_matches(db,copy,peer))
                    self.assertEqual(_incident_evidence(db,copy,1000,1800),"common_incident_backup_mismatch")
                    copy.execute(insert,review)
                    self.assertTrue(backup_matches(db,copy,ids[0]))
                    copy.execute("UPDATE rf_incident_reviews SET reason='conflicting_evidence' WHERE request_id=?",(review[0],))
                    self.assertFalse(backup_matches(db,copy,ids[0]))
                    copy.execute("UPDATE rf_incident_reviews SET reason=? WHERE request_id=?",(review[6],review[0]))
                    original=copy.execute("SELECT evidence FROM rf_incident_events WHERE incident_id=? AND revision=?",
                                          (peer,reviewed_rev)).fetchone()[0]
                    changed=json.dumps(dict(json.loads(original),review_fixture_disagreement=True),sort_keys=True)
                    copy.execute("UPDATE rf_incident_events SET evidence=? WHERE incident_id=? AND revision=?",
                                 (changed,peer,reviewed_rev))
                    validate_links(copy)
                    self.assertFalse(backup_matches(db,copy,ids[0]))
                    copy.execute("UPDATE rf_incident_events SET evidence=? WHERE incident_id=? AND revision=?",
                                 (original,peer,reviewed_rev))
                    self.assertTrue(backup_matches(db,copy,ids[0]))
                    for connection in (db,copy):
                        connection.execute("UPDATE rf_incident_reviews SET evidence_rev=999999 WHERE request_id=?",(review[0],))
                    self.assertFalse(backup_matches(db,copy,ids[0]))
                    for connection in (db,copy):
                        connection.execute("UPDATE rf_incident_reviews SET evidence_rev=? WHERE request_id=?",
                                           (reviewed_rev,review[0]))
                    self.assertTrue(backup_matches(db,copy,ids[0]))
                    self.assertEqual(_incident_reference_holds(db,set(ids)),set(ids))
                    validate_links(db,complete_ledgers=True)
                    db.execute("DELETE FROM rf_incident_events WHERE incident_id=? AND revision=?",
                               (peer,orphan_rev))
                    # Parent references alone still match, but a complete
                    # restored ledger must reject the missing revision.
                    validate_links(db)
                    with self.assertRaisesRegex(ValueError,"common incident member ledger invalid"):
                        validate_links(db,complete_ledgers=True)
                missing=verified_backup(store,p/"missing-member-event",include_aggregates=False)
                from awqm.maintenance import verify
                verify(missing)
                with self.assertRaisesRegex(ValueError,"common incident member ledger invalid"):
                    restore_new(missing,p/"refused-missing-member-event")
                self.assertFalse((p/"refused-missing-member-event").exists())
                verify(missing)
                with store.lock,store._db(store.root/"core.db") as db:
                    db.execute("INSERT INTO rf_incident_events VALUES(?,?,?,?,?)",orphan)
                    db.execute("UPDATE rf_incident_reviews SET evidence_rev=999999 WHERE request_id=?",(review[0],))
                    validate_links(db)
                    with self.assertRaisesRegex(ValueError,"common incident member review invalid"):
                        validate_links(db,complete_ledgers=True)
                broken_review=verified_backup(store,p/"broken-member-review",include_aggregates=False)
                verify(broken_review)
                with self.assertRaisesRegex(ValueError,"common incident member review invalid"):
                    restore_new(broken_review,p/"refused-broken-member-review")
                self.assertFalse((p/"refused-broken-member-review").exists())
                verify(broken_review)
                with store.lock,store._db(store.root/"core.db") as db:
                    db.execute("UPDATE rf_incident_reviews SET evidence_rev=? WHERE request_id=?",
                               (reviewed_rev,review[0]))
                    validate_links(db,complete_ledgers=True)
                    self.assertEqual(_incident_reference_holds(db,set(ids)),set(ids))
                repaired=verified_backup(store,p/"complete-member-ledger",include_aggregates=False)
                self.assertTrue(restore_new(repaired,p/"complete-member-restore").is_dir())
                with store.lock,store._db(store.root/"core.db") as db:
                    db.execute("UPDATE rf_common_incident_children SET evidence_rev=99999 WHERE child_id=?",(ids[0],))
                corrupt=verified_backup(store,p/"corrupt",include_aggregates=False)
                with self.assertRaisesRegex(ValueError,"common incident membership mismatch"):
                    restore_new(corrupt,p/"refused")
                self.assertFalse((p/"refused").exists())

    def test_post_recovery_parent_projection_boundaries(self):
        from awqm.common_incidents import project_post_recovery
        terminal=[["a"*32,4,1300],["b"*32,5,1360]]
        obs=dict(status="recovery_observation",code="CL01",verified=False,service_impact="unverified",
            first_resolved_at=1300,resolved_at=1360,radio_count=2,ap_count=2,
            cpu_at=1630,datapath_at=1660,radio_at=1660,cpu_percent=40,
            datapath_max_1s_percent=25,datapath_max_4s_percent=20)
        expected=dict(obs,terminal=terminal)
        self.assertEqual(project_post_recovery(dict(obs,private="fixture"),terminal,1200,2),expected)
        for changes in ({"cpu_at":1360},{"radio_at":1661},{"cpu_at":1629},
                        {"resolved_at":1359},{"first_resolved_at":1301},
                        {"radio_count":3},{"cpu_percent":True},{"cpu_percent":float("nan")},
                        {"verified":True},{"service_impact":"confirmed"}):
            self.assertIsNone(project_post_recovery(dict(obs,**changes),terminal,1200,2))
        self.assertIsNone(project_post_recovery(obs,terminal,1300,2))
        self.assertIsNone(project_post_recovery(obs,terminal,1200,3))

    def test_pre_risk_parent_projection_boundaries(self):
        from awqm.common_incidents import project_pre_risk
        resource=dict(risk_first_at=1000,cpu_at=670,datapath_at=700,cpu_percent=42,
                      datapath_max_1s_percent=25,datapath_max_4s_percent=20)
        rf=dict(radio_at=700,radio_count=2,prior_positive_risk_radio_count=0,
                prior_policy_normal_radio_count=2,current_positive_risk_radio_count=2)
        self.assertEqual(project_pre_risk(dict(resource,private="fixture"),rf,1000,2),
                         {"resource":resource,"rf":rf})
        for changes in ({"cpu_at":669},{"datapath_at":701},{"risk_first_at":999},
                        {"cpu_percent":True},{"cpu_percent":float("nan")}):
            self.assertIsNone(project_pre_risk(dict(resource,**changes),rf,1000,2))
        for changes in ({"radio_at":669},{"radio_count":3},{"prior_positive_risk_radio_count":1},
                        {"current_positive_risk_radio_count":1},{"prior_policy_normal_radio_count":True}):
            self.assertIsNone(project_pre_risk(resource,dict(rf,**changes),1000,2))
        self.assertIsNone(project_pre_risk(resource,rf,1000,3))

    def test_common_retention_preview_boundaries(self):
        import sqlite3
        from awqm.common_incidents import _retention_preview,MAX_INT,RETENTION_SECONDS
        from contextlib import closing
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript("""CREATE TABLE rf_incident_reviews(incident_id TEXT,evidence_rev INTEGER,at INTEGER);
                CREATE TABLE rf_incident_events(incident_id TEXT,revision INTEGER,at INTEGER);""")
            children=[("a",1),("b",1)]
            self.assertEqual(_retention_preview(db,children,100),100+RETENTION_SECONDS+1)
            db.execute("INSERT INTO rf_incident_events VALUES('a',2,90)")
            db.execute("INSERT INTO rf_incident_reviews VALUES('a',2,99)")
            self.assertEqual(_retention_preview(db,children,100),100+RETENTION_SECONDS+1)
            db.execute("UPDATE rf_incident_reviews SET at=101")
            self.assertEqual(_retention_preview(db,children,100),101+RETENTION_SECONDS+1)
            # An older invalid reference is not hidden by a newer valid review.
            db.execute("INSERT INTO rf_incident_reviews VALUES('a',999,99)")
            self.assertIsNone(_retention_preview(db,children,100))
            db.execute("UPDATE rf_incident_reviews SET evidence_rev=2 WHERE at=99")
            self.assertEqual(_retention_preview(db,children,100),101+RETENTION_SECONDS+1)
            db.execute("UPDATE rf_incident_reviews SET at=89")
            self.assertIsNone(_retention_preview(db,children,100))
            db.execute("UPDATE rf_incident_reviews SET at='bad'")
            self.assertIsNone(_retention_preview(db,children,100))
            self.assertIsNone(_retention_preview(db,children,MAX_INT))
            self.assertIsNone(_retention_preview(db,children,None))

    def test_attestation_generation_and_current_quality_are_required(self):
        self.frame["_field_connection"]="fixture:4"
        self.assertEqual(self.review()["reason"],"matching_attestation_required")
        self.frame["_field_connection"]="fixture:3"
        self.frame["_resource_radio_tag"]="different"
        self.assertEqual(self.review()["reason"],"matching_attestation_required")
        self.frame["_resource_radio_tag"]=self.tag
        old=self.frame["readings"][DATAPATH]
        self.frame["readings"][DATAPATH]=replace(old,generation=4)
        self.assertEqual(self.review()["reason"],"resource_evidence_required")
        self.frame["readings"][DATAPATH]=old
        q=self.quality[self.radios[-1].radio_id]
        for key,value in (("observed_at",999),("valid_until",1000),("status","RECOVERING"),("approval","different"),("incident_id",None)):
            with self.subTest(key=key):
                self.quality[self.radios[-1].radio_id]=dict(q,**{key:value})
                self.assertEqual(self.review()["reason"],"distinct_persistent_aps_required")
        self.quality[self.radios[-1].radio_id]=q
        self.assertEqual(self.review(self.radios[:2]+[replace(self.radios[-1],utilization=10,interference=0)])["reason"],"distinct_persistent_aps_required")
        self.frame["resource_validation"]["cpu_ids"]=(1,)
        self.assertEqual(self.review()["reason"],"resource_evidence_required")
    def test_current_window_contrary_observations_are_limited_and_attested(self):
        def normal(ap,physical):
            r=replace(self.radio(ap,physical),utilization=20,interference=2,noise=-95)
            self.quality[r.radio_id]={"scope":"local_operator_attested_radio","status":"NORMAL",
                "incident_id":None,"observed_at":1000,"approval":self.tag[:12],"valid_until":1005}
            return r
        other=[normal(3,0),normal(3,1),normal(4,0)]
        same=normal(1,2)
        self.assertEqual(self.review()["counter_evidence"],{"status":"not_observed","other_ap_count":0,"normal_radio_count":0})
        self.assertEqual(self.review(self.radios+[same])["counter_evidence"]["status"],"not_observed")
        result=self.review(self.radios+other+[same])
        self.assertEqual(result["counter_evidence"],{"status":"observed","other_ap_count":2,"normal_radio_count":3})
        self.assertEqual((result["confidence"],result["valid_until"]),("low",1005))
        self.assertFalse(result["verified"])
        self.assertNotIn("00:11",json.dumps(result))
        r=other[-1];q=self.quality[r.radio_id]
        for key,value in (("approval","other"),("observed_at",999),("valid_until",1000),
                          ("status","UNKNOWN"),("incident_id","open"),("scope","other")):
            with self.subTest(key=key):
                self.quality[r.radio_id]=dict(q,**{key:value})
                self.assertEqual(self.review(self.radios+other)["counter_evidence"]["other_ap_count"],1)
        self.quality[r.radio_id]=q
        self.assertEqual(self.review(self.radios+other[:2]+[replace(r,utilization=50)])["counter_evidence"]["other_ap_count"],1)
        self.assertEqual(self.review(self.radios+other[:2]+[replace(r,controller="w2")])["counter_evidence"]["other_ap_count"],1)
        with tempfile.TemporaryDirectory() as root:
            clock=[1000]
            view=DiagnosticView(Store(root,mode="diagnostic"),lambda:clock[0])
            view.publish({"cluster":{"nodes":[{"controller":"w1","load_review":result}]}},[])
            self.assertEqual(view.page()["cluster"]["nodes"][0]["load_review"]["counter_evidence"],result["counter_evidence"])
            clock[0]=1005
            self.assertEqual(view.page()["cluster"]["nodes"][0]["load_review"]["status"],"not_evaluated")
    def test_pre_risk_resource_pair_exact_window_and_scope(self):
        history=ControllerLoadHistory()
        self.frame["resource_validation"].update(approved_at=100,until=3000)
        def at(t,cpu=70,skew=30):
            self.now=t
            self.snapshot=replace(self.snapshot,observed_at=t,field_until=3000)
            self.frame["readings"][CPU]=replace(self.frame["readings"][CPU],observed_at=t-skew,data=cpu)
            self.frame["readings"][DATAPATH]=replace(self.frame["readings"][DATAPATH],observed_at=t)
            radios=[replace(r,observed_at=t) for r in self.radios]
            quality={r.radio_id:dict(self.quality[r.radio_id],observed_at=t,valid_until=3000,
                        incident_first_at=1600 if i<2 else 1660) for i,r in enumerate(radios)}
            return review_controller_load("w1",self.frame,self.snapshot,radios,quality,t,history)
        # Earlier eligible pair, exact upper boundary and pair outside it.
        self.assertEqual(at(730,20)["reason"],"cpu_screen_not_met")
        self.assertEqual(at(1300,42)["reason"],"cpu_screen_not_met")
        self.assertEqual(at(1301,10)["reason"],"cpu_screen_not_met")
        result=at(2000)
        self.assertEqual(result["baseline"],"observed")
        self.assertEqual(result["baseline_observation"],{"cpu_at":1270,"cpu_percent":42,
            "datapath_at":1300,"datapath_max_1s_percent":25,"datapath_max_4s_percent":20,"risk_first_at":1600})
        self.assertEqual(result["confidence"],"low")
        self.assertNotIn("fixture",json.dumps(result))
        radios=[replace(r,observed_at=2000) for r in self.radios]
        quality={r.radio_id:dict(self.quality[r.radio_id],observed_at=2000,valid_until=3000,
                  incident_first_at=1600 if i<2 else None) for i,r in enumerate(radios)}
        missing=review_controller_load("w1",self.frame,self.snapshot,radios,quality,2000,history)
        self.assertEqual(missing["baseline"],"unavailable")
        with tempfile.TemporaryDirectory() as root:
            view=DiagnosticView(Store(root,mode="diagnostic"),lambda:2000)
            view.publish({"cluster":{"nodes":[{"controller":"w1","load_review":result}]}},[])
            self.assertEqual(view.page()["cluster"]["nodes"][0]["load_review"]["baseline_observation"],
                             result["baseline_observation"])
        self.frame["_field_connection"]="fixture:4"
        self.snapshot=replace(self.snapshot,field_connection="fixture:4")
        self.assertEqual(at(2060)["baseline"],"unavailable")
        self.assertTrue(all(k[0]>=2030 for k in history.pairs))
        history.clear()
        self.assertFalse(history.pairs)

    def test_history_bounds_clock_and_inventory(self):
        history=ControllerLoadHistory()
        history.context(("scope",),2000)
        dp={"observed_at":1000,"data":{"rows":[{"id":0,"type":"FP"}],
             "max_1s_percent":25,"max_4s_percent":20}}
        for t in range(1000,1300):
            history.record(t,30,dict(dp,observed_at=t))
        self.assertEqual(len(history.pairs),history.MAX_PAIRS)
        history.context(("scope",),4000)
        self.assertFalse(history.pairs)
        history.record(3990,30,dict(dp,observed_at=3990))
        history.context(("scope",),3999)
        self.assertFalse(history.pairs)
        history.record(3990,30,dict(dp,observed_at=3990))
        changed={"observed_at":3999,"data":dict(dp["data"],rows=[{"id":0,"type":"SP"}])}
        history.record(3999,35,changed)
        self.assertEqual(list(history.pairs),[(3999,3999)])
        history.record(3999,36,changed)
        self.assertIsNone(history.before_risk([4299],4300))

    def test_independent_resource_timestamp_conflicts_block_replayed_pairs(self):
        history=ControllerLoadHistory()
        history.context(("scope",),1200)
        rows=[{"id":0,"type":"FP","percent_1s":25,"percent_4s":20},
              {"id":1,"type":"FP","percent_1s":10,"percent_4s":5}]
        def dp(at,other=10):
            return {"observed_at":at,"data":{"rows":[rows[0],dict(rows[1],percent_1s=other)],
                "max_1s_percent":25,"max_4s_percent":20}}
        self.assertTrue(history.record(1000,40,dp(1010)))
        self.assertTrue(history.record(1000,40,dp(1020)))
        self.assertFalse(history.record(1000,41,dp(1030)))
        self.assertFalse(history.pairs)
        self.assertIsNone(history.before_risk([1400],1400))
        self.assertFalse(history.record(1000,40,dp(1040)))
        self.assertFalse(history.record(1040,40,dp(1030)))
        self.assertTrue(history.record(1040,40,dp(1050)))
        self.assertTrue(history.record(1045,41,dp(1050)))
        # Same Datapath timestamp and same maxima but contradictory CPU row.
        self.assertFalse(history.record(1049,42,dp(1050,other=11)))
        self.assertFalse(history.record(1060,42,dp(1050)))
        self.assertTrue(history.record(1060,42,dp(1070)))
        public=history.before_risk([1400],1400)
        self.assertEqual(public["cpu_at"],1060)
        self.assertNotIn("_datapath_fingerprint",public)
        history.context(("changed",),1200)
        self.assertTrue(history.record(1000,40,dp(1010)))

    def test_live_review_withholds_conflicting_resource_and_requires_fresh_pair(self):
        history=ControllerLoadHistory()
        self.frame["resource_validation"].update(approved_at=100,until=3000)
        def at(t,cpu_at,cpu_value,dp_at):
            snapshot=replace(self.snapshot,observed_at=t,field_until=3000)
            self.frame["readings"][CPU]=replace(self.frame["readings"][CPU],observed_at=cpu_at,data=cpu_value)
            self.frame["readings"][DATAPATH]=replace(self.frame["readings"][DATAPATH],observed_at=dp_at)
            radios=[replace(r,observed_at=t) for r in self.radios]
            quality={r.radio_id:dict(self.quality[r.radio_id],observed_at=t,valid_until=3000,
                                     incident_first_at=900) for r in radios}
            return review_controller_load("w1",self.frame,snapshot,radios,quality,t,history)
        self.assertEqual(at(1000,990,70,1000)["status"],"review_candidate")
        conflict=at(1010,990,71,1010)
        self.assertEqual(conflict,{"status":"not_evaluated","reason":"resource_observation_conflict"})
        self.assertEqual(at(1015,990,70,1015),conflict)
        self.assertEqual(at(1020,1010,70,1020),conflict)
        result=at(1030,1020,70,1030)
        self.assertEqual(result["status"],"review_candidate")
        self.assertEqual(result["baseline"],"unavailable")
        with tempfile.TemporaryDirectory() as root:
            view=DiagnosticView(Store(root,mode="diagnostic"),lambda:1010)
            view.publish({"cluster":{"nodes":[{"controller":"w1","load_review":conflict}]}},[])
            self.assertEqual(view.page()["cluster"]["nodes"][0]["load_review"],conflict)
        # An approval lifetime or reading generation change starts a new
        # bounded segment; it must not reuse the previous resource history.
        self.frame["resource_validation"]["until"]=2900
        self.assertEqual(at(1040,1035,70,1040)["status"],"review_candidate")
        self.assertEqual(list(history.pairs),[(1035,1040)])
        for command in (CPU,DATAPATH):
            self.frame["readings"][command]=replace(self.frame["readings"][command],generation=4)
        self.assertEqual(at(1050,1045,70,1050)["status"],"review_candidate")
        self.assertEqual(list(history.pairs),[(1045,1050)])

    def test_publication_masks_expired_candidate_without_mutating_evidence(self):
        self.quality[self.radios[-1].radio_id]["valid_until"]=1002
        candidate=self.review()
        clock=[1000]
        with tempfile.TemporaryDirectory() as root:
            view=DiagnosticView(Store(root,mode="diagnostic"),lambda:clock[0])
            view.publish({"cluster":{"nodes":[{"controller":"w1","load_review":candidate}]}},[])
            row=view.page()["cluster"]["nodes"][0]["load_review"]
            self.assertEqual(row["status"],"review_candidate")
            self.assertNotIn("valid_until",row)
            clock[0]=1002
            self.assertEqual(view.page()["cluster"]["nodes"][0]["load_review"],{"status":"not_evaluated","reason":"stale_or_paused"})
            self.assertEqual(candidate["valid_until"],1002)

    def test_exact_prior_radio_cohort_comparison(self):
        self.frame["resource_validation"].update(approved_at=100,until=3000)
        def evaluate(history,t,prior=False,missing=False,changed=False,skew=30):
            snapshot=replace(self.snapshot,observed_at=t,field_until=3000)
            self.frame["readings"][CPU]=replace(self.frame["readings"][CPU],
                observed_at=t-skew,data=42 if prior else 82)
            self.frame["readings"][DATAPATH]=replace(self.frame["readings"][DATAPATH],observed_at=t)
            radios=[replace(r,observed_at=t,epoch="different" if changed and i==0 else r.epoch,
                utilization=20 if prior and i<2 else 90,
                interference=2 if prior and i<2 else 30) for i,r in enumerate(self.radios)]
            if missing:radios=radios[:-1]
            quality={r.radio_id:dict(self.quality[r.radio_id],observed_at=t,valid_until=3000,
                status="NORMAL" if prior and i<2 else "PERSISTENT",
                incident_id=None if prior and i<2 else "private",incident_first_at=1600)
                for i,r in enumerate(radios)}
            return review_controller_load("w1",self.frame,snapshot,radios,quality,t,history)
        history=ControllerLoadHistory()
        self.assertEqual(evaluate(history,1300,prior=True)["reason"],"cpu_screen_not_met")
        result=evaluate(history,2000)
        self.assertEqual(result["rf_baseline"],"observed")
        self.assertEqual(result["rf_baseline_observation"],{"radio_at":1300,"radio_count":3,
            "prior_positive_risk_radio_count":1,"prior_policy_normal_radio_count":2,
            "current_positive_risk_radio_count":3})
        self.assertEqual(result["confidence"],"low")
        self.assertNotIn("00:11",json.dumps(result));self.assertNotIn("private",json.dumps(result))
        with tempfile.TemporaryDirectory() as root:
            clock=[2000]
            view=DiagnosticView(Store(root,mode="diagnostic"),lambda:clock[0])
            view.publish({"cluster":{"nodes":[{"controller":"w1","load_review":result}]}},[])
            self.assertEqual(view.page()["cluster"]["nodes"][0]["load_review"]["rf_baseline_observation"],
                             result["rf_baseline_observation"])
            # The publication TTL (20 s) is independent of the candidate
            # evidence lifetime. Exercise both boundaries without relaxing either.
            self.assertGreater(result["valid_until"],2021)
            clock[0]=2020
            self.assertEqual(view.page()["cluster"]["nodes"][0]["load_review"]["rf_baseline_observation"],
                             result["rf_baseline_observation"])
            clock[0]=2021
            stale=view.page()
            self.assertFalse(stale["available"])
            self.assertIsNone(stale["cluster"])
            # The coordinator may republish the same still-valid evidence.
            # Keep the publication fresh to isolate the evidence expiry guard.
            clock[0]=result["valid_until"]-1
            view.publish({"cluster":{"nodes":[{"controller":"w1","load_review":result}]}},[])
            self.assertEqual(view.page()["cluster"]["nodes"][0]["load_review"]["rf_baseline_observation"],
                             result["rf_baseline_observation"])
            clock[0]=result["valid_until"]
            expired=view.page()
            self.assertTrue(expired["available"])
            self.assertEqual(expired["cluster"]["nodes"][0]["load_review"],
                             {"status":"not_evaluated","reason":"stale_or_paused"})
            self.assertEqual(result["rf_baseline"],"observed")
            self.assertEqual(result["rf_baseline_observation"]["radio_count"],3)
        # Same resource comparison remains available, but do not substitute
        # an older apparently favorable cohort for a missing or changed one.
        for mode in ("missing","changed","outside"):
            with self.subTest(mode=mode):
                history=ControllerLoadHistory()
                evaluate(history,1260,prior=True)
                evaluate(history,1300 if mode!="outside" else 1301,prior=True,
                         missing=mode=="missing",changed=mode=="changed")
                if mode=="outside":
                    # Use a fresh history containing only a pair outside the
                    # five-minute upper boundary.
                    history=ControllerLoadHistory()
                    evaluate(history,1301,prior=True)
                result=evaluate(history,2000)
                self.assertEqual(result["rf_baseline"],"unavailable")
                self.assertIsNone(result["rf_baseline_observation"])
                self.assertEqual(result["confidence"],"low")

    def test_radio_history_bounds_alignment_conflict_and_scope(self):
        history=ControllerLoadHistory()
        history.context(("scope",),1400)
        prior={"private-radio":("epoch","5GHz",44,False,True)}
        current={"private-radio":("epoch","5GHz",44,True,False)}
        baseline={"risk_first_at":1600,"cpu_at":1270,"datapath_at":1300}
        self.assertTrue(history.record_radio_snapshot(1269,prior))
        self.assertIsNone(history.before_risk_radio(baseline,current))
        self.assertTrue(history.record_radio_snapshot(1270,prior))
        self.assertEqual(history.before_risk_radio(baseline,current)["radio_at"],1270)
        self.assertTrue(history.record_radio_snapshot(1300,prior))
        self.assertEqual(history.before_risk_radio(baseline,current)["radio_at"],1300)
        self.assertFalse(history.record_radio_snapshot(1300,current))
        self.assertFalse(history.radio_frames)
        self.assertFalse(history.record_radio_snapshot(1299,prior))
        self.assertTrue(history.record_radio_snapshot(1301,prior))
        self.assertIsNone(history.before_risk_radio(baseline,current))
        for t in range(1302,1400):history.record_radio_snapshot(t,prior)
        self.assertEqual(len(history.radio_frames),history.MAX_RADIO_FRAMES)
        self.assertFalse(history.record_radio_snapshot(1400,{str(i):prior["private-radio"]
            for i in range(history.MAX_RADIOS_PER_FRAME+1)}))
        self.assertFalse(history.radio_frames)
        history.context(("changed",),1400)
        self.assertTrue(history.record_radio_snapshot(1300,prior))
        history.context(("changed",),3200)
        self.assertFalse(history.radio_frames)

    def test_current_radio_conflicts_withhold_candidate_and_block_replay(self):
        history=ControllerLoadHistory()
        self.frame["resource_validation"].update(approved_at=100,until=3000)
        def at(t,mode="valid",h=history):
            snapshot=replace(self.snapshot,observed_at=t,field_until=3000)
            self.frame["readings"][CPU]=replace(self.frame["readings"][CPU],observed_at=t-10,data=82)
            self.frame["readings"][DATAPATH]=replace(self.frame["readings"][DATAPATH],observed_at=t)
            radios=[replace(r,observed_at=t) for r in self.radios]
            quality={r.radio_id:dict(self.quality[r.radio_id],observed_at=t,valid_until=3000,
                                     incident_first_at=900) for r in radios}
            if mode=="duplicate":radios.append(radios[0])
            if mode=="duplicate_conflict":radios.append(replace(radios[0],utilization=91))
            if mode=="changed":radios[0]=replace(radios[0],utilization=91)
            return review_controller_load("w1",self.frame,snapshot,radios,quality,t,h)
        blocked={"status":"not_evaluated","reason":"radio_observation_unusable"}
        first=at(1000)
        self.assertEqual(first["status"],"review_candidate")
        self.assertEqual(at(1000,"duplicate"),first)
        # Conflicting observations in the same risk bucket are not equivalent.
        self.assertEqual(at(1000,"changed"),blocked)
        self.assertFalse(history.radio_frames)
        self.assertEqual(at(1000),blocked)
        self.assertEqual(at(1010,"duplicate_conflict"),blocked)
        self.assertEqual(at(1010),blocked)
        self.assertEqual(at(1020)["status"],"review_candidate")
        self.assertEqual(at(1020)["rf_baseline"],"unavailable")
        # The same-frame check is also enforced without optional history.
        self.assertEqual(at(1030,"duplicate_conflict",None),blocked)
        self.assertEqual(at(1030,"duplicate",None)["radio_count"],3)
        with tempfile.TemporaryDirectory() as root:
            view=DiagnosticView(Store(root,mode="diagnostic"),lambda:1030)
            view.publish({"cluster":{"nodes":[{"controller":"w1","load_review":blocked}]}},[])
            self.assertEqual(view.page()["cluster"]["nodes"][0]["load_review"],blocked)
            self.assertNotIn("00:11",json.dumps(view.page()["cluster"]))

    def test_over_capacity_radio_frame_cannot_be_a_partial_cause_candidate(self):
        from unittest.mock import patch
        history=ControllerLoadHistory()
        with patch.object(ControllerLoadHistory,"MAX_RADIOS_PER_FRAME",2):
            self.assertEqual(self.review(),{"status":"not_evaluated","reason":"radio_observation_unusable"})
            result=review_controller_load("w1",self.frame,self.snapshot,self.radios,self.quality,self.now,history)
            self.assertEqual(result,{"status":"not_evaluated","reason":"radio_observation_unusable"})
            self.assertFalse(history.radio_frames)
        # Same frame must not be accepted once discarded.
        self.assertEqual(review_controller_load("w1",self.frame,self.snapshot,self.radios,self.quality,self.now,history),result)

    def test_same_cohort_after_recovery_with_real_ledger(self):
        from awqm.quality_ledger import QualityLedger
        history=ControllerLoadHistory()
        self.frame["resource_validation"].update(approved_at=100,until=3000)
        with tempfile.TemporaryDirectory() as root:
            store=Store(root,mode="diagnostic")
            ledger=QualityLedger(store)
            def at(t,risk):
                snapshot=replace(self.snapshot,observed_at=t,field_until=3000)
                self.frame["readings"][CPU]=replace(self.frame["readings"][CPU],observed_at=t-10,data=82 if risk else 40)
                self.frame["readings"][DATAPATH]=replace(self.frame["readings"][DATAPATH],observed_at=t)
                radios=[replace(r,observed_at=t,utilization=90 if risk else 20,
                    interference=30 if risk else 2,noise=-95) for r in self.radios]
                for r in radios:store.save(r)
                q=ledger.evaluate(radios,[snapshot],t,{r.radio_id:t for r in radios})
                return review_controller_load("w1",self.frame,snapshot,radios,q,t,history)
            for t in (1000,1060):self.assertEqual(at(t,True)["status"],"not_evaluated")
            candidate=at(1120,True)
            self.assertEqual(candidate["status"],"review_candidate")
            for t in (1180,1240,1300):self.assertEqual(at(t,False)["status"],"not_evaluated")
            self.assertEqual(at(1300,False)["status"],"not_evaluated")
            result=at(1360,False)
            self.assertEqual((result["status"],result["resolved_at"],result["radio_count"]),
                ("recovery_observation",1300,3))
            self.assertEqual((result["risk_observation"]["cpu_percent"],result["cpu_percent"]),(82,40))
            self.assertEqual(result["risk_observation"]["radio_at"],1120)
            self.assertFalse(result["verified"])
            self.assertNotIn("00:11",json.dumps(result))
            self.assertNotIn("private",json.dumps(result))
            clock=[1360]
            view=DiagnosticView(store,lambda:clock[0])
            view.publish({"cluster":{"nodes":[{"controller":"w1","load_review":result}]}},[])
            self.assertEqual(view.page()["cluster"]["nodes"][0]["load_review"]["status"],"recovery_observation")
            # Refresh the publication separately from the evidence expiry.
            clock[0]=result["valid_until"]-1
            view.publish({"cluster":{"nodes":[{"controller":"w1","load_review":result}]}},[])
            self.assertEqual(view.page()["cluster"]["nodes"][0]["load_review"]["status"],"recovery_observation")
            clock[0]+=1
            self.assertEqual(view.page()["cluster"]["nodes"][0]["load_review"]["reason"],"stale_or_paused")
            for t in (1420,1480,1540,1600):
                self.assertEqual(at(t,False)["status"],"recovery_observation")
            self.assertEqual(at(1601,False)["status"],"not_evaluated")

    def test_recovery_rejects_missing_staggered_changed_or_new_incidents(self):
        self.frame["resource_validation"].update(approved_at=100,until=3000)
        def at(h,t,status,mode=None,resource_offset=10):
            snapshot=replace(self.snapshot,observed_at=t,field_until=3000,field_profile="standard")
            self.frame["readings"][CPU]=replace(self.frame["readings"][CPU],
                observed_at=t-resource_offset,data=82 if status=="PERSISTENT" else 40)
            self.frame["readings"][DATAPATH]=replace(self.frame["readings"][DATAPATH],observed_at=t)
            radios=[replace(r,observed_at=t,utilization=90 if status=="PERSISTENT" else 20,
                    interference=30 if status=="PERSISTENT" else 2,noise=-95,
                    epoch="changed" if mode=="epoch" and i==0 else r.epoch) for i,r in enumerate(self.radios)]
            if mode=="missing":radios=radios[:-1]
            quality={r.radio_id:dict(self.quality[r.radio_id],observed_at=t,valid_until=3000,
                status=("RECOVERING" if mode=="staggered" and i==0 else status),
                incident_id=None if status=="NORMAL" else ("%032x"%(i+1)),
                incident_first_at=900) for i,r in enumerate(radios)}
            if mode=="new":quality[radios[0].radio_id]["incident_id"]="f"*32
            return review_controller_load("w1",self.frame,snapshot,radios,quality,t,h)
        for mode in ("missing","staggered","epoch","new"):
            with self.subTest(mode=mode):
                h=ControllerLoadHistory()
                self.assertEqual(at(h,1000,"PERSISTENT")["status"],"review_candidate")
                self.assertEqual(at(h,1060,"RESOLVED",mode)["status"],"not_evaluated")
                if mode!="staggered":self.assertIsNone(h.recovery)
                # A partially resolved cohort must never infer the missing
                # explicit RESOLVED event from a later NORMAL sample.
                self.assertEqual(at(h,1120,"NORMAL")["status"],"not_evaluated")
                self.assertIsNone(h.recovery)
        h=ControllerLoadHistory()
        self.assertEqual(at(h,1000,"PERSISTENT")["status"],"review_candidate")
        self.assertEqual(at(h,1060,"RESOLVED")["status"],"not_evaluated")
        # A cached CPU reading at the resolution boundary is not post-risk.
        self.assertEqual(at(h,1080,"NORMAL",resource_offset=20)["status"],"not_evaluated")
        self.assertEqual(at(h,1090,"NORMAL")["status"],"recovery_observation")
        self.assertEqual(at(h,1190,"NORMAL")["status"],"not_evaluated")
        self.assertIsNone(h.recovery)

    def test_staggered_recovery_preserves_original_cohort_with_real_ledger(self):
        from awqm.quality_ledger import QualityLedger
        history=ControllerLoadHistory()
        self.frame["resource_validation"].update(approved_at=100,until=3000)
        with tempfile.TemporaryDirectory() as root:
            store=Store(root,mode="diagnostic")
            ledger=QualityLedger(store)
            def at(t,risk_indices,cpu,dp_offset=0):
                snapshot=replace(self.snapshot,observed_at=t,field_until=3000,
                    field_profile="standard")
                self.frame["readings"][CPU]=replace(self.frame["readings"][CPU],
                    observed_at=t-10,data=cpu)
                self.frame["readings"][DATAPATH]=replace(self.frame["readings"][DATAPATH],
                    observed_at=t+dp_offset)
                radios=[replace(r,observed_at=t,utilization=90 if i in risk_indices else 20,
                    interference=30 if i in risk_indices else 2,noise=-95)
                    for i,r in enumerate(self.radios)]
                for r in radios:store.save(r)
                q=ledger.evaluate(radios,[snapshot],t+dp_offset,{r.radio_id:t for r in radios})
                return review_controller_load("w1",self.frame,snapshot,radios,q,t+dp_offset,history)
            for t in (1000,1060):self.assertEqual(at(t,{0,1,2},82)["status"],"not_evaluated")
            original=at(1120,{0,1,2},82)
            self.assertEqual(original["radio_count"],3)
            # Radio 0 clears earlier, while the other two still qualify
            # as a current multi-AP candidate. Never shrink the old cohort.
            for t in (1180,1240,1300):
                remaining=at(t,{1,2},82)
                self.assertEqual((remaining["status"],remaining["radio_count"]),("review_candidate",2))
                self.assertEqual(len(history.recovery["cohort"]),3)
            self.assertEqual(list(history.recovery["resolved"].values()),[1300])
            for t in (1360,1420,1480):
                self.assertEqual(at(t,set(),40)["status"],"not_evaluated")
            self.assertEqual(at(1480,set(),40)["status"],"not_evaluated")
            result=at(1540,set(),40)
            self.assertEqual((result["status"],result["first_resolved_at"],
                result["resolved_at"],result["radio_count"]),("recovery_observation",1300,1480,3))
            self.assertEqual(result["risk_observation"]["radio_at"],1120)
            self.assertFalse(result["verified"])
            self.assertNotIn("00:11",json.dumps(result))
            view=DiagnosticView(store,lambda:1540)
            view.publish({"cluster":{"nodes":[{"controller":"w1","load_review":result}]}},[])
            self.assertEqual(view.page()["cluster"]["nodes"][0]["load_review"]["first_resolved_at"],1300)
            for t in (1600,1660,1720):
                self.assertEqual(at(t,set(),40)["status"],"recovery_observation")
            # Aligned but after the five-minute resource window.
            self.assertEqual(at(1780,set(),40,dp_offset=1)["status"],"not_evaluated")
            self.assertEqual(at(1781,set(),40)["status"],"not_evaluated")

    def test_staggered_recovery_rejects_recurrence_and_lost_context(self):
        def row(status,ident,epoch="e",clear=True):
            return (epoch,"5GHz",44,not clear,clear,20 if clear else 90,
                    2 if clear else 30,-95,status,ident)
        ids={k:"%032x"%i for i,k in enumerate(("a","b","c"),1)}
        risk={k:row("PERSISTENT",v,clear=False) for k,v in ids.items()}
        public={"cpu_percent":82,"cpu_at":990,"datapath_at":1000,
                "datapath_max_1s_percent":25,"datapath_max_4s_percent":20,
                "radio_at":1000,"ap_count":2,"radio_count":3}
        early={"a":row("RESOLVED",ids["a"]),"b":risk["b"],"c":risk["c"]}
        for mode in ("recur","missing","epoch","unclear","wrong_id","gap"):
            with self.subTest(mode=mode):
                h=ControllerLoadHistory()
                h.remember_risk(public,risk,set(risk))
                self.assertIsNone(h.after_recovery(early,{},public,1060,3000,90))
                self.assertEqual(h.recovery["resolved"],{"a":1060})
                following={"a":row("NORMAL",None),"b":row("RESOLVED",ids["b"]),
                           "c":row("RESOLVED",ids["c"])}
                t=1120
                if mode=="recur":following["a"]=row("DETECTED","f"*32,clear=False)
                if mode=="missing":del following["a"]
                if mode=="epoch":following["a"]=row("NORMAL",None,epoch="changed")
                if mode=="unclear":following["a"]=row("WATCH",None,clear=False)
                if mode=="wrong_id":following["b"]=row("RESOLVED","f"*32)
                if mode=="gap":t=1151
                self.assertIsNone(h.after_recovery(following,{},public,t,3000,90))
                self.assertIsNone(h.recovery)

    def test_common_parent_atomic_retirement_holds_and_rollback(self):
        from awqm.quality_ledger import QualityLedger
        from awqm.live_neighbors import LiveNeighbors,NeighborApproval,COMMAND
        from awqm.rf_neighbors import ChannelBlock
        from awqm.common_incidents import CommonIncidents,validate_links
        from awqm.maintenance import verified_backup,restore_new
        from awqm.retention import Retention,readonly
        from awqm.storage import day_for,day_start
        from datetime import datetime,timezone
        from pathlib import Path
        from unittest.mock import patch
        base=day_start("20261101")
        a,b=self.radios[0],self.radios[-1]
        a=replace(a,ap_name="AP1",epoch="w1:5GHz:AP:44+")
        b=replace(b,ap_name="AP2",channel=48,epoch="w1:5GHz:AP:48-")
        blocks={("5GHz","44+"):ChannelBlock("5GHz",44,(44,48),True),
                ("5GHz","48-"):ChannelBlock("5GHz",48,(44,48),True)}
        with tempfile.TemporaryDirectory() as root,tempfile.TemporaryDirectory() as bdir:
            store=Store(root,mode="diagnostic")
            ledger=QualityLedger(store)
            for dt in (1000,1180,1360):
                t=base+dt
                radios=[replace(r,observed_at=t) for r in (a,b)]
                snap=ControllerSnapshot("w1",t,[],[
                    {"name":"AP1","ip":"192.0.2.1","roles":["A"]},
                    {"name":"AP2","ip":"192.0.2.2","roles":["A"]}],[],
                    field_tag=self.tag,field_until=base+2000,field_connection="fixture:3")
                store.save_batch(radios)
                quality=ledger.evaluate(radios,[snap],t,{r.radio_id:t for r in radios})
            bss=("02:ff:00:01:00:01","02:ff:00:02:00:01")
            frames={"w1":(snap,Reading("show ap bss-table","success",base+1360,[
                {"bssid":mac,"ap_name":r.ap_name,"ip":f"192.0.2.{i+1}",
                 "band":r.band,"channel":r.channel,"width":"40MHz","service":True}
                for i,(r,mac) in enumerate(zip(radios,bss))],generation=3))}
            neighbors=LiveNeighbors({"w1":NeighborApproval(self.tag,base+900,base+1900,True,0,blocks)},
                                    ledger.incidents,key=b"fixture")
            index=neighbors.index(radios,[snap],frames,base+1360)
            stamp=datetime.fromtimestamp(base+1360,timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            for i in (0,1):
                j=1-i;target=radios[j]
                data=[{"bssid":bss[j],"band":target.band,"primary_channel":target.channel,
                       "width_candidate":40,"channel_raw":target.epoch.rsplit(":",1)[-1],
                       "snr":35,"discovery":"active","last_update_raw":stamp}]
                neighbors.ingest(Reading(COMMAND,"success",base+1365,data,generation=3,target=bss[i]),
                                 "w1",snap,index,quality,base+1365)
            views=neighbors.publish(radios,[snap],quality,base+1365)
            self.frame["resource_validation"].update(approved_at=base+100,until=base+1900)
            history=ControllerLoadHistory()
            self.frame["readings"][CPU]=replace(self.frame["readings"][CPU],observed_at=base+1335,data=70)
            self.frame["readings"][DATAPATH]=replace(self.frame["readings"][DATAPATH],observed_at=base+1360)
            result=review_controller_load("w1",self.frame,snap,radios,quality,base+1365,history,neighbor_views=views)
            ids=sorted(q["incident_id"] for q in quality.values())
            created=CommonIncidents(store).capture("w1",result,base+1365)
            self.assertEqual(len(created),1)
            # Resolve both members cleanly.
            for dt in (1420,1480,1540):
                t=base+dt
                current=[replace(r,observed_at=t,utilization=20,interference=2,noise=-95) for r in (a,b)]
                store.save_batch(current)
                ledger.evaluate(current,[replace(snap,observed_at=t)],t,{r.radio_id:t for r in current})
            p=Path(bdir)
            # Build aggregates and take an aggregate backup so raw day can retire cleanly.
            store.aggregate_day(day_for(base+1540),base+86400+100)
            agg=verified_backup(store,p/"aggregate-saved",include_aggregates=True)
            ret=Retention(store,p)
            # Retire raw day first (after 7 days); incidents must remain held (<365d).
            first_pass=ret.run(base+10*86400,aggregate_backup_name=agg.name)
            self.assertEqual(len(first_pass["raw_deleted"]),1)
            self.assertEqual(first_pass["incidents_deleted"],0)
            self.assertEqual(first_pass["common_parent_retirement"]["retired"],0)
            # Take core backup after raw retirement; before boundary, still held.
            core_bak=verified_backup(store,p/"core-saved",include_aggregates=False)
            boundary=base+1540+365*86400+1
            early=ret.run(boundary-1,common_backup_name=core_bak.name)
            self.assertEqual(early["common_parent_retirement"]["retired"],0)
            self.assertEqual(early["incidents_deleted"],0)
            # Without verified backup at boundary, still held.
            no_bak=ret.run(boundary)
            self.assertEqual(no_bak["common_parent_retirement"]["retired"],0)
            self.assertEqual(no_bak["incidents_deleted"],0)
            # External reference from a third incident holds the entire cohort (no partial delete).
            ext_id="e"*32
            with store.lock,store._db(store.root/"core.db") as db:
                db.execute("""INSERT INTO rf_incidents VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                           (ext_id,"ext:radio","ext:ctx","AP-EXT","w1","5GHz",base+2000,base+2000,None,None,
                            "DETECTED",1,json.dumps({"previous_incident_id":ids[0]})))
            held_ext=ret.run(boundary,common_backup_name=core_bak.name)
            self.assertEqual(held_ext["common_parent_retirement"],
                             {"retired":0,"incidents_deleted":0,"held":{"external_reference":1}})
            self.assertEqual(held_ext["incidents_deleted"],0)
            with store.lock,store._db(store.root/"core.db") as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM rf_common_incidents").fetchone(),(1,))
                self.assertEqual(db.execute("SELECT COUNT(*) FROM rf_common_incident_children").fetchone(),(2,))
                db.execute("DELETE FROM rf_incidents WHERE incident_id=?",(ext_id,))
            # Failed post-check rolls back the savepoint completely; nothing deleted.
            with patch("awqm.common_incidents.validate_links",side_effect=ValueError("injected")):
                rolled=ret.run(boundary,common_backup_name=core_bak.name)
            self.assertEqual(rolled["common_parent_retirement"],
                             {"retired":0,"incidents_deleted":0,"held":{"retirement_rolled_back":1}})
            with store.lock,store._db(store.root/"core.db") as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM rf_common_incidents").fetchone(),(1,))
                self.assertEqual(db.execute("SELECT COUNT(*) FROM rf_common_incident_children").fetchone(),(2,))
                self.assertEqual(db.execute("SELECT COUNT(*) FROM rf_incidents").fetchone(),(2,))
            # Clean atomic whole-cohort retirement (internal reciprocal neighbor refs do not deadlock).
            done=ret.run(boundary,common_backup_name=core_bak.name)
            self.assertEqual(done["common_parent_retirement"],{"retired":1,"incidents_deleted":2,"held":{}})
            self.assertEqual(done["incidents_deleted"],2)
            with store.lock,store._db(store.root/"core.db") as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM rf_common_incidents").fetchone(),(0,))
                self.assertEqual(db.execute("SELECT COUNT(*) FROM rf_common_incident_children").fetchone(),(0,))
                self.assertEqual(db.execute("SELECT COUNT(*) FROM rf_incidents").fetchone(),(0,))
                self.assertEqual(db.execute("SELECT COUNT(*) FROM rf_incident_events").fetchone(),(0,))
                self.assertEqual(db.execute("SELECT COUNT(*) FROM rf_incident_reviews").fetchone(),(0,))
                self.assertEqual(db.execute("SELECT COUNT(*) FROM radio_quality_events").fetchone(),(0,))
                validate_links(db)
            # Backup remains completely restorable with full ledger integrity.
            restored=restore_new(core_bak,p/"restored")
            with readonly(restored/"core.db") as copy:
                validate_links(copy,complete_ledgers=True)

    def test_engine_auto_common_incidents_bounded_and_opt_in(self):
        from awqm.quality_ledger import QualityLedger
        from awqm.live_neighbors import LiveNeighbors,NeighborApproval,COMMAND
        from awqm.rf_neighbors import ChannelBlock
        from awqm.common_incidents import CommonIncidents
        from awqm.engine import Engine
        from datetime import datetime,timezone
        from unittest.mock import Mock,patch
        a,b=self.radios[0],self.radios[-1]
        a=replace(a,ap_name="AP1",epoch="w1:5GHz:AP:44+")
        b=replace(b,ap_name="AP2",channel=48,epoch="w1:5GHz:AP:48-")
        blocks={("5GHz","44+"):ChannelBlock("5GHz",44,(44,48),True),
                ("5GHz","48-"):ChannelBlock("5GHz",48,(44,48),True)}
        with tempfile.TemporaryDirectory() as root:
            demo_store=Store(root+"/demo",mode="demo")
            with self.assertRaises(ValueError):
                Engine([Mock(controller="w1")],demo_store,simulation=True,auto_common_incidents=True)
            store=Store(root+"/diag",mode="diagnostic")
            ledger=QualityLedger(store)
            for t in (1000,1180,1360):
                radios=[replace(r,observed_at=t) for r in (a,b)]
                snap=ControllerSnapshot("w1",t,[],[
                    {"name":"AP1","ip":"192.0.2.1","roles":["A"]},
                    {"name":"AP2","ip":"192.0.2.2","roles":["A"]}],[],
                    field_tag=self.tag,field_until=2000,field_connection="fixture:3")
                store.save_batch(radios)
                quality=ledger.evaluate(radios,[snap],t,{r.radio_id:t for r in radios})
            bss=("02:ff:00:01:00:01","02:ff:00:02:00:01")
            frames={"w1":(snap,Reading("show ap bss-table","success",1360,[
                {"bssid":mac,"ap_name":r.ap_name,"ip":f"192.0.2.{i+1}",
                 "band":r.band,"channel":r.channel,"width":"40MHz","service":True}
                for i,(r,mac) in enumerate(zip(radios,bss))],generation=3))}
            neighbors=LiveNeighbors({"w1":NeighborApproval(self.tag,900,1900,True,0,blocks)},
                                    ledger.incidents,key=b"fixture")
            index=neighbors.index(radios,[snap],frames,1360)
            stamp=datetime.fromtimestamp(1360,timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            for i in (0,1):
                j=1-i;target=radios[j]
                data=[{"bssid":bss[j],"band":target.band,"primary_channel":target.channel,
                       "width_candidate":40,"channel_raw":target.epoch.rsplit(":",1)[-1],
                       "snr":35,"discovery":"active","last_update_raw":stamp}]
                neighbors.ingest(Reading(COMMAND,"success",1365,data,generation=3,target=bss[i]),
                                 "w1",snap,index,quality,1365)
            views=neighbors.publish(radios,[snap],quality,1365)
            self.frame["resource_validation"].update(approved_at=100,until=1900)
            history=ControllerLoadHistory()
            self.frame["readings"][CPU]=replace(self.frame["readings"][CPU],observed_at=1335,data=70)
            self.frame["readings"][DATAPATH]=replace(self.frame["readings"][DATAPATH],observed_at=1360)
            result=review_controller_load("w1",self.frame,snap,radios,quality,1365,history,neighbor_views=views)
            # Default off: no parent created.
            off_engine=Engine([Mock(controller="w1")],store,quality_ledger=ledger)
            try:
                self.assertEqual(off_engine._capture_common_initial("w1",result,1365),[])
            finally:off_engine.close()
            # Opt-in on: bounded by MAX_PARENTS, deduplicated per review, fail-closed on storage error.
            on_engine=Engine([Mock(controller="w1")],store,quality_ledger=ledger,auto_common_incidents=True)
            try:
                with patch("awqm.common_incidents.MAX_PARENTS",0):
                    self.assertEqual(CommonIncidents(store,initialize=False).preview_initial("w1",result,1365)["eligible_new_groups"],0)
                    self.assertEqual(on_engine._capture_common_initial("w1",result,1365),[])
                on_engine.common_initial_captures.clear()
                on_engine.paused=True
                self.assertEqual(on_engine._capture_common_initial("w1",result,1365),[])
                on_engine.paused=False
                with patch.object(CommonIncidents,"capture",side_effect=OSError("disk")):
                    self.assertEqual(on_engine._capture_common_initial("w1",result,1365),[])
                self.assertEqual(on_engine.error,"OSError")
                on_engine.recover_storage()
                created=on_engine._capture_common_initial("w1",result,1365)
                self.assertEqual(len(created),1)
                with patch.object(CommonIncidents,"capture",side_effect=AssertionError("duplicate write")):
                    self.assertEqual(on_engine._capture_common_initial("w1",result,1365),created)
            finally:on_engine.close()

