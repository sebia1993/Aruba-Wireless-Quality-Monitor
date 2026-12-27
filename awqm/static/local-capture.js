"use strict";
(() => {
  const commands = new Map([
    ["show cpuload", "cpu"], ["show ap radio-summary", "radio"], ["show ap database long", "inventory"],
    ["show ap active details", "active"], ["show ap bss-table", "bss"], ["show ap association", "association"],
    ["show ap debug client-table", "client"], ["show ap arm neighbors", "neighbors"],
    ["show lc-cluster group-membership", "cluster-membership"],
    ["show lc-cluster load distribution ap", "cluster-ap-load"],
    ["show lc-cluster load distribution client", "cluster-client-load"]
  ]);
  const detailCommands = new Set(["show ap debug client-table", "show ap arm neighbors"]);
  const transport = {complete:"수신 완료", timeout:"타임아웃", disconnected:"연결 종료", cancelled:"수집 취소",
    byte_limit:"수신 한도", capture_limit:"캡처 한도", pager_incomplete:"페이지 수신 미완료",
    terminal_uncertain:"터미널 복원 미확인", unavailable:"수신 확인 불가"};
  const parseStatuses = {parsed:"파싱 성공", partial:"부분 조회", parse_error:"파싱 실패",
    transport_error:"수신 실패", permission_denied:"권한 부족", unsupported:"명령 미지원",
    budget_deferred:"시간 한도 보류"};
  const modeLabels = {routine:"일반 점검", once:"1회 실행"};
  const dialog = $("capture-view");
  // The editor and parsed-table renderer come from a separate, deferred script.
  const editorReady = typeof captureEditor !== "undefined" && typeof renderParsedTables === "function";
  let viewer = null, grantTimer = null;
  let requestOrder = 0, evidenceIdentity = null;
  let shownSnapshot = null, openerIdentity = null, outsidePointer = null;

  function sources(slot) {
    return [...(slot?.sources || []), ...(slot?.cluster_sources || [])];
  }
  function randomKey() {
    return Array.from(crypto.getRandomValues(new Uint8Array(32)), b => b.toString(16).padStart(2, "0")).join("");
  }
  function formatKst(epochSec) {
    if (epochSec == null) return null;
    try {
      return new Date(epochSec * 1000).toLocaleString("ko-KR", {timeZone: "Asia/Seoul"}) + " KST";
    } catch (_) {
      return new Date(epochSec * 1000).toLocaleString("ko-KR");
    }
  }
  async function request(body, keepalive = false, signal) {
    let response;
    try {
      response = await fetch("/api/desktop/local-capture", {method:"POST", cache:"no-store", keepalive, signal,
        headers:{"Content-Type":"application/json","X-AWQM-Settings":token}, body:JSON.stringify(body)});
      if (response.ok) return await response.json();
    } catch (_) {
      throw Object.assign(new Error("저장된 수집 결과를 읽지 못했습니다."), {retryable:true});
    }
    const data = await response.json().catch(() => ({}));
    throw Object.assign(new Error(data.error || "로컬 진단 요청을 처리할 수 없습니다."), {
      status:response.status, retryable:response.status >= 500
    });
  }
  function releaseGrantKey(key) {
    if (!key) return;
    request({action:"close", view:key}, true).catch(() => {});
  }
  function releaseViewerGrant() {
    clearTimeout(grantTimer);
    grantTimer = null;
    if (viewer?.grantKey) {
      const key = viewer.grantKey;
      viewer.grantKey = null;
      viewer.grantExpires = 0;
      releaseGrantKey(key);
    }
  }
  function hideUpdateBanner() {
    $("capture-update").hidden = true;
    $("capture-update-text").textContent = "";
  }
  function clearDialog() {
    if (editorReady) captureEditor.reset();
    ++requestOrder;
    releaseViewerGrant();
    shownSnapshot = viewer = openerIdentity = outsidePointer = evidenceIdentity = null;
    $("capture-retry").hidden = true;
    $("capture-data").setAttribute("aria-busy", "false");
    $("capture-data").replaceChildren();
    $("capture-command").replaceChildren();
    $("capture-meta").textContent = "";
    $("capture-notice").textContent = "";
    $("capture-notice").dataset.incomplete = "false";
    hideUpdateBanner();
    if (dialog.open) dialog.close();
  }
  function closeViewer() {
    const trigger = openerIdentity;
    clearDialog();
    // Routine refresh replaces the table rows, including the button that opened this dialog.
    if (!trigger) return;
    const row = Array.from($("source-results").rows).find(item =>
      item.dataset.slot === trigger.slotId && item.dataset.command === trigger.command);
    const buttons = Array.from(document.querySelectorAll("[data-focus-key]"));
    const target = [trigger.element, buttons.find(item=>trigger.focusKey && item.dataset.focusKey===trigger.focusKey),
      row?.querySelector(".raw-open"), buttons.find(item=>item.dataset.focusKey==="wlc-commands-"+trigger.slotId),
      $("command-browser")].find(item=>item && item!==document.body && !item.disabled && item.getClientRects().length);
    target?.focus({preventScroll:true});
  }
  function outsideDialog(event) {
    const box = dialog.getBoundingClientRect();
    return event.clientX < box.left || event.clientX >= box.right ||
      event.clientY < box.top || event.clientY >= box.bottom;
  }
  function movedOutsideTolerance(event) {
    return Math.hypot(event.clientX - outsidePointer.x, event.clientY - outsidePointer.y) > 8;
  }
  dialog.addEventListener("pointerdown", event => {
    outsidePointer = event.isPrimary && event.button === 0 && outsideDialog(event)
      ? {id:event.pointerId, x:event.clientX, y:event.clientY, ended:false} : null;
  });
  dialog.addEventListener("pointermove", event => {
    if (outsidePointer?.id === event.pointerId && movedOutsideTolerance(event)) outsidePointer = null;
  });
  dialog.addEventListener("pointercancel", () => { outsidePointer = null; });
  dialog.addEventListener("pointerup", event => {
    if (outsidePointer?.id === event.pointerId && event.button === 0 &&
        outsideDialog(event) && !movedOutsideTolerance(event)) {
      outsidePointer.ended = true;
    } else {
      outsidePointer = null;
    }
  });
  dialog.addEventListener("click", event => {
    const dismiss = outsidePointer?.ended && outsidePointer.id === event.pointerId &&
      outsideDialog(event) && !event.defaultPrevented;
    outsidePointer = null;
    if (dismiss) closeViewer();
  });
  function expireRecentGrant(grantKey) {
    if (!grantKey || viewer?.grantKey !== grantKey) return;
    releaseViewerGrant();
    ++requestOrder;
    viewer.loading = false;
    viewer.retryable = false;
    $("capture-retry").hidden = true;
    $("capture-data").setAttribute("aria-busy", "false");
    shownSnapshot = null;
    captureEditor.clearHighlights();
    $("capture-data").replaceChildren();
    $("capture-notice").dataset.incomplete = "false";
    $("capture-notice").textContent = "열람 권한이 만료되었습니다. 최근 원문 열기를 누르거나 다시 열어 확인하세요.";
    if (evidenceIdentity) {
      $("capture-notice").textContent = "이 시점의 원문 열람이 만료되었습니다. 장애 근거에서 다시 여세요.";
      return;
    }
    const ownerSlot = snapshot?.slots.find(s => s.id === viewer.slotId);
    const ownerSource = sources(ownerSlot).find(s => s.command === viewer.command);
    if (ownerSource?.capture?.snapshot_id) {
      $("capture-update-text").textContent = "저장된 최근 원문을 추가 SSH 없이 다시 열 수 있습니다.";
      $("capture-update").hidden = false;
    }
  }
  function renderPageContext() {
    if (!shownSnapshot?.contextNode) return;
    if(evidenceIdentity){shownSnapshot.contextNode.hidden=true;return;}
    const {slotId, command, runId, contextNode} = shownSnapshot;
    const owner = snapshot?.slots.find(slot => slot.id === slotId);
    const current = sources(owner).find(s => s.command === command);
    const source = current?.run_id === runId ? current : null;
    if (shownSnapshot.bssMismatchNote) {
      const previous = shownSnapshot.previous || !source || source.status !== "parsed" || source.stale ||
        owner.stale || !owner.running || current.capture?.relation === "previous_attempt";
      shownSnapshot.bssMismatchNote.textContent = previous
        ? "이전 수집 결과의 연결 수 합계입니다. 당시 행별 관측값을 그대로 표시합니다."
        : "BSS 목록은 정상 조회되었습니다. 연결 수 합계가 달라 확인이 필요하며, 행별 관측값은 그대로 표시합니다.";
    }
    const safe = source?.diagnostics;
    const matched = !!(safe?.command_key === command && safe.structure?.trace?.run_id === runId);
    if (!matched) {
      contextNode.hidden = true;
      contextNode.textContent = "";
      return;
    }
    const t = safe.structure.trace;
    const count = v => v ?? "미확인";
    contextNode.hidden = false;
    contextNode.textContent = "현재 화면 표시 문맥 · 전체 표시 대상 " + count(t.projected_rows) +
      " · 현재 페이지 행 " + count(t.displayed_rows);
  }
  function updateCommandMenuLabels(ownerSlot) {
    const menu = $("capture-command");
    if (!ownerSlot || menu.dataset.slot !== ownerSlot.id) return;
    for (const option of menu.options) {
      const item = sources(ownerSlot).find(s => s.command === option.value);
      if (!item || (viewer?.command === option.value && viewer.snapshotId !== item.capture?.snapshot_id)) continue;
      option.dataset.run = item.run_id || "";
      option.dataset.snapshot = item.capture?.snapshot_id || "";
      const capAt = item.capture?.captured_at ? formatKst(item.capture.captured_at) : null;
      option.textContent = item.label + " · " + item.command + (capAt ? " (" + capAt + ")" : "");
    }
  }
  function latestSource(owner) {
    const slot=snapshot?.slots.find(s=>s.id===owner);
    if(!slot || snapshot.handoff_pending || slot.hostname_status==="key_changed")return null;
    return sources(slot).filter(s=>s.capture?.availability==="available" && s.capture?.snapshot_id &&
      s.capture?.run_id && Number.isSafeInteger(s.capture?.captured_at))
      .sort((a,b)=>b.capture.captured_at-a.capture.captured_at)[0] || null;
  }
  function refreshShortcut() {
    const button=$("wlc-latest-capture");
    if(!button)return;
    const source=latestSource(button.dataset.owner);
    button.disabled=!source;
    $("wlc-capture-state").textContent=source
      ? source.label+" · "+formatKst(source.capture.captured_at)
      : "열람 가능한 최근 원문 없음";
  }
  function openLatestFor(owner) {
    const source=latestSource(owner);
    if(source)openRecentCapture({...source.capture,owner,command:source.command,label:source.label});
    else refreshShortcut();
  }
  function update() {
    refreshShortcut();
    const currentUser = snapshot?.account?.username || "";
    if (viewer && dialog.open) {
      const ownerSlot = snapshot?.slots.find(s => s.id === viewer.slotId);
      const ownerSource = sources(ownerSlot).find(s => s.command === viewer.command);
      const cap = ownerSource?.capture;
      const revoked = viewer.mode === "recent" && (
        cap?.availability === "revoked" ||
        (cap?.snapshot_id === null && cap?.availability === "not_collected")
      );
      if (snapshot?.handoff_pending || !ownerSlot || ownerSlot.profile.host !== viewer.host ||
          ownerSlot.hostname_status === "key_changed" || currentUser !== viewer.username || revoked) {
        clearDialog();
      } else {
        if(evidenceIdentity){hideUpdateBanner();return;}
        updateCommandMenuLabels(ownerSlot);
        renderPageContext();
        const latestId = ownerSource?.capture?.snapshot_id || null;
        if (viewer.mode === "recent" && latestId && latestId !== viewer.snapshotId) {
          $("capture-update-text").textContent = "새 수집 결과 있음 · 현재 창은 이전 스냅샷을 유지 중입니다.";
          $("capture-update").hidden = false;
        } else if (viewer.mode === "empty" && latestId) {
          $("capture-update-text").textContent = "새 수집 결과가 도착했습니다.";
          $("capture-update").hidden = false;
        } else if (viewer.grantKey) {
          hideUpdateBanner();
        }
      }
    }
  }
  async function checkLease() {
    if (!viewer?.grantKey || !viewer.grantExpires || !viewer.runId || !viewer.snapshotId) return;
    const owner = viewer, grantKey = owner.grantKey;
    try {
      const body = {action:"check", id:owner.slotId, run_id:owner.runId,
        snapshot_id:owner.snapshotId, view:grantKey};
      const result = await window.AwqmUnified.guardRead("lease:" + JSON.stringify(body), signal => request(body, false, signal));
      if (result.active !== true && viewer === owner && owner.grantKey === grantKey) clearDialog();
    } catch (_) {
      if (viewer === owner && owner.grantKey === grantKey) clearDialog();
    }
  }
  function emptyNotice(slot, source) {
    const cap = source?.capture;
    const availability = cap?.availability || "not_collected";
    if (availability === "unattributable") {
      return "해당 명령의 응답인지 확인할 수 없어 이 시도의 원문은 제공되지 않습니다.";
    }
    if (availability === "evicted") {
      return "보관 한도로 원문이 제거되었습니다.";
    }
    if (availability === "capacity_limited") {
      return "보관 용량 한도로 이번 시도의 원문을 저장하지 못했습니다.";
    }
    if (availability === "revoked") {
      return "장비·계정 설정 변경 또는 세션 종료로 원문이 폐기되었습니다.";
    }
    if (availability === "collecting") {
      return "현재 이 명령을 수집 중입니다. 수집 완료 후 원문을 열 수 있습니다.";
    }
    if (detailCommands.has(source?.command) || !commands.has(source?.command)) {
      return "이 명령은 일반 점검의 원문 수집 대상이 아닙니다.";
    }
    if (source?.status === "permission_denied") return "조회 권한이 없어 보관된 원문이 없습니다.";
    if (source?.status === "unsupported") return "이 장비가 지원하지 않는 명령입니다.";
    if (source?.status === "cpu_protection") return "CPU 보호로 이번 주기의 명령 실행을 보류했습니다.";
    if (source?.status === "budget_deferred") return "수집 시간 한도로 이번 주기의 명령 실행을 보류했습니다.";
    if (slot.running && !slot.retry_at && source?.next_due_at) {
      return "아직 수집된 원문이 없습니다. 일반 점검의 다음 수집을 기다려 주세요.";
    }
    if (slot.status === "중지됨") return "점검이 중지되었습니다. 아직 수집된 원문이 없습니다.";
    if (!slot.running) return "현재 점검이 실행 중이지 않습니다. 아직 수집된 원문이 없습니다.";
    return "아직 수집된 원문이 없습니다. 이 명령의 다음 수집 시각은 정해지지 않았습니다.";
  }
  function section(parent, title, content) {
    const details = el("details");
    details.open = true;
    details.append(el("summary", title), content);
    parent.append(details);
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
    pre.className = "capture-raw-console__text cli-raw-output";
    pre.tabIndex = 0;
    pre.setAttribute("aria-label", "SSH 수신 원문 출력");

    const footer = el("div", "로컬 캡처 · 읽기 전용");
    footer.className = "capture-raw-console__footer";

    consoleBox.append(bar, commandRow, pre, footer);
    return consoleBox;
  }
  function renderBssTotals(parent, result) {
    if (result.command !== "show ap bss-table") return null;
    const check = el("section");
    check.id = "capture-bss-totals";
    check.append(el("h4", "연결 수 합계 확인"));
    parent.append(check);
    const rows = result.diagnostics?.received_row_count, declared = result.diagnostics?.declared_row_count;
    if (Number.isInteger(rows) && Number.isInteger(declared)) {
      check.append(el("p", "BSS 행 수 " + rows + " / Num APs " + declared +
        (rows === declared ? " · 일치" : " · 차이 있음")));
    }
    const totals = result.bss_client_totals;
    if (!totals) {
      check.append(el("p", "비교값 미보관"));
      return null;
    }
    const {consistency, row_sum, reported_total, difference} = totals;
    const comparable = consistency === "matched" || consistency === "mismatched";
    const signed = difference == null ? "비교 불가" : difference === "0" ? "0" :
      difference.startsWith("-") ? "−" + difference.slice(1) : "+" + difference;
    const values = el("dl");
    for (const [label, value] of [
      ["BSS 행별 연결 수 합계", row_sum ?? "미측정"],
      ["장비 보고 합계 (Num Associations)", reported_total ?? (consistency === "not_present" ? "미제공" : "미확인")],
      ["차이 (행별 합계 − 장비 보고)", signed]
    ]) values.append(el("dt", label), el("dd", value));
    check.append(values);
    if (comparable && result.table?.truncated) check.append(el("p", "전체 응답 기준 · 현재 표는 일부만 표시"));
    else if (comparable && result.truncated) check.append(el("p", "전체 응답 기준 · 원문은 보관 범위만 표시"));
    const description = {
      matched: "행별 연결 수 합계와 장비 보고 합계가 일치합니다.",
      mismatched: "이 수집 결과의 행별 연결 수 합계와 장비 보고 합계에 차이가 있습니다.",
      not_comparable: "미측정 또는 불완전한 행이 있어 합계 비교 불가",
      not_present: "장비가 부가 합계를 제공하지 않음"
    };
    const note = el("p", description[consistency]);
    check.append(note);
    return result.status === "parsed" && consistency === "mismatched" ? note : null;
  }
  function showData(result, ownerSlot, ownerSource, metaContext) {
    const message = $("capture-notice"), panel = $("capture-data"), metaLine = $("capture-meta");
    const capturedText = formatKst(result.captured_at ?? metaContext?.capturedAt);
    const modeName = modeLabels[result.mode || metaContext?.captureMode] || "일반 점검";
    const isStopped = ownerSlot && (!ownerSlot.running || ownerSlot.status === "중지됨");
    const isPrev = metaContext?.relation === "previous_attempt";

    metaLine.textContent = [
      ownerSlot ? deviceName(ownerSlot) : viewer?.slotId,
      result.command,
      modeName,
      capturedText ? "수집 시각 " + capturedText : "",
      "실행 ID " + result.run_id,
      isPrev ? "이전 시도 원문" : metaContext?.relation === "different_attempt" ? "표에 표시된 상태와 다른 회차 원문" : ""
    ].filter(Boolean).join(" · ");

    let lead = "";
    if (evidenceIdentity) {
      lead = "선택한 장애 근거의 수집 원문" + (capturedText ? " · 수집 시각 " + capturedText : "");
    } else if (metaContext?.availability === "unattributable" && isPrev) {
      lead = "해당 명령의 응답인지 확인할 수 없어 이 시도의 원문은 제공되지 않습니다. 아래 원문은 이전 실행입니다.";
    } else if (metaContext?.availability === "capacity_limited" && isPrev) {
      lead = "보관 용량 한도로 이번 시도의 원문을 저장하지 못했습니다. 아래 원문은 이전 실행입니다.";
    } else if (ownerSource?.status === "cpu_protection" || ownerSource?.status === "budget_deferred") {
      lead = "이번 주기 미실행 · 아래 원문은 이전 실행";
    } else if (result.status === "parse_error" && ownerSource?.last_success_at) {
      lead = "최근 시도는 파싱 실패 · 관측 표는 마지막 정상값을 표시 중";
    } else if (isStopped) {
      lead = "정기 수집 중지 · 마지막 수집 원문" + (capturedText ? " · 수집 시각 " + capturedText : "");
    } else if (result.mode === "once") {
      lead = "1회 실행에서 수집한 원문" + (capturedText ? " · 수집 시각 " + capturedText : "");
    } else {
      lead = "일반 점검에서 수집한 원문" + (capturedText ? " · 수집 시각 " + capturedText : "");
    }

    const receivedToPrompt = result.prompt_seen && ["complete", "capture_limit"].includes(result.transport);
    message.dataset.incomplete = String(result.incomplete);
    // The selected execution is held while changing display stages.
    message.textContent = [
      lead,
      "현재 시점 원문 고정",
      receivedToPrompt ? "" : "부분 수집 · 완결성 미확인",
      transport[result.transport] || "수신 확인 불가",
      "페이지 전환 " + result.page_transitions + "회",
      result.prompt_seen ? "종료 프롬프트 확인됨" : "종료 프롬프트 미확인",
      parseStatuses[result.status] ? "파싱 상태 " + parseStatuses[result.status] : "",
      result.transport === "capture_limit" ? "①·②는 수신 응답의 앞부분만 표시합니다. 파싱에는 전체 수신 응답을 사용합니다." :
        result.truncated && !result.table?.truncated ? "원문 보관 한도 도달 · 표시된 범위까지만 확인할 수 있습니다." : "",
      "실행 ID " + result.run_id,
      result.command
    ].filter(Boolean).join(" · ");

    section(panel, "① SSH 수신 원문", renderRawConsole(result));
    section(panel, "② 정규화 후 텍스트", captureEditor.renderNormalizedText(result));
    const wrap = renderParsedTables(result);
    const fixedDiag = el("div");
    fixedDiag.id = "capture-snapshot-diagnostics";
    const bssMismatchNote = renderBssTotals(fixedDiag, result);
    for (const line of deviceStructureLines(result.diagnostics?.structure)) fixedDiag.append(el("p", line));
    wrap.append(fixedDiag);
    const contextNode = el("p");
    contextNode.id = "capture-page-context";
    contextNode.hidden = true;
    wrap.append(contextNode);
    shownSnapshot = {slotId: ownerSlot?.id || viewer?.slotId, command: result.command,
      runId: result.run_id, structure: result.diagnostics?.structure, contextNode, bssMismatchNote, previous: isPrev};
    renderPageContext();
    section(panel, "③ 파싱된 표", wrap);
    // Keep all three original nodes and the pinned lease when switching stages.
    const panes=Array.from(panel.querySelectorAll(":scope > details"));
    const stages=el("div");
    stages.id="capture-stages";
    stages.className="actions";
    stages.setAttribute("role","group");
    stages.setAttribute("aria-label","CLI 표시 단계");
    for(const [i,title] of ["① SSH 수신 원문","② 정규화 후 텍스트","③ 파싱된 표","전체 보기"].entries()){
      const button=el("button",title);
      button.type="button";
      button.setAttribute("aria-pressed",String(i===3));
      button.onclick=()=>{
        for(const control of stages.children)control.setAttribute("aria-pressed",String(control===button));
        panes.forEach((pane,index)=>{
          pane.hidden=i!==3&&i!==index;
          if(!pane.hidden)pane.open=true;
        });
      };
      stages.append(button);
    }
    panel.prepend(stages);
  }
  async function load(explicitSnapshotId = null, retryContext = null, pinned = null) {
    if (!editorReady) return;
    captureEditor.clearHighlights();
    const order = ++requestOrder;
    releaseViewerGrant();
    viewer = shownSnapshot = null;
    $("capture-data").setAttribute("aria-busy", "false");
    $("capture-retry").hidden = true;
    hideUpdateBanner();
    const menu = $("capture-command");
    const slotId = menu.dataset.slot;
    const command = menu.value;
    const ownerSlot = snapshot?.slots.find(s => s.id === slotId) || (
      evidenceIdentity && evidenceIdentity.owner === slotId
        ? {id: slotId, profile: {host: menu.dataset.host || ""}, sources: []}
        : null
    );
    const ownerSource = sources(ownerSlot).find(s => s.command === command) || null;
    $("capture-data").replaceChildren();
    $("capture-meta").textContent = ownerSlot ? deviceName(ownerSlot) + " · " + command : command;
    $("capture-notice").textContent = "";
    $("capture-notice").dataset.incomplete = "false";
    if (!ownerSlot || !command) {
      $("capture-notice").textContent = "선택 장비 정보를 확인할 수 없습니다.";
      return;
    }

    const currentUser = snapshot?.account?.username || "";
    const cap = ownerSource?.capture || null;
    const targetSnapshotId = evidenceIdentity?.snapshot_id || explicitSnapshotId || cap?.snapshot_id || null;
    const expected = evidenceIdentity || pinned || (cap?.snapshot_id === targetSnapshotId ? cap : null);
    if (!targetSnapshotId) {
      viewer = {mode:"empty", slotId:ownerSlot.id, host:ownerSlot.profile.host, username:currentUser,
        command, snapshotId:null, runId:ownerSource?.run_id || null, grantKey:null, grantExpires:0,
        availability:cap?.availability || "not_collected", relation:cap?.relation || "same_attempt"};
      $("capture-notice").textContent = emptyNotice(ownerSlot, ownerSource);
      return;
    }

    const grantKey = randomKey();
    const selectedCap = pinned || cap;
    const metaContext = retryContext || {
      availability: selectedCap?.availability || "available",
      relation: selectedCap?.relation || "same_attempt",
      captureMode: selectedCap?.mode || "routine",
      capturedAt: selectedCap?.captured_at ?? null
    };
    const owner = {mode:"recent", slotId:ownerSlot.id, host:ownerSlot.profile.host, username:currentUser,
      command, snapshotId:targetSnapshotId, runId:expected?.run_id || null, grantKey, grantExpires:0,
      ...metaContext, loading:true, retryable:false};
    viewer = owner;
    const current = () => order === requestOrder && dialog.open && viewer === owner;
    $("capture-notice").textContent = "저장된 수집 결과를 여는 중…";
    $("capture-data").setAttribute("aria-busy", "true");
    try {
      const opened = await request({action:"open", id:ownerSlot.id, snapshot_id:targetSnapshotId, view:grantKey});
      if (!current()) {
        if (opened?.granted) releaseGrantKey(grantKey);
        return;
      }
      if (!opened.granted) {
        viewer.grantKey = null;
        viewer.mode = "empty";
        viewer.snapshotId = null;
        if (opened.reason === "evicted") {
          $("capture-notice").textContent = "보관 한도로 원문이 제거되었습니다.";
        } else if (opened.reason === "revoked") {
          $("capture-notice").textContent = "장비·계정 설정 변경 또는 세션 종료로 원문이 폐기되었습니다.";
        } else {
          $("capture-notice").textContent = "선택한 시점의 원문이 교체되었거나 더 이상 보관되지 않습니다. 최신 상태를 다시 확인합니다.";
        }
        refresh();
        return;
      }
      if(opened.snapshot_id!==targetSnapshotId || opened.command!==command ||
          (expected && (opened.run_id!==expected.run_id || opened.captured_at!==expected.captured_at))){
        releaseViewerGrant();
        $("capture-notice").textContent="선택한 시점과 원문의 장비·명령·시각이 일치하지 않습니다.";
        return;
      }
      viewer.runId = opened.run_id;
      viewer.capturedAt = opened.captured_at;
      viewer.captureMode = opened.mode;
      viewer.grantExpires = Date.now() + opened.expires_in_ms;
      grantTimer = setTimeout(() => expireRecentGrant(grantKey), Math.max(0, opened.expires_in_ms));
      const {capture} = await request({action:"view", id:ownerSlot.id, command:opened.command,
        run_id:opened.run_id, snapshot_id:opened.snapshot_id, view:grantKey});
      if (!current()) return;
      if (!capture || !capture.expires_in_ms) {
        expireRecentGrant(grantKey);
        refresh();
        return;
      }
      clearTimeout(grantTimer);
      viewer.grantExpires = Math.min(viewer.grantExpires, Date.now() + capture.expires_in_ms);
      grantTimer = setTimeout(() => expireRecentGrant(grantKey), Math.max(0, viewer.grantExpires - Date.now()));
      if(capture.run_id!==opened.run_id || capture.command!==command || capture.captured_at!==opened.captured_at){
        releaseViewerGrant();
        $("capture-notice").textContent="원문의 실행 정보가 선택한 근거와 일치하지 않습니다.";
        return;
      }
      const sourceAtCapture=(evidenceIdentity || pinned) && ownerSource?.capture?.snapshot_id!==targetSnapshotId ? null : ownerSource;
      showData(capture, ownerSlot, sourceAtCapture, viewer);
      if(evidenceIdentity) $("capture-meta").prepend("선택한 장애 근거 시점 · ");
    } catch (e) {
      if (!current()) return;
      releaseViewerGrant();
      owner.retryable = e.retryable === true;
      shownSnapshot = null;
      captureEditor.clearHighlights();
      $("capture-data").replaceChildren();
      $("capture-retry").hidden = !owner.retryable;
      $("capture-notice").textContent = owner.retryable
        ? "저장된 수집 결과를 읽지 못했습니다. 같은 결과를 다시 불러올 수 있습니다."
        : e.status === 403 ? "열람 권한을 확인할 수 없습니다. 로컬 장비 설정 화면을 다시 여세요."
        : e.status ? e.message : "수집 결과를 표시할 수 없습니다.";
    } finally {
      if (current()) {
        owner.loading = false;
        $("capture-data").setAttribute("aria-busy", "false");
        update();
      }
    }
  }
  function open(slot, source, binding = null, pinned = null) {
    evidenceIdentity=binding;
    openerIdentity = {slotId:slot.id, command:source.command,element:document.activeElement, focusKey:document.activeElement?.dataset?.focusKey};
    const menu = $("capture-command");
    menu.dataset.slot = slot.id;
    menu.dataset.host = slot.profile.host;
    menu.replaceChildren();
    if (!editorReady) {
      // Keep the failure visible even inside full analysis. Never acquire a raw-data grant.
      menu.disabled = true;
      $("capture-notice").textContent = "원문 화면을 불러오지 못했습니다. 브라우저를 새로고침한 뒤 다시 시도하세요.";
      if (!dialog.open) dialog.showModal();
      return;
    }
    menu.disabled=Boolean(binding);
    const candidates = binding ? [source] : sources(slot)
      .filter(s => s.command === source.command || commands.has(s.command))
      .map(s => s.command === source.command ? source : s);
    if(!candidates.includes(source))candidates.push(source);
    for (const item of candidates) {
      const stamp=binding?.captured_at ?? item.capture?.captured_at;
      const capAt = stamp ? formatKst(stamp) : null;
      const option = new Option(item.label + " · " + item.command + (capAt ? " (" + capAt + ")" : ""), item.command);
      option.dataset.run = item.run_id || "";
      option.dataset.snapshot = item.capture?.snapshot_id || "";
      menu.add(option);
    }
    menu.value = source.command;
    if (!dialog.open) dialog.showModal();
    load(binding?.snapshot_id || pinned?.snapshot_id, null, pinned);
  }
  function openLatest() {
    if (!viewer || evidenceIdentity) return;
    const ownerSlot = snapshot?.slots.find(s => s.id === viewer.slotId);
    const ownerSource = sources(ownerSlot).find(s => s.command === viewer.command);
    const latestId = ownerSource?.capture?.snapshot_id || null;
    if (latestId) load(latestId);
  }
  function retryRead() {
    if (!viewer?.retryable || viewer.loading || !viewer.snapshotId) return;
    const {snapshotId, availability, relation, captureMode, capturedAt} = viewer;
    load(snapshotId, {availability, relation, captureMode, capturedAt});
  }
  function openEvidence(binding) {
    const slot = snapshot?.slots.find(item => item.id === binding.owner);
    const source = sources(slot).find(item => item.command === binding.command);
    if (!source || !binding.snapshot_id || !binding.run_id || !Number.isSafeInteger(binding.captured_at)) return false;
    open(slot, source, binding);
    return true;
  }
  function openRecentCapture(binding) {
    if (!binding || !binding.owner || !binding.command || !commands.has(binding.command)
        || !binding.snapshot_id || !binding.run_id || !Number.isSafeInteger(binding.captured_at)) return false;
    const slot = snapshot?.slots.find(item => item.id === binding.owner);
    if (!slot) return false;
    const source = {
      command: binding.command,
      label: binding.label || binding.command,
      run_id: binding.run_id,
      capture: binding,
    };
    // The table may predate the last device poll. Only an explicit switch may open a newer run.
    open(slot, source, null, binding);
    return true;
  }
  function openDiagnosticCapture(ownerId, command, source) {
    if (source?.command !== command || source.capture?.relation !== "same_attempt" ||
        source.capture.run_id !== (source.source_run_id || source.run_id)) return false;
    return openRecentCapture({...source.capture, owner:ownerId, command, label:source.label});
  }
  window.localCapture = {open, openEvidence, openRecentCapture, openDiagnosticCapture, openLatestFor,
    refreshShortcut, clear:clearDialog, update, checkLease};
  $("capture-retry").addEventListener("click", retryRead);
  $("capture-close").addEventListener("click", closeViewer);
  $("capture-command").addEventListener("change", () => load());
  $("capture-latest").addEventListener("click", openLatest);
  // A populated search input consumes Escape before the dialog's native cancel event.
  dialog.addEventListener("keydown", e => {
    if (e.key === "Escape" && !e.isComposing && e.keyCode !== 229 && e.target.matches(".normalized-tools input")) {
      e.preventDefault();
      closeViewer();
    }
  });
  dialog.addEventListener("cancel", e => {e.preventDefault(); closeViewer();});
  for (const name of ["copy", "cut", "dragstart", "contextmenu"]) $("capture-data").addEventListener(name, e => {
    if (!e.target.closest(".normalized-tools input")) e.preventDefault();
  });
  window.addEventListener("pagehide", clearDialog);
  document.addEventListener("visibilitychange", () => {
    if (viewer?.mode === "recent" && viewer.grantExpires && Date.now() >= viewer.grantExpires) {
      expireRecentGrant(viewer.grantKey);
    }
  });
})();
