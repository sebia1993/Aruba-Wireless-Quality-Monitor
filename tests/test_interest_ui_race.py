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
  getElementById: (id) => byId.get(id) || null,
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
  unified: null, desktopHost: false,
  boardFilters: {}, observationKey: () => "ap", primaryScopeSelected: () => false,
  hostFetch: (...args) => sandbox.fetch(...args),
  listView: name => name === "incidents" || name === "history" || name === "workbench",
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

  // --- Scenario 4 (잔여-04 문제 A): GET started DURING clearSaved arrives AFTER clearSaved finishes ---
  const idC = "c".repeat(32);
  serverSet.clear();
  serverSet.set(idC, { id: idC, label: "AP-C · 5GHz", currently_published: true });
  sandbox.interestTargets.clear();
  sandbox.interestTargets.set("radios:" + idC, { kind: "radios", id: idC, label: "AP-C · 5GHz", saved: true, currently_published: true });
  host.replaceChildren();
  sandbox.interestPanel(host);

  const holdRemoveC = deferred();
  const removeCHit = deferred();
  const holdMidGet = deferred();
  const midGetHit = deferred();
  let s4GetCount = 0;
  fetchHandler = async (url, opts) => {
    if (url === "/api/interests") {
      s4GetCount++;
      if (s4GetCount === 1) {
        // Initial list inside clearSaved
        return jsonResp(200, { rows: [...serverSet.values()] });
      }
      if (s4GetCount === 2) {
        // loadSaved started DURING clearSaved -> returns stale pre-delete snapshot AFTER clearSaved ends!
        midGetHit.resolve();
        await holdMidGet.promise;
        return jsonResp(200, { rows: [{ id: idC, label: "AP-C · 5GHz", currently_published: true }] });
      }
      // Final verification GET inside clearSaved
      return jsonResp(200, { rows: [...serverSet.values()] });
    }
    if (url === "/api/interests/remove") {
      const id = opts.body.get("id");
      removeCHit.resolve();
      await holdRemoveC.promise;
      const existed = serverSet.delete(id);
      return jsonResp(200, { removed: existed });
    }
    throw new Error("unexpected url " + url);
  };

  const clearC = btn("계정 저장 전체 삭제").onclick();
  await removeCHit.promise;
  // User clicks "서버 저장 목록 불러오기" while clearSaved is in-flight
  const midLoad = btn("서버 저장 목록 불러오기").onclick();
  await midGetHit.promise;
  // Complete clearSaved (remove C + final verify GET -> 0 rows)
  holdRemoveC.resolve();
  await clearC;
  await flush();
  assert.strictEqual(sandbox.interestTargets.has("radios:" + idC), false, "C removed after clearSaved");
  // Now the stale GET started during clearSaved arrives -> MUST be invalidated!
  holdMidGet.resolve();
  await midLoad;
  await flush();
  assert.strictEqual(sandbox.interestTargets.has("radios:" + idC), false, "mid-delete stale GET must NOT restore C");

  // --- Scenario 5 (잔여-04 문제 B): final verification GET throws TypeError('Failed to fetch') ---
  const idD = "d".repeat(32);
  serverSet.clear();
  serverSet.set(idD, { id: idD, label: "AP-D · 5GHz", currently_published: true });
  sandbox.interestTargets.clear();
  sandbox.interestTargets.set("radios:" + idD, { kind: "radios", id: idD, label: "AP-D · 5GHz", saved: true, currently_published: true });
  host.replaceChildren();
  sandbox.interestPanel(host);

  let s5GetCount = 0;
  fetchHandler = async (url, opts) => {
    if (url === "/api/interests") {
      s5GetCount++;
      if (s5GetCount === 1) return jsonResp(200, { rows: [...serverSet.values()] });
      // Final verification GET fails with a real network TypeError!
      throw new TypeError("Failed to fetch");
    }
    if (url === "/api/interests/remove") {
      const id = opts.body.get("id");
      const existed = serverSet.delete(id);
      return jsonResp(200, { removed: existed });
    }
    throw new Error("unexpected url " + url);
  };

  // Must NOT throw unhandled exception; must update local UI & show unverified final-state notice.
  await btn("계정 저장 전체 삭제").onclick();
  await flush();
  assert.strictEqual(sandbox.interestTargets.has("radios:" + idD), false, "confirmed deleted D removed locally");
  const renderedText = host.findAll(n => n.tagName === "TD").map(n => n.textContent).join(" ");
  assert(!renderedText.includes("AP-D"), "UI must be re-drawn without deleted D: " + renderedText);
  const notice5 = doc.getElementById("notice").textContent;
  assert(notice5.includes("최종 서버 상태 재확인에 실패"), "notice must warn final state unverified: " + notice5);
  assert(!notice5.includes("모두 삭제"), "notice must NOT claim all deleted when final GET threw: " + notice5);
  assert(!notice5.includes("남아 있습니다"), "notice must NOT assert a definite remaining count: " + notice5);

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

    def test_diagnostic_js_renders_withhold_reasons_and_contrary_evidence(self):
        js = DIAGNOSTIC_JS.read_text(encoding="utf-8")
        self.assertIn("cause_evaluation", js)
        self.assertIn("withholdLabels", js)
        self.assertIn("보류 사유:", js)
        self.assertIn("반대 근거:", js)

    @unittest.skipUnless(shutil.which("node"), "requires node runtime for JS DOM harness")
    def test_open_incident_renders_retracted_causes_and_preserves_history_in_diagnostic_js(self):
        import json as _json
        detail_payload = {
            "incident_id": "a" * 32,
            "ap_name": "AP1",
            "controller": "w1",
            "band": "5GHz",
            "first_at": 1000,
            "last_at": 1360,
            "persistent_at": 1360,
            "ended_at": None,
            "state": "PERSISTENT",
            "display_state": "PERSISTENT",
            "revision": 3,
            "timeline_truncated": False,
            "reviews_truncated": False,
            "prior_observation_window_days": 30,
            "prior_resolved_observation": None,
            "repeat_observation_window_seconds": 1800,
            "repeat_observation_assessed": True,
            "repeat_observation": None,
            "evidence": {
                "observed_at": 1360, "utilization": 90, "interference": 45, "noise": -75,
                "candidates": [
                    {"code": "RF04", "label": "Radio congestion observed", "confidence": "medium", "basis": ["utilization_at_or_above_75"], "limit": "unverified"},
                    {"code": "UNKNOWN", "label": "RF interference/noise source unconfirmed", "confidence": "low", "basis": ["interference_at_or_above_30"], "limit": "unverified"},
                ],
                "cause_evaluation": {
                    "evaluated_at": 1366,
                    "service_impact": "unverified",
                    "withheld": [
                        {"evaluated_for": "RF01", "withhold_reason": "approval_expired_or_revoked", "contrary_evidence": []},
                        {"evaluated_for": "RF07", "withhold_reason": "neighbor_explanation_unclear", "contrary_evidence": []},
                    ],
                },
            },
            "timeline": [
                {
                    "revision": 2, "at": 1365, "state": "PERSISTENT",
                    "evidence": {
                        "observed_at": 1360, "utilization": 90, "interference": 45, "noise": -75,
                        "neighbor_observed_at": 1365,
                        "neighbor_evidence": [{
                            "ap_name": "AP2", "band": "5GHz", "channel": 48, "width": 40, "snr": 35,
                            "discovery": "active", "neighbor_at": 1360, "target_radio_at": 1360,
                            "relation": "same_block", "overlap_mhz": 40, "candidate": "RF05", "confidence": "medium",
                            "peer_incident_id": "b" * 32, "peer_incident_revision": 2,
                        }],
                        "candidates": [
                            {"code": "RF04", "label": "Radio congestion observed", "confidence": "medium", "basis": ["utilization_at_or_above_75"], "limit": "unverified"},
                            {"code": "RF05", "label": "Aligned neighbor contention candidate", "confidence": "medium", "basis": ["direct_ota_observation"], "limit": "unverified"},
                        ],
                        "cause_evaluation": {
                            "evaluated_at": 1365,
                            "service_impact": "unverified",
                            "withheld": [
                                {"evaluated_for": "RF07", "withhold_reason": "explained_by_wifi_neighbors", "contrary_evidence": ["wifi_neighbor_contention_present"]},
                            ],
                        },
                    },
                },
                {
                    "revision": 3, "at": 1366, "state": "PERSISTENT",
                    "evidence": {
                        "observed_at": 1360, "utilization": 90, "interference": 45, "noise": -75,
                        "candidates": [
                            {"code": "RF04", "label": "Radio congestion observed", "confidence": "medium", "basis": ["utilization_at_or_above_75"], "limit": "unverified"},
                            {"code": "UNKNOWN", "label": "RF interference/noise source unconfirmed", "confidence": "low", "basis": ["interference_at_or_above_30"], "limit": "unverified"},
                        ],
                        "cause_evaluation": {
                            "evaluated_at": 1366,
                            "service_impact": "unverified",
                            "withheld": [
                                {"evaluated_for": "RF01", "withhold_reason": "approval_expired_or_revoked", "contrary_evidence": []},
                                {"evaluated_for": "RF07", "withhold_reason": "neighbor_explanation_unclear", "contrary_evidence": []},
                            ],
                        },
                    },
                },
            ],
            "reviews": [
                {"revision": 2, "at": 1365, "verdict": "supported", "reason": "radio_evidence", "candidate": "RF05"},
            ],
        }
        node_script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");
const src = fs.readFileSync(process.argv[1], "utf8");
const domSrc = fs.readFileSync(require("path").join(require("path").dirname(process.argv[1]), "diagnostic-dom.js"), "utf8");
const detail = JSON.parse(process.argv[2]);

class NodeEl {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.listeners = {};
    this.attrs = {};
    this.textContent = "";
    this.value = "";
    this.disabled = false;
    this.hidden = false;
    this.className = "";
    this.parentNode = null;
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
  addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
  dispatch(ev) { for (const fn of this.listeners[ev] || []) fn(); }
  findAll(pred, out = []) {
    if (pred(this)) out.push(this);
    for (const c of this.children) c.findAll(pred, out);
    return out;
  }
}
const byId = new Map();
const make = (id, tag = "div") => { const n = new NodeEl(tag); byId.set(id, n); return n; };
const doc = {
  createElement: (tag) => new NodeEl(tag),
  getElementById: (id) => byId.get(id) || make(id),
  querySelector: () => ({ value: "csrf" }),
};
make("detail"); make("detailBody");
const start = src.indexOf("const radioPolicyLabels=");
const end = src.indexOf("function clientButton(");
assert(start > 0 && end > start, "slice openIncident");
const sandbox = {
  unified: null, desktopHost: false, sessionGeneration: 0,
  hostFetch: (...args) => sandbox.fetch(...args),
  listView: name => name === "incidents" || name === "history" || name === "workbench",
  console, URLSearchParams, document: doc, scopeRequestPath:path=>path,
  URL:class extends URL {constructor(path){super(path,"https://fixture.invalid");}},
  $: (id) => doc.getElementById(id),
  el: (tag, value, cls) => { const n = doc.createElement(tag); if (value != null) n.textContent = String(value); if (cls) n.className = cls; return n; },
  table: (h, rows) => { const w = doc.createElement("div"); for (const r of rows) { const tr = doc.createElement("tr"); for (const c of r) { const td = doc.createElement("td"); if (c instanceof NodeEl) td.append(c); else td.textContent = c == null ? "" : String(c); tr.append(td); } w.append(tr); } return w; },
  kst: (t) => "KST(" + t + ")",
  detailLink: () => doc.createElement("a"),
  request: async () => detail,
  expired: false, selected: null, view: "history",
  submittedFilters: {}, submittedSearch: "",
  clearDetail: () => {}, render: () => {}, navigate: () => {},
  fetch: async () => { throw new Error("unexpected fetch"); },
};
vm.createContext(sandbox);
// Load the same DOM metric builder the real diagnostic page imports.
sandbox.window = {};
sandbox.document.body = { dataset: {} };
vm.runInContext(domSrc, sandbox);
sandbox.metric = sandbox.window.AwqmDiagnosticDom.metric;
vm.runInContext(src.slice(start, end) + "\nglobalThis.openIncident = openIncident;", sandbox);

(async () => {
  await sandbox.openIncident(detail.incident_id);
  const body = doc.getElementById("detailBody");
  const kpis = body.findAll(n => n.className === "kpi");
  assert.deepStrictEqual(kpis.map(kpi => kpi.children[0].textContent),
    ["상태", "최초 관측", "마지막 관측", "서비스 영향"]);
  assert.strictEqual(kpis[3].children[1].textContent, "미검증 (원인 미확정)");
  const selects = body.findAll(n => n.tagName === "SELECT");
  const revSelect = selects[0];
  const candSelect = selects[1];
  const allP = body.findAll(n => n.tagName === "P").map(n => n.textContent);
  const basisP = allP.find(t => t.includes("보류 사유:"));
  assert.strictEqual(revSelect.value, "3", "defaults to latest retracted revision 3");
  const currOptions = candSelect.children.map(o => o.value);
  assert(!currOptions.includes("RF05"), "retracted RF05 must not be in current candidate dropdown");
  assert(!currOptions.includes("RF07"), "unconfirmed RF07 must not be in current candidate dropdown");
  assert(basisP && basisP.includes("인접 Wi-Fi 설명 여부 불명확"), "must show RF07 unclear withhold reason: " + basisP);
  assert(basisP && basisP.includes("승인 만료 또는 철회"), "must show RF01 revoked withhold reason: " + basisP);
  assert(!basisP.includes("wifi_neighbor_contention_present"), "stale contrary evidence must not appear on rev 3");
  assert(!basisP.includes("인접 후보"), "retracted neighbor_evidence must not appear on rev 3");
  assert.strictEqual(body.findAll(n => n.tagName === "BUTTON" && n.textContent.includes("관련 RF 관측 상세")).length, 0, "no peer link on retracted rev 3");
  // Preserved operator review on rev 2 still shown in review history table!
  const tds = body.findAll(n => n.tagName === "TD").map(n => n.textContent).join(" ");
  assert(tds.includes("동일 채널 경합 후보") && tds.includes("근거 지지"), "preserved rev 2 review must remain visible");

  // Switch dropdown to historical revision 2 -> historical RF05, contrary evidence, and peer link reappear!
  revSelect.value = "2";
  revSelect.dispatch("change");
  const histOptions = candSelect.children.map(o => o.value);
  assert(histOptions.includes("RF05"), "historical rev 2 must still expose RF05");
  const histBasis = body.findAll(n => n.tagName === "P").map(n => n.textContent).find(t => t.includes("보류 사유:"));
  assert(histBasis && histBasis.includes("인접 Wi-Fi 경합으로 설명됨") && histBasis.includes("wifi_neighbor_contention_present"), "historical rev 2 contrary evidence must remain intact");
  assert(histBasis.includes("인접 후보 AP2"), "historical rev 2 neighbor evidence must remain intact");
  assert.strictEqual(body.findAll(n => n.tagName === "BUTTON" && n.textContent.includes("관련 RF 관측 상세")).length, 1, "historical rev 2 peer link must remain intact");
  console.log("INCIDENT_UI_RETRACTION_OK");
})().catch((e) => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run(
            ["node", "-e", node_script, str(DIAGNOSTIC_JS), _json.dumps(detail_payload)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("INCIDENT_UI_RETRACTION_OK", proc.stdout)

    @unittest.skipUnless(shutil.which("node"), "requires node runtime for JS DOM harness")
    def test_open_incident_renders_qualitative_indirect_and_legacy_compat_in_diagnostic_js(self):
        import json as _json
        detail_payload = {
            "incident_id": "c" * 32,
            "ap_name": "AP1",
            "controller": "w1",
            "band": "5GHz",
            "first_at": 1000,
            "last_at": 1810,
            "persistent_at": 1360,
            "ended_at": None,
            "state": "PERSISTENT",
            "display_state": "PERSISTENT",
            "revision": 3,
            "timeline_truncated": False,
            "reviews_truncated": False,
            "prior_observation_window_days": 30,
            "prior_resolved_observation": None,
            "repeat_observation_window_seconds": 1800,
            "repeat_observation_assessed": True,
            "repeat_observation": None,
            "evidence": {
                "observed_at": 1810, "utilization": 90, "interference": 10, "noise": -90,
                "candidates": [
                    {"code": "RF04", "label": "Radio congestion observed", "confidence": "medium", "basis": ["utilization_at_or_above_75"], "limit": "unverified"},
                ],
                "cause_evaluation": {
                    "evaluated_at": 1811,
                    "service_impact": "unverified",
                    "withheld": [
                        {"evaluated_for": "RF01", "withhold_reason": "insufficient_indirect_activity_evidence", "contrary_evidence": ["indirect_frame_share=7.7pct_not_airtime"]},
                        {"evaluated_for": "RF02", "withhold_reason": "unaligned_indirect_comparison_cohort", "contrary_evidence": []},
                    ],
                },
            },
            "timeline": [
                {
                    "revision": 1, "at": 1700, "state": "PERSISTENT",
                    "evidence": {
                        "observed_at": 1700, "utilization": 90, "interference": 10, "noise": -90,
                        "candidates": [
                            {"code": "RF01", "label": "단말 과점유/고부하", "confidence": "low", "method": "indirect", "basis": ["airtime_indirect", "active_traffic"], "limit": "legacy indirect"},
                            {"code": "RF04", "label": "Radio congestion observed", "confidence": "medium", "basis": ["utilization_at_or_above_75"], "limit": "unverified"},
                        ],
                        "cause_evaluation": {
                            "evaluated_at": 1700,
                            "service_impact": "unverified",
                            "withheld": [
                                {"evaluated_for": "RF01", "method": "indirect", "withhold_reason": "below_occupancy_candidate_floor", "contrary_evidence": ["airtime_percent=12.0"]},
                            ],
                        },
                    },
                },
                {
                    "revision": 2, "at": 1810, "state": "PERSISTENT",
                    "evidence": {
                        "observed_at": 1810, "utilization": 90, "interference": 10, "noise": -90,
                        "candidates": [
                            {"code": "RF01", "label": "단말 과점유/고부하", "confidence": "low", "method": "indirect", "basis": ["indirect_qualitative_activity", "active_traffic", "aligned_cohort_dominant_tx_frames", "aligned_peers_impacted=2/2"], "limit": "Qualitative indirect candidate (no numeric Airtime; aligned cohort only); service impact unverified"},
                            {"code": "RF02", "label": "저속 단말 영향", "confidence": "low", "method": "indirect", "basis": ["sustained_low_rate", "active_traffic", "indirect_qualitative_activity", "aligned_peers_impacted=2/2"], "limit": "Qualitative indirect low-rate candidate (no numeric Airtime; aligned cohort only); service impact unverified"},
                            {"code": "RF04", "label": "Radio congestion observed", "confidence": "medium", "basis": ["utilization_at_or_above_75"], "limit": "unverified"},
                        ],
                        "cause_evaluation": {"evaluated_at": 1810, "service_impact": "unverified", "withheld": []},
                    },
                },
                {
                    "revision": 3, "at": 1811, "state": "PERSISTENT",
                    "evidence": {
                        "observed_at": 1810, "utilization": 90, "interference": 10, "noise": -90,
                        "candidates": [
                            {"code": "RF04", "label": "Radio congestion observed", "confidence": "medium", "basis": ["utilization_at_or_above_75"], "limit": "unverified"},
                        ],
                        "cause_evaluation": {
                            "evaluated_at": 1811,
                            "service_impact": "unverified",
                            "withheld": [
                                {"evaluated_for": "RF01", "withhold_reason": "insufficient_indirect_activity_evidence", "contrary_evidence": ["indirect_frame_share=7.7pct_not_airtime"]},
                                {"evaluated_for": "RF02", "withhold_reason": "unaligned_indirect_comparison_cohort", "contrary_evidence": []},
                            ],
                        },
                    },
                },
            ],
            "reviews": [],
        }
        node_script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");
const src = fs.readFileSync(process.argv[1], "utf8");
const domSrc = fs.readFileSync(require("path").join(require("path").dirname(process.argv[1]), "diagnostic-dom.js"), "utf8");
const detail = JSON.parse(process.argv[2]);

class NodeEl {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.listeners = {};
    this.attrs = {};
    this.textContent = "";
    this.value = "";
    this.disabled = false;
    this.hidden = false;
    this.className = "";
    this.parentNode = null;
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
  addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
  dispatch(ev) { for (const fn of this.listeners[ev] || []) fn(); }
  findAll(pred, out = []) {
    if (pred(this)) out.push(this);
    for (const c of this.children) c.findAll(pred, out);
    return out;
  }
}
const byId = new Map();
const make = (id, tag = "div") => { const n = new NodeEl(tag); byId.set(id, n); return n; };
const doc = {
  createElement: (tag) => new NodeEl(tag),
  getElementById: (id) => byId.get(id) || make(id),
  querySelector: () => ({ value: "csrf" }),
};
make("detail"); make("detailBody");
const start = src.indexOf("const radioPolicyLabels=");
const end = src.indexOf("function clientButton(");
const sandbox = {
  unified: null, desktopHost: false, sessionGeneration: 0,
  hostFetch: (...args) => sandbox.fetch(...args),
  listView: name => name === "incidents" || name === "history" || name === "workbench",
  console, URLSearchParams, document: doc, scopeRequestPath:path=>path,
  URL:class extends URL {constructor(path){super(path,"https://fixture.invalid");}},
  $: (id) => doc.getElementById(id),
  el: (tag, value, cls) => { const n = doc.createElement(tag); if (value != null) n.textContent = String(value); if (cls) n.className = cls; return n; },
  table: (h, rows) => { const w = doc.createElement("div"); for (const r of rows) { const tr = doc.createElement("tr"); for (const c of r) { const td = doc.createElement("td"); if (c instanceof NodeEl) td.append(c); else td.textContent = c == null ? "" : String(c); tr.append(td); } w.append(tr); } return w; },
  kst: (t) => "KST(" + t + ")",
  detailLink: () => doc.createElement("a"),
  request: async () => detail,
  expired: false, selected: null, view: "history",
  submittedFilters: {}, submittedSearch: "",
  clearDetail: () => {}, render: () => {}, navigate: () => {},
  fetch: async () => { throw new Error("unexpected fetch"); },
};
vm.createContext(sandbox);
// Load the same DOM metric builder the real diagnostic page imports.
sandbox.window = {};
sandbox.document.body = { dataset: {} };
vm.runInContext(domSrc, sandbox);
sandbox.metric = sandbox.window.AwqmDiagnosticDom.metric;
vm.runInContext(src.slice(start, end) + "\nglobalThis.openIncident = openIncident;", sandbox);

(async () => {
  await sandbox.openIncident(detail.incident_id);
  const body = doc.getElementById("detailBody");
  const revSelect = body.findAll(n => n.tagName === "SELECT")[0];
  const getBasis = () => body.findAll(n => n.tagName === "P").map(n => n.textContent).find(t => t.includes("무선 혼잡 (채널 사용률 높음)"));

  // Rev 3: low indirect share withheld -> NEVER shows airtime_percent=, shows Korean indirect labels!
  const b3 = getBasis();
  assert(b3.includes("간접 활동·점유 정성 근거 부족"), "rev 3 RF01 withhold label: " + b3);
  assert(b3.includes("간접 비교 구간·집단 불일치"), "rev 3 RF02 withhold label: " + b3);
  assert(b3.includes("indirect_frame_share=7.7pct_not_airtime"), "rev 3 non-Airtime contrary: " + b3);
  assert(!b3.includes("airtime_percent"), "rev 3 MUST NOT show airtime_percent: " + b3);

  // Rev 2: positive qualitative indirect RF01/RF02 -> explicitly labeled qualitative non-Airtime!
  revSelect.value = "2";
  revSelect.dispatch("change");
  const b2 = getBasis();
  assert(b2.includes("[간접 정성 후보 · 수치 Airtime 아님]"), "rev 2 qualitative tag: " + b2);
  assert(b2.includes("간접 정성 활동 근거(수치 Airtime 아님)"), "rev 2 qualitative basis: " + b2);
  assert(b2.includes("정렬 비교 집단 내 상위 송신 프레임 활동"), "rev 2 dominant tx label: " + b2);
  assert(!b2.includes("airtime_indirect"), "rev 2 must not emit airtime_indirect: " + b2);
  assert(!b2.includes("airtime_percent"), "rev 2 must not emit airtime_percent: " + b2);

  // Rev 1: legacy historical revision read-only compatibility -> rewrites display safely without DB mutation!
  revSelect.value = "1";
  revSelect.dispatch("change");
  const b1 = getBasis();
  assert(b1.includes("간접 정성 활동 근거(수치 Airtime 아님)"), "rev 1 legacy basis mapped: " + b1);
  assert(b1.includes("레거시 간접 비교 비중(수치 Airtime 아님)"), "rev 1 legacy contrary mapped: " + b1);
  assert(!b1.includes("airtime_percent="), "rev 1 legacy display must not show raw airtime_percent=: " + b1);
  console.log("INDIRECT_UI_QUALITATIVE_OK");
})().catch((e) => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run(
            ["node", "-e", node_script, str(DIAGNOSTIC_JS), _json.dumps(detail_payload)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("INDIRECT_UI_QUALITATIVE_OK", proc.stdout)

    @unittest.skipUnless(shutil.which("node"), "requires node runtime for JS DOM harness")
    def test_open_incident_renders_methodless_legacy_and_verified_provenance_in_diagnostic_js(self):
        """FINAL-03R-INDIRECT-02: real reopened SQLite detail -> diagnostic.js openIncident() across method-less legacy, explicit indirect legacy, real measured/estimated provenance, and malformed entries."""
        import json as _json
        import tempfile
        from awqm.incidents import Incidents
        from awqm.quality_ledger import QualityLedger
        from awqm.storage import Store
        from test_incidents import observation, snap

        peers = [{"active": True, "comparable": True, "health_drop_pp": 22, "retry_increase_pp": 5} for _ in range(2)]
        with tempfile.TemporaryDirectory() as tmp:
            store_root = Path(tmp) / "store"
            store = Store(store_root, mode="diagnostic")
            ledger = QualityLedger(store)
            for t in (1000, 1180, 1360):
                r = observation(t)
                s = snap(t)
                store.save(r)
                q = ledger.evaluate([r], [s], t, {r.radio_id: t})
            ctx = f"{s.field_tag}|{s.field_connection}|{r.epoch}"
            ident = q[r.radio_id]["incident_id"]

            # Rev A: exact real previous SQLite format (NO method key!) + operator review
            with store.lock, store._db(store.root / "core.db") as c:
                row = c.execute("SELECT evidence_rev, evidence FROM rf_incidents WHERE incident_id=?", (ident,)).fetchone()
                rev_methodless = row[0] + 1
                ev_ml = _json.loads(row[1])
                ev_ml["cause_evaluation"] = {
                    "evaluated_at": 1362, "service_impact": "unverified",
                    "withheld": [{"evaluated_for": "RF01", "withhold_reason": "below_occupancy_candidate_floor", "contrary_evidence": ["airtime_percent=12.0"]}],
                }
                p_ml = _json.dumps(ev_ml, sort_keys=True, allow_nan=False)
                c.execute("UPDATE rf_incidents SET evidence_rev=?, evidence=? WHERE incident_id=?", (rev_methodless, p_ml, ident))
                c.execute("INSERT INTO rf_incident_events VALUES(?,?,?,?,?)", (ident, rev_methodless, 1362, "PERSISTENT", p_ml))
                # Rev B: explicit indirect legacy revision
                rev_exp_ind = rev_methodless + 1
                ev_ei = _json.loads(p_ml)
                ev_ei["cause_evaluation"]["evaluated_at"] = 1363
                ev_ei["cause_evaluation"]["withheld"] = [{"evaluated_for": "RF01", "method": "indirect", "withhold_reason": "below_occupancy_candidate_floor", "contrary_evidence": ["airtime_percent=11.0"]}]
                p_ei = _json.dumps(ev_ei, sort_keys=True, allow_nan=False)
                c.execute("UPDATE rf_incidents SET evidence_rev=?, evidence=? WHERE incident_id=?", (rev_exp_ind, p_ei, ident))
                c.execute("INSERT INTO rf_incident_events VALUES(?,?,?,?,?)", (ident, rev_exp_ind, 1363, "PERSISTENT", p_ei))

            self.assertTrue(ledger.incidents.review(ident, rev_methodless, "ui-rev-ml", "alice", "inconclusive", "insufficient_evidence", "RF04")["recorded"])

            # Rev C & Rev D via real Incidents.record_normalized_candidates -> SQLite!
            reopened = Incidents(Store(store_root, mode="diagnostic"))
            self.assertTrue(reopened.record_normalized_candidates(
                r, q[r.radio_id], ctx, 1365,
                {"rf01": {"target": {"radio_id": r.radio_id, "epoch_valid": True, "source_conflict": False,
                                     "observed_at": 1360, "overlap_ratio": 0.92, "active_traffic": True,
                                     "airtime_method": "measured", "field_validated": True, "airtime_percent": 20.0,
                                     "source": "attested-measured-counter-v2"}, "peers": peers}},
            ))
            rev_meas = reopened.detail(ident)["revision"]
            self.assertTrue(reopened.record_normalized_candidates(
                r, q[r.radio_id], ctx, 1366,
                {"rf01": {"target": {"radio_id": r.radio_id, "epoch_valid": True, "source_conflict": False,
                                     "observed_at": 1360, "overlap_ratio": 0.92, "active_traffic": True,
                                     "airtime_method": "estimated", "field_validated": True, "airtime_percent": 18.5,
                                     "source": "attested-estimated-tx-v2"}, "peers": peers}},
            ))
            rev_est = reopened.detail(ident)["revision"]

            # Reopen fresh from SQLite and append one synthetic malformed revision in memory for UI resilience test
            detail_payload = Incidents(Store(store_root, mode="diagnostic")).detail(ident)
            rev_mal = rev_est + 1
            detail_payload["timeline"].append({
                "revision": rev_mal, "at": 1367, "state": "PERSISTENT",
                "evidence": {
                    "observed_at": 1360, "utilization": 90, "interference": 10, "noise": -90,
                    "candidates": [None, {"code": "RF04", "label": "Radio congestion", "confidence": "medium", "basis": "not-an-array", "limit": "unverified"}],
                    "cause_evaluation": {
                        "evaluated_at": 1367, "service_impact": "unverified",
                        "withheld": [
                            None,
                            {"evaluated_for": "RF01", "method": 123, "withhold_reason": "below_occupancy_candidate_floor", "contrary_evidence": [None, "  AIRTIME_PERCENT=9.5  "]},
                            {"evaluated_for": "RF02", "withhold_reason": "idle_low_rate_client", "contrary_evidence": "not-an-array"},
                        ],
                    },
                },
            })

            node_script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");
const src = fs.readFileSync(process.argv[1], "utf8");
const domSrc = fs.readFileSync(require("path").join(require("path").dirname(process.argv[1]), "diagnostic-dom.js"), "utf8");
const detail = JSON.parse(process.argv[2]);
const revs = JSON.parse(process.argv[3]);

class NodeEl {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.listeners = {};
    this.attrs = {};
    this.textContent = "";
    this.value = "";
    this.disabled = false;
    this.hidden = false;
    this.className = "";
    this.parentNode = null;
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
  addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
  dispatch(ev) { for (const fn of this.listeners[ev] || []) fn(); }
  findAll(pred, out = []) {
    if (pred(this)) out.push(this);
    for (const c of this.children) c.findAll(pred, out);
    return out;
  }
}
const byId = new Map();
const make = (id, tag = "div") => { const n = new NodeEl(tag); byId.set(id, n); return n; };
const doc = {
  createElement: (tag) => new NodeEl(tag),
  getElementById: (id) => byId.get(id) || make(id),
  querySelector: () => ({ value: "csrf" }),
};
make("detail"); make("detailBody");
const start = src.indexOf("const radioPolicyLabels=");
const end = src.indexOf("function clientButton(");
const sandbox = {
  unified: null, desktopHost: false, sessionGeneration: 0,
  hostFetch: (...args) => sandbox.fetch(...args),
  listView: name => name === "incidents" || name === "history" || name === "workbench",
  console, URLSearchParams, document: doc, scopeRequestPath:path=>path,
  URL:class extends URL {constructor(path){super(path,"https://fixture.invalid");}},
  $: (id) => doc.getElementById(id),
  el: (tag, value, cls) => { const n = doc.createElement(tag); if (value != null) n.textContent = String(value); if (cls) n.className = cls; return n; },
  table: (h, rows) => { const w = doc.createElement("div"); for (const r of rows) { const tr = doc.createElement("tr"); for (const c of r) { const td = doc.createElement("td"); if (c instanceof NodeEl) td.append(c); else td.textContent = c == null ? "" : String(c); tr.append(td); } w.append(tr); } return w; },
  kst: (t) => "KST(" + t + ")",
  detailLink: () => doc.createElement("a"),
  request: async () => detail,
  expired: false, selected: null, view: "history",
  submittedFilters: {}, submittedSearch: "",
  clearDetail: () => {}, render: () => {}, navigate: () => {},
  fetch: async () => { throw new Error("unexpected fetch"); },
};
vm.createContext(sandbox);
// Load the same DOM metric builder the real diagnostic page imports.
sandbox.window = {};
sandbox.document.body = { dataset: {} };
vm.runInContext(domSrc, sandbox);
sandbox.metric = sandbox.window.AwqmDiagnosticDom.metric;
vm.runInContext(src.slice(start, end) + "\nglobalThis.openIncident = openIncident;", sandbox);

(async () => {
  await sandbox.openIncident(detail.incident_id);
  const body = doc.getElementById("detailBody");
  const revSelect = body.findAll(n => n.tagName === "SELECT")[0];
  const getBasis = () => body.findAll(n => n.tagName === "P").map(n => n.textContent).find(t => t.includes("보류 사유:"));

  // Default latest (estimated provenance saved via record_normalized_candidates) preserves airtime_percent=18.5!
  const bEst = getBasis();
  assert(bEst.includes("airtime_percent=18.5"), "verified estimated must preserve airtime_percent=18.5: " + bEst);

  // Measured provenance saved via record_normalized_candidates preserves airtime_percent=20.0!
  revSelect.value = String(revs.meas);
  revSelect.dispatch("change");
  const bMeas = getBasis();
  assert(bMeas.includes("airtime_percent=20.0"), "verified measured must preserve airtime_percent=20.0: " + bMeas);

  // Real method-less SQLite legacy revision -> MUST show measurement-method-unverified, NEVER airtime_percent=12.0 or indirect!
  revSelect.value = String(revs.methodless);
  revSelect.dispatch("change");
  const bMl = getBasis();
  assert(bMl.includes("과거 기록 비중(측정 방식 미확인 · 수치 Airtime 미검증)"), "method-less legacy label: " + bMl);
  assert(!bMl.includes("airtime_percent=12.0"), "method-less legacy must not expose raw airtime_percent=12.0: " + bMl);
  assert(!bMl.includes("레거시 간접"), "method-less legacy must not guess indirect: " + bMl);

  // Explicit indirect legacy revision -> shows explicit indirect non-Airtime label!
  revSelect.value = String(revs.exp_ind);
  revSelect.dispatch("change");
  const bEi = getBasis();
  assert(bEi.includes("레거시 간접 비교 비중(수치 Airtime 아님)"), "explicit indirect legacy label: " + bEi);
  assert(!bEi.includes("airtime_percent=11.0"), "explicit indirect legacy must not expose raw airtime_percent=11.0: " + bEi);

  // Malformed / corrupted revision -> renders safely and masks AIRTIME_PERCENT=9.5!
  revSelect.value = String(revs.malformed);
  revSelect.dispatch("change");
  const bMal = getBasis();
  assert(bMal.includes("과거 기록 비중(측정 방식 미확인 · 수치 Airtime 미검증)"), "malformed entry masked: " + bMal);
  assert(!bMal.includes("AIRTIME_PERCENT=9.5"), "malformed uppercase airtime_percent must not leak: " + bMal);

  // Preserved operator review on historical legacy revision remains visible in table!
  const tds = body.findAll(n => n.tagName === "TD").map(n => n.textContent).join(" ");
  assert(tds.includes("판단 보류") && tds.includes("insufficient_evidence"), "legacy review preserved: " + tds);
  console.log("LEGACY_METHODLESS_UI_OK");
})().catch((e) => { console.error(e); process.exit(1); });
"""
            proc = subprocess.run(
                [
                    "node", "-e", node_script, str(DIAGNOSTIC_JS),
                    _json.dumps(detail_payload),
                    _json.dumps({"methodless": rev_methodless, "exp_ind": rev_exp_ind, "meas": rev_meas, "est": rev_est, "malformed": rev_mal}),
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("LEGACY_METHODLESS_UI_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
