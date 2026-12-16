"use strict";

// The marker identifies one native AWQM session to the Windows tab selector.
// It grants no access and is unrelated to the local settings capability.
const awqmNativeTitle = (() => {
  const unchanged = text => text;
  if (typeof window === "undefined" || !window.location || !window.document) return unchanged;
  let id = new URLSearchParams(window.location.hash.slice(1)).get("awqm_window");
  try {
    if (!id && performance.getEntriesByType("navigation")[0]?.type === "reload")
      id = sessionStorage.getItem("awqm.native-tab");
    if (/^[a-f0-9]{12}$/.test(id)) sessionStorage.setItem("awqm.native-tab", id);
  } catch { /* The current launch still works with storage disabled. */ }
  const title = document.querySelector("title");
  if (!title || !/^[a-f0-9]{12}$/.test(id)) return unchanged;
  const suffix = " [AWQM-" + id + "]";
  const decorated = text => text.endsWith(suffix) ? text : text + suffix;
  const mark = () => {
    const next = decorated(document.title);
    if (document.title !== next) document.title = next;
  };
  mark();
  new MutationObserver(mark).observe(title, {childList:true, characterData:true, subtree:true});
  return decorated;
})();

// Shared DOM builders, formatters, and authenticated API client for diagnostic views.
window.AwqmDiagnosticDom = (() => {
  const kst = t => t == null ? "미확인" : new Date(t * 1000).toLocaleString("ko-KR", {timeZone: "Asia/Seoul"});

  function scopeParams(fields) {
    return new URLSearchParams(Object.entries(fields).filter(([, value]) => value));
  }

  function el(tag, value, cls) {
    const n = document.createElement(tag);
    if (value != null) n.textContent = String(value);
    if (cls) n.className = cls;
    return n;
  }

  // IDs are independent of row values. The observation schemas also keep their
  // IDs when a heading is reworded. "+" is required, "-" is optional/off.
  const observationColumns = {
    "obs-wlc": "+wlc name +role +ssh resources -membership apload clients +radio -schedule",
    "obs-ap": "+ap -wlc bands utilization interference clients +status -radios -approval -model -time",
    "obs-radios": "+ap -wlc band -channel utilization interference -noise clients +status -reference -approval -risk -time -location",
    "obs-ssids": "+ssid +bssid +ap +wlc band channel bss association -time",
    "obs-client": "+client +ap +wlc band health snr phy -quality -tx retry -window -airtime -candidate -comparison +time"
  };
  const columnId = /^[a-z][a-z0-9-]{0,40}$/;
  const configured = new WeakMap();
  const columnSources = new WeakMap();
  let preferences = {}, persist = null, editor = null, generation = 0;
  // Only static headings are used for the generic diagnostic tables. Do not
  // use the row contents, raw CLI or a controller/account name as a key.
  function schemaKey(text) {
    let h = 2166136261;
    for (let i = 0; i < text.length; ++i) h = Math.imul(h ^ text.charCodeAt(i), 16777619);
    return "c" + (h >>> 0).toString(36);
  }

  function validList(value) {
    return Array.isArray(value) && value.length <= 64 &&
      value.every(id => typeof id === "string" && columnId.test(id)) && new Set(value).size === value.length;
  }
  function cleanPreferences(raw) {
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return {};
    return Object.fromEntries(Object.entries(raw).filter(([key, item]) =>
      columnId.test(key) && item?.version === 1 && validList(item.order) && validList(item.hidden) &&
      item.hidden.every(id => item.order.includes(id))
    ).slice(0, 100).map(([key, item]) => [key, {version: 1, order: [...item.order], hidden: [...item.hidden]}]));
  }
  function portableColumnSettings(raw) {
    if (!raw || Object.prototype.toString.call(raw) !== "[object Object]") return null;
    const result = {};
    for (const [key, spec] of Object.entries(raw)) {
      if (!Object.hasOwn(observationColumns, key) || !spec ||
          !["version", "order", "hidden"].every(field => Object.hasOwn(spec, field)) ||
          Object.keys(spec).length !== 3 || spec.version !== 1 ||
          !validList(spec.order) || !validList(spec.hidden)) return null;
      const tokens = observationColumns[key].split(" ");
      const ids = tokens.map(token => token.replace(/^[+-]/, ""));
      const optional = tokens.filter(token => !token.startsWith("+")).map(token => token.replace(/^-/, ""));
      // Accept complete pre-removal AP backups, then project onto today's columns.
      const legacyMetrics = key === "obs-ap" && spec.order.includes("metrics");
      if (legacyMetrics) {ids.push("metrics"); optional.push("metrics");}
      if (spec.order.length !== ids.length || !spec.order.every(id => ids.includes(id)) ||
          !spec.hidden.every(id => optional.includes(id))) return null;
      const keep = id => !legacyMetrics || id !== "metrics";
      result[key] = {version: 1, order: spec.order.filter(keep), hidden: spec.hidden.filter(keep)};
    }
    return result;
  }
  function portableColumnsSnapshot(source = preferences) {
    const result = {};
    for (const key of Object.keys(observationColumns)) {
      if (!Object.hasOwn(source, key)) continue;
      const schema = observationColumns[key].split(" ").map(token => ({
        id: token.replace(/^[+-]/, ""), required: token.startsWith("+"), off: token.startsWith("-")
      }));
      result[key] = currentColumns(schema, key, source);
    }
    return result;
  }
  function currentColumns(schema, key, source = preferences) {
    const saved = Object.hasOwn(source, key) ? source[key] : null;
    const defaults = schema.map(c => c.id);
    const known = (saved?.order || []).filter(id => defaults.includes(id));
    const order = [...known, ...defaults.filter(id => !known.includes(id))];
    const hidden = schema.filter(c => !c.required &&
      (known.includes(c.id) ? saved.hidden.includes(c.id) : c.off)).map(c => c.id);
    return {version: 1, order, hidden};
  }

  function applyAll(key) {
    for (const t of document.querySelectorAll("table[data-column-schema]")) {
      if (!key || t.dataset.columnSchema === key) configured.get(t)?.apply();
    }
  }
  function setColumnStore(initial, save) {
    generation++;
    if (editor) {
      editor.close();
      editor.remove();
      editor = null;
    }
    preferences = cleanPreferences(initial);
    persist = save;
    applyAll();
  }
  function clearColumnSession() {
    setColumnStore({}, null);
  }
  async function savePreferences(next, key) {
    const epoch = generation;
    if (!persist) throw Error("unavailable");
    await persist(key ? {[key]: next[key]} : {}, key);
    if (epoch !== generation) return;
    preferences = next;
    applyAll(key);
  }
  function resetColumns() {
    return savePreferences({});
  }

  let serviceColumnBackup = null;
  const scope = document.body.dataset.preferenceScope;
  if (document.body.dataset.host === "service" && /^[0-9a-f]{64}$/.test(scope)) {
    const key = "awqm-columns-v1-" + scope;
    // Read legacy whole-profile settings, then overlay atomic per-table
    // writes. Other tabs never resend a stale copy of an unrelated table.
    const prefix = key + ":";
    function readSetting(name) {
      try { return JSON.parse(localStorage.getItem(name)); } catch { return null; }
    }
    const initial = cleanPreferences(readSetting(key));
    function tableKeys() {
      return Object.keys(localStorage).filter(k => k.startsWith(prefix) && columnId.test(k.slice(prefix.length)));
    }
    try {
      for (const name of tableKeys()) {
        Object.assign(initial, cleanPreferences({[name.slice(prefix.length)]: readSetting(name)}));
      }
    } catch { /* Unavailable browser storage leaves defaults in place. */ }
    const session = async () => {
      const epoch = generation;
      if (!window.awqmCheckSession || !await window.awqmCheckSession()) throw Error("인증 세션 확인 실패");
      if (epoch !== generation) throw Error("인증 세션 변경");
      return epoch;
    };
    const underLock = (epoch, task, required = true) => {
      const run = () => {
        if (epoch !== generation) throw Error("인증 세션 변경");
        return task();
      };
      if (navigator.locks?.request) return navigator.locks.request(key, run);
      if (required) throw Error("이 브라우저는 안전한 관측 표 복원을 지원하지 않습니다.");
      return run();
    };
    setColumnStore(initial, async (patch, table) => {
      const epoch = await session();
      return underLock(epoch, () => {
        if (table) localStorage.setItem(prefix + table, JSON.stringify(patch[table]));
        else {
          localStorage.removeItem(key);
          for (const name of tableKeys()) localStorage.removeItem(name);
        }
      }, false);
    });
    const tickets = new WeakMap();
    function readPortableState() {
      const names = Object.keys(observationColumns);
      const raw = [key, ...names.map(name => prefix + name)].map(name => localStorage.getItem(name));
      if (raw.some(value => value !== null && value.length > 65536)) throw Error("invalid column state");
      const legacy = raw[0] === null ? {} : JSON.parse(raw[0]);
      if (!legacy || typeof legacy !== "object" || Array.isArray(legacy)) throw Error("invalid column state");
      const saved = {};
      names.forEach((name, index) => {
        if (raw[index + 1] === null && !Object.hasOwn(legacy, name)) return;
        const record = raw[index + 1] === null ? legacy[name] : JSON.parse(raw[index + 1]);
        const entry = cleanPreferences({[name]: record})[name];
        if (!entry) throw Error("invalid column state");
        saved[name] = entry;
      });
      return {raw, columns: portableColumnsSnapshot(saved)};
    }
    if (navigator.locks?.request) serviceColumnBackup = Object.freeze({
      async backupColumns() {
        const epoch = await session();
        return underLock(epoch, () => {
          const {raw, columns} = readPortableState(), revision = Object.freeze({});
          tickets.set(revision, {raw, epoch});
          return {columns, revision};
        });
      },
      async restoreColumns(proposed, revision) {
        const columns = portableColumnSettings(proposed);
        const epoch = await session(), previous = tickets.get(revision);
        if (!columns || !previous || previous.epoch !== epoch) throw Error("invalid column restore");
        return underLock(epoch, () => {
          const latest = readPortableState();
          if (latest.raw.some((value, index) => value !== previous.raw[index])) throw Error("stale column restore");
          const changed = Object.keys(columns).filter(name => {
            const old = latest.columns[name], proposed = columns[name];
            return !old || JSON.stringify(old.order) !== JSON.stringify(proposed.order) ||
              [...old.hidden].sort().join(",") !== [...proposed.hidden].sort().join(",");
          });
          if (changed.length > 1) throw Error("one table per restore");
          tickets.delete(revision);
          if (changed.length === 0) return {ok: true, changed: false};
          const name = changed[0];
          localStorage.setItem(prefix + name, JSON.stringify(columns[name]));
          preferences[name] = columns[name];
          applyAll(name);
          return {ok: true, changed: true};
        });
      }
    });
  }

  function editColumns(key, schema, opener) {
    if (editor?.open) return;
    const dialog = el("dialog", null, "column-editor");
    editor = dialog;
    dialog.setAttribute("aria-labelledby", "column-editor-title");
    const title = el("h3", "열 설정");
    title.id = "column-editor-title";
    const list = el("div", null, "column-list"), status = el("p", "");
    status.setAttribute("role", "status");
    const actions = el("div", null, "column-actions");
    const reset = el("button", "기본값 복원"), cancel = el("button", "취소"), save = el("button", "적용");
    for (const button of [reset, cancel, save]) button.type = "button";
    const draft = currentColumns(schema, key);
    function draw() {
      list.replaceChildren();
      for (const [index, id] of draft.order.entries()) {
        const column = schema.find(c => c.id === id);
        const line = el("div"), label = el("label"), input = el("input");
        input.type = "checkbox";
        input.checked = !draft.hidden.includes(id);
        input.disabled = column.required;
        input.setAttribute("aria-label", column.name);
        input.onchange = () => {
          draft.hidden = draft.hidden.filter(item => item !== id);
          if (!input.checked) draft.hidden.push(id);
        };
        label.append(input, el("span", column.name + (column.required ? " · 필수" : "")));
        line.append(label);
        for (const offset of [-1, 1]) {
          const direction = offset < 0 ? "위로" : "아래로";
          const move = el("button", offset < 0 ? "↑" : "↓");
          move.type = "button";
          move.setAttribute("aria-label", column.name + " " + direction);
          const next = index + offset;
          move.disabled = next < 0 || next >= draft.order.length;
          move.onclick = () => {
            [draft.order[index], draft.order[next]] = [draft.order[next], id];
            draw();
            const row = list.children[next], preferred = row.children[offset < 0 ? 1 : 2];
            (preferred.disabled ? row.querySelector("button:enabled") : preferred)?.focus();
            status.textContent = column.name + " · " + (next + 1) + "번째";
          };
          line.append(move);
        }
        list.append(line);
      }
    }
    reset.onclick = () => {
      draft.order = schema.map(c => c.id);
      draft.hidden = schema.filter(c => c.off && !c.required).map(c => c.id);
      draw();
      status.textContent = "기본값을 적용하려면 적용을 선택하세요.";
    };
    cancel.onclick = () => dialog.close();
    save.onclick = async () => {
      save.disabled = true;
      const next = {...preferences, [key]: {version: 1, order: [...draft.order], hidden: [...draft.hidden]}};
      try {
        await savePreferences(next, key);
        dialog.close();
      } catch {
        status.textContent = "열 설정을 저장하지 못했습니다. 로그인과 저장 공간을 확인하세요.";
        save.disabled = false;
      }
    };
    dialog.onclose = () => {
      dialog.remove();
      if (editor !== dialog) return;
      editor = null;
      const current = opener.isConnected ? opener :
        [...document.querySelectorAll(".column-settings")].find(b => b.dataset.schema === key && b.getClientRects().length);
      // The close event can run after the operator has focused another control.
      if (document.activeElement === document.body) current?.focus({preventScroll: true});
    };
    draw();
    actions.append(reset, cancel, save);
    dialog.append(title, el("p", "표시할 열을 선택하고 화살표 버튼으로 순서를 바꿉니다."), list, status, actions);
    document.body.append(dialog);
    dialog.showModal();
  }

  function configureTable(t, schemaId, requiredIndices = []) {
    const previous = configured.get(t);
    const restoreFocus = previous?.button === document.activeElement;
    // Device status may reuse its header while replacing just the body.
    previous?.restore();
    previous?.button.remove();
    configured.delete(t);
    delete t.dataset.columnSchema;
    const head = t.tHead?.rows[0];
    if (!head || !t.parentNode || head.cells.length < 2 || head.cells.length > 64) return;
    const cells = [...head.cells];
    if (cells.some(c => c.hidden || c.colSpan !== 1 || c.rowSpan !== 1)) return;
    const labels = cells.map(c => c.textContent.trim());
    const key = schemaId || schemaKey(labels.join("\u001f"));
    if (!columnId.test(key)) return;
    const spec = Object.hasOwn(observationColumns, key) ? observationColumns[key].split(" ") : null;
    if (spec && spec.length !== cells.length) return;
    const rows = [...t.rows];
    if (rows.some(row => row.cells.length !== cells.length) ||
        t.querySelector('td[hidden], td[colspan]:not([colspan="1"]), td[rowspan]:not([rowspan="1"])')) return;
    const schema = labels.map((name, i) => {
      const token = spec?.[i];
      const id = token ? token.replace(/^[+-]/, "") : schemaKey(name) + "-" + labels.slice(0, i).filter(n => n === name).length;
      const required = token ? token.startsWith("+") :
        requiredIndices.includes(i) || i === 0 || cells.length === 2 || /^(WLC|AP|보고 AP명|BSSID|SSID|대역|ID|항목)$|상태|미승인|권한|검증|승인|식별|대상|상세|제어|취소|작업 ID|예약 ID|단말 ID|보호|동작|SSH 연결|구조 진단|항목 \/ 명령/.test(name);
      return {name, id, required, off: token?.startsWith("-")};
    });
    const button = el("button", "열 설정", "column-settings");
    button.type = "button";
    button.dataset.schema = key;
    button.setAttribute("aria-haspopup", "dialog");
    button.onclick = () => editColumns(key, schema, button);
    t.before(button);
    t.dataset.columnSchema = key;
    for (const row of rows) columnSources.set(row, [...row.cells]);
    const positions = new Map(schema.map((column, i) => [column.id, i]));
    for (const action of t.querySelectorAll("tbody button, tbody a, tbody input, tbody select")) {
      const cell = action.closest("td");
      if (cell?.closest("table") === t) schema[cell.cellIndex].required = true;
    }
    function apply() {
      // A pending desktop profile or expired account must never edit under
      // another scope or overwrite preferences that have not loaded yet.
      button.disabled = !persist;
      button.title = persist ? "열 설정" : "사용자 표시 설정을 확인할 수 없습니다.";
      const {order, hidden} = currentColumns(schema, key);
      t.toggleAttribute("data-wide-columns",key==="obs-ap"&&schema.length-hidden.length>=10);
      const indices = order.map(id => positions.get(id));
      for (const row of t.rows) {
        const source = columnSources.get(row);
        if (!source) continue;
        for (const [j, pos] of indices.entries()) {
          const cell = source[pos];
          const hide = hidden.includes(schema[pos].id);
          if (cell.hidden !== hide) cell.hidden = hide;
          if (row.cells[j] !== cell && cell.parentNode === row) row.insertBefore(cell, row.cells[j]);
        }
      }
    }
    function restore() {
      for (const row of t.rows) {
        for (const [j, cell] of (columnSources.get(row) || []).entries()) {
          if (cell.parentNode !== row) continue;
          if (cell.hidden) cell.hidden = false;
          if (row.cells[j] !== cell) row.insertBefore(cell, row.cells[j]);
        }
      }
    }
    configured.set(t, {apply, button, restore});
    apply();
    if (restoreFocus) button.focus({preventScroll:true});
  }

  const mobileObservationSchemas = new Set(["obs-wlc","obs-ap","obs-radios","obs-ssids","obs-client"]);
  function table(headers, rows, schemaId, requiredIndices) {
    const wrap = el("div", null, "table-wrap"), t = el("table"), head = el("thead"), tr = el("tr");
    const narrow = mobileObservationSchemas.has(schemaId);
    if(narrow){
      wrap.classList.add("obs-adaptive-table");
      // Explicit roles preserve the native relationships when CSS lays rows out as cards.
      for(const [element,role] of [[t,"table"],[head,"rowgroup"],[tr,"row"]])element.setAttribute("role",role);
    }
    for (const h of headers) {
      const cell=el("th",h);
      if(narrow){cell.scope="col";cell.setAttribute("role","columnheader");}
      tr.append(cell);
    }
    head.append(tr);
    t.append(head);
    const b = el("tbody");
    if(narrow)b.setAttribute("role","rowgroup");
    for (const row of rows) {
      const r = el("tr");
      if(narrow)r.setAttribute("role","row");
      for (const [i,value] of row.entries()) {
        const c = el("td");
        if(narrow){
          c.setAttribute("role","cell");
          const label=el("span",null,"obs-card-label");
          label.dataset.label=headers[i];
          label.setAttribute("aria-hidden","true");
          c.append(label);
          if(i===0)c.classList.add("obs-card-primary");
        }
        if (value instanceof Node) c.append(value);
        else if(narrow)c.append(String(value ?? "미확인"));
        else c.textContent = value ?? "미확인";
        r.append(c);
      }
      b.append(r);
    }
    t.append(b);
    wrap.append(t);
    if (schemaId !== false) configureTable(t, schemaId, requiredIndices);
    for (const named of t.querySelectorAll("button[data-focus-key]:not([data-quick-preview])")) named.title = named.textContent;
    t.addEventListener("click", event => {
      const row = event.target.closest("tbody tr");
      if (!row) return;
      t.querySelector("tr.row-selected")?.classList.remove("row-selected");
      row.classList.add("row-selected");
    });
    return wrap;
  }

  // Match live rows and controls by identity before updating their presentation.
  // The source tree is temporary. Scroll containers and keyboard focus stay mounted.
  function refreshKey(node) {
    if (node.nodeType !== 1) return null;
    const key = node.awqmRowKey || node.id || node.dataset.focusKey || node.dataset.schema ||
      (node.tagName === "TABLE" && node.dataset.columnSchema) ||
      (node.tagName === "SECTION" && node.querySelector(":scope > h3")?.textContent);
    // A column editor button and its sibling table deliberately share the schema ID.
    return key ? node.nodeName + ":" + key : null;
  }

  // A detached draft must not take a cached chart, input or details node off screen.
  function retainedSlot(node) {
    if (!node.isConnected) return node;
    const slot = document.createElement("template");
    slot.dataset.awqmRetained = "";
    slot.awqmRetained = node;
    return slot;
  }

  function place(parent, node, before) {
    if (node.isConnected && parent.isConnected && parent.moveBefore) {
      parent.moveBefore(node, before);
      return;
    }
    const focused = node.isConnected && node.contains(document.activeElement) ? document.activeElement : null;
    parent.insertBefore(node, before);
    if (focused?.isConnected && document.activeElement === document.body) focused.focus({preventScroll: true});
  }

  function patchChildren(parent, fresh) {
    const old = [...parent.childNodes];
    const keyed = new Map(old.filter(refreshKey).map(node => [refreshKey(node), node]));
    const available = new Set(old);
    let cursor = parent.firstChild;
    for (const entry of [...fresh.childNodes]) {
      const sample = entry.awqmRetained || entry;
      const key = refreshKey(sample);
      let live = key ? keyed.get(key) : cursor;
      if (!live || !available.has(live) || live.nodeName !== sample.nodeName ||
          refreshKey(live) !== key || (sample.awqmLiveHost && live !== sample)) {
        live = sample;
      } else if (live !== sample) {
        if (live.nodeType === Node.TEXT_NODE) {
          if (live.data !== sample.data) live.data = sample.data;
        } else if (live.nodeType === Node.ELEMENT_NODE) {
          if (live.matches("button[data-focus-key^='focus-']") &&
              live.getAttribute("aria-pressed") !== sample.getAttribute("aria-pressed")) {
            // The star's command and focus ID belong to this collection.
            live = sample;
          } else {
            const selected = live.matches("tr.row-selected");
            const nextValue = sample.tagName === "SELECT" ? sample.value : null;
            // Reading NamedNodeMap items creates persistent Attr nodes on every live cell.
            for (const name of live.getAttributeNames()) {
              if (name !== "open" && !sample.hasAttribute(name)) live.removeAttribute(name);
            }
            for (const name of sample.getAttributeNames()) {
              const value = sample.getAttribute(name);
              if (name === "open" || live.getAttribute(name) === value) continue;
              if (name === "style") {
                // Preserve the renderer's CSSOM updates. Replaying a style
                // attribute as text is blocked by the dashboard's CSP.
                for (const property of [...live.style]) {
                  if (!sample.style.getPropertyValue(property)) live.style.removeProperty(property);
                }
                for (const property of sample.style) {
                  live.style.setProperty(property, sample.style.getPropertyValue(property),
                                         sample.style.getPropertyPriority(property));
                }
              } else {
                live.setAttribute(name, value);
              }
            }
            if (selected) live.classList.add("row-selected");
            if (sample.awqmRefreshAction) live.onclick = sample.onclick;
            patchChildren(live, sample);
            if (nextValue !== null && document.activeElement !== live && live.value !== nextValue)
              live.value = nextValue;
          }
        }
      }
      available.delete(live);
      if (live !== cursor) {
        place(parent, live, cursor);
        // Resolve slots nested inside an entirely new parent as well.
        if (live === sample && live.nodeType === 1) {
          for (const slot of live.querySelectorAll("template[data-awqm-retained]")) {
            place(slot.parentNode, slot.awqmRetained, slot);
            slot.remove();
          }
        }
      }
      cursor = live.nextSibling;
    }
    for (const node of available) if (node.parentNode === parent) node.remove();
  }

  function metric(n, v) {
    const b = el("div", null, "kpi");
    b.append(el("span", n), el("strong", v ?? "미확인"));
    return b;
  }

  function radioBoundaryLabel(value) {
    const labels = {
      not_assessed: "비교 미평가",
      reported_decrease: "보고 카운터 감소 · 비교 보류",
      reported_reset_increase: "보고 Radio reset 증가 · 비교 보류",
      no_boundary_observed: "비교 대상 보고값에서 경계 미관측"
    };
    if (value === undefined) value = "not_assessed";
    if (typeof value !== "string" || !Object.hasOwn(labels, value)) throw Error("invalid Radio boundary hint");
    return "카운터 경계 참고: " + labels[value] + " (실제 Epoch 미검증)";
  }

  function portBoundaryLabel(value) {
    const labels = {
      not_assessed: "비교 미평가",
      reported_decrease: "보고 포트 카운터 감소 · 비교 보류",
      reported_port_context_changed: "보고 포트 문맥 변경 · 비교 보류",
      no_boundary_observed: "비교 대상 포트 보고값에서 경계 미관측"
    };
    if (value === undefined) value = "not_assessed";
    if (typeof value !== "string" || !Object.hasOwn(labels, value)) throw Error("invalid port boundary hint");
    return "포트 카운터 경계 참고: " + labels[value] + " (실제 Epoch 미검증)";
  }

  function createRequest(hostFetch, onUnauthorized) {
    return async function request(path, signal) {
      const r = await hostFetch(path, {cache: "no-store", signal});
      if (!r.ok) {
        if (r.status === 401) onUnauthorized();
        // Fetch resolves on headers, not after the body. Drain these small
        // API error replies so Chromium can complete the request.
        try { await r.arrayBuffer(); } catch { /* Preserve the original HTTP status. */ }
        if (r.status === 401) throw Error("expired");
        throw Object.assign(Error("unavailable"), {status: r.status});
      }
      return r.json();
    };
  }

  function setTabTitle(text) {
    const next = awqmNativeTitle(text);
    if (document.title !== next) document.title = next;
  }

  return {
    kst,
    setTabTitle,
    scopeParams,
    patchChildren, retainedSlot,
    el,
    table,
    configureTable, setColumnStore, resetColumns, clearColumnSession, portableColumnSettings, portableColumnsSnapshot, serviceColumnBackup,
    metric,
    radioBoundaryLabel,
    portBoundaryLabel,
    createRequest
  };
})();
