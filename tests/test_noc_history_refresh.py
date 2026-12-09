"""Synthetic checks for NOC history reuse and selected WLC filtering."""
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import Mock
from urllib.parse import urlsplit

from awqm.operations_queries import read_query


class NocHistoryRefreshTests(unittest.TestCase):
    def test_history_query_keeps_selected_wlc_filter(self):
        token = "a" * 32
        path = urlsplit(f"/api/history?id={token}&start=100&end=150&resolution=raw&controller=WLC-3")
        view, record = Mock(), Mock()
        status, response = read_query(path, view, record, source="desktop", role="operator")
        self.assertEqual(status, 200)
        self.assertIs(response, view.history.return_value)
        view.history.assert_called_once_with(token, 100, 150, "raw", controller="WLC-3")
        record.assert_called_once_with("history", token)

    @unittest.skipUnless(shutil.which("node"), "requires node runtime")
    def test_noc_repaints_do_not_repeat_unchanged_history(self):
        source = Path(__file__).resolve().parents[1] / "awqm/static/diagnostic-charts.js"
        script = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const window = {};
let now = 12000000;
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"),
                   {window, URLSearchParams, Date:{now:()=>now}});
const calls = [];
let cache, fail = false, overview = {published_at:100};
const {drawTrend} = window.AwqmDiagnosticCharts.createCharts({
  el:(_tag, label)=>label,
  request:async url => {
    calls.push(url);
    if (fail) throw Error("unavailable");
    return {rows:[]};
  },
  isExpired:()=>false,
  getOverviewData:()=>overview,
  getTrendCache:()=>cache,
  setTrendCache:x=>{cache=x;},
});
const target = {id:"synthetic", observed_at:11990, controller:"WLC-3"};
const out = {isConnected:true, replaceChildren:()=>{}};
(async()=>{
  // An unchanged radio and range may re-render many times between polls.
  await drawTrend(target, 1, out);
  for(let i=0;i<8;i++){
    overview.published_at++;
    await drawTrend(target, 1, out);
  }
  assert.equal(calls.length, 1, "a publication heartbeat is not a new RF sample");
  const first = new URLSearchParams(calls[0].split("?")[1]);
  assert.equal(first.get("end"), "11991", "exclude unpublished observations from the trend");
  assert.equal(first.get("start"), "8391", "keep the complete one-hour interval");
  await drawTrend({...target, observed_at:12000}, 1, out);
  assert.equal(calls.length, 2, "a fresh RF sample must reload");
  overview.service_ap_monitoring={selected_group:"different-group"};
  await drawTrend(target, 1, out);
  assert.equal(calls.length, 3);
  assert.match(calls.at(-1), /controller=WLC-3/);
  now+=60000;
  fail=true;
  await drawTrend(target, 1, out);
  fail=false;
  await drawTrend(target, 1, out);
  assert.equal(calls.length, 5, "failed requests are retried on the next repaint");
})().catch(err=>{console.error(err);process.exitCode=1});
"""
        result = subprocess.run(["node", "-e", script, str(source)], capture_output=True,
                                text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
