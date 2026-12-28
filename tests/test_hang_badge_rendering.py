"""Keep Hang badge rendering tied to the server-qualified observation verdict."""
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "Node is required")
class HangBadgeRenderingTests(unittest.TestCase):
    def test_only_qualified_open_suspicions_and_one_coverage_note(self):
        script = Path(__file__).resolve().parents[1] / "awqm/static/hang-panel.js"
        result = subprocess.run(["node", "-e", r"""
const a=require("node:assert/strict");
global.window={};require(process.argv[1]);
const panel=window.AwqmHangPanel({el:(tag,text,cls)=>({tag,text,cls})});
const parent={children:[],append(n){this.children.push(n);}};
for(const state of [
  null, {quality:"UNKNOWN",stage:"SUSTAINED",badge:null},
  {quality:"OBSERVED",stage:"SUSTAINED",badge:null},
  {quality:"OBSERVED",stage:"RECOVERING",badge:null},
  {quality:"SUPPRESSED",stage:"SUSPECTED",badge:"SUSPECTED"},
])panel.rowStatus(parent,state);
a.equal(parent.children.length,0);
panel.rowStatus(parent,{quality:"OBSERVED",badge:"SUSPECTED",service_impact:"UNVERIFIED"});
panel.rowStatus(parent,{quality:"OBSERVED",badge:"SUSTAINED",service_impact:"IMPACT_CONFIRMED",last_valid_utc:1770000000});
a.deepEqual(parent.children.map(x=>x.text),["통신 정지 의심(Hang)","통신 정지 의심 지속"]);
a.match(parent.children[0].cls,/watch/);
a.match(parent.children[1].title,/서비스 영향 확인 · 마지막 유효 관측/);
const note=panel.coverageNotice({state:"limited",observed_on_page:3,rows_on_page:5});
a.match(note.text,/통신 정지 여부를 확인할 수 있는 항목은 5개 중 3개/);
a.match(note.text,/정상 여부를 판단할 수 없습니다/);
a.match(panel.coverageNotice({state:"storage_unavailable"}).text,/저장할 수 없/);
a.match(panel.coverageNotice({state:"read_unavailable"}).text,/불러올 수 없/);
a.match(panel.coverageNotice({state:"disabled"}).text,/꺼져/);
a.equal(panel.coverageNotice({state:"observed"}),null);
""", str(script)], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
