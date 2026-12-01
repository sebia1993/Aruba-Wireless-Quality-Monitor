"""R2 & FOLLOW-02 deterministic delayed-response race regression tests against real awqm/static/diagnostic.js."""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIAGNOSTIC_JS = ROOT / "awqm/static/diagnostic.js"

NODE_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const src = fs.readFileSync(process.argv[1], "utf8");

// Minimal deterministic DOM shim sufficient to run interestPanel() from diagnostic.js.
class NodeEl {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.attrs = {};
    this.textContent = "";
    this.value = "";
    this.disabled = false;
    this.hidden = false;
    this.className = "";
    this.classList = { add(){}, remove(){}, toggle(){} };
    this.dataset = {};
    this.parentNode = null;
  }
  get isConnected() {
    let cur = this;
    while (cur) { if (cur === doc.body) return true; cur = cur.parentNode; }
    return false;
  }
  append(...nodes) {
    for (const n of nodes) {
      if (n instanceof NodeEl) { n.parentNode = this; this.children.push(n); }
      else if (n != null) { this.textContent += String(n); }
    }
  }
  replaceChildren(...nodes) {
    for (const c of this.children) c.parentNode = null;
    this.children = [];
    this.textContent = "";
    this.append(...nodes);
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k]; }
  addEventListener() {}
  scrollIntoView() {}
  querySelector() { return null; }
  findAll(pred, out = []) {
    if (pred(this)) out.push(this);
    for (const c of this.children) c.findAll(pred, out);
    return out;
  }
}

const byId = new Map();
function makeById(id, tag = "div") {
  const n = new NodeEl(tag);
  byId.set(id, n);
  return n;
}
const doc = {
  body: new NodeEl("body"),
  documentElement: new NodeEl("html"),
  createElement: (tag) => new NodeEl(tag),
  getElementById: (id) => byId.get(id) || makeById(id),
  querySelector: (sel) => {
    if (sel === "input[name=csrf]") return { value: "csrf-token" };
    return null;
  },
  querySelectorAll: () => [],
};
doc.body.append(makeById("notice"), makeById("content"), makeById("detail"), makeById("detailBody"), makeById("interest-open", "button"));

// Extract only the top helpers + interest state/panel from diagnostic.js without booting network loops.
const startIdx = src.indexOf("const interestTargets=new Map()");
const endIdx = src.indexOf("function searchGroup(");
assert(startIdx > 0 && endIdx > startIdx, "failed to slice interestPanel from diagnostic.js");

let fetchHandler = null;
const sandbox = {
  console,
  URLSearchParams,
  document: doc,
  $: (id) => doc.getElementById(id),
  el: (tag, value, cls) => {
    const n = doc.createElement(tag);
    if (value != null) n.textContent = String(value);
    if (cls) n.className = cls;
    return n;
  },
  table: (headers, rows) => {
    const wrap = doc.createElement("div");
    for (const row of rows) {
      const tr = doc.createElement("tr");
      for (const cell of row) {
        const td = doc.createElement("td");
        if (cell instanceof NodeEl) td.append(cell);
        else td.textContent = cell == null ? "" : String(cell);
        tr.append(td);
      }
      wrap.append(tr);
    }
    return wrap;
  },
  notice: (s) => { doc.getElementById("notice").textContent = s; },
  clearDetail: () => {},
  invalidate: () => { sandbox.sessionGeneration++; sandbox.interestSyncSeq++; sandbox.knownServerUnloaded = 0; sandbox.interestTargets.clear(); sandbox.expired = true; },
  expired: false,
  sessionGeneration: 0,
  fetch: (url, opts) => fetchHandler(url, opts),
};
vm.createContext(sandbox);
vm.runInContext(src.slice(startIdx, endIdx) + "\nglobalThis.interestTargets = interestTargets; globalThis.interestPanel = interestPanel;", sandbox);

function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}
function jsonResp(status, body) {
  return { status, ok: status >= 200 && status < 300, async json() { return body; } };
}
async function flush() {
  for (let i = 0; i < 10; i++) await Promise.resolve();
}

(async () => {
  const idA = "a".repeat(32);
  const idB = "b".repeat(32);
  const serverSet = new Map([[idA, { id: idA, label: "AP-A · 5GHz", currently_published: true }]]);

  // Mount panel with A (saved) and B (tab temporary).
  const host = doc.getElementById("content");
  sandbox.interestTargets.set("radios:" + idA, { kind: "radios", id: idA, label: "AP-A · 5GHz", saved: true, currently_published: true });
  sandbox.interestTargets.set("radios:" + idB, { kind: "radios", id: idB, label: "AP-B · 5GHz", saved: false, currently_published: null });
  sandbox.interestPanel(host);

  const btn = (label) => host.findAll(n => n.tagName === "BUTTON" && n.textContent === label)[0];

  // --- Scenario 1 (R2 exact repro): clearSaved removes A while B is saved concurrently ---
  const holdRemoveA = deferred();
  let removeAHit = deferred();
  fetchHandler = async (url, opts) => {
    if (url === "/api/interests") {
      return jsonResp(200, { rows: [...serverSet.values()] });
    }
    if (url === "/api/interests/remove") {
      const id = opts.body.get("id");
      if (id === idA) {
        removeAHit.resolve();
        await holdRemoveA.promise;
      }
      const existed = serverSet.delete(id);
      return jsonResp(200, { removed: existed });
    }
    if (url === "/api/interests/add") {
      const id = opts.body.get("id");
      serverSet.set(id, { id, label: "AP-B · 5GHz", currently_published: true });
      return jsonResp(200, { id, label: "AP-B · 5GHz", saved: true, duplicate: false });
    }
    throw new Error("unexpected url " + url);
  };

  const clearPromise = btn("계정 저장 전체 삭제").onclick();
  await removeAHit.promise;
  // While A's remove is still in-flight, save B to server!
  await btn("서버 저장").onclick();
  assert.strictEqual(sandbox.interestTargets.get("radios:" + idB).saved, true, "B should be saved");

  // Now release A's delayed remove response and let clearSaved finish.
  holdRemoveA.resolve();
  await clearPromise;
  await flush();

  // B MUST stay saved in both server and UI, clearSaved button MUST stay enabled,
  // and notice MUST NOT falsely claim all items were deleted.
  assert.strictEqual(serverSet.has(idA), false, "A deleted on server");
  assert.strictEqual(serverSet.has(idB), true, "B preserved on server");
  assert.strictEqual(sandbox.interestTargets.has("radios:" + idA), false, "A removed from tab");
  assert.strictEqual(sandbox.interestTargets.get("radios:" + idB).saved, true, "B MUST remain saved in UI");
  assert.strictEqual(btn("계정 저장 전체 삭제").disabled, false, "clearSaved button MUST stay enabled");
  const notice1 = doc.getElementById("notice").textContent;
  assert(!notice1.includes("모두 삭제"), "notice must not claim all deleted: " + notice1);
  assert(notice1.includes("1건이 남아 있습니다"), "notice must report remaining server row: " + notice1);

  // --- Scenario 2 (FOLLOW-02 B): stale GET started before remove arrives after remove ---
  const holdStaleGet = deferred();
  const staleGetHit = deferred();
  let getCount = 0;
  fetchHandler = async (url, opts) => {
    if (url === "/api/interests") {
      getCount++;
      if (getCount === 1) {
        staleGetHit.resolve();
        await holdStaleGet.promise;
        return jsonResp(200, { rows: [{ id: idB, label: "AP-B · 5GHz", currently_published: true }] });
      }
      return jsonResp(200, { rows: [...serverSet.values()] });
    }
    if (url === "/api/interests/remove") {
      const id = opts.body.get("id");
      const existed = serverSet.delete(id);
      return jsonResp(200, { removed: existed });
    }
    throw new Error("unexpected url " + url);
  };
  const staleLoad = btn("서버 저장 목록 불러오기").onclick();
  await staleGetHit.promise;
  await btn("계정 저장 삭제").onclick();
  assert.strictEqual(sandbox.interestTargets.has("radios:" + idB), false, "B deleted from UI");
  // Release stale GET that still contains B -> MUST be discarded!
  holdStaleGet.resolve();
  await staleLoad;
  await flush();
  assert.strictEqual(sandbox.interestTargets.has("radios:" + idB), false, "stale GET must NOT revive deleted B");

  // --- Scenario 3 (FOLLOW-02 A): item deleted in another tab loses saved badge on reload ---
  sandbox.interestTargets.set("radios:" + idA, { kind: "radios", id: idA, label: "AP-A · 5GHz", saved: true, currently_published: true });
  serverSet.clear();
  fetchHandler = async (url) => {
    if (url === "/api/interests") return jsonResp(200, { rows: [] });
    throw new Error("unexpected url " + url);
  };
  await btn("서버 저장 목록 불러오기").onclick();
  assert.strictEqual(sandbox.interestTargets.has("radios:" + idA), true, "tab item retained");
  assert.strictEqual(sandbox.interestTargets.get("radios:" + idA).saved, false, "saved badge cleared after external delete");

  console.log("ALL_RACE_SCENARIOS_PASSED");
})().catch((e) => { console.error(e); process.exit(1); });
"""


class TestInterestUIRaces(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "requires node runtime for JS race harness")
    def test_bulk_delete_vs_concurrent_save_and_stale_get_ordering(self):
        proc = subprocess.run(
            ["node", "-e", NODE_HARNESS, str(DIAGNOSTIC_JS)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("ALL_RACE_SCENARIOS_PASSED", proc.stdout)


if __name__ == "__main__":
    unittest.main()
