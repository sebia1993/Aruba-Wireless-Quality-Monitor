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
assert.equal(r(hash+"&settings=secret"),null);
assert.equal(r(hash+"&quick=high_utilization"),null);
assert.equal(r("share=1&view=observations&tab=client&quick=attention"),null);
assert.equal(r("share=1&view=incidents&tab=hourly"),null);
assert.equal(s({view:"incidents",tab:"current",band:"2.4GHz",quick:"clients"}),"share=1&view=incidents&tab=current&band=2.4GHz&quick=clients");
assert.equal(JSON.stringify(start("observations/wlc",{view:"settings"},false)), '{"view":"observations","tab":"wlc"}');
'''
        result=subprocess.run(["node","-e",assertions,str(source)],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)


    def test_login_preserves_canonical_same_origin_fragments_only(self):
        source=Path(__file__).resolve().parents[1]/"awqm/static/login-detail.js"
        assertions=r"""
const vm=require("node:vm"),fs=require("node:fs"),assert=require("node:assert/strict");
const form={},ctx={document:{querySelector:()=>form},window:{addEventListener(){}},location:{hash:""}};
vm.createContext(ctx); vm.runInContext(fs.readFileSync(process.argv[1],"utf8"),ctx);
const ok="#share=1&view=observations&tab=ap&band=5GHz&quick=attention&area=1&sort=name";
for(const [hash,want] of [[ok,ok],["#radio/"+"a".repeat(32),"#radio/"+"a".repeat(32)],
  [ok+"&settings=secret",""],[ok+"&q=private",""],["#share=1&view=https://elsewhere.invalid&tab=ap",""],
  [ok+"&quick=clients",""]]){
  ctx.location.hash=hash;ctx.syncDetailDestination();
  assert.equal(form.action,"/auth/login"+want);
}
"""
        result=subprocess.run(["node","-e",assertions,str(source)],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
