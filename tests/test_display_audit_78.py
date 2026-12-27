"""Deterministic UI checks for status labels, bounded 503s and discard behavior."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

from awqm.radio_observation_status import OBSERVATION_REASON_LABELS, OBSERVATION_STATUSES

ROOT = Path(__file__).resolve().parents[1]
HARNESS = r"""
const assert=require("node:assert/strict"), fs=require("node:fs"), vm=require("node:vm");
const load=(name)=>{
 const source=fs.readFileSync("awqm/static/"+name+".js","utf8");
 // Normalize Git checkout line endings before locating literal JS boundaries.
 const checkout=process.argv[3]==="crlf"?source.replace(/\r?\n/g,"\r\n"):source;
 return checkout.replace(/\r\n/g,"\n");
};
const part=(s,a,b)=>{let i=s.indexOf(a),j=s.indexOf(b,i);assert(i>=0&&j>i);return s.slice(i,j);};
(async()=>{
 const c=vm.createContext({window:{}, document:{body:{dataset:{}}}, location:{hash:""}, URLSearchParams});
 if(process.argv[1]==="labels"){
   vm.runInContext(load("unified"),c);
   const ui=c.window.AwqmUnified;
   for(const code of JSON.parse(process.argv[2])){
     const label=ui.radioReasonLabel(code);
     assert.match(label,/[가-힣]/);
     assert(!label.includes("("+code+")"),code);
   }
   assert.match(ui.radioReasonLabel("UNKNOWN_NEW_CODE"),/\(UNKNOWN_NEW_CODE\)/);
   assert.equal(ui.radioReasonLabel("secret text 192.0.2.1"),"세부 사유 미확인");
 }else if(process.argv[1]==="discard"){
   const calls=[], form={"recheck-password":{value:""},"wlc-exception-password":{value:""},"append-device-password":{value:""},"append-device-result":{textContent:""},"alerts-save-state":{textContent:""}};
   Object.assign(c,{view:"settings",currentTab:"devices",appendReview:null,appendChecking:false,checkingAddresses:false,wizardVisible:()=>false,
     $:id=>form[id],clearAppendReview:()=>{c.appendReview=null;calls.push("append");},unifiedShell:true,busy:true,edited:true,alertsEdited:true,snapshot:{},
     groupEditor:{dirty:true,isDirty(){return this.dirty;},reset(){this.dirty=false;calls.push("group");}},
     siteEditor:{dirty:false,saving:false,isDirty(){return this.dirty;},isSaving(){return this.saving;},
       reset(){this.dirty=false;calls.push("site");}},
     fill:()=>calls.push("fill"),render:()=>calls.push("render")});
   let choice=false, asks=0;
   c.confirm=()=>{asks++;return choice;};
   vm.runInContext(part(load("devices"),"function discardSettingsDraft()", "\nconst selectedStarts="),c);
   vm.runInContext(part(load("devices"),"if (unifiedShell) {\n  window.awqmConfirmDiscardDeviceEdits", "\n  window.awqmDiagnosticsHelpers")+"\n}",c);
   const leave=c.window.awqmConfirmDiscardDeviceEdits;
   assert(!leave());assert(c.edited);assert.equal(asks,0);assert.deepEqual(calls,[]);
   c.busy=false;
   assert(!leave());assert(c.edited);assert.deepEqual(calls,[]);
   choice=true;
   assert(leave());assert(leave());c.busy=true;assert(!leave());assert.equal(asks,2);
   assert(!c.edited&&!c.alertsEdited);
   assert.deepEqual(calls,["group","site","fill","render"]);
   calls.length=0;c.busy=false;c.siteEditor.saving=true;
   assert(!leave());assert.equal(asks,2);
   c.siteEditor.saving=false;c.siteEditor.dirty=true;choice=false;
   assert(!leave());assert(c.siteEditor.dirty);assert.deepEqual(calls,[]);
   choice=true;
   assert(leave());assert(!c.siteEditor.dirty);assert.equal(asks,4);
   assert.deepEqual(calls,["group","site","fill","render"]);
   calls.length=0;c.appendChecking=true;
   assert(!leave());assert.equal(asks,4);assert.deepEqual(calls,[]);
   c.appendChecking=false;c.appendReview={};
   form["append-device-password"].value="fixture-only";
   choice=false;
   assert(!leave());assert.equal(form["append-device-password"].value,"fixture-only");
   assert(c.appendReview);assert.deepEqual(calls,[]);
   choice=true;
   assert(leave());assert.equal(form["append-device-password"].value,"");
   assert(!c.appendReview);assert.equal(asks,6);
   assert.deepEqual(calls,["append","group","site","fill","render"]);
   form["recheck-password"].value="fixture-only";
   form["wlc-exception-password"].value="other-fixture";
   choice=false;assert(!leave());assert.equal(form["recheck-password"].value,"fixture-only");
   choice=true;assert(leave());assert.equal(asks,8);
   assert.equal(form["recheck-password"].value,"");assert.equal(form["wlc-exception-password"].value,"");
 }else{
   const queue=new Map(), delays=[], nodes=[];
   let seq=0, fail=false, reads=0;
   Object.assign(c,{document:{hidden:false},queueMicrotask:()=>{},Option:class{},
     el:(tag,text)=>{const n={tag,textContent:text,isConnected:true,children:[],events:{},
       append(...items){this.children.push(...items);},setAttribute(){},
       replaceChildren(...items){this.children=items;},querySelectorAll(){return[];},contains(){return false;},
       hasChildNodes(){return this.children.length>0;},addEventListener(k,f){this.events[k]=f;}};
       nodes.push(n);return n;},
     request:async()=>{reads++;if(fail)throw {status:503};return {enabled:true,generation:7,phase:"measured"};},
     setTimeout:(f,ms)=>{delays.push(ms);queue.set(++seq,f);return seq;},
     clearTimeout:id=>queue.delete(id), pages:new Map()});
   vm.runInContext(part(load("diagnostic"),"function apTrafficEvidencePanel(","\nasync function openApDetail("),c);
   c.apTrafficEvidencePanel({radios:[]},"fixture",()=>true);
   const reload=nodes.find(n=>n.textContent==="측정값 새로 조회");
   await reload.events.click();
   await new Promise(setImmediate);
   fail=true;
   for(let i=0;i<6;i++){
     assert.equal(queue.size,1);const [[id,f]]=queue;queue.delete(id);f();
     await new Promise(setImmediate);
   }
   assert.deepEqual(delays,[10000,10000,20000,40000,80000,160000]);
   assert.equal(queue.size,0);assert.equal(reads,7);assert.equal(reload.textContent,"다시 시도");
   fail=false;reload.events.click();await new Promise(setImmediate);
   assert.equal(reload.textContent,"측정값 새로 조회");assert.equal(queue.size,1);
 }
})().catch(e=>{console.error(e);process.exitCode=1;});
"""


@unittest.skipUnless(shutil.which("node"), "Node is required for UI regressions")
class DisplayAuditUI(unittest.TestCase):
    def check(self, scenario, values=(), line_endings="native"):
        r = subprocess.run(["node", "-e", HARNESS, scenario, json.dumps(list(values)), line_endings],
                           cwd=ROOT, capture_output=True, encoding="utf-8", timeout=10)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_radio_status_and_parser_catalog_is_localized(self):
        self.check("labels", [*OBSERVATION_REASON_LABELS, *OBSERVATION_STATUSES])

    def test_discard_confirmation_is_one_time_and_cancel_preserves_edits(self):
        for line_endings in ("native", "crlf"):
            with self.subTest(line_endings=line_endings):
                self.check("discard", line_endings=line_endings)

    def test_503_retry_delays_stop_and_allow_manual_recovery(self):
        self.check("503")
