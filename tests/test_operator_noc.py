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
const clear={...data,rf_candidates:{...data.rf_candidates,candidate_total:0},operator_noc:{candidate_total:0,clear_observed_at:2000,items:[]}};
assert.equal(f(clear,false,0,2010).state,"clear");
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
assert.equal(f({...composed,hang_groups:[{observed:0,suspected:0,last_valid_utc:2000}]},false,0,2010).summary.hang,null);

assert.equal(f(clear,true,0,2010).state,"partial");
assert.equal(f({...clear,published_at:2190},false,0,2195).state,"partial");
assert.equal(f({...clear,coherent_controllers:1},false,0,2010).state,"partial");
assert.equal(f({...clear,rf_candidates:{...clear.rf_candidates,maintenance_excluded:1}},false,0,2010).state,"partial");
""",str(js)],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
