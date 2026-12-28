import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"), "Node required")
class OperatorShareLinkTests(unittest.TestCase):
    def test_fields_and_share_fragment_preserve_only_approved_display_values(self):
        source=Path(__file__).resolve().parents[1]/"awqm/static/unified.js"
        assertions=r'''
const vm=require("node:vm"), fs=require("node:fs"), assert=require("node:assert/strict");
const ctx={document:{body:{dataset:{}}},window:{},location:{hash:""},URLSearchParams};
vm.createContext(ctx);vm.runInContext(fs.readFileSync(process.argv[1],"utf8"),ctx);
const {operatorFieldValue:v,operatorShareFragment:s,operatorReadShare:r,operatorViewStart:start}=ctx.window.AwqmUnified;
assert.equal(v("ap","AP-A / 테스트"),"AP-A / 테스트");
assert.equal(v("bssid","02:AA:00:11:22:33"),"02:AA:00:11:22:33");
assert.equal(v("bssid","mac:masked"),null);
assert.equal(v("ap","미확인"),null);
assert.equal(v("ap","AP\nnext"),null);
assert.equal(v("wiredMac","02:AA:00:11:22:33"),null);
assert.equal(v("ip","192.0.2.5"),null);
const payload={view:"observations",tab:"ap",band:"5GHz",quick:"attention",area:true,sort:"name",
  q:"192.0.2.100",id:"private",settings:"local-token",group:"f3",mac:"00:01:02:03:04:05"};
const hash=s(payload);
assert.equal(hash,"share=1&view=observations&tab=ap&band=5GHz&quick=attention&area=1&sort=name");
assert.equal(JSON.stringify(r(hash)),JSON.stringify({view:"observations",tab:"ap",band:"5GHz",quick:"attention",area:true,sort:"name"}));
assert.equal(s({view:"settings",tab:"admin"}),null);
assert.equal(s({view:"overview",settings:"PRIVATE",band:"5GHz"}),"share=1&view=overview");
assert.equal(r("share=1&view=overview").view,"overview");
assert.equal(r("share=1&view=overview&tab=ap"),null);
assert.equal(r(hash+"&settings=secret"),null);
assert.equal(r(hash+"&quick=high_utilization"),null);
assert.equal(r("share=1&view=observations&tab=client&quick=attention"),null);
const factory="share=1&view=observations&tab=ap&quick=factory_name";
assert.equal(s({view:"observations",tab:"ap",quick:"factory_name"}),factory);
assert.equal(r(factory).quick,"factory_name");
assert.equal(r(factory.replace("tab=ap","tab=radios")),null);
const total="share=1&view=observations&tab=ap&sort=total_clients_asc";
assert.equal(s({view:"observations",tab:"ap",sort:"total_clients_asc"}),total);
assert.equal(r(total).sort,"total_clients_asc");
assert.equal(r(total.replace("tab=ap","tab=radios")),null);
for(const review of ["all","confirmed","normal","unknown"]){
 const h=s({...payload, review});
 assert.equal(r(h).review,review);
 assert.equal(r(h+"&review=all"),null);
 assert.equal(r(h.replace("tab=ap","tab=radios")),null);
}
assert.equal(r(total+"&review=private-value"),null);
assert.equal(s({...payload,review:"review"}),hash);


assert.equal(r("share=1&view=incidents&tab=hourly"),null);
assert.equal(s({view:"incidents",tab:"current",band:"2.4GHz",quick:"clients"}),"share=1&view=incidents&tab=current&band=2.4GHz&quick=clients");
for(const k of ["ap","physical","radios","ssids","client","wlc","rf-cluster"]){
  assert.equal(start("observations/"+k,{},false).tab,k==="physical"?"ap":k);
}
for(const k of ["current","focus","hang","availability","common-cause","history","manual","ended","hourly"]){
  const t=start("incidents/"+k,{},false);
  assert.equal(t.tab,k);
  assert.equal(t.section,["history","manual","ended","hourly"].includes(k)?"history":"current");
  if(k!==t.section)assert.equal(r("share=1&view=incidents&tab="+k),null);
}
assert.equal(start("view=incidents&tab=manual&tab=hang",{},false).tab,null);
assert.equal(start("incidents/constructor",{},false).tab,null);
assert.equal(JSON.stringify(start("observations/wlc",{view:"settings"},false)), '{"view":"observations","tab":"wlc"}');
'''
        result=subprocess.run(["node","-e",assertions,str(source)],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)


    def test_login_preserves_canonical_same_origin_fragments_only(self):
        source=Path(__file__).resolve().parents[1]/"awqm/static/login-detail.js"
        assertions=r"""
const vm=require("node:vm"),fs=require("node:fs"),assert=require("node:assert/strict");
const form={},ctx={document:{querySelector:()=>form},window:{addEventListener(){}},location:{hash:""},URLSearchParams};
vm.createContext(ctx); vm.runInContext(fs.readFileSync(process.argv[1],"utf8"),ctx);
const ok="#share=1&view=observations&tab=ap&band=5GHz&quick=attention&area=1&sort=name";
const privateOk="#"+new URLSearchParams({bookmark:"1",screen:ok.slice(1),wlc:"b".repeat(32),area:"c".repeat(32)});
const badNested="#"+new URLSearchParams({bookmark:"1",screen:"share=1&view=overview&redirect=https://example.invalid",wlc:"b".repeat(32)});
const badArea="#"+new URLSearchParams({bookmark:"1",screen:"share=1&view=overview",area:"c".repeat(32)});
for(const [hash,want] of [[privateOk,privateOk],[privateOk+"&wlc="+"d".repeat(32),""],
                          [privateOk+"&settings=not-a-grant",""],[badNested,""],[badArea,""]]){
  ctx.location.hash=hash;ctx.syncDetailDestination();
  assert.equal(form.action,"/auth/login"+want);
}
for(const [hash,want] of [[ok,ok],["#share=1&view=overview","#share=1&view=overview"],
  ["#share=1&view=observations&tab=ap&sort=total_clients","#share=1&view=observations&tab=ap&sort=total_clients"],
  ["#share=1&view=observations&tab=radios&sort=total_clients",""],
  ["#share=1&view=observations&tab=radios&sort=interference_asc","#share=1&view=observations&tab=radios&sort=interference_asc"],
  ["#share=1&view=overview&settings=secret",""],["#radio/"+"a".repeat(32),"#radio/"+"a".repeat(32)],
  [ok+"&settings=secret",""],[ok+"&q=private",""],[ok+"&review=all",ok+"&review=all"],[ok+"&review=secret",""],[ok+"&review=all&review=unknown",""],["#share=1&view=https://elsewhere.invalid&tab=ap",""],
  [ok+"&review=normal",ok+"&review=normal"],[ok+"&quick=clients",""]]){
  ctx.location.hash=hash;ctx.syncDetailDestination();
  assert.equal(form.action,"/auth/login"+want);
}
"""
        result=subprocess.run(["node","-e",assertions,str(source)],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
