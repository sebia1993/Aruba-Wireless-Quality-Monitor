import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"), "Node required")
class OperatorViewPreferencesTests(unittest.TestCase):
    def test_issued_scope_and_allowlisted_values_only(self):
        source = Path(__file__).resolve().parents[1]/"awqm/static/unified.js"
        assertions = r'''
const vm = require("node:vm"), fs = require("node:fs"), assert = require("node:assert/strict");
const ctx = {document:{body:{dataset:{}}},location:{hash:""},window:{},URLSearchParams};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"),ctx);
const {operatorViewPrefs: sanitize, operatorViewPrefsKey: key, operatorViewStart: start} = ctx.window.AwqmUnified;
assert.equal(typeof sanitize, "function");
const scope = "a".repeat(64);
assert.equal(key(scope,"operator"), "awqm_ui_prefs_v1-"+scope+"-operator");
assert.notEqual(key(scope,"operator"),key(scope,"admin"));
assert.equal(key(scope,"none"),null);
assert.equal(key("wrong","operator"),null);
for(const v of [340,420,680])assert.equal(sanitize({drawerWidth:v}).drawerWidth,v);
for(const v of [339,681,419.5,"420",null,NaN])assert.equal(sanitize({drawerWidth:v}).drawerWidth,undefined);
const stored = sanitize({view:"observations",tab:"ap",sort:"name",areaGrouped:true,hours:24,theme:"light",font:"lg",
  q:"PRIVATE",controller:"WLC-SECRET",area:"OPAQUE",quickRadio:"attention",ssid:"SECRET"});
assert.equal(JSON.stringify(stored),'{"view":"observations","tab":"ap","sort":"name","areaGrouped":true,"hours":24,"theme":"light","font":"lg"}');
assert.equal(JSON.stringify(sanitize({view:"noc",theme:"bad",font:"large",areaGrouped:"yes",hours:"24",tab:"admin",sort:"__proto__"})), "{}");
assert.equal(JSON.stringify(start("",stored,false)), '{"view":"observations","tab":"ap"}');
assert.equal(JSON.stringify(start("observations/wlc",stored,false)), '{"view":"observations","tab":"wlc"}');
assert.equal(JSON.stringify(start("view=observations&tab=ssids",stored,false)), '{"view":"observations","tab":"ssids"}');
assert.equal(JSON.stringify(start("overview",stored,false)), '{"view":"overview","tab":null}');
assert.equal(JSON.stringify(start("settings=grant",stored,true)), '{"view":"settings","tab":null}');
'''
        subprocess.run(["node", "-e", assertions, str(source)],check=True,capture_output=True,text=True)
