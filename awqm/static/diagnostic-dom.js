"use strict";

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
    "obs-ap": "+ap -wlc bands utilization interference clients +status -radios -metrics -approval -model -time",
    "obs-radios": "+ap -wlc band -channel utilization interference -noise clients +status -reference -approval -risk -time -location",
    "obs-ssids": "+ssid +bssid +ap +wlc band channel bss association -time",
    "obs-client": "+client +ap +wlc band health snr phy -quality -tx retry -window -airtime -candidate -comparison +time"
  };
  const columnId = /^[a-z][a-z0-9-]{0,40}$/;
  const configured = new WeakMap();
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
  function currentColumns(schema, key) {
    const saved = Object.hasOwn(preferences, key) ? preferences[key] : null;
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
    setColumnStore(initial, async (patch, table) => {
      const epoch = generation;
      if (window.awqmCheckSession && !await window.awqmCheckSession()) throw new Error("인증 세션 확인 실패");
      if (epoch !== generation) throw new Error("인증 세션 변경");
      if (table) {
        // The last committed edit wins for a single table.
        localStorage.setItem(prefix + table, JSON.stringify(patch[table]));
      } else {
        localStorage.removeItem(key);
        for (const name of tableKeys()) localStorage.removeItem(name);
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
      current?.focus({preventScroll: true});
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
    const original = rows.map(r => [...r.cells]);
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
      const indices = order.map(id => positions.get(id));
      for (const [i, row] of rows.entries()) {
        const source = original[i];
        for (const [j, pos] of indices.entries()) {
          const cell = source[pos];
          const hide = hidden.includes(schema[pos].id);
          if (cell.hidden !== hide) cell.hidden = hide;
          if (row.cells[j] !== cell && cell.parentNode === row) row.insertBefore(cell, row.cells[j]);
        }
      }
    }
    function restore() {
      for (const [i, row] of rows.entries()) {
        if (!t.contains(row)) continue;
        for (const [j, cell] of original[i].entries()) {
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

  function table(headers, rows, schemaId, requiredIndices) {
    const wrap = el("div", null, "table-wrap"), t = el("table"), head = el("thead"), tr = el("tr");
    for (const h of headers) tr.append(el("th", h));
    head.append(tr);
    t.append(head);
    const b = el("tbody");
    for (const row of rows) {
      const r = el("tr");
      for (const value of row) {
        const c = el("td");
        if (value instanceof Node) c.append(value);
        else c.textContent = value ?? "미확인";
        r.append(c);
      }
      b.append(r);
    }
    t.append(b);
    wrap.append(t);
    if (schemaId !== false) configureTable(t, schemaId, requiredIndices);
    for (const named of t.querySelectorAll("button[data-focus-key]")) named.title = named.textContent;
    t.addEventListener("click", event => {
      const row = event.target.closest("tbody tr");
      if (!row) return;
      t.querySelector("tr.row-selected")?.classList.remove("row-selected");
      row.classList.add("row-selected");
    });
    return wrap;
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

  return {
    kst,
    scopeParams,
    el,
    table,
    configureTable, setColumnStore, resetColumns, clearColumnSession,
    metric,
    radioBoundaryLabel,
    portBoundaryLabel,
    createRequest
  };
})();
