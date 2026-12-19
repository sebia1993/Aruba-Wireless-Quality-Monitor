"""Exercise the real diagnostics refresh functions without timers or live devices."""
from pathlib import Path
import shutil
import subprocess
import unittest

SOURCE = Path(__file__).resolve().parents[1] / "awqm/static/diagnostic.js"
HARNESS = r"""
const fs = require("fs"), vm = require("vm"), assert = require("assert");
const source = fs.readFileSync(process.argv[1], "utf8");
const scenario = process.argv[2];
const requests = [], notices = [];
const makeNode = (tag,text) => ({tag,text,append(){},setAttribute(){},addEventListener(){}});
const existing = {text:"original diagnostics"};
const at=Math.floor(Date.now()/1000)-3;
const healthy=(controller="fixture")=>({available:true,paused:false,published_at:at,
  publication:{status:"ok"},controllers:[{controller,ssh_connection:{status:"connected"},
    radio:{observation_status:"observed",last_radio_success_at:at-1}}]});
const outside = {tagName:"SELECT"};
let open = false;
const input = {tagName:"SELECT"};
const out = {
  children:[existing],
  hasChildNodes(){return this.children.length !== 0;},
  replaceChildren(...children){this.children=children;},
  querySelector(selector){assert.strictEqual(selector,"details[open]");return open ? {} : null;},
  contains(node){return node === input || this.children.includes(node);}
};
const document = {hidden:false, activeElement:outside};
const page = vm.createContext({
  awaitBookmarkScope:()=>false,boardFilters:{},
  expired:false,busy:false,view:"diagnostics",desktopHost:false,diagRequestSeq:0,
  sessionGeneration:1,diagCache:null,diagScope:"fixture",lastAutomatic:0,selected:null,detailRoute:null,
  document,Date,URLSearchParams,
  $:id=>id==="content"?out:{hidden:true},
  el:makeNode, unified:null, kst:stamp=> "T"+stamp, table:()=>makeNode("table"), diagnosticStatus(row){
    return row.radio?.observation_status==="observed"?{level:"ok"}:{level:"check"};
  }, diagGroup:"", diagStatusFilter:"all",
  registeredWlcCatalog:[], Option:class {}, notice:text=>notices.push(text),
  request:path=>new Promise((resolve,reject)=>requests.push({path,resolve,reject}))
});
function load(from,to){
  const start=source.indexOf(from);
  const end=source.indexOf(to,start);
  assert(start >= 0 && end > start);
  vm.runInContext(source.slice(start,end),page);
}
load("function primaryBookmarkId(", "\nasync function primaryBookmarkChoices(");
load("function browserTransportError(", "\nfunction showBrowserLink(");
load("function collectionFailureSummary(", "\nfunction apInventoryDeltaLabel(");
load("async function renderDiagnostics(", "\nfunction renderObsPager(");
load("async function refresh(force=false){", "\nfunction clearDetail(");
load("function diagnosticsInteracting(", "\nfunction setWsStatus(");
(async()=>{
  const message="공통 수집 진단 정보를 조회할 수 없습니다.";
  const badge=()=>out.children.find(node=>node.id==="diag-retained-collection");
  assert.strictEqual(page.collectionFailureSummary(undefined),"집계 자료 없음");
  assert.strictEqual(page.collectionFailureSummary({
    window_seconds:86400,observed_since_seconds:7200,total:2,top:[{category:"timeout",count:2}],
  }),"응답 시간 초과 2건 · 전체 2건 · 이 실행에서 처음 시도한 지 120분");
  const seed=async(data=healthy())=>{
    const first=page.renderDiagnostics(page.diagScope);
    requests.at(-1).resolve(data);
    await first;
  };
  if(scenario==="failure"){
    await seed();
    const previous=out.children;
    const pending=page.refresh();
    assert.strictEqual(requests.at(-1).path,"/api/observations/diagnostics?controller=fixture");
    assert.strictEqual(out.children,previous,"pending request erased existing DOM");
    requests.at(-1).reject(new TypeError("offline"));
    await pending;
    assert.strictEqual(out.children,previous,"failed request erased existing DOM");
    assert.strictEqual(badge().hidden,false);
    assert.match(badge().textContent,/직전 정상 데이터 유지 중.*KST/);
    assert(badge().textContent.includes("T"+(at-1)),"show measured success, not publication time");
    assert.deepStrictEqual(notices,[message]);
    const recovery=page.refresh();
    requests.at(-1).resolve(healthy());await recovery;
    assert.strictEqual(badge().hidden,true);
  }else if(scenario==="scope"){
    for(const change of [
      ()=>{page.diagScope="other";}, ()=>{page.sessionGeneration++;},
      ()=>{out.replaceChildren(existing);}, ()=>{}
    ]){
      await seed(healthy(page.diagScope));
      change();
      const prior=out.children;
      const pending=page.refresh();
      requests.at(-1).reject(Object.assign(new TypeError("reject"),{status:403}));
      await pending;
      assert(!badge(),"authorization must never preserve a diagnostic frame");
      assert.notStrictEqual(out.children,prior,"authorization denial must clear old rows");
    }
    page.diagScope="fixture";
    await seed(healthy());
    page.diagScope="other";
    const pending=page.refresh();
    requests.at(-1).reject(new TypeError("wrong scope"));await pending;
    assert(!badge(),"a transport error cannot retain another controller's frame");
    await seed(healthy("other"));
    page.boardFilters.rf_group="new-scope";
    const changedPrimary=page.refresh();
    requests.at(-1).reject(new TypeError("wrong primary"));await changedPrimary;
    assert(!badge(),"a transport error cannot retain another cluster's frame");
    await seed({...healthy("other"),paused:true});
    const paused=page.refresh();
    requests.at(-1).reject(new TypeError("offline"));await paused;
    assert(!badge(),"a paused frame must not be labeled normal");
  }else if(scenario==="collector"){
    const c=healthy().controllers[0];
    c.radio={observation_status:"failed",last_radio_success_at:at-1,last_radio_attempt_at:at,
      commands:{"show ap radio-summary":{status:"transport_error"}}};
    await seed({...healthy(),controllers:[c]});
    assert.strictEqual(badge().hidden,false);
    assert.match(badge().textContent,/장비 수집 실패.*직전 정상 데이터 유지 중.*KST/);
    assert.notStrictEqual(out.children[0].text, "조회 정상", "must preserve current failure state");
    for(const state of ["partial","parse_error","permission_denied"]){
      c.radio.commands["show ap radio-summary"].status=state;
      await seed({...healthy(),controllers:[c]});
      assert.strictEqual(badge().hidden,true);
    }
  }else if(scenario==="idle"){
    await seed();
    const previous=out.children;
    page.automaticRefresh(true);
    assert.strictEqual(requests.length,2,"focus outside diagnostics must not suppress refresh");
    assert.strictEqual(out.children,previous);
    requests.at(-1).resolve(healthy());
    await new Promise(setImmediate);
    assert.strictEqual(out.children[0].text,"공통 수집 진단 · fixture");
    assert.deepStrictEqual(notices,[]);
  }else if(scenario==="editing"){
    open=true;
    page.automaticRefresh(true);
    assert.strictEqual(requests.length,0,"open disclosure must suppress refresh");
    open=false;
    document.activeElement=input;
    for(const tag of ["INPUT","TEXTAREA","SELECT"]){
      input.tagName=tag;
      page.automaticRefresh(true);
      assert.strictEqual(requests.length,0,tag+" must suppress refresh");
    }
    document.activeElement=outside;
    page.automaticRefresh(true);
    assert.strictEqual(requests.length,1,"refresh must resume after editing");
  }else if(scenario==="offline-modal"){
    document.body={dataset:{offlineAnalysis:"true"}};
    page.automaticRefresh(true);
    assert.strictEqual(requests.length,0,"an offline modal must suppress diagnostics refresh");
    delete document.body.dataset.offlineAnalysis;
    page.automaticRefresh(true);
    assert.strictEqual(requests.length,1,"diagnostics refresh must resume after closing the modal");
  }else if(scenario==="in-flight"){
    await seed();
    const previous=out.children;
    const pending=page.refresh();
    open=true;
    requests.at(-1).resolve(healthy());
    await pending;
    assert.strictEqual(out.children,previous,"response erased newly opened disclosure");
    assert.deepStrictEqual(notices,[]);
  }else if(scenario==="foreground"){
    document.activeElement=input;
    const pending=page.refresh(true);
    assert.strictEqual(requests.length,1);
    assert.strictEqual(out.children[0].text,"공통 수집 진단 조회 중");
    requests[0].reject(new Error("offline"));
    await pending;
    assert.strictEqual(out.children[0].text,message);
    assert.deepStrictEqual(notices,[]);
  }else throw new Error("unknown scenario: "+scenario);
})().catch(error=>{console.error(error);process.exitCode=1;});
"""


@unittest.skipUnless(shutil.which("node"), "Node is required for deterministic diagnostics regression")
class DiagnosticsRefreshTests(unittest.TestCase):
    def run_scenario(self, scenario):
        result = subprocess.run(
            ["node", "-e", HARNESS, str(SOURCE), scenario],
            capture_output=True, encoding="utf-8", timeout=10, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_background_failure_preserves_dom_and_notifies(self):
        self.run_scenario("failure")

    def test_idle_auto_refresh_dispatches(self):
        self.run_scenario("idle")

    def test_open_details_and_focused_input_suppress_auto_refresh(self):
        self.run_scenario("editing")

    def test_offline_modal_suppresses_refresh_until_closed(self):
        self.run_scenario("offline-modal")

    def test_newly_opened_details_survive_inflight_response(self):
        self.run_scenario("in-flight")

    def test_forced_refresh_still_shows_loading_and_error(self):
        self.run_scenario("foreground")

    def test_background_diagnostics_fail_closed_on_scope_or_auth_change(self):
        self.run_scenario("scope")

    def test_confirmed_diagnostic_failure_keeps_dated_previous_reference_only(self):
        self.run_scenario("collector")
