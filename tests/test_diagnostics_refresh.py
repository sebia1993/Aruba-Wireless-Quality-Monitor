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
const outside = {tagName:"SELECT"};
let open = false;
const input = {tagName:"SELECT"};
const out = {
  children:[existing],
  hasChildNodes(){return this.children.length !== 0;},
  replaceChildren(...children){this.children=children;},
  querySelector(selector){assert.strictEqual(selector,"details[open]");return open ? {} : null;},
  contains(node){return node === input;}
};
const document = {hidden:false, activeElement:outside};
const page = vm.createContext({
  expired:false,busy:false,view:"diagnostics",desktopHost:false,diagRequestSeq:0,
  diagCache:null,diagScope:"fixture",lastAutomatic:0,selected:null,detailRoute:null,
  document,Date,URLSearchParams,
  $:id=>id==="content"?out:{hidden:true},
  el:makeNode, unified:null, kst:()=> "time", diagGroup:"", diagStatusFilter:"all",
  registeredWlcCatalog:[], Option:class {}, notice:text=>notices.push(text),
  request:path=>new Promise((resolve,reject)=>requests.push({path,resolve,reject}))
});
function load(from,to){
  const start=source.indexOf(from);
  const end=source.indexOf(to,start);
  assert(start >= 0 && end > start);
  vm.runInContext(source.slice(start,end),page);
}
load("async function renderDiagnostics(", "\nfunction renderObsPager(");
load("async function refresh(force=false){", "\nfunction clearDetail(");
load("function diagnosticsInteracting(", "\nfunction setWsStatus(");
(async()=>{
  const message="공통 수집 진단 정보를 조회할 수 없습니다.";
  if(scenario==="failure"){
    const pending=page.refresh();
    assert.strictEqual(requests[0].path,"/api/observations/diagnostics?controller=fixture");
    assert.deepStrictEqual(out.children,[existing],"pending request erased existing DOM");
    requests[0].reject(new Error("offline"));
    await pending;
    assert.deepStrictEqual(out.children,[existing],"failed request erased existing DOM");
    assert.deepStrictEqual(notices,[message]);
  }else if(scenario==="idle"){
    page.automaticRefresh(true);
    assert.strictEqual(requests.length,1,"focus outside diagnostics must not suppress refresh");
    assert.deepStrictEqual(out.children,[existing]);
    requests[0].resolve({controllers:[]});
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
  }else if(scenario==="in-flight"){
    const pending=page.refresh();
    open=true;
    requests[0].resolve({controllers:[]});
    await pending;
    assert.deepStrictEqual(out.children,[existing],"response erased newly opened disclosure");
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

    def test_newly_opened_details_survive_inflight_response(self):
        self.run_scenario("in-flight")

    def test_forced_refresh_still_shows_loading_and_error(self):
        self.run_scenario("foreground")
