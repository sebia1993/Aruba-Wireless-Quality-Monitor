"""Collector connection display transitions ignore delayed or unrelated errors."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

NODE=shutil.which("node")
ROOT=Path(__file__).resolve().parents[1]


@unittest.skipUnless(NODE,"node is required")
class OperatorBrowserLinkTests(unittest.TestCase):
    def test_primary_read_sequence_and_recovery(self):
        script=r"""
global.window={}; global.document={body:{dataset:{}}}; global.location={hash:""};
require(process.argv[1]);
const track=window.AwqmUnified.operatorBrowserLink();
const result=[];
result.push(track.observe(1,"success"));
result.push(track.observe(3,"transport"));
result.push(track.observe(2,"success"));  // obsolete completion can't reverse state
result.push(track.observe(4,"server"));
result.push(track.observe(5,"transport"));
result.push(track.observe(6,"transport"));
result.push(track.observe(7,"success"));
result.push(track.observe(8,"success"));
track.reset();
result.push(track.observe(10,"denied"));
result.push(track.observe(9,"transport"));
console.log(JSON.stringify(result));
"""
        path=ROOT/"awqm/static/unified.js"
        result=subprocess.check_output([NODE,"-e",script,str(path)],text=True)
        self.assertEqual(json.loads(result),["connected","checking","checking","connected",
                                             "checking","disconnected","recovered","recovered",
                                             "unknown","unknown"])
