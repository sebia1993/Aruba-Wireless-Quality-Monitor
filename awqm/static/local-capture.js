"use strict";
(() => {
  const commands = new Map([
    ["show cpuload", "cpu"], ["show ap radio-summary", "radio"], ["show ap database long", "inventory"],
    ["show ap active details", "active"], ["show ap bss-table", "bss"], ["show ap association", "association"],
    ["show ap debug client-table", "client"], ["show ap arm neighbors", "neighbors"]
  ]);
  const detailCommands = new Set(["show ap debug client-table", "show ap arm neighbors"]);
  const phases = {A:"SSH 수신·페이징·종료", B:"전처리·줄바꿈", C:"표 선택·블록 분리",
    D:"열 경계·필드 매핑·타입·단위", E:"저장·조회·화면 표시", U:"미확정"};
  const transport = {complete:"수신 완료", timeout:"타임아웃", disconnected:"연결 종료", cancelled:"수집 취소",
    byte_limit:"수신 한도", capture_limit:"캡처 한도", pager_incomplete:"페이지 수신 미완료",
    terminal_uncertain:"터미널 복원 미확인", unavailable:"수신 확인 불가"};
  const parseStatuses = {parsed:"파싱 성공", partial:"부분 조회", parse_error:"파싱 실패",
    transport_error:"수신 실패", permission_denied:"권한 부족", unsupported:"명령 미지원",
    budget_deferred:"시간 한도 보류"};
  const modeLabels = {routine:"일반 점검", once:"1회 실행", detail:"정밀 진단"};
  const kinds = new Map([
    ["selected","선택 표"], ["repeated","반복 머리글"], ["separate","별개 표"], ["rejected","미선택 표"],
    ["preview","진단용 미확정 표"]
  ]);
  const dialog = $("capture-view");
  let detailLease = null, detailTimer = null;
  let viewer = null, grantTimer = null;
  let requestOrder = 0, starting = false, targetOrder = 0;
  let checklist = null, shownSnapshot = null;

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
  async function request(body, keepalive = false) {
    const response = await fetch("/api/desktop/local-capture", {method:"POST", cache:"no-store", keepalive,
      headers:{"Content-Type":"application/json","X-AWQM-Settings":token}, body:JSON.stringify(body)});
    const data = await response.json();
    if (!response.ok) throw Error(data.error || "로컬 진단 요청을 처리할 수 없습니다.");
    return data;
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
      releaseGrantKey(key);
    }
  }
  function releaseDetailLease() {
    clearTimeout(detailTimer);
    detailTimer = null;
    const prev = detailLease;
    detailLease = null;
    if (prev?.key) releaseGrantKey(prev.key);
  }
  function hideUpdateBanner() {
    $("capture-update").hidden = true;
    $("capture-update-text").textContent = "";
  }
  function clearDialog() {
    ++requestOrder;
    releaseViewerGrant();
    checklist = shownSnapshot = viewer = null;
    $("capture-data").replaceChildren();
    $("capture-command").replaceChildren();
    $("capture-meta").textContent = "";
    $("capture-copy-status").textContent = $("capture-notice").textContent = "";
    $("capture-notice").dataset.incomplete = "false";
    hideUpdateBanner();
    if (dialog.open) dialog.close();
  }
  function clear() {
    clearDialog();
    releaseDetailLease();
  }
  function closeViewer() {
    const wasDetail = viewer?.mode === "detail";
    clearDialog();
    if (wasDetail) releaseDetailLease();
  }
  function reset() {
    clear();
    ++targetOrder;
    $("capture-enable").checked = false;
    $("capture-detail").value = "";
    $("capture-target").replaceChildren();
    update();
  }
  function expireRecentGrant(grantKey) {
    if (!viewer || viewer.grantKey !== grantKey) return;
    releaseViewerGrant();
    ++requestOrder;
    shownSnapshot = null;
    $("capture-data").replaceChildren();
    $("capture-notice").dataset.incomplete = "false";
    $("capture-notice").textContent = "열람 권한이 만료되었습니다. 최근 원문 열기를 누르거나 다시 열어 확인하세요.";
    const ownerSlot = snapshot?.slots.find(s => s.id === viewer.slotId);
    const ownerSource = ownerSlot?.sources.find(s => s.command === viewer.command);
    if (ownerSource?.capture?.snapshot_id) {
      $("capture-update-text").textContent = "저장된 최근 원문을 추가 SSH 없이 다시 열 수 있습니다.";
      $("capture-update").hidden = false;
    }
  }
  function renderPageContext() {
    if (!shownSnapshot?.contextNode) return;
    const {slotId, command, runId, contextNode} = shownSnapshot;
    const owner = snapshot?.slots.find(slot => slot.id === slotId);
    const current = owner?.sources.find(s => s.command === command);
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
      const item = ownerSlot.sources.find(s => s.command === option.value);
      if (!item) continue;
      option.dataset.run = item.run_id || "";
      option.dataset.snapshot = item.capture?.snapshot_id || "";
      const capAt = item.capture?.captured_at ? formatKst(item.capture.captured_at) : null;
      option.textContent = item.label + " · " + item.command + (capAt ? " (" + capAt + ")" : "");
    }
  }
  function update() {
    const currentUser = snapshot?.account?.username || "";
    if (detailLease) {
      const leaseSlot = snapshot?.slots.find(s => s.id === detailLease.id);
      if (snapshot?.handoff_pending || !leaseSlot || leaseSlot.profile.host !== detailLease.host ||
          leaseSlot.hostname_status === "key_changed" || currentUser !== detailLease.username) {
        const viewingDetail = viewer?.mode === "detail";
        releaseDetailLease();
        if (viewingDetail) clearDialog();
      }
    }
    if (viewer && dialog.open) {
      const ownerSlot = snapshot?.slots.find(s => s.id === viewer.slotId);
      const ownerSource = ownerSlot?.sources.find(s => s.command === viewer.command);
      const cap = ownerSource?.capture;
      const revoked = viewer.mode === "recent" && (
        cap?.availability === "revoked" ||
        (cap?.snapshot_id === null && cap?.availability === "not_collected")
      );
      if (snapshot?.handoff_pending || !ownerSlot || ownerSlot.profile.host !== viewer.host ||
          ownerSlot.hostname_status === "key_changed" || currentUser !== viewer.username || revoked) {
        clearDialog();
      } else {
        updateCommandMenuLabels(ownerSlot);
        renderPageContext();
        const latestId = ownerSource?.capture?.snapshot_id || null;
        if (viewer.mode === "recent" && latestId && latestId !== viewer.snapshotId) {
          $("capture-update-text").textContent = "새 수집 결과 있음 · 현재 창은 이전 스냅샷을 유지 중입니다.";
          $("capture-update").hidden = false;
        } else if (viewer.mode === "empty" && latestId) {
          $("capture-update-text").textContent = "새 수집 결과가 도착했습니다.";
          $("capture-update").hidden = false;
        } else if (viewer.grantKey || viewer.mode === "detail") {
          hideUpdateBanner();
        }
      }
    }
    const precise = $("capture-enable").checked;
    const detail = precise && !!$("capture-detail").value;
    $("capture-detail-label").hidden = !precise;
    $("capture-target-label").hidden = !detail;
    $("capture-start").disabled = starting || busy || !!snapshot?.handoff_pending || !!snapshot?.testing ||
      !active()?.can_start || !!(detail && !$("capture-target").value);
    $("capture-hint").textContent = active()?.running
      ? "점검 중에도 명령 결과의 수집 원문 보기에서 기본 명령 원문을 바로 열 수 있습니다. 1회 정밀 실행을 하려면 진행 중인 점검을 먼저 중지하세요."
      : "일반 점검에서 수집된 기본 명령 원문은 명령 결과의 수집 원문 보기에서 바로 확인할 수 있습니다. 정밀 진단은 AP 대상 추가 명령(Client/Neighbors) 1회 실행에 사용합니다.";
  }
  async function checkLease() {
    const checks = [];
    if (detailLease?.run) {
      const owner = detailLease;
      checks.push(
        request({action:"check", id:owner.id, run_id:owner.run, view:owner.key})
          .then(result => {
            if (result.active !== true && detailLease === owner) {
              const viewingDetail = viewer?.mode === "detail";
              releaseDetailLease();
              if (viewingDetail) clearDialog();
            }
          })
          .catch(() => {
            if (detailLease === owner) {
              const viewingDetail = viewer?.mode === "detail";
              releaseDetailLease();
              if (viewingDetail) clearDialog();
            }
          })
      );
    }
    if (viewer?.mode === "recent" && viewer.grantKey && viewer.snapshotId && viewer.runId) {
      const activeViewer = viewer;
      const grantKey = activeViewer.grantKey;
      checks.push(
        request({action:"check", id:activeViewer.slotId, run_id:activeViewer.runId,
                 snapshot_id:activeViewer.snapshotId, view:grantKey})
          .then(result => {
            if (result.active !== true && viewer === activeViewer && viewer.grantKey === grantKey) {
              clearDialog();
            }
          })
          .catch(() => {
            if (viewer === activeViewer && viewer.grantKey === grantKey) clearDialog();
          })
      );
    }
    if (checks.length) await Promise.all(checks);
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
    clearDialog();
    releaseDetailLease();
    const precise = $("capture-enable").checked;
    const detail = precise ? $("capture-detail").value || null : null;
    const key = precise ? randomKey() : null;
    const owner = selected;
    const currentSlot = active();
    if (key && currentSlot) {
      detailLease = {key, id:owner, host:currentSlot.profile.host,
        username:snapshot?.account?.username || "", run:null, expires:0};
    }
    starting = true; update();
    try {
      const result = await request({action:"start", id:owner, view:key, detail, target:detail ? $("capture-target").value : null});
      if (key && detailLease?.key !== key) {
        releaseGrantKey(key);
        return;
      }
      if (detailLease) {
        detailLease.run = result.run_id;
        detailLease.expires = Date.now() + result.expires_in_ms;
        detailTimer = setTimeout(() => {
          const viewingDetail = viewer?.mode === "detail";
          releaseDetailLease();
          if (viewingDetail) clearDialog();
        }, result.expires_in_ms);
      }
      $("capture-enable").checked = false;
      $("capture-detail").value = "";
      $("capture-target").replaceChildren();
      status("선택한 장비의 1회 관측을 요청했습니다.");
      await refresh();
    } catch (e) { if (detailLease?.key === key) releaseDetailLease(); status(e.message); }
    finally { starting = false; update(); }
  }
  function emptyNotice(command, cap) {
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
    if (detailCommands.has(command)) {
      return "이 실행의 원문 없음 · 정밀 진단을 켜고 관측된 AP를 선택해 1회 실행하세요.";
    }
    return "아직 수집된 원문이 없습니다. 일반 점검의 다음 수집을 기다려 주세요.";
  }
  function section(parent, title, content) {
    const details = el("details");
    details.open = true;
    details.append(el("summary", title), content);
    parent.append(details);
  }
  function populateChecklist(capture) {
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
      isPrev ? "이전 시도 원문" : ""
    ].filter(Boolean).join(" · ");

    let lead = "";
    if (metaContext?.availability === "unattributable" && isPrev) {
      lead = "해당 명령의 응답인지 확인할 수 없어 이 시도의 원문은 제공되지 않습니다. 아래 원문은 이전 실행입니다.";
    } else if (metaContext?.availability === "capacity_limited" && isPrev) {
      lead = "보관 용량 한도로 이번 시도의 원문을 저장하지 못했습니다. 아래 원문은 이전 실행입니다.";
    } else if (ownerSource?.status === "cpu_protection" || ownerSource?.status === "budget_deferred") {
      lead = "이번 주기 미실행 · 아래 원문은 이전 실행";
    } else if (result.status === "parse_error" && ownerSource?.last_success_at) {
      lead = "최근 시도는 파싱 실패 · 관측 표는 마지막 정상값을 표시 중";
    } else if (isStopped && result.mode !== "detail") {
      lead = "점검 중지 · 마지막 수집 원문" + (capturedText ? " · 수집 시각 " + capturedText : "");
    } else if (result.mode === "routine") {
      lead = "일반 점검에서 수집한 원문" + (capturedText ? " · 수집 시각 " + capturedText : "");
    } else if (result.mode === "once") {
      lead = "1회 실행에서 수집한 원문" + (capturedText ? " · 수집 시각 " + capturedText : "");
    } else {
      lead = "정밀 진단에서 수집한 원문";
    }

    message.dataset.incomplete = String(result.incomplete);
    message.textContent = [
      lead,
      result.incomplete ? "부분 수집 · 완결성 미확인" : "종료 프롬프트 확인",
      transport[result.transport] || "수신 확인 불가",
      "페이지 전환 " + result.page_transitions + "회",
      result.prompt_seen ? "종료 프롬프트 확인됨" : "종료 프롬프트 미확인",
      parseStatuses[result.status] ? "파싱 상태 " + parseStatuses[result.status] : "",
      result.truncated ? "원문 보관 한도 도달 · 표시된 범위까지만 확인할 수 있습니다." : "",
      "실행 ID " + result.run_id,
      result.command
    ].filter(Boolean).join(" · ");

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
      for (const name of block.columns) header.append(el("th", name));
      table.append(header);
      for (const cells of block.rows) {
        const row = el("tr");
        for (const cell of cells) row.append(el("td", cell));
        table.append(row);
      }
      wrap.append(table);
    }
    if (!result.table.blocks.length) wrap.append(el("p", "확인된 표 블록 없음"));
    const fixedDiag = el("div");
    fixedDiag.id = "capture-snapshot-diagnostics";
    const bssMismatchNote = renderBssTotals(fixedDiag, result);
    for (const line of cliStructureLines(result.diagnostics?.structure)) fixedDiag.append(el("p", line));
    wrap.append(fixedDiag);
    const contextNode = el("p");
    contextNode.id = "capture-page-context";
    contextNode.hidden = true;
    wrap.append(contextNode);
    shownSnapshot = {slotId: ownerSlot?.id || viewer?.slotId, command: result.command,
      runId: result.run_id, structure: result.diagnostics?.structure, contextNode, bssMismatchNote, previous: isPrev};
    renderPageContext();
    section(panel, "③ 파싱된 표", wrap);
  }
  async function load(explicitSnapshotId = null) {
    const order = ++requestOrder;
    releaseViewerGrant();
    shownSnapshot = null;
    hideUpdateBanner();
    const menu = $("capture-command");
    const slotId = menu.dataset.slot;
    const command = menu.value;
    const ownerSlot = snapshot?.slots.find(s => s.id === slotId);
    const ownerSource = ownerSlot?.sources.find(s => s.command === command);
    $("capture-data").replaceChildren();
    $("capture-meta").textContent = ownerSlot ? deviceName(ownerSlot) + " · " + command : command;
    $("capture-copy-status").textContent = $("capture-notice").textContent = "";
    $("capture-notice").dataset.incomplete = "false";
    $("capture-pattern").value = "U";
    checklist = {command:commands.get(command) || "모름", prompt:"모름", pages:"모름", limits:"모름",
      reason:"모름", blocks:"모름"};
    if (!ownerSlot || !command) {
      $("capture-notice").textContent = "선택 장비 정보를 확인할 수 없습니다.";
      return;
    }

    const currentUser = snapshot?.account?.username || "";
    const detailMatches = explicitSnapshotId === null && detailLease &&
      detailLease.id === ownerSlot.id && detailLease.run &&
      detailLease.run === ownerSource?.run_id && Date.now() < detailLease.expires;
    if (detailMatches) {
      const lease = detailLease;
      viewer = {mode:"detail", slotId:ownerSlot.id, host:ownerSlot.profile.host, username:currentUser,
        command, snapshotId:null, runId:lease.run, grantKey:null, grantExpires:lease.expires,
        availability:"available", relation:"same_attempt", captureMode:"detail", capturedAt:null};
      try {
        const {capture} = await request({action:"view", id:lease.id, command, run_id:lease.run, view:lease.key});
        if (order !== requestOrder || !dialog.open || viewer?.mode !== "detail") return;
        if (!capture || !capture.expires_in_ms) {
          $("capture-notice").textContent = emptyNotice(command, ownerSource?.capture);
          return;
        }
        clearTimeout(detailTimer);
        lease.expires = Math.min(lease.expires, Date.now() + capture.expires_in_ms);
        detailTimer = setTimeout(() => {
          const viewingDetail = viewer?.mode === "detail";
          releaseDetailLease();
          if (viewingDetail) clearDialog();
        }, Math.max(0, lease.expires - Date.now()));
        populateChecklist(capture);
        showData(capture, ownerSlot, ownerSource, viewer);
      } catch (e) { if (order === requestOrder) $("capture-notice").textContent = e.message; }
      return;
    }

    const cap = ownerSource?.capture || null;
    const targetSnapshotId = explicitSnapshotId || cap?.snapshot_id || null;
    if (!targetSnapshotId) {
      viewer = {mode:"empty", slotId:ownerSlot.id, host:ownerSlot.profile.host, username:currentUser,
        command, snapshotId:null, runId:ownerSource?.run_id || null, grantKey:null, grantExpires:0,
        availability:cap?.availability || "not_collected", relation:cap?.relation || "same_attempt"};
      $("capture-notice").textContent = emptyNotice(command, cap);
      return;
    }

    const grantKey = randomKey();
    const metaContext = {
      availability: cap?.availability || "available",
      relation: cap?.relation || "same_attempt",
      captureMode: cap?.mode || "routine",
      capturedAt: cap?.captured_at ?? null
    };
    viewer = {mode:"recent", slotId:ownerSlot.id, host:ownerSlot.profile.host, username:currentUser,
      command, snapshotId:targetSnapshotId, runId:cap?.run_id || null, grantKey, grantExpires:0,
      ...metaContext};
    try {
      const opened = await request({action:"open", id:ownerSlot.id, snapshot_id:targetSnapshotId, view:grantKey});
      if (order !== requestOrder || !dialog.open || viewer?.grantKey !== grantKey) {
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
      viewer.runId = opened.run_id;
      viewer.capturedAt = opened.captured_at;
      viewer.captureMode = opened.mode;
      viewer.grantExpires = Date.now() + opened.expires_in_ms;
      grantTimer = setTimeout(() => expireRecentGrant(grantKey), Math.max(0, opened.expires_in_ms));
      const {capture} = await request({action:"view", id:ownerSlot.id, command:opened.command,
        run_id:opened.run_id, snapshot_id:opened.snapshot_id, view:grantKey});
      if (order !== requestOrder || !dialog.open || viewer?.grantKey !== grantKey) return;
      if (!capture || !capture.expires_in_ms) {
        releaseViewerGrant();
        viewer.mode = "empty";
        viewer.snapshotId = null;
        $("capture-notice").textContent = "선택한 시점의 원문을 읽을 수 없습니다. 최신 상태를 다시 확인합니다.";
        refresh();
        return;
      }
      clearTimeout(grantTimer);
      viewer.grantExpires = Math.min(viewer.grantExpires, Date.now() + capture.expires_in_ms);
      grantTimer = setTimeout(() => expireRecentGrant(grantKey), Math.max(0, viewer.grantExpires - Date.now()));
      populateChecklist(capture);
      showData(capture, ownerSlot, ownerSource, viewer);
    } catch (e) {
      if (viewer?.grantKey === grantKey) releaseViewerGrant();
      if (order === requestOrder) $("capture-notice").textContent = e.message;
    }
  }
  function open(slot, source) {
    releaseViewerGrant();
    ++requestOrder;
    const menu = $("capture-command");
    menu.dataset.slot = slot.id;
    menu.dataset.host = slot.profile.host;
    menu.replaceChildren();
    const candidates = (slot.sources || []).filter(s => s.command === source.command || commands.has(s.command));
    for (const item of candidates) {
      const capAt = item.capture?.captured_at ? formatKst(item.capture.captured_at) : null;
      const option = new Option(item.label + " · " + item.command + (capAt ? " (" + capAt + ")" : ""), item.command);
      option.dataset.run = item.run_id || "";
      option.dataset.snapshot = item.capture?.snapshot_id || "";
      menu.add(option);
    }
    menu.value = source.command;
    if (!dialog.open) dialog.showModal();
    load();
  }
  function openLatest() {
    if (!viewer) return;
    const ownerSlot = snapshot?.slots.find(s => s.id === viewer.slotId);
    const ownerSource = ownerSlot?.sources.find(s => s.command === viewer.command);
    const latestId = ownerSource?.capture?.snapshot_id || null;
    if (latestId) load(latestId);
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
  $("capture-command").addEventListener("change", () => load());
  $("capture-latest").addEventListener("click", openLatest);
  $("capture-copy").addEventListener("click", copyChecklist);
  dialog.addEventListener("cancel", e => {e.preventDefault(); closeViewer();});
  for (const name of ["copy", "cut", "dragstart", "contextmenu"]) $("capture-data").addEventListener(name, e => e.preventDefault());
  window.addEventListener("pagehide", reset);
  document.addEventListener("visibilitychange", () => {
    if (detailLease?.expires && Date.now() >= detailLease.expires) {
      const viewingDetail = viewer?.mode === "detail";
      releaseDetailLease();
      if (viewingDetail) clearDialog();
    }
    if (viewer?.mode === "recent" && viewer.grantExpires && Date.now() >= viewer.grantExpires) {
      expireRecentGrant(viewer.grantKey);
    }
  });
})();
