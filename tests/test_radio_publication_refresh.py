"""Check the committed Radio refresh without relying on wall-clock timers."""
from pathlib import Path
import shutil
import subprocess
import unittest

SOURCE = Path(__file__).resolve().parents[1] / "awqm/static/diagnostic.js"
HARNESS = r"""
const fs = require("fs"), vm = require("vm"), assert = require("assert");
const source = fs.readFileSync(process.argv[1], "utf8");
const start = source.indexOf("function schedulePublicationRefresh(){");
const end = source.indexOf("\nfunction operatorDisplaySupported(){", start);
assert(start >= 0 && end > start);
const pending = [], calls = [];
const context = vm.createContext({
  view:"observations", obsHubState:{tab:"ap", apSubView:"radios"},
  document:{hidden:false}, publicationTimer:null, publicationPending:false,
  busy:false, expired:false, setTimeout:(fn,delay)=>pending.push({fn,delay}),
  automaticRefresh: committed=>calls.push(committed),
});
const keyStart=source.indexOf("function observationKey(){");
const keyEnd=source.indexOf("\nfunction changePrimaryScope",keyStart);
assert(keyStart >= 0 && keyEnd > keyStart);
vm.runInContext(source.slice(keyStart,keyEnd)+source.slice(start,end),context);
context.schedulePublicationRefresh();
context.schedulePublicationRefresh();
assert.strictEqual(pending.length,1,"same-turn notifications must stay coalesced");
assert.strictEqual(pending[0].delay,0,"a committed Radio view does not need an extra debounce delay");
pending.shift().fn();
assert.deepStrictEqual(calls,[true]);
context.busy=true;
context.schedulePublicationRefresh();
assert.strictEqual(pending.length,0);
assert(context.publicationPending);
context.busy=false;
context.schedulePublicationRefresh();
assert.strictEqual(pending.length,1);
pending.shift().fn();
assert.deepStrictEqual(calls,[true,true]);
context.view="noc";
context.schedulePublicationRefresh();
assert.strictEqual(pending[0].delay,120,"other views retain their debounce");
pending.shift().fn();
context.document.hidden=true;
context.schedulePublicationRefresh();
assert.strictEqual(pending.length,0);
"""

@unittest.skipUnless(shutil.which("node"), "Node is required for deterministic publication checks")
class RadioPublicationRefreshTests(unittest.TestCase):
    def test_committed_radio_refresh_skips_extra_delay_and_stays_coalesced(self):
        result = subprocess.run(["node", "-e", HARNESS, str(SOURCE)], capture_output=True,
                                encoding="utf-8", timeout=10, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
