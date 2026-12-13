"""Daily report should never translate missing or future evidence into zero."""
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "Node is required")
class DailyReportModelTest(unittest.TestCase):
    def test_named_day_boundaries_time_coverage_and_peak(self):
        script=Path(__file__).resolve().parents[1]/"awqm/static/unified.js"
        subprocess.run(["node","-e",r"""
const fs=require('node:fs'), vm=require('node:vm'), assert=require('node:assert/strict');
const env={window:{},document:{body:{dataset:{host:'service'}}},
           location:{hash:''},URLSearchParams};
vm.runInNewContext(fs.readFileSync(process.argv[1],'utf8'),env);
const report=env.window.AwqmUnified.operatorDailyReport;
const day=1796914800, now=day+4*3600+12;
const observed=(hour, measured, danger, watch)=>(
  {hour,start:day+hour*3600,state:'observed',measured,danger,watch});
const hours=Array.from({length:24},(_,hour)=>({hour,start:day+hour*3600,state:hour>4?'future':'unknown'}));
hours[0]=observed(0,4,0,0);
hours[1]=observed(1,8,1,2);
hours[2]=observed(2,12,1,2);
hours[3].state='capacity';
hours[4].state='excluded';
const result=report({day_start:day,hours,basis:'current_process_committed_observations'},now);
assert.equal(result.day,day);
assert.equal(result.known,3);
assert.equal(result.flagged,2);
assert.equal(result.missing,1);
assert.equal(result.excluded,1);
assert.equal(result.peak.hour,1);
assert.equal(result.hours[0].danger,0);
assert.equal(result.hours[3].danger,null);
assert.equal(result.hours[5].state,'future');
assert.equal(report({day_start:day,hours},day+86401),null);
assert.equal(report({day_start:day,hours:hours.slice(0,23)},now),null);
hours[1]=observed(1,1,3,0);
hours[5]=observed(5,10,4,0);
const invalid=report({day_start:day,hours},now);
assert.equal(invalid.hours[1].state,'unknown');
assert.equal(invalid.hours[5].state,'future');
assert.equal(invalid.peak.hour,2);
hours[2].start+=1800;
assert.equal(report({day_start:day,hours},now),null);
""",str(script)],check=True)
