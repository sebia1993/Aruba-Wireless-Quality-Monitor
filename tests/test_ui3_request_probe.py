import unittest
from tools.ui3_request_probe import RequestProbe


class CutoffTests(unittest.TestCase):
    def setUp(self):
        self.now=0
        self.p=RequestProbe(lambda:self.now)

    def test_new_periodic_poll_does_not_substitute_for_old_response(self):
        self.p.start("before","/api/operations/overview")
        cutoff=self.p.outstanding_at_boundary()
        self.now=1
        self.p.start("after","/api/state")
        self.assertEqual(self.p.waiting(cutoff),{"before"})
        self.p.end("before")
        self.assertFalse(self.p.waiting(cutoff))
        self.assertEqual(set(self.p.live),{"after"})
        self.assertEqual(self.p.peak,2)

    def test_old_request_really_remains_pending_and_age_is_visible(self):
        self.p.start("held","/api/operations/overview")
        self.now=2
        cutoff=self.p.outstanding_at_boundary()
        self.p.start("other","/api/state")
        self.p.end("other")
        self.now=7
        self.assertEqual(self.p.waiting(cutoff),{"held"})
        self.assertEqual(self.p.oldest(),7)
        self.assertEqual(self.p.describe(self.p.waiting(cutoff)),{"/api/operations/overview":7})
        self.p.end("held")
        self.assertEqual(self.p.longest,7)


class BrowserRequestGuardTests(unittest.TestCase):
    def test_same_scope_shares_body_timeout_and_recovers(self):
        import shutil
        import subprocess
        from pathlib import Path
        if not shutil.which("node"):
            self.skipTest("Node required")
        source = Path(__file__).resolve().parents[1] / "awqm/static/unified.js"
        result = subprocess.run(["node", "-e", r"""
const fs=require("node:fs"), vm=require("node:vm"), assert=require("node:assert/strict");
const timers=new Map(), cleared=[];
let id=0;
const ctx={window:{}, document:{body:{dataset:{}}}, location:{hash:""}, URLSearchParams, AbortController,
  setTimeout(fn, delay){assert.equal(delay,10000); timers.set(++id,fn); return id;},
  clearTimeout(i){cleared.push(i); timers.delete(i);}};
vm.runInNewContext(fs.readFileSync(process.argv[1],"utf8"),ctx);
const {guardRead}=ctx.window.AwqmUnified;
(async()=>{
  let calls=0;
  const hold=async signal=>{
    calls++;
    await Promise.resolve({status:200}); // Headers received; body still pending.
    return new Promise((resolve,reject)=>signal.addEventListener("abort",()=>reject(signal.reason),{once:true}));
  };
  const a=guardRead("scope1",hold), b=guardRead("scope1",hold);
  const other=guardRead("scope2",async()=>42);
  assert.equal(a,b);
  assert.equal(await other,42);
  assert.equal(calls,1);
  assert.equal(timers.size,1);
  const rejection=assert.rejects(a,/abort/i);
  [...timers.values()][0]();
  await rejection;
  assert.equal(timers.size,0);
  assert.equal(cleared.length,2);
  assert.equal(await guardRead("scope1",async()=>43),43);
})().catch(err=>{console.error(err);process.exitCode=1;});
""", str(source)], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
