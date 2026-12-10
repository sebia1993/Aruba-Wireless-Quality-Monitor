"""Deterministic view-age boundaries independent of the collector clock and transport."""
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "Node is required")
class OperatorDisplayFreshness(unittest.TestCase):
    def test_real_timestamps_and_twice_interval_with_three_minute_floor(self):
        harness = r"""
const assert=require("node:assert/strict");
global.window={}; global.document={body:{dataset:{}}}; global.location={hash:""};
require("./awqm/static/unified.js");
const age=window.AwqmUnified.operatorDisplayFreshness;
assert.deepEqual(age(100,60,279),{stale:false,minutes:2});
assert.deepEqual(age(100,60,280),{stale:true,minutes:3});
assert.deepEqual(age(100,300,699),{stale:false,minutes:9});
assert.deepEqual(age(100,300,700),{stale:true,minutes:10});
assert.deepEqual(age(100,undefined,280),{stale:true,minutes:3});
assert.deepEqual(age(100,"300",280),{stale:true,minutes:3});
for(const bad of [undefined,null,0,Infinity,400,"100"])
  assert.deepEqual(age(bad,60,300),{stale:false,minutes:null});
"""
        result = subprocess.run(["node", "-e", harness], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
