from pathlib import Path
import shutil
import subprocess
import unittest

STATIC = Path(__file__).resolve().parents[1] / "awqm/static"


class DesktopShutdownBrowserTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node required")
    def test_only_authenticated_local_shutdown_response_stops_new_and_late_reads(self):
        program = """
const fs=require("node:fs"),vm=require("node:vm"),assert=require("node:assert/strict");
const source=fs.readFileSync(process.argv[2],"utf8");
const start=source.indexOf("let desktopShutdownObserved"),end=source.indexOf("async function localResponse(",start);
assert.ok(start>=0&&end>start);
const signals=[];
const ctx=vm.createContext({desktop:true, window:{dispatchEvent:event=>signals.push(event.type)}, Event, Error});
vm.runInContext(source.slice(start,end),ctx);
const check=vm.runInContext("inspectDesktopResponse",ctx);
const resp=(status,body)=>({status,clone:()=>({json:async()=>body})});
(async()=>{
 assert.equal((await check(resp(503,{reason:"busy"}))).status,503);
 assert.deepEqual(signals,[]);
 await assert.rejects(check(resp(503,{reason:"desktop_shutdown"})),e=>e.desktopShutdown===true);
 assert.deepEqual(signals,["awqm:desktop-shutdown"]);
 await assert.rejects(check(resp(200,{})),e=>e.desktopShutdown===true);
 assert.deepEqual(signals,["awqm:desktop-shutdown"]);
})().catch(e=>{ console.error(e);process.exitCode=1;});
"""
        r = subprocess.run(["node", "-", str(STATIC / "unified.js")],
                           input=program, capture_output=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_browser_shutdown_path_does_not_close_tabs(self):
        for file in ("diagnostic.js", "devices.js"):
            content = (STATIC / file).read_text(encoding="utf-8")
            self.assertIn('addEventListener("awqm:desktop-shutdown"', content)
            self.assertNotIn("window.close()", content)
