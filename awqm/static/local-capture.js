"use strict";
(() => {
  const commands = new Map([
    ["show cpuload", "cpu"], ["show ap radio-summary", "radio"], ["show ap database long", "inventory"],
    ["show ap active details", "active"], ["show ap bss-table", "bss"], ["show ap association", "association"],
    ["show ap debug client-table", "client"], ["show ap arm neighbors", "neighbors"]
  ]);
  const phases = {A:"SSH 수신·페이징·종료", B:"전처리·줄바꿈", C:"표 선택·블록 분리",
    D:"열 경계·필드 매핑·타입·단위", E:"저장·조회·화면 표시", U:"미확정"};
  const transport = {complete:"수신 완료", timeout:"타임아웃", disconnected:"연결 종료", cancelled:"수집 취소",
    byte_limit:"수신 한도", capture_limit:"캡처 한도", pager_incomplete:"페이지 수신 미완료",
    terminal_uncertain:"터미널 복원 미확인", unavailable:"수신 확인 불가"};
  const kinds = new Map([
    ["selected","선택 표"], ["repeated","반복 머리글"], ["separate","별개 표"], ["rejected","미선택 표"],
    ["preview","진단용 미확정 표"]
  ]);
  const dialog = $("capture-view");
  let lease = null, requestOrder = 0, timer, starting = false, targetOrder = 0;
  let checklist = null, shownDiagnostics = null;

  async function request(body, keepalive = false) {
    const response = await fetch("/api/desktop/local-capture", {method:"POST", cache:"no-store", keepalive,
      headers:{"Content-Type":"application/json","X-AWQM-Settings":token}, body:JSON.stringify(body)});
    const data = await response.json();
    if (!response.ok) throw Error(data.error || "로컬 진단 요청을 처리할 수 없습니다.");
    return data;
  }

  function clearDialog() {
    ++requestOrder;
    checklist = shownDiagnostics = null;
    $("capture-data").replaceChildren();
    $("capture-command").replaceChildren();
    $("capture-copy-status").textContent = $("capture-notice").textContent = "";
    if (dialog.open) dialog.close();
  }
  function clear() {
    clearDialog();
    clearTimeout(timer);
    const previous = lease;
    lease = null;
    if (previous) request({action:"close", view:previous.key}, true).catch(() => {});
  }
  function closeViewer() {
    const menu = $("capture-command");
    if (lease && (menu.dataset.slot !== lease.id || menu.selectedOptions[0]?.dataset.run !== lease.run)) clearDialog();
    else clear();
  }
  function reset() {
    clear();
    ++targetOrder;
    $("capture-enable").checked = false;
    $("capture-detail").value = "";
    $("capture-target").replaceChildren();
    update();
  }
  function update() {
    if (lease && (snapshot?.handoff_pending || selected !== lease.id || active()?.profile.host !== lease.host)) clear();
    if (shownDiagnostics) renderDiagnostics();
    const precise = $("capture-enable").checked;
    const detail = precise && !!$("capture-detail").value;
    $("capture-detail-label").hidden = !precise;
    $("capture-target-label").hidden = !detail;
    $("capture-start").disabled = starting || busy || !!snapshot?.handoff_pending || !!snapshot?.testing ||
      !active()?.can_start || !!(detail && !$("capture-target").value);
    $("capture-hint").textContent = active()?.running
      ? "선택 장비에서 점검 중입니다. 1회 실행하려면 장비 설정에서 진행 중인 점검을 먼저 중지하세요."
      : "정밀 진단을 켜면 이번 실행의 원문을 이 화면에서 5분 동안 확인할 수 있습니다.";
  }
  async function checkLease() {
    const owner = lease;
    if (!owner?.run) return;
    try {
      const result = await request({action:"check", id:owner.id, run_id:owner.run, view:owner.key});
      if (result.active !== true && lease === owner) clear();
    } catch (_) {
      if (lease === owner) clear();
    }
  }
  async function targets() {
    const order = ++targetOrder;
    const wanted = $("capture-enable").checked && $("capture-detail").value;
    $("capture-target").replaceChildren();
    update();
    if (!wanted || !selected) return;
    try {
      const result = await request({action:"targets", id:selected});
      if (order !== targetOrder) return;
      for (const name of result.targets) $("capture-target").add(new Option(name, name));
      if (!result.targets.length) status("기본 관측을 먼저 실행해 이 장비의 AP 목록을 확인하세요.");
    } catch (e) { if (order === targetOrder) status(e.message); }
    update();
  }
  async function start() {
    if ($("capture-start").disabled) return;
    clear();
    const precise = $("capture-enable").checked;
    const detail = precise ? $("capture-detail").value || null : null;
    const key = precise ? Array.from(crypto.getRandomValues(new Uint8Array(32)), b => b.toString(16).padStart(2,"0")).join("") : null;
    const owner = selected;
    if (key) lease = {key, id:owner, host:active().profile.host, run:null, expires:0};
    starting = true; update();
    try {
      const result = await request({action:"start", id:owner, view:key, detail, target:detail ? $("capture-target").value : null});
      if (key && lease?.key !== key) {
        await request({action:"close",view:key});
        return;
      }
      if (lease) {
        lease.run = result.run_id;
        lease.expires = Date.now() + result.expires_in_ms;
        timer = setTimeout(clear, result.expires_in_ms);
      }
      $("capture-enable").checked = false;
      $("capture-detail").value = "";
      $("capture-target").replaceChildren();
      status("선택한 장비의 1회 관측을 요청했습니다.");
      await refresh();
    } catch (e) { if (lease?.key === key) clear(); status(e.message); }
    finally { starting = false; update(); }
  }
  function empty() {
    $("capture-notice").textContent = "이 실행의 원문 없음 · 다음 관측에서 정밀 진단을 켜고 명시적으로 새 실행을 시작하세요.";
  }
  function section(parent, title, content) {
    const details = el("details");
    details.open = true;
    details.append(el("summary", title), content);
    parent.append(details);
  }
  function renderDiagnostics() {
    const {node, command, run, structure} = shownDiagnostics;
    const owner = snapshot?.slots.find(slot => slot.id === $("capture-command").dataset.slot);
    const source = owner?.sources.find(s => s.command === command && s.run_id === run);
    const safe = source?.diagnostics;
    const matched = safe?.command_key === command && safe.structure?.trace?.run_id === run;
    const selectedStructure = matched ? safe.structure : structure;
    node.replaceChildren(...cliStructureLines(selectedStructure).map(text => el("p", text)));
  }
  function renderRawConsole(result) {
    const consoleBox = el("div");
    consoleBox.className = "capture-raw-console";

    const bar = el("div");
    bar.className = "capture-raw-console__bar";
    const barTitle = el("span");
    barTitle.className = "capture-raw-console__bar-title";
    const glyph = el("span", ">_");
    glyph.className = "capture-raw-console__glyph";
    glyph.setAttribute("aria-hidden", "true");
    const title = el("span", "CLI OUTPUT");
    title.className = "capture-raw-console__title";
    barTitle.append(glyph, title);
    const badge = el("span", "읽기 전용");
    badge.className = "capture-raw-console__badge";
    bar.append(barTitle, badge);

    const commandRow = el("div");
    commandRow.className = "capture-raw-console__command";
    const label = el("span", "명령");
    label.className = "capture-raw-console__label";
    const value = el("span", result.command);
    value.className = "capture-raw-console__value";
    commandRow.append(label, value);

    const pre = el("pre", result.raw);
    pre.className = "capture-raw-console__text";
    pre.tabIndex = 0;
    pre.setAttribute("aria-label", "SSH 수신 원문 출력");

    const footer = el("div", "로컬 캡처 · 읽기 전용");
    footer.className = "capture-raw-console__footer";

    consoleBox.append(bar, commandRow, pre, footer);
    return consoleBox;
  }
  function showData(result) {
    const message = $("capture-notice"), panel = $("capture-data");
    message.dataset.incomplete = String(result.incomplete);
    message.textContent = [result.incomplete ? "부분 수집 · 완결성 미확인" : "종료 프롬프트 확인",
      transport[result.transport] || "수신 확인 불가", "페이지 전환 " + result.page_transitions + "회",
      result.prompt_seen ? "종료 프롬프트 확인됨" : "종료 프롬프트 미확인",
      result.truncated ? "캡처 한도 초과" : "", "실행 ID " + result.run_id, result.command].filter(Boolean).join(" · ");
    section(panel, "① SSH 수신 원문", renderRawConsole(result));
    section(panel, "② 정규화 후 텍스트", el("pre", result.normalized));
    const wrap = el("div"); wrap.className = "table-wrap";
    if (result.table.blocks.some(block => block.kind === "preview")) {
      wrap.append(el("p", "열을 구분할 수 있는 행을 표시합니다. 이 미리보기는 관측값으로 저장하지 않습니다."));
    }
    for (const block of result.table.blocks) {
      const table = el("table");
      table.append(el("caption", kinds.get(block.kind) || "표"));
      const header = el("tr");
      for (const name of block.columns) header.append(el("th",name));
      table.append(header);
      for (const cells of block.rows) {
        const row = el("tr");
        for (const cell of cells) row.append(el("td",cell));
        table.append(row);
      }
      wrap.append(table);
    }
    if (!result.table.blocks.length) wrap.append(el("p","확인된 표 블록 없음"));
    const node = el("div");
    wrap.append(node);
    shownDiagnostics = {node, command:result.command, run:result.run_id, structure:result.diagnostics?.structure};
    renderDiagnostics();
    section(panel, "③ 파싱된 표", wrap);
  }
  async function load() {
    const order = ++requestOrder;
    shownDiagnostics = null;
    const menu = $("capture-command"), option = menu.selectedOptions[0];
    $("capture-data").replaceChildren();
    $("capture-copy-status").textContent = $("capture-notice").textContent = "";
    $("capture-notice").dataset.incomplete = "false";
    $("capture-pattern").value = "U";
    checklist = {command:commands.get(menu.value) || "모름", prompt:"모름", pages:"모름", limits:"모름",
      reason:"모름", blocks:"모름"};
    if (!lease || lease.id !== menu.dataset.slot || lease.run !== option?.dataset.run || Date.now() >= lease.expires) {
      empty(); return;
    }
    try {
      const {capture} = await request({action:"view", id:lease.id, command:menu.value, run_id:lease.run, view:lease.key});
      if (order !== requestOrder || !dialog.open) return;
      if (!capture || !capture.expires_in_ms) { empty(); return; }
      clearTimeout(timer);
      lease.expires = Math.min(lease.expires, Date.now() + capture.expires_in_ms);
      timer = setTimeout(clear, Math.max(0, lease.expires - Date.now()));
      checklist.prompt = capture.prompt_seen ? "확인" : "미확인";
      checklist.pages = capture.page_transitions > 0 ? "전환 있음" : "없음";
      checklist.limits = capture.truncated || ["timeout","byte_limit","capture_limit","pager_incomplete"].includes(capture.transport) ? "있음" : "없음";
      const code = capture.diagnostics?.reason_code ?? capture.diagnostics?.structure?.reason_code;
      if (typeof code === "string" && (Object.hasOwn(parseReasonLabels, code) || Object.hasOwn(structureReasons, code))) {
        checklist.reason = code;
      } else if (code == null && capture.status === "parsed") {
        checklist.reason = "없음";
      }
      checklist.blocks = capture.table.blocks.map(block =>
        (kinds.get(block.kind) || "표") + (block.rows.length ? " 행 있음" : " 행 없음")).join(", ") || "표 없음";
      showData(capture);
    } catch (e) { if (order === requestOrder) $("capture-notice").textContent = e.message; }
  }
  function open(slot, source) {
    const menu = $("capture-command");
    menu.dataset.slot = slot.id;
    menu.replaceChildren();
    for (const item of slot.sources.filter(s => s.command === source.command ||
      (source.run_id && s.run_id === source.run_id && commands.has(s.command)))) {
      const option = new Option(item.label + " · " + item.command, item.command);
      option.dataset.run = item.run_id || "";
      menu.add(option);
    }
    menu.value = source.command;
    dialog.showModal();
    load();
  }
  async function copyChecklist() {
    if (!checklist) return;
    const pattern = $("capture-pattern").value;
    if (!Object.hasOwn(phases, pattern)) return;
    const version = /^\d+\.\d+\.\d+$/.test(snapshot?.collector_version) ? snapshot.collector_version : "모름";
    const text = ["수집기 버전 " + version, "명령 키 " + checklist.command, "종료 프롬프트 " + checklist.prompt,
      "페이지 " + checklist.pages, "제한·타임아웃 " + checklist.limits, "첫 불일치 " + phases[pattern], "패턴 " + pattern,
      "파싱 코드 " + checklist.reason, "③ 표시 행 " + checklist.blocks].join(" / ");
    try { await navigator.clipboard.writeText(text); $("capture-copy-status").textContent = "체크표를 복사했습니다."; }
    catch (_) { $("capture-copy-status").textContent = "체크표 복사 권한을 확인하세요."; }
  }
  window.localCapture = {open, clear:reset, update, checkLease};
  $("capture-start").addEventListener("click", start);
  $("capture-enable").addEventListener("change", targets);
  $("capture-detail").addEventListener("change", targets);
  $("capture-target").addEventListener("change", update);
  $("capture-close").addEventListener("click", closeViewer);
  $("capture-command").addEventListener("change", load);
  $("capture-copy").addEventListener("click", copyChecklist);
  dialog.addEventListener("cancel", e => {e.preventDefault(); closeViewer();});
  for (const name of ["copy", "cut", "dragstart", "contextmenu"]) $("capture-data").addEventListener(name,e=>e.preventDefault());
  window.addEventListener("pagehide", reset);
  document.addEventListener("visibilitychange", () => {if (lease?.expires && Date.now() >= lease.expires) reset();});
})();
