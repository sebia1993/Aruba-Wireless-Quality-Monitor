"""Verify the hot-path timestamp formatter reuses locale setup without changing labels."""
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "Node.js required")
class OperatorKstFormatterTests(unittest.TestCase):
    def test_observation_rows_reuse_one_formatter_and_keep_korean_labels(self):
        source = Path(__file__).resolve().parents[1] / "awqm/static/unified.js"
        script = r"""
const assert=require("node:assert/strict"), fs=require("node:fs"), vm=require("node:vm");
const context=vm.createContext({window:{},location:{hash:""},URLSearchParams,document:{
  body:{dataset:{}},
  createElement(tag){ return {tag,dataset:{},attrs:{},setAttribute(k,v){this.attrs[k]=v}}; }
}});
vm.runInContext(`
let allocations=0, legacyCalls=0;
const Actual=Intl.DateTimeFormat, legacy=Date.prototype.toLocaleString;
Intl.DateTimeFormat=function(...args){allocations++;return new Actual(...args);};
Date.prototype.toLocaleString=function(...args){legacyCalls++;return legacy.apply(this,args);};
`,context);
vm.runInContext(fs.readFileSync(process.argv[1],"utf8"),context);
const ui=context.window.AwqmUnified;
for(let i=0;i<240;i++){
  const ts=1797174000+3631*i;
  const date=new Date(ts*1000);
  const exact=date.toLocaleString("ko-KR",{timeZone:"Asia/Seoul",hour12:false})+" KST";
  assert.equal(ui.time(ts),exact);
  const mark=ui.observationTime(ts,true,ts+8);
  assert.equal(mark.dateTime,date.toISOString());
  assert.equal(mark.attrs["aria-label"],"최근 · "+exact);
}
assert.equal(ui.time(NaN),"미확인");
assert.deepEqual([...vm.runInContext("[allocations,legacyCalls]",context)],[1,0],
                 "all rows in a page must share one already-built KST formatter");
"""
        subprocess.run(["node", "-e", script, str(source)], check=True, capture_output=True, text=True)
