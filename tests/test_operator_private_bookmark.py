"""Opaque display references do not transport scope or grant permissions."""
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "Node required")
class OperatorPrivateBookmarkTests(unittest.TestCase):
    def test_exact_browser_account_scope_and_no_raw_ids(self):
        source=Path(__file__).resolve().parents[1]/"awqm/static/unified.js"
        js=r"""
const fs=require("node:fs"), vm=require("node:vm"), assert=require("node:assert/strict");
const {webcrypto}=require("node:crypto");
const memory=new Map();
const ctx={document:{body:{dataset:{}}},window:{},location:{hash:""},URLSearchParams,
           TextEncoder,Uint8Array,crypto:webcrypto,localStorage:{getItem:k=>memory.get(k),setItem:(k,v)=>memory.set(k,v)}};
vm.createContext(ctx);vm.runInContext(fs.readFileSync(process.argv[1],"utf8"),ctx);
(async()=>{
  const ui=ctx.window.AwqmUnified;
  const account=ui.operatorPrivateBookmarkKey("a".repeat(64),"operator");
  const other=ui.operatorPrivateBookmarkKey("a".repeat(64),"admin");
  const raw="a".repeat(32), area="f".repeat(32);
  assert.equal(await ui.operatorPrivateBookmarkRef(account,"wlc","WLC-1"),null);
  const wlc=await ui.operatorPrivateBookmarkRef(account,"wlc",raw);
  const zone=await ui.operatorPrivateBookmarkRef(account,"area",area);
  assert.match(wlc,/^[a-f0-9]{32}$/);assert.notEqual(wlc,raw);
  assert.notEqual(await ui.operatorPrivateBookmarkRef(account,"area",raw),wlc);
  assert.notEqual(await ui.operatorPrivateBookmarkRef(other,"wlc",raw),wlc);
  assert.equal(await ui.operatorPrivateBookmarkRef(account,"wlc",raw),wlc);
  assert.equal(memory.size,2);
  assert.ok([...memory.values()].every(v=>/^[a-f0-9]{64}$/.test(v)&&!v.includes(raw)));
  assert.equal(await ui.operatorResolvePrivateBookmark(account,"wlc",wlc,[
    {id:"WLC-2",proof:"b".repeat(32)},{id:"WLC-1",proof:raw}]),"WLC-1");
  assert.equal(await ui.operatorResolvePrivateBookmark(account,"wlc",wlc,[{id:"WLC-2",proof:raw},{id:"WLC-1",proof:raw}]),null);
  assert.equal(await ui.operatorResolvePrivateBookmark(account,"wlc",wlc,[{id:"WLC-1",proof:"c".repeat(32)}]),null);
  assert.equal(await ui.operatorResolvePrivateBookmark(other,"wlc",wlc,[{id:"WLC-1",proof:raw}]),null);
  assert.equal(await ui.operatorResolvePrivateBookmark(account,"wlc",wlc,Array.from({length:201},()=>({id:"x",proof:raw}))),null);
  const state={view:"observations",tab:"ap",area:true,band:"5GHz",review:"all",q:"192.0.2.1",owner:"WLC-1"};
  const encoded=ui.operatorPrivateBookmarkFragment(state,{wlc,area:zone});
  assert.ok(encoded&&!encoded.includes("192.0.2.1")&&!encoded.includes("WLC-1")&&!encoded.includes(raw));
  const decoded=ui.operatorReadPrivateBookmark(encoded);
  assert.equal(decoded.screen.tab,"ap");assert.equal(decoded.screen.review,"all");assert.equal(decoded.wlc,wlc);assert.equal(decoded.area,zone);
  assert.equal(ui.operatorReadShare(encoded),null);
  const observed="rf:cluster-a", unknown="unconfirmed";
  for(const id of [observed,unknown]){
    const tag=await ui.operatorPrivateBookmarkRef(account,"primary",id);
    assert.match(tag,/^[a-f0-9]{32}$/);
    assert.equal(await ui.operatorResolvePrivateBookmark(account,"primary",tag,[{id,proof:id}]),id);
    assert.equal(await ui.operatorResolvePrivateBookmark(account,"primary",tag,[]),null);
  }
  const selected="group:east";
  const primary=await ui.operatorPrivateBookmarkRef(account,"primary",selected);
  const classified=ui.operatorPrivateBookmarkFragment(state,{wlc,primary,area:zone});
  assert.ok(classified&&!classified.includes("east"));
  assert.equal(ui.operatorReadPrivateBookmark(classified).primary,primary);
  assert.equal(ui.operatorReadPrivateBookmark(classified+"&primary="+primary),null);
  assert.equal(ui.operatorReadShare(classified),null);
  assert.equal(ui.operatorReadShare(ui.operatorShareFragment(state)+"&primary="+primary),null);
  const choices=[selected,"standalone"].map(id=>({id,proof:id}));
  assert.equal(await ui.operatorResolvePrivateBookmark(account,"primary",primary,choices),selected);
  assert.equal(await ui.operatorResolvePrivateBookmark(account,"primary",primary,choices.slice(1)),null);
  assert.equal(await ui.operatorResolvePrivateBookmark(other,"primary",primary,choices),null);
  assert.equal(ui.operatorReadPrivateBookmark(encoded+"&wlc="+wlc),null);
  assert.equal(ui.operatorReadPrivateBookmark(encoded+"&settings=PRIVATE"),null);
  assert.equal(ui.operatorPrivateBookmarkFragment({view:"incidents",tab:"current"},{area:zone}),null);
  assert.equal(ui.operatorPrivateBookmarkFragment({view:"observations",tab:"ap"},{area:"AP-raw"}),null);
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
        result=subprocess.run(["node","-e",js,str(source)],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
