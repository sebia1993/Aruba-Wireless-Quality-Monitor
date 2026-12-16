import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"), "Node required")
class OperatorRefreshCuesTests(unittest.TestCase):
    def test_literal_mark_ranges_and_reliable_row_changes(self):
        script=r'''
const vm=require("node:vm"),fs=require("node:fs"),assert=require("node:assert/strict");
const ctx={window:{},document:{body:{dataset:{}}},location:{hash:""},URLSearchParams};
vm.createContext(ctx);vm.runInContext(fs.readFileSync(process.argv[1],"utf8"),ctx);
const {operatorMarkRanges:m,operatorApMarkRanges:ap,operatorChangedRows:c}=ctx.window.AwqmUnified;
assert.equal(JSON.stringify(m("AP-3f.02:aa","3F.02:")),"[[3,9]]");
assert.equal(JSON.stringify(m("a.* b.*",".*")),"[[1,3],[5,7]]");
assert.equal(JSON.stringify(m("A<tag>&K","<tag>")),"[[1,6]]");
assert.equal(JSON.stringify(m("5GHz / 44, 2.4GHz / 144","ch44",true)),"[[7,9]]");
assert.equal(JSON.stringify(m("5GHz / 44","ch4",true)),"[]");
const selectedChannel=(labels, query)=>Array.from(m(labels,query,true), ([a,b])=>labels.slice(a,b));
assert.deepEqual(selectedChannel("2.4GHz · ch6, 5GHz · ch60, 5GHz / 6", "CH 6"),["6","6"]);
assert.deepEqual(selectedChannel("5GHz · ch36, 5GHz · ch149, 6GHz · ch36x", "ch36"),["36"]);
assert.deepEqual(selectedChannel("5GHz · ch149, 5GHz / 149", "ch149"),["149","149"]);
assert.deepEqual(selectedChannel("5GHz · ch600, 5GHz · ch60", "ch6"),[]);
assert.deepEqual(selectedChannel("5GHz · ch999", "ch999"),[]);
assert.equal(JSON.stringify(m("SiteA"," ")),"[]");
assert.equal(JSON.stringify(m("SiteA","x".repeat(129))),"[]");
assert.equal(JSON.stringify(ap("🌐3F–AP-02-X","3fap02")),"[[2,10]]");
assert.equal(JSON.stringify(ap("대한-연수","ㄷㅎㅇㅅ")),"[[0,5]]");
assert.equal(JSON.stringify(ap("대한 AP 연수","ㄷㅎㅇㅅ")),"[]");
assert.equal(JSON.stringify(ap("ch-44","ch44")),"[]");
assert.equal(JSON.stringify(ap("axxxb","a.*b")),"[]");
const item=(id,level,usage,at=20)=>({id,level,usage,at});
const prev={scope:"s",at:20,rows:[item("a","watch",45),item("b","watch",30),item("c","normal_reference",20),item("d",null,null)]};
const next={scope:"s",at:21,rows:[item("a","watch",55,21),item("b","watch",39.9,21),item("c","danger",22,21),item("d","watch",90,21),item("e","danger",22,21)]};
assert.equal(JSON.stringify(c(prev,next)), '["a","c"]');
assert.equal(JSON.stringify(c(prev,{...next,scope:"different"})), "[]");
assert.equal(JSON.stringify(c(prev,{...next,at:20})), "[]");
assert.equal(JSON.stringify(c(prev,{...next,rows:[item("a",null,90,21),item("c","danger",99,20)]})), "[]");
const rows=Array.from({length:50},(_,i)=>item(String(i),"watch",20));
assert.equal(JSON.stringify(c({scope:"s",at:20,rows},{scope:"s",at:21,rows:rows.map(r=>({...r,usage:65,at:21}))})), "[]");
'''
        source=Path(__file__).resolve().parents[1]/"awqm/static/unified.js"
        result=subprocess.run(["node","-e",script,str(source)],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
