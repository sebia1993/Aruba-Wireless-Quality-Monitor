"""Run the real overview refresh function with a held local response."""
from pathlib import Path
import shutil
import subprocess
import unittest

SOURCE = Path(__file__).resolve().parents[1] / "awqm/static/diagnostic.js"
HARNESS = r"""
const fs = require("fs"), vm = require("vm"), assert = require("assert");
const source = fs.readFileSync(process.argv[1], "utf8");
const start = source.indexOf("async function refresh(force=false){");
const end = source.indexOf("\nfunction clearDetail(){", start);
assert(start !== -1 && end > start);
const requests = [], publications = [], noticeFrames = [];
const el = {setAttribute(){},querySelector(){return null},querySelectorAll(){return []},toggleAttribute(){},removeAttribute(){}};
const page = vm.createContext({
  awaitBookmarkScope:()=>false, primaryScopeSelected:()=>false,
  view:"noc", desktopHost:true, nocDetailed:false, refreshPaused:false, kioskActive:false, busy:false, expired:false, revision:0, boardFilters:{}, publicationPending:false,
  boardOverviewRequest:null, boardRfBand:"5GHz", overviewData:null, overviewError:"", snapshot:null,
  displayEpoch:0, noteRenderedEvidence(){}, applyMaintenanceScope(){}, showOperatorCollection(){},
  operatorNotificationEpoch:0, operatorNotificationsReady:()=>false,
  resetOperatorNotifications(){}, checkOperatorNotifications(data){noticeFrames.push(data.published_at);},
  unified:{}, roleLabel:"권한: operator", $:id=>id==="content"?el:id==="role"?{textContent:page.roleLabel}:null, boardView:v=>v==="noc"||v==="overview",
  listView:()=>false, deviceSection:()=>false, scopeParams: filters=>new URLSearchParams(filters),
  render:()=>publications.push(page.overviewData.published_at), notice(){}, syncGlobalWlcOptions(){}, updateScopeBar(){},
  request:key=>new Promise(resolve=>requests.push({key,resolve})),
});
vm.runInContext(source.slice(start,end),page);
(async()=>{
  const automatic=page.refresh();
  const manual=page.refresh(true);
  const secondClick=page.refresh(true);
  assert.strictEqual(requests.length,1,"same-scope auto/manual/rapid clicks must share one request");
  page.boardFilters={controller:"fixture-wlc"};
  const scoped=page.refresh(true);
  assert.strictEqual(requests.length,2,"a different scope must issue a new request");
  const query=new URL(requests[1].key,"https://example.invalid").searchParams;
  assert.strictEqual(query.get("controller"),"fixture-wlc");
  assert.strictEqual(query.get("rf_summary"),"omit");
  assert.strictEqual(query.get("noc_current"),"1");
  requests[1].resolve({available:true,published_at:200});
  await scoped;
  requests[0].resolve({available:true,published_at:100});
  await Promise.all([automatic,manual,secondClick]);
  assert.deepStrictEqual(publications,[200],"superseded response must not replace current scope");
  const next=page.refresh(true);
  assert.strictEqual(requests.length,3,"next manual refresh must run after completion");
  requests[2].resolve({available:true,published_at:300});
  await next;
  assert.deepStrictEqual(publications,[200,300]);
  const held=page.refresh();
  await page.refresh(true);
  await page.refresh(true);
  assert.strictEqual(requests.length,4,"rapid clicks must not overlap the current request");
  requests[3].resolve({available:true,published_at:400});
  await held;
  assert.strictEqual(requests.length,5,"the queued manual refresh must dispatch exactly once");
  requests[4].resolve({available:true,published_at:500});
  await new Promise(setImmediate);
  assert.deepStrictEqual(publications,[200,300,400,500]);
  const prefrozen=page.refresh();
  page.displayEpoch++;
  page.displayEpoch++;
  await page.refresh(true);
  assert.strictEqual(requests.length,6,"only the existing request stays in flight after unfreeze");
  requests[5].resolve({available:true,published_at:600});
  await prefrozen;
  assert.strictEqual(requests.length,7,"one explicit refresh is queued after ignoring the unfrozen old request");
  requests[6].resolve({available:true,published_at:700});
  await new Promise(setImmediate);
  assert.deepStrictEqual(publications,[200,300,400,500,700]);
  const premute=page.refresh();
  page.operatorNotificationEpoch++;
  requests[7].resolve({available:true,published_at:800});
  await premute;
  assert.deepStrictEqual(publications,[200,300,400,500,700,800]);
  assert.deepStrictEqual(noticeFrames,[200,300,400,500,700],
    "an in-flight frame may update the board but cannot alert after mute or scope reset");
  for(const mode of ["kiosk","detail"]){
    page.kioskActive=mode==="kiosk";
    page.nocDetailed=mode==="detail";
    if (page.nocDetailed){
      const count=requests.length;
      page.refreshPaused=true;
      await page.refresh();
      await page.refresh(true);
      assert.strictEqual(requests.length,count,"paused detailed NOC must remain frozen");
      page.refreshPaused=false;
    }
    const updated=page.refresh(true);
    assert(!requests.at(-1).key.includes("rf_summary=omit"),mode+" needs RF cluster data");
    assert(!requests.at(-1).key.includes("noc_current="),mode+" does not request simple NOC evidence");
    requests.at(-1).resolve({available:true,published_at:900});
    await updated;
  }
  const oldScope=page.refresh(true);
  page.displayEpoch++;
  requests.at(-1).resolve({available:true,published_at:1000});
  await oldScope;
  assert.strictEqual(publications.at(-1),900,"manual reads cannot survive a scope change");
  page.kioskActive=false;
  page.nocDetailed=false;
  page.desktopHost=false;
  for(const [role,visible] of [["viewer",false],["operator",true],["admin",true],["anonymous",false]]){
    page.roleLabel="권한: "+role;
    const checked=page.refresh(true);
    const req=requests.at(-1);
    assert.strictEqual(new URL(req.key,"https://example.invalid").searchParams.has("noc_current"),
      visible,role+" current evidence request");
    req.resolve({available:true,published_at:1100});
    await checked;
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
"""


@unittest.skipUnless(shutil.which("node"), "Node is required for deterministic NOC refresh regression")
class NocOverviewRefreshTests(unittest.TestCase):
    def test_coalesces_same_scope_but_not_new_scope(self):
        result = subprocess.run(["node", "-e", HARNESS, str(SOURCE)], capture_output=True,
                                encoding="utf-8", timeout=10, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
