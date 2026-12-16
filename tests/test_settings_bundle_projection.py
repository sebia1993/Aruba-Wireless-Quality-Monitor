import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"),"Node required")
class SettingsBundleProjectionTests(unittest.TestCase):
    def test_bundle_strictly_separates_browser_values_from_policy_upload(self):
        static=Path(__file__).resolve().parents[1]/"awqm/static"
        program=r'''
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const ctx={window:{},document:{body:{dataset:{}}},location:{hash:""},TextDecoder,TextEncoder,URLSearchParams};
vm.createContext(ctx);
for(const file of ["unified.js","diagnostic-dom.js","portable-backup.js"])
  vm.runInContext(fs.readFileSync(process.argv[1]+"/"+file,"utf8"),ctx);
const api=ctx.window.AwqmPortableBackup,key="a".repeat(32),marker="합성 메모 서버전송 금지";
(async()=>{
 const data={
  display:{settings:{display:{theme:"light"}}},
  notes:{ap:{version:1,kind:"ap",notes:{[key]:marker}}},
  policy:{sections:{collection_policy:{version:1,business_interval:90}}},
  wlcPins:{version:1,wlcPins:[key]}
 };
 const encoded=api.encodeBundle(data,{createdAt:1700000000,appVersion:"1.0.44"});
 const doc=await api.readBundle(new Blob([encoded]));
 assert.equal(doc.sections.notes.payload.ap.notes[key],marker);
 for(const selected of [[],["display","notes"],["wlcPins"]])assert.equal(api.policyUpload(doc,selected),null);
 const outbound=api.policyUpload(doc,["policy","display","notes","wlcPins"]);
 assert.equal(outbound.includes(marker),false);
 assert.equal(outbound.includes('"theme"'),false);
 assert.equal(outbound.includes(key),false);
 assert.equal(JSON.parse(outbound).sections.collection_policy.business_interval,90);
 const rawWithDuplicate=encoded.replace('"version":1','"version":1,"version":1');
 await assert.rejects(api.readBundle(new Blob([rawWithDuplicate])),/Invalid settings backup/);
 const unsafe=JSON.parse(encoded);
 unsafe.sections.policy.payload.sections.collection_policy.notes=marker;
 await assert.rejects(api.readBundle(new Blob([JSON.stringify(unsafe)])),/Invalid settings backup/);
 const wrong=JSON.parse(encoded);
 wrong.sections.notes.count=99;
 await assert.rejects(api.readBundle(new Blob([JSON.stringify(wrong)])),/Invalid settings backup/);
 const legacy={kind:"awqm_device_policy_bundle",version:1,sections:{
   rf_policy:{util_watch:52.5,updated_at:12,history:[{actor:"NOT-EXPORTABLE"}]},wlc_metadata:{groups:[]}}};
 // Explicitly derive transferable fields from an authenticated legacy export, never forward old audit.
 const clean=api.policyBundleFromLegacy(legacy);
 assert.equal(clean.sections.rf_policy.util_watch,52.5);
 assert.equal(clean.sections.rf_policy.history,undefined);
 assert.equal(clean.sections.wlc_metadata,undefined);
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
        result=subprocess.run(["node","-e",program,str(static)],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
