"use strict";

// Both hosts render this shell. Only the local adapter can use the desktop grant.
window.AwqmUnified = (() => {
  const desktop = document.body.dataset.host === "desktop";
  const fragment = new URLSearchParams(location.hash.slice(1));
  const credential = desktop ? fragment.get("settings") : null;
  const number = new Intl.NumberFormat("ko-KR");
  function node(tag, value, className) {
    const result = document.createElement(tag);
    if (value !== undefined && value !== null) result.textContent = value;
    if (className) result.className = className;
    return result;
  }
  function button(label, action, focusKey) {
    const b = node("button", label);
    b.type = "button";
    if(focusKey)b.dataset.focusKey=focusKey;
    b.addEventListener("click", action);
    return b;
  }
  function measure(value, suffix="") {
    return typeof value === "number" && Number.isFinite(value) ? number.format(value) + suffix : "미측정";
  }
  function time(value) {
    return Number.isFinite(value) ? new Date(value * 1000).toLocaleString("ko-KR", {timeZone:"Asia/Seoul", hour12:false}) + " KST" : "미확인";
  }
  function localResponse(path, options = {}) {
    if (!desktop) return fetch(path, options);
    if (!credential) return Promise.resolve(new Response(JSON.stringify({error:"Windows AWQM에서 웹 화면을 다시 여세요."}), {status:403}));
    const data = {source:path};
    if (options.method === "POST") {
      const fields = Object.fromEntries(new URLSearchParams(options.body));
      delete fields.csrf;
      data.fields = fields;
    }
    return fetch("/api/desktop/analysis", {method:"POST", cache:"no-store", signal:options.signal,
      headers:{"Content-Type":"application/json","X-AWQM-Settings":credential}, body:JSON.stringify(data)});
  }
  function detailHref(kind,id) {
    if (!desktop) return "/#" + kind + "/" + id;
    const params = new URLSearchParams({settings:credential || "",detail:kind + "/" + id});
    return "/#" + params;
  }
  function reportLink(link, current, notify) {
    if (!desktop) return false;
    const source = new URL(link.href);
    link.removeAttribute("href");
    link.setAttribute("role","button");
    link.tabIndex = 0;
    link.addEventListener("keydown", e => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); link.click(); }
    });
    link.addEventListener("click", async e => {
      e.preventDefault();
      if (!current() || link.getAttribute("aria-disabled") === "true") return;
      link.setAttribute("aria-disabled","true");
      try {
        const reply = await localResponse(source.pathname + source.search);
        if (!reply.ok) throw Error(reply.status === 403 ? "보고서 열람 권한을 확인하세요." : "조회 범위에서 보고서를 준비할 수 없습니다.");
        const blob = await reply.blob();
        if (!current() || !link.isConnected) return;
        const url = URL.createObjectURL(blob);
        try {
          const download = node("a"); download.href = url; download.download = link.download;
          document.body.append(download); download.click(); download.remove();
        } finally { setTimeout(() => URL.revokeObjectURL(url),30000); }
      } catch(error) { if(current()) notify(error.message || "보고서 조회 실패"); }
      finally { link.removeAttribute("aria-disabled"); }
    });
    return true;
  }
  function kpi(label, value, caption, tone, formatted=false) {
    const item = node("div",null,"ui-kpi");
    item.dataset.tone = tone || "";
    item.append(node("small",label),node("strong",formatted ? value : measure(value)),node("div",caption,"basis"));
    return item;
  }
  const radioObsLabels = {
    observed: "최근 관측",
    delayed: "갱신 지연",
    failed: "수집 실패",
    protection_withheld: "보호 보류",
    permission_denied: "권한 부족",
    not_run: "미실행",
    unidentified: "식별 불가",
    storage_failed: "저장 실패",
    publication_delayed: "게시 지연",
  };
  const radioAttestLabels = {
    attested: "현장 승인 평가",
    unattested: "현장 미승인",
    not_evaluated: "평가 보류",
  };
  const radioReasonLabels = {
    ok: "정상 수집·식별·저장",
    within_scheduled_interval: "예정 주기 이내 (엄격 분석 창 경과)",
    awaiting_first_collection: "첫 Radio 수집 대기",
    connecting: "장비 연결 대기",
    paused: "수집 일시 중지",
    disconnected: "장비 연결 종료",
    reconnecting: "장비 재접속 대기",
    session_reconnected: "재접속 후 새 Radio 관측 대기",
    refresh_delayed: "예정 수집 주기 초과",
    clock_skew: "시스템 시각 역전 또는 미래 시각 감지",
    not_in_latest_cycle: "최근 수집 회차 미관측",
    newer_unidentified_observation_pending: "최신 원본 Radio 식별 불가 (이전 저장값 유지)",
    parse_error: "응답 해석 실패",
    partial: "일부 행 제외로 미확정",
    transport_error: "CLI 통신 실패",
    worker_error: "수집 워커 처리 오류",
    auth_blocked: "인증 또는 호스트 키 확인 필요",
    cpu_protection: "CPU 보호 정책으로 보류",
    budget_deferred: "CLI 시간 예산으로 보류",
    withheld: "보호 정책 또는 권한 조건으로 보류",
    permission_denied: "Radio 명령 권한 부족",
    unsupported: "Radio 명령 미지원",
    active_ap_missing: "활성 AP 목록 미수집",
    active_ap_failed: "활성 AP 조회 실패",
    active_ap_stale: "활성 AP 기준 시각 만료",
    active_ap_permission_denied: "활성 AP 명령 권한 부족/미지원",
    inventory_missing: "AP DB(Wired MAC) 미수집",
    inventory_failed: "AP DB 조회 실패",
    inventory_stale: "AP DB 기준 시각 만료",
    inventory_permission_denied: "AP DB 명령 권한 부족/미지원",
    radio_strict_window_exceeded: "엄격 분석 시간창 초과",
    inventory_identity_ambiguous: "AP DB Wired MAC 누락 또는 중복",
    aac_unknown_or_conflicting: "활성 AAC 소유권 미확인 또는 충돌",
    local_ap_identity_missing: "로컬 AP 이름/IP 누락",
    local_ap_identity_ambiguous: "중복 AP 이름/IP 또는 로컬 식별 불일치",
    cross_controller_identity_conflict: "WLC 간 AP 물리 식별 충돌",
    physical_radio_identity_ambiguous: "물리 Radio 슬롯 식별 불가",
    duplicate_physical_radio: "동일 물리 Radio 중복 보고",
    partial_unidentified: "일부 Radio 물리 식별 불가",
    storage_error: "진단 DB 저장 실패",
    pending_writes: "진단 DB 쓰기 미완료",
    disk_protection: "디스크 공간 부족으로 저장 중지",
    db_commit_failed: "진단 DB 커밋 실패",
    publication_expired: "대시보드 게시 주기(20초) 초과",
    never_published: "초기 게시 대기",
    stale_or_unconfirmed: "이전 저장 관측 (현재 갱신 미확인)",
    field_approval_missing: "현장 품질 승인 미구성",
    field_approval_expired: "현장 품질 승인 만료",
    strict_window_elapsed: "엄격 분석 시간창 경과",
    approved: "현장 승인 유효",
    TABLE_ROW_COUNT_MISMATCH: "합계와 수신 행 수 불일치",
    CLI_RESPONSE_MIXED: "다른 명령 응답 혼입",
    CAPTURE_INCOMPLETE: "수신 경계 미확인",
    AMBIGUOUS_TABLE_BLOCKS: "반복 표 연속성 미확인",
    TABLE_FOOTER_MISSING: "표 끝 합계 없음",
    TABLE_HEADER_UNRECOGNIZED: "필수 열 누락 또는 머리글 줄바꿈",
    partial_coverage: "일부 WLC만 최신 관측 (부분 집계 · 전체 합계 아님)",
    no_current_coverage: "현재 유효한 단말 관측 없음",
    single_controller_observed: "선택 WLC 단독 고유 활성 단말 집계",
    single_controller_unavailable: "선택 WLC의 최신 단말 관측 없음",
    filter_not_supported_for_unique_clients: "대역·검색·Radio 상태 필터에서는 WLC 고유 단말 합계를 분리 집계할 수 없음",
  };
  const radioObsOrder = ["observed","delayed","failed","protection_withheld","permission_denied","not_run","unidentified","storage_failed","publication_delayed"];
  function radioReasonLabel(code) {
    return radioReasonLabels[code] || code || "세부 사유 미확인";
  }
  function radioObservationText(row) {
    const status = row?.observation_status || (row?.freshness === "observed" ? "observed" : "delayed");
    const base = radioObsLabels[status] || "확인 불가";
    const reason = row?.observation_reason;
    if (status === "observed" && reason === "within_scheduled_interval") return base + " · 예정 주기 이내";
    if (status !== "observed" && reason && reason !== status && reason !== "stale_or_unconfirmed") {
      return base + " · " + radioReasonLabel(reason);
    }
    return base;
  }
  function radioAttestationText(row) {
    const status = row?.attestation_status || (row?.quality === "local_operator_attested" ? "attested" : "unattested");
    const base = radioAttestLabels[status] || "현장 미승인";
    const reason = row?.attestation_reason;
    if (status === "unattested" && reason === "field_approval_expired") return base + " · 승인 만료";
    if (status === "unattested" && reason === "strict_window_elapsed") return base + " · 엄격 창 경과";
    return base;
  }
  function radioObservationPanel(obs) {
    if (!obs || typeof obs !== "object") return null;
    const box = panel("Radio 관측 및 검증 상태");
    box.classList.add("radio-obs-panel");
    const pub = obs.publication || {};
    const pubText = pub.status === "ok"
      ? "게시 정상 · 마지막 게시 " + time(pub.published_at)
      : (radioObsLabels[pub.status] || "게시 지연") + " · " + radioReasonLabel(pub.reason) + " · 마지막 게시 " + time(pub.published_at);
    box.append(node("p", pubText, "obs-pub-line"));
    box.append(node("p", "관측 성공과 현장 품질 미승인은 별도 집계입니다. 화면 표시·수집·게시 지연은 실제 무선 또는 장비 장애 판정이 아닙니다.", "obs-note"));

    const breakdown = node("dl", null, "obs-breakdown");
    const ctrls = obs.controllers || {};
    const cCounts = ctrls.by_observation_status || {};
    const cBasis = ctrls.basis === "filtered_controllers" ? "필터 WLC" : "등록 WLC";
    const cParts = radioObsOrder
      .filter(k => k === "observed" || (cCounts[k] || 0) > 0)
      .map(k => (radioObsLabels[k] || k) + " " + measure(cCounts[k] || 0));
    definition(
      breakdown,
      "WLC Radio 수집 (분모: " + cBasis + " " + measure(ctrls.denominator) + "대)",
      (cParts.length ? cParts.join(" · ") : "집계 없음") + " | 마지막 성공 " + time(obs.last_success_at) + " · DB 커밋 " + time(obs.last_db_commit_at)
    );

    const rObs = obs.radios?.observation || {};
    const rObsCounts = rObs.by_status || {};
    const rObsParts = radioObsOrder
      .filter(k => k === "observed" || (rObsCounts[k] || 0) > 0)
      .map(k => (radioObsLabels[k] || k) + " " + measure(rObsCounts[k] || 0));
    const freshNote = Number.isFinite(rObs.display_fresh) && Number.isFinite(rObs.strict_fresh) && rObs.display_fresh !== rObs.strict_fresh
      ? " (표시 신선 " + measure(rObs.display_fresh) + " / 엄격 분석 " + measure(rObs.strict_fresh) + ")"
      : "";
    definition(
      breakdown,
      "물리 Radio 관측 상태 (분모: 저장 확인 물리 Radio " + measure(rObs.denominator) + "개)",
      (rObsParts.length ? rObsParts.join(" · ") : "저장 Radio 없음") + freshNote
    );

    const rAtt = obs.radios?.attestation || {};
    const rAttCounts = rAtt.by_status || {};
    definition(
      breakdown,
      "현장 품질 검증 상태 (별도 집계 · 동일 분모 " + measure(rAtt.denominator) + "개)",
      "현장 승인 평가 " + measure(rAttCounts.attested || 0) + " · 현장 미승인 " + measure(rAttCounts.unattested || 0) + " · 평가 보류 " + measure(rAttCounts.not_evaluated || 0)
    );
    box.append(breakdown);

    const items = ctrls.items || [];
    if (items.length) {
      const wrap = node("div", null, "table-wrap"), t = node("table"), head = t.createTHead().insertRow();
      for (const h of ["WLC", "Radio 관측 상태", "사유", "식별/미식별", "마지막 성공", "DB 커밋", "다음 예정"]) {
        const th = node("th", h); th.scope = "col"; head.append(th);
      }
      const body = t.createTBody();
      for (const c of items) {
        const tr = body.insertRow();
        tr.insertCell().textContent = c.controller || "미확인";
        tr.insertCell().append(stateMark(c.observation_status));
        tr.insertCell().textContent = radioReasonLabel(c.reason);
        tr.insertCell().textContent = measure(c.identified_radios || 0) + " / " + measure(c.unidentified_radios || 0);
        tr.insertCell().textContent = time(c.last_radio_success_at);
        tr.insertCell().textContent = c.db_status === "commit_failed" ? "저장 실패" : time(c.last_db_commit_at);
        tr.insertCell().textContent = time(c.next_radio_due_at);
      }
      wrap.append(t);
      box.append(wrap);
    }

    const unid = obs.radios?.unidentified_reference;
    if (unid && unid.count > 0) {
      const refBox = node("div", null, "obs-ref-panel");
      refBox.append(
        node("h4", "미식별 원본 Radio 참고 관측 (" + measure(unid.count) + "건" + (unid.truncated ? " · 일부 표시" : "") + ")"),
        node("p", "원본 show ap radio-summary 관측 참고값입니다. 확인된 물리 AP/Radio 집계·정식 이력·위험 판정에는 포함되지 않습니다.", "obs-note")
      );
      const wrap = node("div", null, "table-wrap"), t = node("table"), head = t.createTHead().insertRow();
      for (const h of ["출처 WLC", "보고 AP명", "대역", "채널", "사용률 %", "간섭률 %", "NF dBm", "관측 시각 KST", "식별 불가 사유"]) {
        const th = node("th", h); th.scope = "col"; head.append(th);
      }
      const body = t.createTBody();
      for (const r of unid.rows || []) {
        const tr = body.insertRow();
        for (const v of [
          r.controller || "미확인", r.ap_name || "미확인", r.band || "미확인", r.channel ?? "미측정",
          measure(r.utilization), measure(r.interference), measure(r.noise),
          time(r.observed_at), radioReasonLabel(r.identification_reason),
        ]) {
          tr.insertCell().textContent = v;
        }
      }
      wrap.append(t);
      refBox.append(wrap);
      box.append(refBox);
    }
    return box;
  }
  function clientCountKpi(k, cc) {
    if (!cc || typeof cc !== "object" || !cc.mode) {
      return kpi("활성 단말", k.clients, "확인한 수집 범위");
    }
    const lastFull = cc.last_full_success;
    const conflictNote = n => Number.isFinite(n) && n > 0 ? " · 상충 보류 " + measure(n) : "";
    if (cc.mode === "full" && cc.full?.active_clients != null) {
      const caption = "전체 " + measure(cc.full.coverage) + "/" + measure(cc.full.expected_controllers) + " WLC 고유 단말" + conflictNote(cc.full.conflicting_clients);
      return kpi("활성 단말", cc.full.active_clients, caption);
    }
    if (cc.mode === "partial" && cc.scope?.kind === "single_controller" && cc.scope.active_clients != null) {
      const caption = (cc.scope.controller || "선택 WLC") + " 단독 고유 단말 · 전체 합계 아님" + conflictNote(cc.scope.conflicting_clients);
      return kpi("활성 단말 (선택 WLC)", measure(cc.scope.active_clients), caption, "", true);
    }
    if (cc.mode === "partial" && cc.partial?.active_clients != null) {
      const missing = (cc.partial.missing_controllers || []).map(m => m.controller).join(", ");
      let caption = "부분 집계 " + measure(cc.partial.coverage) + "/" + measure(cc.partial.expected_controllers) + " WLC" + (missing ? " (누락: " + missing + ")" : "") + " · 전체 합계 아님" + conflictNote(cc.partial.conflicting_clients);
      if (lastFull) caption += " · 마지막 전체 " + measure(lastFull.active_clients) + "대 (갱신 지연)";
      return kpi("활성 단말 (부분)", "부분 " + measure(cc.partial.active_clients), caption, "warn", true);
    }
    if (cc.mode === "stale_last_full" && lastFull) {
      const caption = "갱신 지연 · 마지막 전체(" + measure(lastFull.coverage) + "/" + measure(lastFull.expected_controllers) + "): " + measure(lastFull.active_clients) + "대 (" + time(lastFull.observed_at) + ")";
      return kpi("활성 단말", null, caption, "warn");
    }
    if (cc.mode === "scope_unsupported") {
      return kpi("활성 단말", null, "선택 필터에서는 고유 단말 합계를 분리 집계할 수 없음");
    }
    return kpi("활성 단말", null, radioReasonLabel(cc.reason));
  }
  function clientCountPanel(cc) {
    if (!cc || typeof cc !== "object" || (!cc.controllers?.length && !cc.last_full_success && cc.mode === "unavailable")) {
      return null;
    }
    const box = panel("단말 집계 상태 (show ap association)");
    box.classList.add("client-count-panel");
    box.append(node("p", "show ap association 고유 활성 단말 MAC 기준입니다. BSS 연결 수 합계와 별개이며, WLC 간 동일 접속은 중복 제거하고 위치 상충·로밍 단말은 보류합니다.", "obs-note"));
    const dl = node("dl", null, "obs-breakdown");
    const conflictText = n => Number.isFinite(n) && n > 0 ? " · 상충/로밍 보류 " + measure(n) + "대" : "";
    if (cc.mode === "full" && cc.full?.active_clients != null) {
      definition(dl, "전체 집계 (등록 전체 coverage)", measure(cc.full.active_clients) + "대 (" + measure(cc.full.coverage) + "/" + measure(cc.full.expected_controllers) + " WLC · 관측 " + time(cc.full.observed_at) + ")" + conflictText(cc.full.conflicting_clients));
    } else {
      definition(dl, "전체 집계 (등록 전체 coverage)", "미확인 · " + radioReasonLabel(cc.reason));
    }
    if (cc.partial?.active_clients != null) {
      const obsList = (cc.partial.observed_controllers || []).join(", ") || "없음";
      const missList = (cc.partial.missing_controllers || []).map(m => m.controller + "(" + radioReasonLabel(m.reason) + ")").join(", ");
      definition(dl, "부분 집계 (전체 합계 아님)", measure(cc.partial.active_clients) + "대 (" + measure(cc.partial.coverage) + "/" + measure(cc.partial.expected_controllers) + " WLC · 관측: " + obsList + (missList ? " · 누락: " + missList : "") + " · 관측 " + time(cc.partial.observed_at) + ")" + conflictText(cc.partial.conflicting_clients));
    }
    if (cc.last_full_success) {
      const lf = cc.last_full_success;
      definition(dl, "마지막 전체 성공값", measure(lf.active_clients) + "대 (" + measure(lf.coverage) + "/" + measure(lf.expected_controllers) + " WLC · 관측 " + time(lf.observed_at) + ")" + (lf.stale ? " · 갱신 지연 (이전 값)" : " · 최신") + conflictText(lf.conflicting_clients));
    }
    if (cc.scope && cc.scope.kind !== "all_registered") {
      const scopeMsg = cc.scope.kind === "single_controller"
        ? (cc.scope.active_clients != null
            ? (cc.scope.controller + " 단독 고유 활성 단말 " + measure(cc.scope.active_clients) + "대 (관측 " + time(cc.scope.observed_at) + ")" + conflictText(cc.scope.conflicting_clients))
            : (cc.scope.controller + " 단독 단말 집계 불가 · " + radioReasonLabel(cc.scope.reason)))
        : ("선택 범위 집계 불가 · " + radioReasonLabel(cc.scope.reason) + " (" + (cc.scope.unsupported_filters || []).join(", ") + ")");
      definition(dl, "선택 범위 집계", scopeMsg);
    }
    box.append(dl);
    if (cc.controllers?.length) {
      const wrap = node("div", null, "table-wrap"), t = node("table"), head = t.createTHead().insertRow();
      for (const h of ["WLC", "단말 수집 상태", "사유", "단독 고유 단말", "상충 보류", "마지막 성공", "다음 예정"]) {
        const th = node("th", h); th.scope = "col"; head.append(th);
      }
      const body = t.createTBody();
      for (const c of cc.controllers) {
        const tr = body.insertRow();
        tr.insertCell().textContent = c.controller || "미확인";
        tr.insertCell().append(stateMark(c.status));
        tr.insertCell().textContent = radioReasonLabel(c.reason);
        tr.insertCell().textContent = measure(c.active_clients);
        tr.insertCell().textContent = c.conflicting_clients == null ? "미측정" : measure(c.conflicting_clients);
        tr.insertCell().textContent = time(c.last_success_at);
        tr.insertCell().textContent = time(c.next_due_at);
      }
      wrap.append(t);
      box.append(wrap);
    }
    return box;
  }
  function stateLabel(state) {
    const local=["수집 대기","연결 중","조회 중","연결 성공","정상 관측","점검 중지","미연결","조회 실패","SSH 연결 실패","SSH 종료 확인 실패","부분 관측"];
    if(local.includes(state))return state;
    if(radioObsLabels[state])return radioObsLabels[state];
    return ({self_only:"자체 관측",peer_only:"Peer 관측",peer_disagreement:"Peer 관측 상충",time_unaligned:"시각 불일치",peer_issue_observed:"Peer 상태 확인 필요",self_issue_observed:"자체 상태 확인 필요",connected_observed:"멤버십 관측",running:"점검 중",observed:"최근 관측",fresh:"최근 관측",stale:"갱신 지연",partial:"부분 관측",error:"수집 오류",offline:"연결 중단",
      unavailable:"미관측",unknown:"미확인",pending:"첫 수집 대기",stopped:"점검 중지",collecting:"갱신 중",
      unobserved:"미관측",unverified:"미검증",stale_or_unconfirmed:"오래됨 / 확인 불가"})[state] || "확인 불가";
  }
  function stateMark(state) {
    const span=node("span",stateLabel(state),"observation-state");
    span.dataset.tone=["observed","fresh","connected_observed","연결 성공","정상 관측"].includes(state) ? "good" : ["partial","error","stale","offline","delayed","failed","protection_withheld","permission_denied","unidentified","storage_failed","publication_delayed","조회 실패","SSH 연결 실패","SSH 종료 확인 실패","부분 관측"].includes(state) ? "warn":"";
    return span;
  }
  function panel(title) {
    const box=node("section",null,"ui-panel"); box.append(node("h3",title)); return box;
  }
  function definition(parent,label,value) {parent.append(node("dt",label),node("dd",value));}
  function controllers(data, onSelect) {
    const box = panel("WLC 클러스터 관측"), grid = node("div",null,"controller-grid");
    for (const row of data.controllers || []) {
      const card=node("article",null,"controller-card");
      const name=button(row.id,() => onSelect(row.id),"wlc-"+row.id);
      name.setAttribute("aria-label",row.id + " 관측 조회");
      const heading=node("h4"); heading.append(name);
      const details=node("dl"); definition(details,"CPU",measure(row.cpu,"%")); definition(details,"메모리",measure(row.memory,"%"));
      definition(details,"최근 수집 오류",row.recent_error || "보고 없음");
      definition(details,"마지막 성공",time(row.last_success_at)); definition(details,"다음 예정",time(row.next_due_at));
      card.append(heading,stateMark(row.status),details); grid.append(card);
    }
    if (!grid.childElementCount) grid.append(node("p","이 범위에서 관측한 WLC가 없습니다."));
    const links = data.topology?.links || [];
    const linked = node("ul",null,"logical-links");
    for (const edge of links) {
      if(edge.state === "connected_observed" && typeof edge.from==="string" && typeof edge.to==="string" && Number.isFinite(edge.observed_at))
        {
          const link=node("li");link.append(node("span",edge.from,"member"),node("span","↔"),node("span",edge.to,"member"),node("small",time(edge.observed_at)));linked.append(link);
        }
    }
    if(data.controllers_truncated)grid.append(node("p","전체 "+data.controller_count+"대 중 "+data.controllers.length+"대를 표시합니다."));
    box.append(grid,node("h4","논리 멤버십"));
    if (linked.childElementCount) box.append(linked);
    else box.append(node("p","현재 범위와 시각에서 확인된 WLC 간 연결이 없습니다."));
    return box;
  }
  function clientCountKpi(k, cc) {
    if (!cc || typeof cc !== "object" || !cc.mode) {
      return kpi("활성 단말", k.clients, "확인한 수집 범위");
    }
    const lastFull = cc.last_full_success;
    const conflictNote = n => Number.isFinite(n) && n > 0 ? " · 상충 보류 " + measure(n) : "";
    if (cc.mode === "full" && cc.full?.active_clients != null) {
      const caption = "전체 " + measure(cc.full.coverage) + "/" + measure(cc.full.expected_controllers) + " WLC 고유 단말" + conflictNote(cc.full.conflicting_clients);
      return kpi("활성 단말", cc.full.active_clients, caption);
    }
    if (cc.mode === "partial" && cc.scope?.kind === "single_controller" && cc.scope.active_clients != null) {
      const caption = (cc.scope.controller || "선택 WLC") + " 단독 고유 단말 · 전체 합계 아님" + conflictNote(cc.scope.conflicting_clients);
      return kpi("활성 단말 (선택 WLC)", measure(cc.scope.active_clients), caption, "", true);
    }
    if (cc.mode === "partial" && cc.partial?.active_clients != null) {
      const missing = (cc.partial.missing_controllers || []).map(m => m.controller).join(", ");
      let caption = "부분 집계 " + measure(cc.partial.coverage) + "/" + measure(cc.partial.expected_controllers) + " WLC" + (missing ? " (누락: " + missing + ")" : "") + " · 전체 합계 아님" + conflictNote(cc.partial.conflicting_clients);
      if (lastFull) caption += " · 마지막 전체 " + measure(lastFull.active_clients) + "대 (갱신 지연)";
      return kpi("활성 단말 (부분)", "부분 " + measure(cc.partial.active_clients), caption, "warn", true);
    }
    if (cc.mode === "stale_last_full" && lastFull) {
      const caption = "갱신 지연 · 마지막 전체(" + measure(lastFull.coverage) + "/" + measure(lastFull.expected_controllers) + "): " + measure(lastFull.active_clients) + "대 (" + time(lastFull.observed_at) + ")";
      return kpi("활성 단말", null, caption, "warn");
    }
    if (cc.mode === "scope_unsupported") {
      return kpi("활성 단말", null, "선택 필터에서는 고유 단말 합계를 분리 집계할 수 없음");
    }
    return kpi("활성 단말", null, radioReasonLabel(cc.reason));
  }
  function clientCountPanel(cc) {
    if (!cc || typeof cc !== "object" || (!cc.controllers?.length && !cc.last_full_success && cc.mode === "unavailable")) {
      return null;
    }
    const box = panel("단말 집계 상태 (show ap association)");
    box.classList.add("client-count-panel");
    box.append(node("p", "show ap association 고유 활성 단말 MAC 기준입니다. BSS 연결 수 합계와 별개이며, WLC 간 동일 접속은 중복 제거하고 위치 상충·로밍 단말은 보류합니다.", "obs-note"));
    const dl = node("dl", null, "obs-breakdown");
    const conflictText = n => Number.isFinite(n) && n > 0 ? " · 상충/로밍 보류 " + measure(n) + "대" : "";
    if (cc.mode === "full" && cc.full?.active_clients != null) {
      definition(dl, "전체 집계 (등록 전체 coverage)", measure(cc.full.active_clients) + "대 (" + measure(cc.full.coverage) + "/" + measure(cc.full.expected_controllers) + " WLC · 관측 " + time(cc.full.observed_at) + ")" + conflictText(cc.full.conflicting_clients));
    } else {
      definition(dl, "전체 집계 (등록 전체 coverage)", "미확인 · " + radioReasonLabel(cc.reason));
    }
    if (cc.partial?.active_clients != null) {
      const obsList = (cc.partial.observed_controllers || []).join(", ") || "없음";
      const missList = (cc.partial.missing_controllers || []).map(m => m.controller + "(" + radioReasonLabel(m.reason) + ")").join(", ");
      definition(dl, "부분 집계 (전체 합계 아님)", measure(cc.partial.active_clients) + "대 (" + measure(cc.partial.coverage) + "/" + measure(cc.partial.expected_controllers) + " WLC · 관측: " + obsList + (missList ? " · 누락: " + missList : "") + " · 관측 " + time(cc.partial.observed_at) + ")" + conflictText(cc.partial.conflicting_clients));
    }
    if (cc.last_full_success) {
      const lf = cc.last_full_success;
      definition(dl, "마지막 전체 성공값", measure(lf.active_clients) + "대 (" + measure(lf.coverage) + "/" + measure(lf.expected_controllers) + " WLC · 관측 " + time(lf.observed_at) + ")" + (lf.stale ? " · 갱신 지연 (이전 값)" : " · 최신") + conflictText(lf.conflicting_clients));
    }
    if (cc.scope && cc.scope.kind !== "all_registered") {
      const scopeMsg = cc.scope.kind === "single_controller"
        ? (cc.scope.active_clients != null
            ? (cc.scope.controller + " 단독 고유 활성 단말 " + measure(cc.scope.active_clients) + "대 (관측 " + time(cc.scope.observed_at) + ")" + conflictText(cc.scope.conflicting_clients))
            : (cc.scope.controller + " 단독 단말 집계 불가 · " + radioReasonLabel(cc.scope.reason)))
        : ("선택 범위 집계 불가 · " + radioReasonLabel(cc.scope.reason) + " (" + (cc.scope.unsupported_filters || []).join(", ") + ")");
      definition(dl, "선택 범위 집계", scopeMsg);
    }
    box.append(dl);
    if (cc.controllers?.length) {
      const wrap = node("div", null, "table-wrap"), t = node("table"), head = t.createTHead().insertRow();
      for (const h of ["WLC", "단말 수집 상태", "사유", "단독 고유 단말", "상충 보류", "마지막 성공", "다음 예정"]) {
        const th = node("th", h); th.scope = "col"; head.append(th);
      }
      const body = t.createTBody();
      for (const c of cc.controllers) {
        const tr = body.insertRow();
        tr.insertCell().textContent = c.controller || "미확인";
        tr.insertCell().append(stateMark(c.status));
        tr.insertCell().textContent = radioReasonLabel(c.reason);
        tr.insertCell().textContent = measure(c.active_clients);
        tr.insertCell().textContent = c.conflicting_clients == null ? "미측정" : measure(c.conflicting_clients);
        tr.insertCell().textContent = time(c.last_success_at);
        tr.insertCell().textContent = time(c.next_due_at);
      }
      wrap.append(t);
      box.append(wrap);
    }
    return box;
  }
  function loads(data) {
    const box=panel("WLC별 부하 분포");
    const categories=[["ap","AP"],["client","단말"]];
    for(const [key,label] of categories){
      const load=data.load?.[key];
      const rows=load?.rows || [];
      const states={unknown:"미확인",time_unaligned:"시각 불일치",single_source:"단일 출처",crosschecked:"교차 확인",conflicting_observations:"출처 간 상충"};
      const title=node("h4",label+" · "+(states[load?.status] || "미관측"));
      box.append(title);
      if(!rows.length){box.append(node("p","이 범위에 연결된 "+label+" 부하 자료가 없습니다."));continue;}
      const list=node("dl",null,"load-distribution");
      for(const row of rows)definition(list,row.controller,"활성 "+measure(row.active)+" / 대기 "+measure(row.standby));
      box.append(list,node("small","관측 "+time(load.observed_at)));
    }
    return box;
  }
  function clientCountKpi(k, cc) {
    if (!cc || typeof cc !== "object" || !cc.mode) {
      return kpi("활성 단말", k.clients, "확인한 수집 범위");
    }
    const lastFull = cc.last_full_success;
    const conflictNote = n => Number.isFinite(n) && n > 0 ? " · 상충 보류 " + measure(n) : "";
    if (cc.mode === "full" && cc.full?.active_clients != null) {
      const caption = "전체 " + measure(cc.full.coverage) + "/" + measure(cc.full.expected_controllers) + " WLC 고유 단말" + conflictNote(cc.full.conflicting_clients);
      return kpi("활성 단말", cc.full.active_clients, caption);
    }
    if (cc.mode === "partial" && cc.scope?.kind === "single_controller" && cc.scope.active_clients != null) {
      const caption = (cc.scope.controller || "선택 WLC") + " 단독 고유 단말 · 전체 합계 아님" + conflictNote(cc.scope.conflicting_clients);
      return kpi("활성 단말 (선택 WLC)", measure(cc.scope.active_clients), caption, "", true);
    }
    if (cc.mode === "partial" && cc.partial?.active_clients != null) {
      const missing = (cc.partial.missing_controllers || []).map(m => m.controller).join(", ");
      let caption = "부분 집계 " + measure(cc.partial.coverage) + "/" + measure(cc.partial.expected_controllers) + " WLC" + (missing ? " (누락: " + missing + ")" : "") + " · 전체 합계 아님" + conflictNote(cc.partial.conflicting_clients);
      if (lastFull) caption += " · 마지막 전체 " + measure(lastFull.active_clients) + "대 (갱신 지연)";
      return kpi("활성 단말 (부분)", "부분 " + measure(cc.partial.active_clients), caption, "warn", true);
    }
    if (cc.mode === "stale_last_full" && lastFull) {
      const caption = "갱신 지연 · 마지막 전체(" + measure(lastFull.coverage) + "/" + measure(lastFull.expected_controllers) + "): " + measure(lastFull.active_clients) + "대 (" + time(lastFull.observed_at) + ")";
      return kpi("활성 단말", null, caption, "warn");
    }
    if (cc.mode === "scope_unsupported") {
      return kpi("활성 단말", null, "선택 필터에서는 고유 단말 합계를 분리 집계할 수 없음");
    }
    return kpi("활성 단말", null, radioReasonLabel(cc.reason));
  }
  function clientCountPanel(cc) {
    if (!cc || typeof cc !== "object" || (!cc.controllers?.length && !cc.last_full_success && cc.mode === "unavailable")) {
      return null;
    }
    const box = panel("단말 집계 상태 (show ap association)");
    box.classList.add("client-count-panel");
    box.append(node("p", "show ap association 고유 활성 단말 MAC 기준입니다. BSS 연결 수 합계와 별개이며, WLC 간 동일 접속은 중복 제거하고 위치 상충·로밍 단말은 보류합니다.", "obs-note"));
    const dl = node("dl", null, "obs-breakdown");
    const conflictText = n => Number.isFinite(n) && n > 0 ? " · 상충/로밍 보류 " + measure(n) + "대" : "";
    if (cc.mode === "full" && cc.full?.active_clients != null) {
      definition(dl, "전체 집계 (등록 전체 coverage)", measure(cc.full.active_clients) + "대 (" + measure(cc.full.coverage) + "/" + measure(cc.full.expected_controllers) + " WLC · 관측 " + time(cc.full.observed_at) + ")" + conflictText(cc.full.conflicting_clients));
    } else {
      definition(dl, "전체 집계 (등록 전체 coverage)", "미확인 · " + radioReasonLabel(cc.reason));
    }
    if (cc.partial?.active_clients != null) {
      const obsList = (cc.partial.observed_controllers || []).join(", ") || "없음";
      const missList = (cc.partial.missing_controllers || []).map(m => m.controller + "(" + radioReasonLabel(m.reason) + ")").join(", ");
      definition(dl, "부분 집계 (전체 합계 아님)", measure(cc.partial.active_clients) + "대 (" + measure(cc.partial.coverage) + "/" + measure(cc.partial.expected_controllers) + " WLC · 관측: " + obsList + (missList ? " · 누락: " + missList : "") + " · 관측 " + time(cc.partial.observed_at) + ")" + conflictText(cc.partial.conflicting_clients));
    }
    if (cc.last_full_success) {
      const lf = cc.last_full_success;
      definition(dl, "마지막 전체 성공값", measure(lf.active_clients) + "대 (" + measure(lf.coverage) + "/" + measure(lf.expected_controllers) + " WLC · 관측 " + time(lf.observed_at) + ")" + (lf.stale ? " · 갱신 지연 (이전 값)" : " · 최신") + conflictText(lf.conflicting_clients));
    }
    if (cc.scope && cc.scope.kind !== "all_registered") {
      const scopeMsg = cc.scope.kind === "single_controller"
        ? (cc.scope.active_clients != null
            ? (cc.scope.controller + " 단독 고유 활성 단말 " + measure(cc.scope.active_clients) + "대 (관측 " + time(cc.scope.observed_at) + ")" + conflictText(cc.scope.conflicting_clients))
            : (cc.scope.controller + " 단독 단말 집계 불가 · " + radioReasonLabel(cc.scope.reason)))
        : ("선택 범위 집계 불가 · " + radioReasonLabel(cc.scope.reason) + " (" + (cc.scope.unsupported_filters || []).join(", ") + ")");
      definition(dl, "선택 범위 집계", scopeMsg);
    }
    box.append(dl);
    if (cc.controllers?.length) {
      const wrap = node("div", null, "table-wrap"), t = node("table"), head = t.createTHead().insertRow();
      for (const h of ["WLC", "단말 수집 상태", "사유", "단독 고유 단말", "상충 보류", "마지막 성공", "다음 예정"]) {
        const th = node("th", h); th.scope = "col"; head.append(th);
      }
      const body = t.createTBody();
      for (const c of cc.controllers) {
        const tr = body.insertRow();
        tr.insertCell().textContent = c.controller || "미확인";
        tr.insertCell().append(stateMark(c.status));
        tr.insertCell().textContent = radioReasonLabel(c.reason);
        tr.insertCell().textContent = measure(c.active_clients);
        tr.insertCell().textContent = c.conflicting_clients == null ? "미측정" : measure(c.conflicting_clients);
        tr.insertCell().textContent = time(c.last_success_at);
        tr.insertCell().textContent = time(c.next_due_at);
      }
      wrap.append(t);
      box.append(wrap);
    }
    return box;
  }
  function distribution(title,rows,label) {
    const box=panel(title), list=node("ul",null,"ui-bars");
    const valid=(rows || []).filter(r => Number.isSafeInteger(r.count) && r.count>=0);
    const max=Math.max(1,...valid.map(r=>r.count));
    for (const r of valid) {
      const item=node("li"), meter=node("meter"); meter.min=0;meter.max=max;meter.value=r.count;
      meter.setAttribute("aria-label",label(r)+" 관측 수");
      item.append(node("span",label(r)),meter,node("strong",measure(r.count)));list.append(item);
    }
    if (!valid.length) box.append(node("p","저장된 분포 관측이 없습니다."));
    else box.append(list);
    return box;
  }
  function clientCountKpi(k, cc) {
    if (!cc || typeof cc !== "object" || !cc.mode) {
      return kpi("활성 단말", k.clients, "확인한 수집 범위");
    }
    const lastFull = cc.last_full_success;
    const conflictNote = n => Number.isFinite(n) && n > 0 ? " · 상충 보류 " + measure(n) : "";
    if (cc.mode === "full" && cc.full?.active_clients != null) {
      const caption = "전체 " + measure(cc.full.coverage) + "/" + measure(cc.full.expected_controllers) + " WLC 고유 단말" + conflictNote(cc.full.conflicting_clients);
      return kpi("활성 단말", cc.full.active_clients, caption);
    }
    if (cc.mode === "partial" && cc.scope?.kind === "single_controller" && cc.scope.active_clients != null) {
      const caption = (cc.scope.controller || "선택 WLC") + " 단독 고유 단말 · 전체 합계 아님" + conflictNote(cc.scope.conflicting_clients);
      return kpi("활성 단말 (선택 WLC)", measure(cc.scope.active_clients), caption, "", true);
    }
    if (cc.mode === "partial" && cc.partial?.active_clients != null) {
      const missing = (cc.partial.missing_controllers || []).map(m => m.controller).join(", ");
      let caption = "부분 집계 " + measure(cc.partial.coverage) + "/" + measure(cc.partial.expected_controllers) + " WLC" + (missing ? " (누락: " + missing + ")" : "") + " · 전체 합계 아님" + conflictNote(cc.partial.conflicting_clients);
      if (lastFull) caption += " · 마지막 전체 " + measure(lastFull.active_clients) + "대 (갱신 지연)";
      return kpi("활성 단말 (부분)", "부분 " + measure(cc.partial.active_clients), caption, "warn", true);
    }
    if (cc.mode === "stale_last_full" && lastFull) {
      const caption = "갱신 지연 · 마지막 전체(" + measure(lastFull.coverage) + "/" + measure(lastFull.expected_controllers) + "): " + measure(lastFull.active_clients) + "대 (" + time(lastFull.observed_at) + ")";
      return kpi("활성 단말", null, caption, "warn");
    }
    if (cc.mode === "scope_unsupported") {
      return kpi("활성 단말", null, "선택 필터에서는 고유 단말 합계를 분리 집계할 수 없음");
    }
    return kpi("활성 단말", null, radioReasonLabel(cc.reason));
  }
  function clientCountPanel(cc) {
    if (!cc || typeof cc !== "object" || (!cc.controllers?.length && !cc.last_full_success && cc.mode === "unavailable")) {
      return null;
    }
    const box = panel("단말 집계 상태 (show ap association)");
    box.classList.add("client-count-panel");
    box.append(node("p", "show ap association 고유 활성 단말 MAC 기준입니다. BSS 연결 수 합계와 별개이며, WLC 간 동일 접속은 중복 제거하고 위치 상충·로밍 단말은 보류합니다.", "obs-note"));
    const dl = node("dl", null, "obs-breakdown");
    const conflictText = n => Number.isFinite(n) && n > 0 ? " · 상충/로밍 보류 " + measure(n) + "대" : "";
    if (cc.mode === "full" && cc.full?.active_clients != null) {
      definition(dl, "전체 집계 (등록 전체 coverage)", measure(cc.full.active_clients) + "대 (" + measure(cc.full.coverage) + "/" + measure(cc.full.expected_controllers) + " WLC · 관측 " + time(cc.full.observed_at) + ")" + conflictText(cc.full.conflicting_clients));
    } else {
      definition(dl, "전체 집계 (등록 전체 coverage)", "미확인 · " + radioReasonLabel(cc.reason));
    }
    if (cc.partial?.active_clients != null) {
      const obsList = (cc.partial.observed_controllers || []).join(", ") || "없음";
      const missList = (cc.partial.missing_controllers || []).map(m => m.controller + "(" + radioReasonLabel(m.reason) + ")").join(", ");
      definition(dl, "부분 집계 (전체 합계 아님)", measure(cc.partial.active_clients) + "대 (" + measure(cc.partial.coverage) + "/" + measure(cc.partial.expected_controllers) + " WLC · 관측: " + obsList + (missList ? " · 누락: " + missList : "") + " · 관측 " + time(cc.partial.observed_at) + ")" + conflictText(cc.partial.conflicting_clients));
    }
    if (cc.last_full_success) {
      const lf = cc.last_full_success;
      definition(dl, "마지막 전체 성공값", measure(lf.active_clients) + "대 (" + measure(lf.coverage) + "/" + measure(lf.expected_controllers) + " WLC · 관측 " + time(lf.observed_at) + ")" + (lf.stale ? " · 갱신 지연 (이전 값)" : " · 최신") + conflictText(lf.conflicting_clients));
    }
    if (cc.scope && cc.scope.kind !== "all_registered") {
      const scopeMsg = cc.scope.kind === "single_controller"
        ? (cc.scope.active_clients != null
            ? (cc.scope.controller + " 단독 고유 활성 단말 " + measure(cc.scope.active_clients) + "대 (관측 " + time(cc.scope.observed_at) + ")" + conflictText(cc.scope.conflicting_clients))
            : (cc.scope.controller + " 단독 단말 집계 불가 · " + radioReasonLabel(cc.scope.reason)))
        : ("선택 범위 집계 불가 · " + radioReasonLabel(cc.scope.reason) + " (" + (cc.scope.unsupported_filters || []).join(", ") + ")");
      definition(dl, "선택 범위 집계", scopeMsg);
    }
    box.append(dl);
    if (cc.controllers?.length) {
      const wrap = node("div", null, "table-wrap"), t = node("table"), head = t.createTHead().insertRow();
      for (const h of ["WLC", "단말 수집 상태", "사유", "단독 고유 단말", "상충 보류", "마지막 성공", "다음 예정"]) {
        const th = node("th", h); th.scope = "col"; head.append(th);
      }
      const body = t.createTBody();
      for (const c of cc.controllers) {
        const tr = body.insertRow();
        tr.insertCell().textContent = c.controller || "미확인";
        tr.insertCell().append(stateMark(c.status));
        tr.insertCell().textContent = radioReasonLabel(c.reason);
        tr.insertCell().textContent = measure(c.active_clients);
        tr.insertCell().textContent = c.conflicting_clients == null ? "미측정" : measure(c.conflicting_clients);
        tr.insertCell().textContent = time(c.last_success_at);
        tr.insertCell().textContent = time(c.next_due_at);
      }
      wrap.append(t);
      box.append(wrap);
    }
    return box;
  }
  const risks={WATCH:"주의 관측",DETECTED:"최초 위험",PERSISTENT:"지속 위험",RECOVERING:"회복 관측 중",
    UNKNOWN:"미검증",NORMAL:"정책 정상 범위",RESOLVED:"RF 정책 정상화"};
  function riskTable(rows,actions) {
    const box=panel("우선 확인 대상");
    if (!(rows || []).length) {box.append(node("p","이 범위에서 우선 확인할 정책 관측이 없습니다."));return box;}
    const wrap=node("div",null,"table-wrap"), t=node("table"), head=t.createTHead().insertRow();
    for(const x of ["AP / Radio","WLC","대역","정책 관측","관측 시각 KST","이력"]) {const th=node("th",x);th.scope="col";head.append(th);}
    const body=t.createTBody();
    for(const r of rows) {
      const tr=body.insertRow();
      tr.insertCell().append(button(r.ap_name || "Radio",()=>actions.radio(r.id),"radio-"+r.id));
      for(const x of [r.controller,r.band,risks[r.risk_status] || "미확인",time(r.observed_at)]) tr.insertCell().textContent=x??"미확인";
      const last=tr.insertCell();
      if(r.incident_id) last.append(button("장애 근거",()=>actions.incident(r.incident_id),"incident-"+r.incident_id));
      else last.textContent="연결 이력 없음";
    }
    wrap.append(t);box.append(wrap);return box;
  }
  function storage(info) {
    const dl=document.getElementById("desktop-storage");if(!dl) return;
    dl.replaceChildren();const bytes=v=>Number.isFinite(v)?number.format(Math.round(v/1048576))+" MiB":"미측정";
    definition(dl,"진단 이력 저장 위치",info?.path || info?.root || "확인 불가");
    definition(dl,"현재 파일 사용량",bytes(info?.used_bytes));
    definition(dl,"남은 디스크",bytes(info?.free_bytes));
    definition(dl,"예상 Radio 이력 용량",bytes(info?.estimated_bytes));
    definition(dl,"산정 기준",info?.estimate_basis || "현재 범위에 적용할 용량 자료가 없습니다.");
  }
  function renderView(parent,v,data,actions) {
    parent.replaceChildren();
    const k=data.kpis || {};
    const header = node("div",null,"panel-heading"), right=node("div",null,"panel-tools");
    header.append(node("h3",v==="noc"?"수집 및 무선 관측":v==="rf"?"RF 채널과 대역":"관측 요약"),right);
    if(v==="noc") {
      const b=button(document.fullscreenElement?"전체 화면 종료":"전체 화면", async()=>{
        try {
          if(document.fullscreenElement) await document.exitFullscreen();
          else await document.querySelector(".workspace-body").requestFullscreen();
        } catch {actions.notify("이 창에서는 전체 화면을 사용할 수 없습니다.");}
      },"fullscreen");
      right.append(button(actions.paused()?"화면 갱신 재개":"화면 갱신 일시 중지",actions.togglePause,"pause"),b);
    } else right.append(button("NOC 상황판 열기",()=>actions.navigate("noc"),"noc"));
    parent.append(header);
    const kpis=node("div",null,"kpis ui-kpis");
    const wlcCaption=actions.limited?"선택 범위의 출처":"동시 관측 "+measure(data.coherent_controllers)+" / 등록 "+measure(data.expected_controllers);
    const pubStatus=data.radio_observation?.publication?.status;
    const radioCaption=k.radios==null && pubStatus && pubStatus!=="ok" ? (radioObsLabels[pubStatus] || "확인 불가") : "필터 범위";
    kpis.append(kpi(actions.limited?"조건 일치 WLC":"등록 WLC",k.wlcs,wlcCaption),kpi("AP 인벤토리",k.aps,"확인된 물리 AP"),kpi("Radio",k.radios,radioCaption),
      clientCountKpi(k, data.client_count),kpi("확인 대상",k.attention,"정책 주의·위험",k.attention>0?"warn":""));
    parent.append(kpis);
    if(!data.available) {
      const reason = data.radio_observation?.publication?.reason;
      const statusText = pubStatus === "storage_failed"
        ? "진단 DB 저장 실패로 최신 게시를 제공할 수 없습니다. 이전 저장 이력의 관측 시각을 확인하세요. (실제 무선·장비 장애 판정 아님)"
        : "최근 게시를 확인할 수 없습니다" + (reason ? " (" + radioReasonLabel(reason) + ")" : "") + ". 표시된 이력의 관측 시각을 확인하세요. (실제 무선·장비 장애 판정 아님)";
      parent.append(node("p",statusText,"notice"));
    }
    const radioObsBox = radioObservationPanel(data.radio_observation);
    if (radioObsBox) parent.append(radioObsBox);
    const clientBox = clientCountPanel(data.client_count);
    if (clientBox) parent.append(clientBox);
    const grid=node("div",null,"ui-panels");
    if(v!=="rf") grid.append(controllers(data,actions.controller));
    const trend=panel("RF 품질 추세"), target=data.trend_radio;
    if(target?.id) {
      const selector=node("div",null,"panel-tools"), display=node("div"), label=node("p",(target.ap_name || "Radio")+" · "+(target.band || "대역 미확인")+" · "+(target.controller || "WLC 미확인"));
      const active=actions.hours(), choices=[[0.25,"15분"],[1,"1시간"],[3,"3시간"]];
      for(const [period,caption] of choices) {
        const b=button(caption,()=>actions.setHours(period),"period-"+period);b.setAttribute("aria-pressed",String(active===period));selector.append(b);
      }
      display.append(node("p","저장 이력 조회 중"));trend.append(label,selector,display);
      actions.trend(target,active,display);
    } else trend.append(node("p","선택 범위에 시계열을 연결할 수 있는 최근 Radio가 없습니다."));
    grid.append(trend);
    if(v!=="rf")grid.append(loads(data));
    grid.append(distribution("대역별 Radio 분포",data.rf?.bands,r=>r.band || "대역 미확인"));
    const channels=distribution("채널별 Radio 분포",data.rf?.channels,r=>(r.band || "대역 미확인")+" · "+(r.channel??"채널 미확인"));
    if(data.rf?.channels_truncated)channels.append(node("small","관측 수가 많은 채널부터 조회 상한까지 표시합니다."));
    grid.append(channels);
    parent.append(grid,riskTable(data.attention,actions));
    storage(data.storage);
  }
  function captureEvidence(info, callback) {
    const box=panel("근거 시점의 CLI 원문");
    const reasons={capture_not_retained:"해당 시점의 원문을 보관하고 있지 않습니다.",identity_unconfirmed:"같은 장비·Radio·수집 시점의 근거를 확인할 수 없습니다.",
      capture_scope_changed:"장비나 계정의 범위가 바뀌어 해당 원문을 열 수 없습니다.", service_capture_not_available:"이 수집 시점의 원문은 서비스에 보관되지 않았습니다.",revision_unavailable:"선택한 근거 버전은 보존 범위를 벗어났습니다."};
    if(info?.available && desktop && typeof window.localCapture?.openEvidence==="function") {
      const message=node("p"); const open=button("이 시점의 원문 열기",()=>{
        if(!window.localCapture.openEvidence(info)) message.textContent=reasons.capture_scope_changed;
      });
      box.append(node("p",(info.command || "")+" · "+time(info.observed_at)),open,message);
    } else box.append(node("p",reasons[info?.reason] || "이 시점에 열람 가능한 원문을 확인하지 못했습니다."));
    callback(box);
  }
  return {desktop,localResponse,detailHref,reportLink,renderView,storage,captureEvidence,time,
    radioObservationPanel,clientCountPanel,radioObservationText,radioAttestationText,radioReasonLabel,radioObsLabels};
})();
