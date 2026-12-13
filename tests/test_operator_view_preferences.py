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
const {operatorViewPrefs: sanitize, operatorViewPrefsKey: key, operatorViewStart: start, operatorScreenResetPrefs: reset} = ctx.window.AwqmUnified;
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
for(const density of ["roomy","compact"])assert.equal(sanitize({density,font:"lg"}).density,density);
for(const density of ["__proto__",true,1,null,["compact"],"compact;INVALID"])assert.equal(sanitize({density}).density,undefined);
for(const shortcuts of [true,false])assert.equal(sanitize({shortcuts}).shortcuts,shortcuts);
for(const shortcuts of ["true",1,null,[]])assert.equal(sanitize({shortcuts}).shortcuts,undefined);
for(const highContrast of [true,false])assert.equal(sanitize({highContrast}).highContrast,highContrast);
for(const highContrast of ["true",1,null,[]])assert.equal(sanitize({highContrast}).highContrast,undefined);
assert.equal(JSON.stringify(sanitize({sort:"severity"})), '{"sort":"severity"}');
assert.equal(JSON.stringify(reset({...stored,density:"compact",drawerWidth:620,shortcuts:false,highContrast:true,
  notes:{sample:"FIXTURE"},password:"FIXTURE"})), '{"theme":"light","font":"lg","shortcuts":false,"highContrast":true}');
const layout = sanitize({overviewLayout:{
  order:["client","summary","client","rf","__proto__"],
  hidden:["ap","client","history","history"], secret:"FIXTURE"
}}).overviewLayout;
assert.equal(JSON.stringify(layout),'{"order":["client","rf","history","radio"],"hidden":["client","history"]}');
assert.equal(sanitize({overviewLayout:{order:["rf"],hidden:[],extra:1}}).overviewLayout.extra,undefined);
for(const malformed of [null, [], {}, {order:"rf", hidden:[]}, {order:[],hidden:null},
  {order:Array(13).fill("rf"),hidden:[]}])assert.equal(sanitize({overviewLayout:malformed}).overviewLayout,undefined);
assert.equal(reset({overviewLayout:layout,theme:"light"}).overviewLayout,undefined);
assert.equal(reset({overviewLayout:layout,theme:"light"}).theme,"light");
assert.equal(JSON.stringify(start("",stored,false)), '{"view":"observations","tab":"ap"}');
assert.equal(JSON.stringify(start("observations/wlc",stored,false)), '{"view":"observations","tab":"wlc"}');
assert.equal(JSON.stringify(start("view=observations&tab=ssids",stored,false)), '{"view":"observations","tab":"ssids"}');
assert.equal(JSON.stringify(start("overview",stored,false)), '{"view":"overview","tab":null}');
assert.equal(JSON.stringify(start("settings=grant",stored,true)), '{"view":"settings","tab":null}');
'''
        subprocess.run(["node", "-e", assertions, str(source)],check=True,capture_output=True,text=True)
