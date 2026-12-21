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

  function apClientTotal(reading, {current=false, maintained=false}={}) {
    const meta=reading?.client_total;
    const count=value=>Number.isSafeInteger(value)&&value>=0;
    let text="미측정", hint="AP 전체 대역 단말 수";
    if(maintained)text="점검 중";
    else if(!current)text="현재 미확인";
    else if(!meta&&count(reading?.concurrent_clients)){
      text="이전 응답 · Radio 최대 "+reading.concurrent_clients+"대";
      hint="표시 범위 내 Radio 최대값이며 AP 전체 합계가 아닙니다.";
    }else if(["confirmed","radio_sum"].includes(meta?.state)&&count(reading.total_clients)){
      text=reading.total_clients+"대"+(meta.state==="radio_sum"?" · Radio 합산":"");
      hint=meta.state==="radio_sum"?"같은 수집 회차의 전체 대역 Radio를 합산했습니다. 단말 목록 대조는 미확인입니다.":"전체 대역 Radio 합계와 단말 목록 수가 일치합니다.";
    }else if(meta?.state==="partial"){
      const knownScope=count(meta.valid_radios)&&count(meta.expected_radios)&&
        meta.valid_radios>0&&meta.valid_radios<meta.expected_radios;
      text="부분 관측"+(knownScope?" "+meta.valid_radios+"/"+meta.expected_radios:"")+
        (count(reading.partial_clients)?" · 확인분 "+reading.partial_clients+"대":"");
      hint="일부 Radio만 확인되어 AP 전체 단말 수는 알 수 없습니다.";
    }else if(meta?.state==="delayed")text="갱신 지연";
    else if(meta?.state==="withheld"){
      const labels={
        association_conflict:"단말 소속 충돌",
        association_mismatch:"Radio와 단말 목록 수 불일치",
        different_rounds:"수집 시점 불일치",
        unconfirmed_owner:"소속 장비 미확인",
        conflicting_radio:"Radio 기록 충돌",
        scope_conflict:"Radio 범위 충돌",
        unconfirmed_radio_identity:"Radio 식별 미확인",
      };
      const reason=Object.hasOwn(labels,meta.reason)?labels[meta.reason]:null;
      text="합계 보류"+(reason?" · "+reason:"");
      hint=reason?"근거가 일치하지 않아 현재 AP 전체 단말 수를 표시하지 않습니다.":hint;
    }
    const node=el("span",text);
    node.title=hint;
    return node;
  }

  function apRadioColumns(readings, {
    maintained = false,
    labelNode = label => label,
    metricNode = value => value + "%",
  } = {}) {
    if (!Array.isArray(readings)) return null;
    const columns = [0, 1, 2].map(() => el("div", null, "ap-radio-stack"));
    const labels = {
      maintenance: "점검 중", delayed: "갱신 지연", failed: "수집 실패",
      publication_delayed: "게시 지연", storage_failed: "저장 실패",
      permission_denied: "권한 부족", protection_withheld: "보호 보류",
      not_run: "미수집", unidentified: "식별 불가",
    };
    const seen = new Set();
    for (const reading of readings) {
      if (!reading || typeof reading.id !== "string" || !reading.id || seen.has(reading.id)) continue;
      seen.add(reading.id);
      const label = typeof reading.label === "string" && reading.label ? reading.label : "대역 미확인";
      for (const [column, kind] of [null, "utilization", "interference"].entries()) {
        const line = el("div"), content = el("div", null, "ap-radio-line-content");
        line.dataset.apRadioLine = reading.id;
        line.awqmRowKey = "ap-radio:" + reading.id;
        const status = maintained ? "maintenance" : kind ? reading[kind + "_status"] : reading.status;
        const note = Object.hasOwn(labels, status) ? labels[status] : "미측정";
        if (!kind) {
          content.append(labelNode(label));
          if (status !== "observed") content.append(el("small", " · " + note));
        } else {
          content.dataset.bandLabel = label;
          const value = reading[kind];
          content.append(status === "observed" && Number.isFinite(value) && value >= 0 && value <= 100
            ? metricNode(value, kind) : note);
          content.title = label + " · " + content.textContent;
        }
        line.append(content);
        columns[column].append(line);
      }
    }
    return seen.size ? columns : columns.map(() => "미측정");
  }

  function alignApRadioRows(root, {immediate=false}={}) {
    const rows = new Map(), owner = new WeakMap(), pending = new Set();
    for (const line of root.querySelectorAll(".ap-radio-stack > [data-ap-radio-line]")) {
      const row = line.closest("tr"), content = line.firstElementChild;
      if (!row || !content) continue;
      if (!rows.has(row)) rows.set(row, new Map());
      const groups = rows.get(row), key = line.dataset.apRadioLine;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push([line, content]);
      owner.set(content, row);
      pending.add(row);
    }
    let frame = 0;
    const desktop = window.matchMedia("(min-width: 821px)");
    function close() {
      if (frame) window.cancelAnimationFrame(frame);
      observer.disconnect();
      desktop.removeEventListener("change", all);
      pending.clear();
    }
    function queue() {
      if (!frame && pending.size) frame = window.requestAnimationFrame(reflow);
    }
    function all() {
      for (const row of rows.keys()) pending.add(row);
      queue();
    }
    function reflow() {
      frame = 0;
      if (!root.isConnected) { close(); return; }
      const changes = [];
      for (const row of pending) {
        for (const cells of rows.get(row).values()) {
          let maximum = 0;
          if (desktop.matches) for (const [, content] of cells)
            maximum = Math.max(maximum, content.getBoundingClientRect().height);
          const height = maximum ? maximum + "px" : "";
          for (const [line] of cells) if (line.style.minBlockSize !== height) changes.push([line, height]);
        }
      }
      pending.clear();
      for (const [line, height] of changes) line.style.minBlockSize = height;
    }
    const observer = new ResizeObserver(entries => {
      for (const entry of entries) pending.add(owner.get(entry.target));
      queue();
    });
    if (!rows.size) return close;
    for (const groups of rows.values()) for (const cells of groups.values())
      for (const [, content] of cells) observer.observe(content);
    desktop.addEventListener("change", all);
    if(immediate)reflow();
    else queue();
    return close;
  }

  function captureApScrollAnchor(root, active) {
    const table = root.querySelector('table[data-column-schema="obs-ap"]');
    const wrap = table?.closest(".table-wrap");
    if (!wrap || !wrap.scrollTop) return null;
    const bounds = wrap.getBoundingClientRect();
    const top = Math.max(bounds.top, table.tHead?.getBoundingClientRect().bottom || bounds.top);
    const bottom = bounds.top + wrap.clientHeight;
    const visible = row => {
      if (!row || !table.contains(row)) return false;
      const rect = row.getBoundingClientRect();
      return rect.bottom > top && rect.top < bottom;
    };
    const focused = active?.closest("tbody tr");
    const row = visible(focused) ? focused : Array.from(table.tBodies[0]?.rows || []).find(visible);
    const key = row?.querySelector("[data-physical-ap]")?.dataset.physicalAp;
    return key ? {key, offset:row.getBoundingClientRect().top-bounds.top} : null;
  }

  function restoreApScrollAnchor(root, anchor) {
    if (!anchor) return;
    const table = root.querySelector('table[data-column-schema="obs-ap"]');
    const button = Array.from(table?.querySelectorAll("[data-physical-ap]") || [])
      .find(node => node.dataset.physicalAp === anchor.key);
    const row = button?.closest("tr"), wrap = table?.closest(".table-wrap");
    if (row && wrap) wrap.scrollTop += row.getBoundingClientRect().top-wrap.getBoundingClientRect().top-anchor.offset;
  }

  function manualDetailTabs(entries, active=()=>true) {
    const root=el("div",null,"ap-detail-tabset");
    const list=el("div",null,"ap-detail-tablist");
    list.setAttribute("role","tablist");
    list.setAttribute("aria-label","AP 상세");
    root.append(list);
    const tabs=[], panels=[], opened=new Set();
    let selected=0;
    function moveFocus(index) {
      tabs.forEach((button,i)=>{button.tabIndex=i===index?0:-1;});
      tabs[index].focus({preventScroll:true});
    }
    function activate(index) {
      if(!active())return;
      selected=index;
      tabs.forEach((button,i)=>{
        button.setAttribute("aria-selected",String(i===index));
        button.tabIndex=i===index?0:-1;
        panels[i].hidden=i!==index;
      });
      if(!opened.has(index)){
        opened.add(index);
        entries[index].onOpen?.(panels[index]);
      }
    }
    entries.forEach((entry,index)=>{
      const button=el("button",entry.label);
      button.type="button";
      button.id="ap-detail-tab-"+entry.id;
      button.tabIndex=index? -1 : 0;
      button.setAttribute("role","tab");
      button.setAttribute("aria-selected",String(index===0));
      const panel=el("div",null,"ap-detail-tabpanel");
      panel.id="ap-detail-panel-"+entry.id;
      panel.hidden=index!==0;
      panel.tabIndex=0;
      panel.setAttribute("role","tabpanel");
      panel.setAttribute("aria-labelledby",button.id);
      button.setAttribute("aria-controls",panel.id);
      panel.append(...entry.nodes);
      button.onclick=()=>activate(index);
      button.onkeydown=event=>{
        if(event.altKey||event.ctrlKey||event.metaKey||!active())return;
        let next;
        if(event.key==="ArrowRight")next=(index+1)%entries.length;
        else if(event.key==="ArrowLeft")next=(index+entries.length-1)%entries.length;
        else if(event.key==="Home")next=0;
        else if(event.key==="End")next=entries.length-1;
        else return; // A native button supplies Enter and Space activation.
        event.preventDefault();
        moveFocus(next);
      };
      tabs.push(button);panels.push(panel);
      list.append(button);root.append(panel);
    });
    list.addEventListener("focusout",event=>{
      if(!list.contains(event.relatedTarget))tabs.forEach((button,i)=>{button.tabIndex=i===selected?0:-1;});
    });
    opened.add(0);
    return root;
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
    patchChildren, retainedSlot, apClientTotal, apRadioColumns, alignApRadioRows, captureApScrollAnchor, restoreApScrollAnchor, manualDetailTabs,
    el,
    table,
    configureTable, setColumnStore, resetColumns, clearColumnSession, portableColumnSettings, portableColumnsSnapshot, serviceColumnBackup,
    metric,
    radioBoundaryLabel,
    portBoundaryLabel,
    createRequest
  };
})();
