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
const requests = [], publications = [], noticeFrames = [], notices = [];
const el = {setAttribute(){},querySelector(){return null},querySelectorAll(){return []},toggleAttribute(){},removeAttribute(){}};
const page = vm.createContext({
  awaitBookmarkScope:()=>false, primaryScopeSelected:()=>false,
  view:"noc", desktopHost:true, nocDetailed:false, refreshPaused:false, kioskActive:false, busy:false, expired:false, revision:0, boardFilters:{}, publicationPending:false,
  boardOverviewRequest:null, boardRfBand:"5GHz", overviewData:null, overviewError:"", snapshot:null,
  operatorLocal:null, kst:t=>"T"+t,
  displayEpoch:0, noteRenderedEvidence(){}, applyMaintenanceScope(){}, showOperatorCollection(){},
  operatorNotificationEpoch:0, operatorNotificationsReady:()=>false,
  resetOperatorNotifications(){}, checkOperatorNotifications(data){noticeFrames.push(data.published_at);},
  unified:{}, role:"operator", $:id=>id==="content"?el:id==="role"?{dataset:{role:page.role}}:null, boardView:v=>v==="noc"||v==="overview",
  listView:()=>false, deviceSection:()=>false, scopeParams: filters=>new URLSearchParams(filters),
  render:()=>publications.push(page.overviewData.published_at), notice:value=>notices.push(value), syncGlobalWlcOptions(){}, updateScopeBar(){},
  request:key=>new Promise(resolve=>requests.push({key,resolve})),
});
const linkStart = source.indexOf("function browserTransportError(");
const linkEnd = source.indexOf("\nfunction showBrowserLink(",linkStart);
assert(linkStart !== -1 && linkEnd > linkStart);
vm.runInContext(source.slice(linkStart,linkEnd),page);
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
    page.role=role;
    const checked=page.refresh(true);
    const req=requests.at(-1);
    assert.strictEqual(new URL(req.key,"https://example.invalid").searchParams.has("noc_current"),
      visible,role+" current evidence request");
    req.resolve({available:true,published_at:1100});
    await checked;
  }
  // A restored record is dated evidence, never a live success. Test both
  // Desktop boards while preserving the real storage-error precedence.
  page.desktopHost=true;
  page.operatorLocal={seenAt:Date.now()/1000, header_control:{state:"stopped"}};
  for(const view of ["overview","noc"]){
    page.view=view;
    async function restored(at,status="paused"){
      const pull=page.refresh(true);
      requests.at(-1).resolve({available:false,paused:true,published_at:1400,last_saved_radio_at:at,
        radio_observation:{publication:{status,reason:status}}});
      await pull;
      return notices.at(-1);
    }
    assert.strictEqual(await restored(1300),"수집 시작 전 · 마지막 Radio 측정 T1300 KST");
    assert.strictEqual(await restored(null),"수집 시작 전");
    assert((await restored(1300,"storage_failed")).includes("저장 실패"));
    page.operatorLocal.header_control.tray_paused=true;
    assert.strictEqual(await restored(1300),"전체 수집 일시정지 · 마지막 Radio 측정 T1300 KST");
    page.operatorLocal.header_control={state:"stopped",caption:"3대 일시정지 중"};
    assert.strictEqual(await restored(1300),"3대 일시정지 중 · 마지막 Radio 측정 T1300 KST");
    page.operatorLocal.header_control={state:"stopped",caption:"계정 확인 필요"};
    assert.strictEqual(await restored(null),"계정 확인 필요");
    page.operatorLocal.header_control={state:"running"};
    assert.match(await restored(1300),/현재 실행의 Radio 측정값을 확인하지 못했습니다.*T1300 KST/);
    assert.match(await restored(1300,"storage_failed"),/저장 실패/);
    page.operatorLocal.header_control={state:"stopped"};
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
"""


@unittest.skipUnless(shutil.which("node"), "Node is required for deterministic NOC refresh regression")
class NocOverviewRefreshTests(unittest.TestCase):
    def test_coalesces_same_scope_but_not_new_scope(self):
        result = subprocess.run(["node", "-e", HARNESS, str(SOURCE)], capture_output=True,
                                encoding="utf-8", timeout=10, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
