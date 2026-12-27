import shutil
import subprocess
import unittest
from pathlib import Path

from awqm import operations_overview


class OperatorNocTests(unittest.TestCase):
    def test_rank_unique_current_aps_without_exporting_internal_identity(self):
        raw = [(f"wlc-private/ap/{i}", dict(ap_name=f"AP-{i}", band="5GHz", channel=36,
                utilization=79+i, interference=0, observed_at=2000),
                dict(status="danger", candidate=True)) for i in range(15)]
        raw += [(raw[1][0], raw[1][1] | {"band": "2.4GHz", "utilization": 61},
                 dict(status="watch", candidate=True)),
                ("unknown-private", raw[0][1], dict(status="unavailable", candidate=False))]
        payload = operations_overview.operator_noc_candidates(raw, available=True, now=2010)
        self.assertEqual(payload["candidate_total"], 15)
        self.assertEqual(payload["danger_count"], 15)
        self.assertEqual(payload["watch_count"], 0)
        self.assertEqual(payload["items"][0]["ap_name"], "AP-14")
        self.assertNotIn("private", repr(payload))
        self.assertEqual(operations_overview.operator_noc_candidates(raw, available=False, now=2010)["items"], [])
        limited = operations_overview.operator_noc_candidates(raw * 4 + [
            (f"extra-private-{i}", raw[0][1], raw[0][2]) for i in range(100)
        ], available=True, now=2010)
        self.assertEqual((limited["candidate_total"], len(limited["items"])), (115, 115))

    def test_exact_ap_retains_distinct_radio_evidence_without_name_join(self):
        row = dict(ap_name="Same label", band="5GHz", channel=36, utilization=90,
                   interference=2, observed_at=2000)
        candidate = dict(status="danger", candidate=True)
        payload = operations_overview.operator_noc_candidates([
            ("private-a", row, candidate),
            ("private-a", row, candidate),
            ("private-a", row | {"band": "2.4GHz", "channel": 6, "utilization": 75}, candidate),
            ("private-b", row, candidate),
        ], available=True, now=2010)
        self.assertEqual(payload["candidate_total"], 2)
        self.assertEqual(sorted(len(card["radio_evidence"]) for card in payload["items"]), [1, 2])
        self.assertNotIn("private-", repr(payload))
        entries = next(x["radio_evidence"] for x in payload["items"] if len(x["radio_evidence"]) == 2)
        self.assertEqual({(x["band"], x["channel"]) for x in entries}, {("5GHz", 36), ("2.4GHz", 6)})

    def test_rf_card_join_key_is_opaque_and_requires_verified_single_owner(self):
        row = dict(ap_name="Same label", band="5GHz", channel=36, utilization=82,
                   interference=0, observed_at=2000, controller="WLC-1")
        rows = [("private-a", row, dict(status="danger",candidate=True)),
                ("private-b", row, dict(status="danger",candidate=True))]
        projection = operations_overview.operator_noc_candidates(rows, available=True, now=2010,
            proven_token=lambda physical, owner: "opaque" if physical == "private-a" and owner=="WLC-1" else None)
        self.assertEqual([r["noc_match"] for r in projection["items"] if "noc_match" in r], ["opaque"])
        self.assertNotIn("private-", repr(projection))
        self.assertNotIn("WLC-1", repr(projection))
        linked=operations_overview.operator_noc_candidates(rows,available=True,now=2010,
            proven_ap_ref=lambda physical,owner: {"id":"a"*32,"controller":owner} if physical=="private-a" else None)
        self.assertEqual([r["ap_summary_ref"] for r in linked["items"] if "ap_summary_ref" in r],
                         [{"id":"a"*32,"controller":"WLC-1"}])
        self.assertNotIn("private-",repr(linked))

    @unittest.skipUnless(shutil.which("node"), "Node required")
    def test_page_and_clear_are_based_on_current_proven_evidence(self):
        js = Path(__file__).resolve().parents[1]/"awqm/static/unified.js"
        result = subprocess.run(["node","-e",r"""
const vm=require("node:vm"),fs=require("node:fs"), assert=require("node:assert/strict");
const ctx={document:{body:{dataset:{}}},window:{},location:{hash:""},URLSearchParams};
vm.createContext(ctx); vm.runInContext(fs.readFileSync(process.argv[1],"utf8"),ctx);
const {operatorNocFrame:f}=ctx.window.AwqmUnified;
const data={available:true,published_at:2000,coherent_controllers:2,expected_controllers:2,
  rf_candidates:{coverage_status:"full",scope_rows:15},
  operator_noc:{candidate_total:15,danger_count:10,watch_count:5,
    items:Array.from({length:15},(_,i)=>({ap_name:"AP"+i,observed_at:2000,status:i<10?"danger":"watch",clients:i}))}};
assert.equal(f(data,false,0,2010).items.length,12);
assert.equal(f(data,false,1,2010).items.length,3);
assert.equal(f(data,false,99,2010).page,1);
assert.equal(f(data,false,0,2180).state,"stale");
assert.equal(f(data,false,0,2180).items.length,0);
assert.equal(f({...data,paused:true},false,0,2010).state,"unknown");
const clear={...data,rf_candidates:{...data.rf_candidates,candidate_total:0},operator_noc:{candidate_total:0,clear_observed_at:2000,items:[]},
  ap_availability:{enabled:true,connection:{coverage:"observed",last_valid:2000,attention_total:0,rows:[],
    counts:{connected:126,disconnected:0,checking:0,unavailable:0}}},
  hang_groups:[{observed:126,suspected:0,last_valid_utc:2000}]};
assert.equal(f(clear,false,0,2010).state,"clear");
const incidentReview={schema:1,generated_at:2000,at:2000,rows:[],summary:{complete:true,review:0,unknown:1}};
assert.equal(f({...clear,incident_review:incidentReview},false,0,2010).state,"partial");
assert.equal(f({...clear,incident_review:{...incidentReview,summary:{...incidentReview.summary,unknown:0}}},false,0,2010).state,"clear");
const noConnection=f({...clear,ap_availability:undefined},false,0,2010);
assert.equal(noConnection.state,"partial");
assert.equal(noConnection.summary.rf,0);
assert.equal(noConnection.summary.connected,null);
assert.equal(f({...clear,hang_groups:[]},false,0,2010).state,"partial");
assert.equal(f({...clear,hang_groups:[{observed:126,suspected:1,last_valid_utc:2000}]},false,0,2010).state,"partial");
const con=clear.ap_availability.connection;
for(const partial of [{...con,coverage:"partial"},{...con,last_valid:1000},{...con,attention_total:1},
    {...con,counts:{...con.counts,checking:1}},{...con,counts:{...con.counts,disconnected:1}}]){
  assert.equal(f({...clear,ap_availability:{enabled:true,connection:partial}},false,0,2010).state,"partial");
}
assert.equal(f(clear,false,0,2179).state,"clear");
assert.equal(f(clear,false,0,2180).state,"stale");
const composed={...data,ap_availability:{enabled:true,connection:{coverage:"partial",last_valid:2000,
    counts:{connected:126,checking:0,disconnected:1,unavailable:1}}},
  hang_groups:[{cluster_group:"G-1",observed:126,suspected:1,last_valid_utc:2000}]};
const sum=f(composed,false,0,2010).summary;
assert.equal(sum.connected,126);
assert.equal(sum.monitored,128);
assert.equal(sum.disconnected,1);
assert.equal(sum.unavailable,1);
assert.equal(sum.hang,1);
assert.equal(sum.rf,15);
assert.equal(f(composed,true,0,2010).summary.hang,null);
assert.equal(f({...composed,hang_summary_unavailable:true},false,0,2010).summary.hang,null);
assert.equal(f({...composed,ap_availability:{enabled:false}},false,0,2010).summary.connected,null);
assert.equal(f({...composed,paused:true},false,0,2010).summary.hang,null);
assert.equal(f(composed,false,0,2180).at,2000);
assert.equal(f(composed,false,0,2180).summary.rf,null);
assert.equal(f(composed,false,0,2180).summary.connected,126,"connection has a longer validity window");
assert.equal(f(composed,false,0,2180).summary.hang,1,"RF expiry must not clear Hang evidence");
const {channelUsage}=ctx.window.AwqmUnified;
const freshBoard={...composed,published_at:2170,radio_observation:{publication:{status:"ok"}}};
const prior={id:"A",channel_usage:{status:"delayed",observed_at:2000,value:82}};
assert.match(channelUsage(prior,freshBoard,false,2179).text,/이전 82%/);
assert.doesNotMatch(channelUsage(prior,freshBoard,true,2179).text,/82%/);
assert.equal(channelUsage(prior,freshBoard,true,2180).status,"expired");
assert.equal(channelUsage(prior,{...freshBoard,paused:true},true,2179),null);
assert.equal(channelUsage({...prior,matches_filter:false},freshBoard,false,2179),null);
const exact="a".repeat(32), other="b".repeat(32), ref="1".repeat(32);
const combined={...composed,operator_noc:{candidate_total:2,items:[
  {...data.operator_noc.items[0],noc_match:exact,ap_name:"공통 이름"},
  {...data.operator_noc.items[1],noc_match:other,ap_name:"공통 이름"}]},
  ap_availability:{enabled:true,connection:{...composed.ap_availability.connection,attention_total:2,rows:[
   {ref,controller:"WLC-1",name:"공통 이름",state:"disconnected",noc_match:exact},
   {ref:"2".repeat(32),controller:"WLC-2",name:"공통 이름",state:"unavailable"}]}}};
const joined=f(combined,false,0,2010);
assert.equal(joined.items.length,3);
assert.equal(joined.items[0].connection.ref,ref);
assert.equal(joined.items[0].status,"danger");
assert.equal(joined.items[1].connection,undefined);
assert.equal(joined.items[2].connection.state,"unavailable");
assert.equal(joined.summary.rf,2);
const hangKey="c".repeat(32);
const hang=(key,at=2000)=>({state:"hang_suspected",noc_match:key,controller:"WLC-1",name:"공통 이름",observed_at:at});
const threeLane={...combined,hang_noc:{state:"ready",rows:[hang(hangKey),hang(exact)]}};
const merged=f(threeLane,false,0,2010);
assert.equal(merged.items.length,4);
assert.equal(merged.items[0].connection.state,"disconnected");
assert.equal(merged.items[0].hang.noc_match,exact);
assert.equal(merged.items[1].hang.noc_match,hangKey);
assert.equal(merged.items[1].connection,undefined);
assert.equal(merged.items[2].hang,undefined);
assert.equal(f({...threeLane,hang_noc:{state:"ready",rows:[hang(hangKey,1300),hang(other),hang(other)]}},false,0,2010).items.length,3);
assert.equal(f({...clear,hang_noc:{state:"unavailable",rows:[]}},false,0,2010).state,"partial");


assert.equal(f({...composed,hang_groups:[{observed:0,suspected:0,last_valid_utc:2000}]},false,0,2010).summary.hang,null);

assert.equal(f(clear,true,0,2010).state,"partial");
assert.equal(f({...clear,published_at:2190},false,0,2195).state,"partial");
assert.equal(f({...clear,coherent_controllers:1},false,0,2010).state,"partial");
assert.equal(f({...clear,rf_candidates:{...clear.rf_candidates,maintenance_excluded:1}},false,0,2010).state,"partial");
""",str(js)],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_connection_links_require_exact_unique_current_rf_owner(self):
        from threading import RLock
        from types import SimpleNamespace
        from awqm.ap_stability_api import _ref, link_current_connection_rows

        first, second = "fixture:02:00:00:00:00:01", "fixture:02:00:00:00:00:02"
        view = SimpleNamespace(lock=RLock(), clock=lambda:2010, meta={"available":True,"published_at":2000},
            ap_index={"r1":first,"r2":first,"r3":second},
            rows=[{"id":"r1","controller":"WLC-1","freshness":"observed","observed_at":2000},
                  {"id":"r2","controller":"WLC-2","freshness":"observed","observed_at":2000},
                  {"id":"r3","controller":"WLC-2","freshness":"observed","observed_at":2000}],
            token=lambda value: "confirmed-token" if value=="obs-ap\0"+second else "wrong")
        physical = {"ref":_ref(first),"name":"Same label","controller":"WLC-1","state":"disconnected"}
        verified = {"ref":_ref(second),"name":"Same label","controller":"WLC-2","state":"unavailable"}
        stale_or_wrong_owner = {"ref":_ref(second),"name":"Same label","controller":"WLC-3","state":"disconnected"}
        source = [physical,verified,stale_or_wrong_owner]
        result = link_current_connection_rows(view, source)
        self.assertNotIn("ap_token", result[0])
        self.assertEqual(result[1]["ap_token"],"confirmed-token")
        self.assertNotIn("ap_token", result[2])
        self.assertNotIn("ap_token", verified)
        self.assertNotIn(second, repr(result))
        view.meta["published_at"] = 1989
        self.assertEqual(link_current_connection_rows(view, source),source)


class NocChannelDelayTests(unittest.TestCase):
    def test_delayed_observation_is_not_a_current_alert_even_if_candidate_window_is_open(self):
        from tempfile import TemporaryDirectory
        from awqm.storage import Store
        from tools.ui3_radio_delay import ChannelFixture

        with TemporaryDirectory() as tmp, Store(Path(tmp)/"data", mode="diagnostic") as store:
            fixture = ChannelFixture(store)
            fixture.publish(0, value=82)
            fixture.publish(105, second=96)
            board = operations_overview.summarize(fixture.view, {}, source="service")
            self.assertEqual([item["utilization"] for item in board["operator_noc"]["items"]], [96])
            self.assertEqual(board["operator_noc"]["danger_count"], 1)
            self.assertIsNone(board["operator_noc"]["clear_observed_at"])
            # The existing wider review window is independent of the live screen.
            self.assertEqual(board["rf_candidates"]["candidate_total"], 2)
            fixture.publish(106, value=82)
            fixture.publish(110, command="transport_error")
            fixture.publish(111)
            repeated = operations_overview.summarize(fixture.view, {}, source="service")
            self.assertEqual(repeated["operator_noc"]["danger_count"], 1,
                             "a heartbeat cannot recover the previously failed sample")
            fixture.publish(120, value=82)
            restored = operations_overview.summarize(fixture.view, {}, source="service")
            self.assertEqual(restored["operator_noc"]["danger_count"], 2)
