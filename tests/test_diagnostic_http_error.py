"""Synthetic regressions for desktop/service diagnostic fetch errors."""
from pathlib import Path
import shutil
import subprocess
import unittest


class DiagnosticHttpErrorTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "requires node runtime")
    def test_drain_error_response_before_completing_fetch(self):
        source = Path(__file__).resolve().parents[1] / "awqm/static/diagnostic-dom.js"
        script = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const window = {};
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), {window, document:{body:{dataset:{}}}});
const factory = window.AwqmDiagnosticDom.createRequest;
async function verify() {
  let release, read = 0, expired = 0, settled = false;
  const body = new Promise(resolve => { release = resolve; });
  const path = "/api/history?id=synthetic";
  const fetch = factory(async (got, opts) => {
    assert.equal(got, path);
    assert.equal(opts.cache, "no-store");
    return {status: 503, ok: false, arrayBuffer() { read++; return body; }};
  }, () => expired++);
  const verified = assert.rejects(fetch(path), e => e.status === 503 && e.message === "unavailable")
    .finally(() => { settled = true; });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(read, 1, "drain the 503 body rather than abandoning the connection");
  assert.equal(settled, false);
  release(new ArrayBuffer(0));
  await verified;
  assert.equal(expired, 0);

  const unauthorized = factory(async () => ({status:401, ok:false,
    arrayBuffer: async () => { throw new Error("disconnected"); }}), () => expired++);
  await assert.rejects(unauthorized(path), {message:"expired"});
  assert.equal(expired, 1);

  const success = factory(async () => ({status:200, ok:true,
    json: async () => ({rows:[7]})}), () => expired++);
  assert.deepEqual(await success(path), {rows:[7]});
}
verify().catch(error => { console.error(error); process.exitCode=1; });
"""
        check = subprocess.run(["node", "-e", script, str(source)], capture_output=True,
                               text=True, timeout=20)
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
