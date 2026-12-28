"""Check the compiled dashboard's common route scope and stable choice identities."""
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "Node required")
class ClusterScopeClientTests(unittest.TestCase):
    def test_observed_primary_controls_linked_routes_not_settings(self):
        source = Path(__file__).resolve().parents[1] / "awqm/static/diagnostic.js"
        harness = r"""
const fs=require("node:fs"), vm=require("node:vm"), assert=require("node:assert/strict");
const src=fs.readFileSync(process.argv[1],"utf8");
function segment(start,end){
  const a=src.indexOf(start),b=src.indexOf(end,a);
  assert(a>=0&&b>a);
  return src.slice(a,b);
}
const ctx=vm.createContext({URLSearchParams, view:"observations", boardFilters:{}, $:()=>null,
  expired:false,detailRoute:false,document:{hidden:false,body:{dataset:{}}},
  operatorAway:null,operatorReturnEpoch:0,sessionGeneration:1,hideOperatorReturnSummary:()=>{},
  obsHubState:{controller:"",rfGroup:"other-rf"}, observationKey:()=>"radios"});
vm.runInContext(segment("const listView =","let overviewData=")+
  segment("function primaryScopeSelected()","const request =")+
  segment("function setPrimaryFilter(","async function primaryBookmarkChoices()")+
  segment("function operatorReturnMatches(","async function showOperatorReturnSummary("),ctx);
ctx.setPrimaryFilter("rf:cluster-a");
assert.equal(ctx.primaryBookmarkId(),"rf:cluster-a");
ctx.recordOperatorAway();
assert.equal(ctx.operatorAway.primary,"rf:cluster-a");
assert.equal(ctx.operatorReturnMatches(ctx.operatorAway),true);
ctx.boardFilters.rf_group="other-rf";
assert.equal(ctx.operatorReturnMatches(ctx.operatorAway),false);
ctx.boardFilters.rf_group="cluster-a";
for(const path of ["/api/observations/wlcs","/api/incidents","/api/rf/export.xlsx","/api/radios?rf_group=other-rf","/api/radio?id=a"]){
  const q=new URLSearchParams(ctx.scopeRequestPath(path).split("?")[1]);
  assert.equal(q.get("rf_group"),"cluster-a",path);
  assert.equal(q.get("service_scope"),"all");
}
assert.equal(ctx.scopeRequestPath("/api/settings/wlc"),"/api/settings/wlc");
const choices=ctx.observedClusterChoices({observed_groups:[
 {id:"cluster-a",controllers:["a","b"]},{id:"cluster-b",controllers:["c","d"]}],
 groups:[{id:"wrong",name:"not an alias",controllers:["a","c"]},
         {id:"right",name:"manual label",controllers:["b","a"]}]});
assert.equal(choices[0].name,"manual label");
assert.equal(choices[1].name,"관측 클러스터 2");
assert.match(ctx.observedClusterChoices({retained_groups:[
  {id:"held",controllers:["x","y"]} ]})[0].name,/갱신 대기/);
ctx.boardFilters={};ctx.setPrimaryFilter("unconfirmed");
assert.equal(ctx.primaryBookmarkId(),"unconfirmed");
assert.equal(new URLSearchParams(ctx.scopeRequestPath("/api/history").split("?")[1]).get("service_scope"),"unconfirmed");
ctx.boardFilters={};ctx.setPrimaryFilter("management:ma-fixture");
assert.equal(ctx.primaryBookmarkId(),"management:ma-fixture");
assert.equal(new URLSearchParams(ctx.scopeRequestPath("/api/history").split("?")[1]).get("management_area"),"ma-fixture");
const hang=new URLSearchParams(ctx.scopeRequestPath("/api/hang/detail?id=fixture").split("?")[1]);
assert.equal(hang.get("scope_management_area"),"ma-fixture");
assert.equal(hang.has("scope_rf_group"),false);
"""
        result = subprocess.run(["node", "-e", harness, str(source)], capture_output=True,
                                text=True, timeout=10, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_confirmed_unique_total_labels_ambiguous_locations_separately(self):
        source = Path(__file__).resolve().parents[1] / "awqm/static/unified.js"
        harness = r"""
const fs=require("node:fs"), vm=require("node:vm"), assert=require("node:assert/strict");
const src=fs.readFileSync(process.argv[1],"utf8");
const begin=src.indexOf("function unconfirmedClientNote(")>=0 ? src.indexOf("function unconfirmedClientNote(") : src.indexOf("function clientCountKpi("),end=src.indexOf("function clientCountPanel(",begin);
assert(begin>=0&&end>begin);
const ctx=vm.createContext({measure:String,kpi:(title,value,caption)=>({title,value,caption})});
vm.runInContext(src.slice(begin,end),ctx);
const full={active_clients:1,coverage:2,expected_controllers:2,conflicting_clients:1};
const shown=ctx.clientCountKpi({clients:77},{mode:"full",full});
assert.equal(shown.value,1);
assert.match(shown.caption,/고유 단말/);
assert.match(shown.caption,/소속 미확인 1대 \(합계 제외\)/);
assert.doesNotMatch(shown.caption,/세션/);
const partial={...full,coverage:1};
assert.match(ctx.clientCountKpi({}, {mode:"partial",partial}).caption,/소속 미확인 1대 \(합계 제외\)/);
assert.doesNotMatch(ctx.clientCountKpi({}, {mode:"full",full:{...full,conflicting_clients:0}}).caption,/소속 미확인/);
"""
        result = subprocess.run(["node", "-e", harness, str(source)], capture_output=True,
                                text=True, timeout=10, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
