import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"), "Node required")
class OperatorApCompareTests(unittest.TestCase):
    def test_snapshots_and_worse_metrics_require_compatible_observation(self):
        source=Path(__file__).resolve().parents[1]/"awqm/static/unified.js"
        script=r'''
const vm=require("node:vm"),fs=require("node:fs"),assert=require("node:assert/strict");
const ctx={document:{body:{dataset:{}}},window:{},location:{hash:""},URLSearchParams};
vm.createContext(ctx);vm.runInContext(fs.readFileSync(process.argv[1],"utf8"),ctx);
const {operatorApComparisonSnapshot:s,operatorApComparisonWorse:w}=ctx.window.AwqmUnified;
const d={identity_verified:true,available:true,id:"a".repeat(32),ap_name:"AP-3F-01",controller:"C1",controllers:["C1"]};
const radio={controller:"C1",band:"5GHz",channel:36,utilization:0,interference:13,noise:-96,clients:8,
  display_fresh:true,freshness:"observed",observed_at:2000,observation_attention:{status:"watch"}};
const a=s(d,radio);
const b=s({...d,id:"b".repeat(32),ap_name:"AP-3F-02"},
  {...radio,utilization:85,interference:1,noise:-80,clients:1,observation_attention:{status:"danger"}});
assert.equal(a.utilization,0);
assert.equal(JSON.stringify(w(a,b)),'{"utilization":1,"interference":0,"noise":1}');
assert.equal(JSON.stringify(w(a,{...b,at:2001})),"{}");
assert.equal(JSON.stringify(w(a,{...b,controller:"C2"})),"{}");
assert.equal(JSON.stringify(w(a,{...b,channel:48})),"{}");
assert.equal(JSON.stringify(w(a,{...b,status:"incomplete"})),"{}");
assert.equal(s(d,{...radio,display_fresh:false}).utilization,null);
assert.equal(s(d,{...radio,noise:0}).noise,null);
assert.equal(s(d,{...radio,clients:-1}).clients,null);
assert.equal(s({...d,paused:true},radio).utilization,null);
assert.equal(s({...d,identity_verified:false},radio),null);
assert.equal(s({...d,controllers:["C1","C2"]},radio).controller,null);
'''
        result=subprocess.run(["node","-e",script,str(source)],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
