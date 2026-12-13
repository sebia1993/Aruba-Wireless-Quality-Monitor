import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"), "Node required")
class OperatorFilterPresetTests(unittest.TestCase):
    def test_only_bounded_named_observation_views_survive(self):
        source = Path(__file__).resolve().parents[1] / "awqm/static/unified.js"
        script = r'''
const vm=require("node:vm"), fs=require("node:fs"), assert=require("node:assert/strict");
const ctx={document:{body:{dataset:{}}},window:{},location:{hash:""},URLSearchParams};
vm.createContext(ctx);vm.runInContext(fs.readFileSync(process.argv[1],"utf8"),ctx);
const p=ctx.window.AwqmUnified.operatorFilterPresets;
const good="share=1&view=observations&tab=ap&band=5GHz&quick=attention";
const entries=[{name:"  업무용  ",filter:good,secret:"discard"},
               {name:"업무용",filter:good},{name:"bad\nname",filter:good},
               {name:"no",filter:good+"&q=secret"},
               {name:"no",filter:"share=1&view=incidents&tab=current"}];
assert.equal(JSON.stringify(p(entries)),JSON.stringify([{name:"업무용",filter:good}]));
assert.equal(p(Array.from({length:32},(_,i)=>({name:"Preset "+i,filter:good}))).length,8);
assert.equal(p([{name:"x".repeat(33),filter:good}]).length,0);
assert.equal(p([{name:"a",filter:good},{name:"A",filter:good}]).length,1);
'''
        result = subprocess.run(["node", "-e", script, str(source)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
