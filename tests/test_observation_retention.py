"""Run the actual live observation refresh against synthetic responses."""
from pathlib import Path
import shutil
import subprocess
import unittest

SOURCE = Path(__file__).resolve().parents[1] / "awqm/static/diagnostic.js"
HARNESS = r"""
const fs=require("node:fs"),vm=require("node:vm"),a=require("node:assert/strict");
const js=fs.readFileSync(process.argv[1],"utf8");
const start=js.indexOf("  async function loadObsTab(");
const end=js.indexOf("  obsHubState.reload=loadObsTab;",start);
const evidenceStart=js.indexOf("function browserTransportError(");
const evidenceEnd=js.indexOf("function showBrowserLink(",evidenceStart);
a(start>=0 && end>start && evidenceEnd>evidenceStart);
const sends=[], applied=[], emptyDraws=[], body={
  children:[], querySelector(){return null;}, querySelectorAll(){return [];},
  setAttribute(){}, removeAttribute(){}, toggleAttribute(){}, contains(){return false;},
  replaceChildren(...children){this.children=children;}
};
const at=Math.floor(Date.now()/1000)-3;
const normal=(stamp=at)=>({available:true,paused:false,published_at:stamp,total:1,size:50,rows:[
  {id:"radio-1",controller:"wlc-1",display_fresh:true,observed_at:stamp-1,clients:7,utilization:0,interference:4,noise:-90}
]});
const ctx=vm.createContext({
  renderedRfGroup:"",resetOperatorDisplay(){ctx.displayEpoch++;},
  observationKey:()=>"radios",operatorPinPath:"/api/interests",syncOperatorPins(){},loadOperatorPins(){},
  // The isolated Radio table has no quality summary cards mounted.
  loadQualityCounts:async()=>{}, isPhysicalList:false, searching:()=>false, updateSearchNotice(){},
  body, apSelectionScope:undefined, apSelection:new Set(), boardFilters:{}, view:"observations", expired:false, sessionGeneration:1, displayEpoch:0, previousRows:null,
  obsHubState:{page:1,tab:"ap",apSubView:"radios",serial:0}, activeKey:"radios",
  hub:{isConnected:true}, details:null, groupSel:null, countBar:null, allCount:null,
  retainedObservationFrame:null, document:{activeElement:null,hidden:false},
  statusLine:{textContent:""}, sortStatus:{textContent:"",hidden:true},
  rowIds:new WeakMap(), lastFocus:null, Date, URLSearchParams,
  unified:{tickObservationTimes(){}},
  dom:{patchChildren(target,fresh){
    a.notEqual(target,fresh,"background response stages a separate rendering tree");
    target.replaceChildren(...fresh.children);
  }},
  applyMaintenanceScope(){}, syncSafeBookmark(){}, updateQuickControls(){}, showRadioCount(){},
  updateAppliedFilters(params,data){applied.push([params.get("q"),data?.published_at]);},
  updateEmptyResult(data,total){if(data)emptyDraws.push(total);},
  showOperatorCollection(){}, syncPhysicalApSelection(){}, noteRenderedEvidence(){},showChangedObservationRows(){},
  stopApRadioLayout(){},
  renderObsApRadiosBody(target,data){target.replaceChildren(data);}, publicationPending:false,
  el:(name,text)=>({text,children:[],replaceChildren(...children){this.children=children;}}),
  kst:stamp=>"T"+stamp, clearTimeout(){},
  request:source=>new Promise((resolve,reject)=>sends.push({source,resolve,reject})),
});
vm.runInContext(js.slice(js.indexOf("function primaryScopeSelected("),js.indexOf("const request = path =>")),ctx);
vm.runInContext(js.slice(js.indexOf("function interestPath("),js.indexOf("function syncPinScope(")),ctx);
vm.runInContext(js.slice(evidenceStart,evidenceEnd)+js.slice(start,end),ctx);
const load=(background=true)=>ctx.loadObsTab(true,background);
async function deliver(data,background=true){const p=load(background);sends.at(-1).resolve(data);await p;}
async function fail(error=new TypeError("offline")){const p=load();sends.at(-1).reject(error);await p;}
const warning=/직전 정상 데이터 유지 중/;
(async()=>{
  const scenario=process.argv[2];
  if (scenario==="recovery"){
    ctx.obsHubState.rfGroup="east";await deliver(normal());
    ctx.obsHubState.rfGroup="west";await deliver(normal());
    await deliver(normal());
    ctx.obsHubState.rfGroup="";await deliver(normal());
    a.equal(ctx.displayEpoch,3,"each RF group switch or clear invalidates the previous measurements");
    ctx.retainedObservationFrame=null;
    await fail();
    a.doesNotMatch(ctx.statusLine.textContent,warning);
    const first=normal();await deliver(first,false);await fail();
    a.equal(body.children[0],first);
    a.match(ctx.statusLine.textContent,warning);
    a(ctx.statusLine.textContent.includes("T"+(at-1)),"badge must show verified measurement time");
    const newer=normal(at+1);await deliver(newer);
    a.equal(body.children[0],newer);
    a.doesNotMatch(ctx.statusLine.textContent,warning);
  } else if (scenario==="collector"){
    const first={...normal(),radio_observation:{controllers:{items:[
      {controller:"wlc-1",observation_status:"observed",last_radio_success_at:at-1}
    ]}}};
    const failedRow={...first.rows[0],display_fresh:false,observation_status:"failed",clients:null,utilization:65};
    const controller={controller:"wlc-1",observation_status:"failed",last_radio_attempt_at:at+1,
      last_radio_success_at:at-1,commands:{"show ap radio-summary":{status:"transport_error"}}};
    const failed={...first,published_at:at+1,rows:[failedRow],
      radio_observation:{publication:{status:"ok"},controllers:{items:[controller]}}};
    await deliver(first,false);await deliver(failed);
    a.match(ctx.statusLine.textContent,warning);
    a.match(ctx.statusLine.textContent,/장비 수집 실패/);
    a.equal(body.children[0].rows[0].observation_status,"failed");
    a.equal(body.children[0].rows[0].display_fresh,false,"retained values cannot be upgraded to live");
    a.equal(body.children[0].rows[0].retained_radio.clients,7);
    a.equal(body.children[0].rows[0].retained_radio.utilization,0);
    a.equal(failedRow.retained_radio,undefined,"response must not be mutated");
    await deliver(failed);
    a.match(ctx.statusLine.textContent,warning,"same failed publication can keep last verified values");
    await deliver(normal(at+2));a.doesNotMatch(ctx.statusLine.textContent,warning);
    for(const bad of [
      {...failed,available:false},{...failed,paused:true},{...failed,rows:[]},{...failed,total:2},
      {...failed,rows:[{...failedRow,id:"different"}]},{...failed,rows:[{...failedRow,observed_at:at}]},
      {...failed,rows:[{...failedRow,observation_status:"protection_withheld"}]},
      ...["partial","parse_error","permission_denied","worker_error"].map(status=>({...failed,radio_observation:{
        publication:{status:"ok"},controllers:{items:[{...controller,commands:{"show ap radio-summary":{status}}}]}}})),
      {...failed,radio_observation:{publication:{status:"publication_delayed"},controllers:{items:[controller]}}},
      {...failed,radio_observation:{publication:{status:"ok"},controllers:{items:[controller,controller]}}},
      {...failed,radio_observation:{publication:{status:"ok"},controllers:{items:[{...controller,last_radio_attempt_at:at-1}]}}},
      {...failed,radio_observation:{publication:{status:"ok"},controllers:{items:[{...controller,last_radio_success_at:at}]}}},
    ]){
      await deliver(first,false);await deliver(bad);
      a.doesNotMatch(ctx.statusLine.textContent,warning);
    }
  } else if (scenario==="boundaries"){
    for(const change of [
      ()=>ctx.obsHubState.q="new-filter", ()=>ctx.obsHubState.page=2,
      ()=>ctx.obsHubState.controller="another-wlc", ()=>ctx.sessionGeneration++,
      ()=>ctx.displayEpoch++, ()=>ctx.obsHubState.rfGroup="another-group",
    ]){
      await deliver(normal());change();await fail();
      a.doesNotMatch(ctx.statusLine.textContent,warning);
      a.equal(body.children[0].text,"현재 관측 조회 실패");
    }
    for(const status of [401,403,503]){
      await deliver(normal());await fail(Object.assign(new TypeError("rejected"),{status}));
      a.doesNotMatch(ctx.statusLine.textContent,warning);
      await fail();a.doesNotMatch(ctx.statusLine.textContent,warning);
    }
  } else if (scenario==="evidence"){
    const good=normal();
    for(const bad of [
      {...good,available:false}, {...good,paused:true}, {...good,published_at:at+100},
      {...good,rows:[]}, {...good,rows:[...good.rows,{display_fresh:false,observed_at:at-2}]},
      {...good,rows:[{display_fresh:true,observed_at:null}]},
    ]){
      await deliver(good);await deliver(bad);await fail();
      a.doesNotMatch(ctx.statusLine.textContent,warning);
    }
    await deliver(normal(at-130));await fail();
    a.doesNotMatch(ctx.statusLine.textContent,warning);
    await deliver(good);
    ctx.renderObsApRadiosBody=()=>{throw new TypeError("rendering failed");};
    await deliver(normal(at+1));
    a.doesNotMatch(ctx.statusLine.textContent,warning);
  } else if (scenario==="ordering"){
    await deliver(normal());
    const old=load(), held=sends.at(-1);
    ctx.obsHubState.q="changed";
    const newFrame=normal(at+1);await deliver(newFrame);
    const draws=applied.length;
    const emptyUpdates=emptyDraws.length;
    held.resolve({...normal(),rows:[],total:0});await old;
    a.equal(emptyDraws.length,emptyUpdates,"late zero cannot replace a newer response");
    a.equal(applied.length,draws,"late response cannot replace chips for the current query");
    a.deepEqual(applied.at(-1),["changed",at+1]);
    a.equal(body.children[0],newFrame);
    a.doesNotMatch(ctx.statusLine.textContent,warning);
    const parked=load(), parkedReq=sends.at(-1);
    ctx.sessionGeneration++;
    parkedReq.reject(new TypeError("old session"));await parked;
    a.doesNotMatch(ctx.statusLine.textContent,warning);
  } else throw Error("unknown scenario");
})().catch(e=>{console.error(e);process.exitCode=1;});
"""


@unittest.skipUnless(shutil.which("node"), "Node is required")
class ObservationRetentionTests(unittest.TestCase):
    def test_verified_same_scope_only(self):
        for scenario in ("recovery", "collector", "boundaries", "evidence", "ordering"):
            with self.subTest(scenario=scenario):
                r = subprocess.run(["node", "-e", HARNESS, str(SOURCE), scenario],
                                   capture_output=True, encoding="utf-8", timeout=10)
                self.assertEqual(r.returncode, 0, r.stderr)
