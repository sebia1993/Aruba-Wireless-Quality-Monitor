"""Verify that diagnostic qualifications remain visible outside their methodology."""
from pathlib import Path
import shutil
import subprocess
import unittest


SOURCE = Path(__file__).resolve().parents[1] / "awqm/static/diagnostic.js"
HARNESS = r"""
const assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");
const source = fs.readFileSync(process.argv[1], "utf8");
const start = source.indexOf("function noteIsOpen(");
const end = source.indexOf("\nfunction notice(", start);
assert(start >= 0 && end > start);
function el(tag, text, className) {
  return {tag, text, className, dataset:{}, children:[], append(...nodes){this.children.push(...nodes);}};
}
const page = vm.createContext({el});
vm.runInContext(source.slice(start,end), page);
const detailsText = "MAC·SSID 원문 미표시 <fixture>";
const note = page.diagnosticNote("client-observation","현장 미검증 · 원인 미확정","계산 기준",detailsText);
assert.equal(note.dataset.diagnosticNote,"client-observation");
const [badge, details] = note.children;
assert.equal(badge.className,"attention-badge");
assert.equal(badge.text,"현장 미검증 · 원인 미확정");
assert.equal(details.tag,"details");
assert.equal(details.open,false);
assert.equal(details.children[0].tag,"summary");
assert.equal(details.children[0].text,"계산 기준");
assert.equal(details.children[1].text,detailsText);
const prior = {querySelector(selector){
  assert.equal(selector,'[data-diagnostic-note="client-observation"] > details[open]');
  return details.open ? details : null;
}};
assert.equal(page.noteIsOpen(null,"client-observation"),false);
assert.equal(page.noteIsOpen(prior,"client-observation"),false);
details.open = true;
const updated = page.diagnosticNote("client-observation",badge.text,"계산 기준","새 설명",
                                    page.noteIsOpen(prior,"client-observation"));
assert.equal(updated.children[1].open,true);
assert.equal(updated.children[1].children[1].text,"새 설명");
"""


@unittest.skipUnless(shutil.which("node"), "Node is required for the diagnostic DOM harness")
class DiagnosticDisclosuresTests(unittest.TestCase):
    def test_keeps_core_qualification_visible_and_scopes_open_state(self):
        proc = subprocess.run(["node", "-e", HARNESS, str(SOURCE)], capture_output=True,
                              encoding="utf-8", timeout=10, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
