"""RF sparklines contain only valid, same-context committed observations."""
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "Node is required")
class OperatorRfSparklineTests(unittest.TestCase):
    def test_thresholds_and_gaps_are_not_fake_observations(self):
        script = r"""
const assert=require("node:assert/strict");
global.window={};
require("./awqm/static/diagnostic-charts.js");
const {sparklineGeometry,quickRfHistory}=window.AwqmDiagnosticCharts;
const r=(observed_at, utilization, interference, context_id="a")=>
  ({observed_at, utilization, interference, context_id});
const data={resolution:"raw",start:100,end:160,rows:[
  r(99,95,90),r(100,0,30),r(110,75,20),r(120,null,40),
  r(130,120,0),r(140,60,25,"b"),r(150,50,-1,"b"),r(160,100,100,"b"),
]};
const lines=sparklineGeometry(data,12);
assert.deepEqual(lines.utilization.segments.map(s=>s.map(p=>p.value)),[[0,75],[60,50]]);
assert.deepEqual(lines.interference.segments.map(s=>s.map(p=>p.value)),[[30,20,40,0],[25]]);
assert.equal(lines.utilization.threshold,75);
assert.equal(lines.interference.threshold,30);
assert.equal(sparklineGeometry({...data,rows:[r(100,5,6),r(145,20,40)]},12).utilization.segments.length,2);
assert.equal(sparklineGeometry({...data,rows:[r(100,10,15,""),r(105,11,16,"")]}).utilization.segments.length,2);
assert.deepEqual(sparklineGeometry({...data,rows:[]}).utilization.segments,[]);
assert.equal(sparklineGeometry({...data,rows:[r(100,5,6),r(105,20,40)]},0).utilization.segments.length,2);
assert.equal(sparklineGeometry({...data,resolution:"1h"}),null);
assert.equal(quickRfHistory({id:"a".repeat(32),observed_at:86400,controller:"WLC-1"},24,90000).get("start"),"1");
assert.equal(quickRfHistory({id:"a".repeat(32),observed_at:86400,controller:"WLC-1"},6,90000).get("end"),"86401");
assert.equal(quickRfHistory({id:"a".repeat(32),observed_at:86400,controller:"WLC-1"},6,90000).get("controller"),"WLC-1");
assert.equal(quickRfHistory({id:"a".repeat(32),observed_at:90001},1,90000),null);
assert.equal(quickRfHistory({id:"a".repeat(32),observed_at:86400},2,90000),null);
"""
        result = subprocess.run(["node", "-e", script], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_range_stats_use_true_maximum_and_exact_weighted_buckets(self):
        script=r"""
const assert=require("node:assert/strict");
global.window={};
require("./awqm/static/diagnostic-charts.js");
const {historyRangeStats}=window.AwqmDiagnosticCharts;
const raw={resolution:"raw",start:100,end:200,rows:[
  {observed_at:109,utilization:99,interference:99},
  {observed_at:110,utilization:0,interference:0},
  {observed_at:120,utilization:50,interference:100},
  {observed_at:125,utilization:null,interference:1000},
  {observed_at:130,utilization:100,interference:100},
]};
const rr=historyRangeStats(raw,110,130);
assert.deepEqual(rr.utilization,{samples:2,average:25,maximum:50});
assert.deepEqual(rr.interference,{samples:2,average:50,maximum:100});
assert.equal(historyRangeStats(raw,131,140).utilization.average,null);
assert.equal(historyRangeStats(raw,131,131),null);
const up=(bucket,valid,utilization_avg,utilization_max,interference_avg)=>
  ({bucket,valid,observed:valid,utilization_avg,utilization_max,interference_avg});
const buckets={resolution:"5m",start:0,end:1500,rows:[
  up(0,3,100,100,100),up(300,1,10,12,5),up(600,3,30,58,25),
  up(900,4,100,100,100),
]};
const avg=historyRangeStats(buckets,250,1000);
assert.deepEqual(avg.utilization,{samples:4,average:25,maximum:58});
assert.deepEqual(avg.interference,{samples:4,average:20,maximum:null});
assert.equal(avg.excludedBoundaryRows,2);
"""
        result=subprocess.run(["node","-e",script],cwd=Path(__file__).resolve().parents[1],
                              capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stderr)
