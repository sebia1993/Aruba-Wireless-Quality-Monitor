import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"), "Node required")
class BrowserBackupFileTests(unittest.TestCase):
    def test_reads_locally_and_rejects_ambiguous_json_without_echo(self):
        source = Path(__file__).resolve().parents[1] / "awqm/static/portable-backup.js"
        program = r"""
const {readFileSync, existsSync} = require("node:fs");
const {runInNewContext} = require("node:vm");
const assert = require("node:assert/strict");
const ctx = {window:{}, TextDecoder};
if(existsSync(process.argv[1])) runInNewContext(readFileSync(process.argv[1],"utf8"),ctx);
const read = ctx.window.AwqmPortableBackup?.readFile;
assert.equal(typeof read, "function", "Missing local backup file reader");
const file = text=>new Blob([text],{type:"application/json"});
const reject = /^Error: Invalid settings backup$/;
(async()=>{
  const good = '{"version":1,"settings":{"fixture":["a: \\" b","{","["],"one":{"v":1},"two":{"v":2}}}';
  assert.equal(JSON.stringify(await read(file(good))), JSON.stringify(JSON.parse(good)));
  for (const bad of [
    '{"version":1,"version":1,"settings":{}}',
    '{"version":1,"settings":{"name":"MARKER","\\u006eame":"other"}}',
    '{"version":1,"settings":{"a":[{},{"x":1,"x":2}]}}',
    '{"version":1,"settings":{"a":1e0}}',
    '{"version":1,"settings":{"a":1.0}}',
    '{"version":1,"settings":{"a":999999999999999999999}}',
    '{"version":1} trailing', '\uFEFF{}',
    '['.repeat(80)+'0'+']'.repeat(80),
  ]) await assert.rejects(read(file(bad)),reject);
  await assert.rejects(read(new Blob([new Uint8Array([255])])),reject);
  let opened = false;
  await assert.rejects(read({size:65537, async arrayBuffer(){opened=true;}}),reject);
  assert.equal(opened, false);
  await assert.rejects(read({size:1, async arrayBuffer(){return new Uint8Array(65537).buffer;}}),reject);
})().catch(error => {console.error(error);process.exitCode=1;});
"""
        result = subprocess.run(["node", "-e", program, str(source)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_preview_matches_python_and_rejects_nonportable_settings(self):
        import json
        from awqm.portable_settings_backup import encode_backup, preview_backup_restore

        static = Path(__file__).resolve().parents[1] / "awqm/static"
        current = {"presets": [{"name": "업무 시간", "filter": "share=1&view=observations&tab=ap&band=2.4GHz"}],
                   "display": {"theme": "dark", "highContrast": False, "font": "lg"},
                   "referenceThresholds": {"rfWatch": 10, "rfDanger": 20, "clientWatch": 30, "clientDanger": 40}}
        incoming = {"presets": [
                        {"name": "업무 시간", "filter": "share=1&view=observations&tab=ap&band=5GHz"},
                        {"name": "Radio 관심", "filter": "share=1&view=observations&tab=radios&sort=clients_asc"}],
                    "display": {"theme": "light", "highContrast": True, "drawerWidth": 420},
                    "overviewLayout": {"order": ["client", "radio", "history", "rf"], "hidden": ["rf", "client"]},
                    "columns": {"obs-ap": {"version": 1, "order": [
                        "ap", "wlc", "bands", "utilization", "interference", "clients", "status",
                        "radios", "metrics", "approval", "model", "time"], "hidden": ["model", "wlc"]}}}
        # Simulate a real legacy backup before the new encoder normalizes it.
        incoming["columns"]["obs-ap"]["hidden"].append("metrics")
        raw = json.dumps({"version": 1, "settings": incoming}).encode()
        normalized = json.loads(encode_backup(incoming))["settings"]["columns"]["obs-ap"]
        self.assertEqual(normalized["hidden"], ["model", "wlc"])
        self.assertEqual(normalized["order"], [name for name in incoming["columns"]["obs-ap"]["order"]
                                               if name != "metrics"])
        fixtures = json.dumps([current, raw.decode(), [preview_backup_restore(current, raw, mode)
                                                       for mode in ("merge", "replace")]])
        program = r"""
const {readFileSync} = require("node:fs");
const {createContext,runInContext} = require("node:vm");
const {join} = require("node:path");
const assert = require("node:assert/strict");
const ctx = createContext({window:{},document:{body:{dataset:{}}},location:{hash:""},TextDecoder,URLSearchParams});
for(const name of ["unified.js","diagnostic-dom.js","portable-backup.js"])
    runInContext(readFileSync(join(process.argv[1],name),"utf8"),ctx);
const {readFile,preview} = ctx.window.AwqmPortableBackup;
assert.equal(typeof preview,"function");
const [current, raw, expected] = JSON.parse(process.argv[2]);
const plain = value=>JSON.parse(JSON.stringify(value));
(async()=>{
  const document = await readFile(new Blob([raw]));
  for (const [i, mode] of ["merge","replace"].entries())
    assert.deepEqual(plain(preview(current,document,mode)),expected[i]);
  const column = document.settings.columns["obs-ap"];
  const project = ctx.window.AwqmDiagnosticDom.portableColumnSettings;
  const normalized = project(document.settings.columns)["obs-ap"];
  assert.deepEqual(plain(normalized.hidden), ["model","wlc"]);
  assert.equal(normalized.order.includes("metrics"), false);
  assert.deepEqual(plain(project({"obs-ap":normalized})["obs-ap"]), plain(normalized));
  assert.equal(project({"obs-ap":{...column,order:[...column.order,"metrics"]}}), null);
  assert.equal(project({"obs-ap":{...column,order:column.order.slice(1)}}), null);
  const clean = {version:1,settings:{}};
  for (const value of [
    {...clean,extra:"SYNTHETIC"}, {...clean,version:true},
    {version:1,settings:{display:{theme:"/SYNTHETIC"}}},
    {version:1,settings:{presets:[{name:"클라",filter:"share=1&view=observations&tab=client&controller=SYNTHETIC"}]}},
    {version:1,settings:{presets:[{name:"/tmp/path",filter:"share=1&view=observations&tab=ap"}]}},
    {version:1,settings:{presets:[{name:"API key sample",filter:"share=1&view=observations&tab=ap"}]}},
    {version:1,settings:{presets:[{name:"현장",filter:"share=1&view=observations&tab=ap&area=1&quick=attention"}]}},
    {version:1,settings:{display:{thresholdAudit:[]}}},
    {version:1,settings:{referenceThresholds:{rfWatch:41,rfDanger:40,clientWatch:30,clientDanger:40}}},
    {version:1,settings:{overviewLayout:{order:["rf","history","radio","client"],hidden:["rf","rf"]}}},
    {version:1,settings:{columns:{"obs-ap":{...plain(document.settings.columns["obs-ap"]),hidden:["ap"]}}}},
    {version:1,settings:{columns:{"dynamic-id":{...plain(document.settings.columns["obs-ap"])}}}}
  ]) assert.throws(()=>preview(current,value,"replace"),/^Error: Invalid settings backup$/);
  assert.throws(()=>preview({...current,password:"SYNTHETIC"},clean,"replace"),/^Error: Invalid settings backup$/);
  assert.throws(()=>preview(current,clean,"reset"),/^Error: Invalid settings backup$/);
})().catch(error => {console.error(error);process.exitCode=1;});
"""
        result = subprocess.run(["node", "-e", program, str(static), fixtures],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_private_notes_backup_is_bound_and_never_clears_or_exports_unsafe_text(self):
        source=Path(__file__).resolve().parents[1]/"awqm/static/portable-backup.js"
        program=r"""
const {readFileSync} = require("node:fs");
const {runInNewContext} = require("node:vm");
const assert = require("node:assert/strict");
const ctx={window:{}, TextDecoder};
runInNewContext(readFileSync(process.argv[1],"utf8"),ctx);
const api=ctx.window.AwqmPortableBackup;
const a="a".repeat(32), b="b".repeat(32), c="c".repeat(32), d="d".repeat(32);
const plain=x=>JSON.parse(JSON.stringify(x));
(async()=>{
  const current={[a]:"북쪽 회의실 3층", [b]:"접속 192.0.2.12", [c]:"다른 범위"};
  const raw=api.exportNoteBackup("ap",current,[a,b,d]);
  assert.deepEqual(JSON.parse(raw),{version:1,kind:"ap",notes:{[a]:current[a]}});
  assert(!raw.includes("192.0.2.12"));
  const next=JSON.stringify({version:1,kind:"ap",notes:{[a]:"북쪽 회의실 4층",[b]:"새로운 이름",[d]:"야간 점검"}});
  const doc=await api.readNoteBackup(new Blob([next]));
  assert.deepEqual(plain(api.previewNoteBackup("ap",current,doc,[a,b,d],"merge")),
    {settings:{...current,[d]:"야간 점검"}, changed:[d], unavailable:1});
  assert.deepEqual(plain(api.previewNoteBackup("ap",current,doc,[a,b],"replace")),
    {settings:{...current,[a]:"북쪽 회의실 4층"}, changed:[a], unavailable:2});
  assert.throws(()=>api.previewNoteBackup("wlc",current,doc,[a],"replace"));
  for(const note of ["API key 123","파일 C:\\secret","192.0.2.1","aa:bb:cc:00:00:00","hello\nworld",""]) {
    const invalid=JSON.stringify({version:1,kind:"ap",notes:{[a]:note}});
    await assert.rejects(api.readNoteBackup(new Blob([invalid])),/^Error: Invalid settings backup$/);
  }
  await assert.rejects(api.readNoteBackup(new Blob([next.replace('"version":1','"version":1,"version":1')])));
  const ids=Array.from({length:64},(_,i)=>i.toString(16).padStart(32,'0'));
  const full=Object.fromEntries(ids.map(id=>[id,"keep"]));
  assert.throws(()=>api.previewNoteBackup("ap",full,doc,[d],"merge"));
  assert.deepEqual(current,{[a]:"북쪽 회의실 3층",[b]:"접속 192.0.2.12",[c]:"다른 범위"});
})().catch(err=>{console.error(err);process.exitCode=1;});
"""
        result=subprocess.run(["node","-e",program,str(source)],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_wlc_pin_backup_only_carries_current_exact_bindings(self):
        source=Path(__file__).resolve().parents[1]/"awqm/static/portable-backup.js"
        program=r"""
const {readFileSync}=require("node:fs");
const {runInNewContext}=require("node:vm");
const a=require("node:assert/strict");
const ctx={window:{},TextDecoder};
runInNewContext(readFileSync(process.argv[1],"utf8"),ctx);
const p=ctx.window.AwqmPortableBackup;
const first="a".repeat(32),second="b".repeat(32),stale="c".repeat(32);
const proof=[{slot:"WLC-1",ref:first},{slot:"WLC-2",ref:second}];
const raw=p.exportWlcPins({"WLC-1":first,"WLC-2":stale,"WLC-3":null},proof);
a.deepEqual(JSON.parse(raw),{version:1,wlcPins:[first]});
a(!raw.includes("WLC-1"));
(async()=>{
 const doc=await p.readWlcPinBackup(new Blob([JSON.stringify({version:1,wlcPins:[first,second,stale]})]));
 const plan=p.previewWlcPins(doc,["WLC-1","WLC-3"],proof);
 a.deepEqual(JSON.parse(JSON.stringify(plan)),{additions:[{slot:"WLC-2",ref:second}],unavailable:1});
 a.throws(()=>p.previewWlcPins(doc,[],[...proof,{slot:"other",ref:first}]));
 a.throws(()=>p.previewWlcPins(doc,Array.from({length:20},(_,i)=>"hold-"+i),proof));
 for(const bad of [
    '{"version":1,"wlcPins":["WLC-1"]}',
    JSON.stringify({version:1,wlcPins:[first,first]}),
    JSON.stringify({version:1,wlcPins:[first],host:"192.0.2.1"}),
 ]) await a.rejects(p.readWlcPinBackup(new Blob([bad])));
})().catch(err=>{console.error(err);process.exitCode=1;});
"""
        result=subprocess.run(["node","-e",program,str(source)],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
