import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"), "Node required")
class OperatorApContextTests(unittest.TestCase):
    def test_note_text_and_recent_token_bounds(self):
        source = Path(__file__).resolve().parents[1] / "awqm/static/unified.js"
        script = r'''
const vm = require("node:vm"), fs=require("node:fs"), assert=require("node:assert/strict");
const ctx={document:{body:{dataset:{}}},location:{hash:""},window:{},URLSearchParams};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"),ctx);
const {operatorApNotes:n,operatorRecentAps:r}=ctx.window.AwqmUnified;
const ids=Array.from({length:102},(_,i)=>i.toString(16).padStart(32,"0"));
assert.equal(JSON.stringify(n({bad:"secret",[ids[0]]:"  <b>plain</b>\nnote ",[ids[1]]:true})),
  JSON.stringify({[ids[0]]:"<b>plain</b> note"}));
assert.equal(n({[ids[0]]:"한".repeat(150)})[ids[0]].length,120);
assert.equal(Object.keys(n(Object.fromEntries(ids.map(id=>[id,"one"])))).length,64);
assert.equal(JSON.stringify(r([ids[1],"raw AP",ids[0],ids[1],...ids.slice(2)])),JSON.stringify([ids[1],ids[0],...ids.slice(2,5)]));
assert.equal(JSON.stringify(r({bad:ids[0]})), "[]");
'''
        result = subprocess.run(["node", "-e", script, str(source)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


class OperatorApRecentQueryTests(unittest.TestCase):
    def test_bounded_exact_opaque_recent_lookup(self):
        from unittest.mock import patch
        from urllib.parse import urlsplit
        from awqm.operations_queries import read_query

        a, b = "a" * 32, "b" * 32
        path = "/api/observations/aps?recent="
        view = object()
        with patch("awqm.operations_queries.recent_ap_labels",
                   return_value=[{"id": a, "ap_name": "synthetic"}]) as lookup:
            result = read_query(urlsplit(path + a + "," + b + "&controller=WLC-1"),
                                view, lambda *args: None)
            self.assertEqual(result, (200, {"rows": [{"id": a, "ap_name": "synthetic"}]}))
            lookup.assert_called_once_with(view, (a, b), source="service",
                                           controller="WLC-1", desktop_cache=None)
            for q in (a+","+a, a+"&page=2", "raw-ap", "", ",".join([str(i)*32 for i in range(6)])):
                with self.subTest(q=q), self.assertRaises(ValueError):
                    read_query(urlsplit(path+q), view, lambda *args: None)
            self.assertEqual(lookup.call_count, 1)
