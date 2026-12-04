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
    threshold_exceeded: "기준선 참고 임계치 초과",
    threshold_exceeded_partial_metrics: "기준선 참고 임계치 초과 (일부 지표 누락)",
    within_reference_thresholds: "유효 3개 지표 모두 기준선 이내 (현장 미검증 참고)",
    missing_metrics_not_assumed_normal: "일부 지표 누락 · 정상으로 간주하지 않음",
    all_metrics_missing: "사용률·간섭률·NF 유효 측정값 없음",
    no_observations_in_scope: "선택 범위에 저장된 Radio 관측 없음",
    field_approval_missing_or_expired: "현장 품질 승인 미구성 또는 만료로 정식 평가 보류",
    reciprocal_connected_aligned: "상호 CONNECTED 및 30초 정합 확인",
    peer_disagreement: "Peer 관측 상충 (보류)",
    membership_issue_observed: "멤버십 비정상 상태 관측 (보류)",
    time_unaligned: "시각 불일치 (>30초 · 보류)",
    unidirectional_only: "단방향 관측만 확인 (상호 확인 대기)",
    membership_stale_or_unconfirmed: "멤버십 유효기간(120초) 경과 또는 미확인",
    multi_cluster_separated: "다중 클러스터 분리 표시 (강제 합산 안 함)",
    partial_cluster_registration: "미등록 Peer 포함 (등록 소계와 클러스터 표 합계 분리)",
    conflicting_observations: "클러스터 출처 간 부하 수치 상충 (30초 공통 창)",
    total_mismatch: "부하 표 Total 합계와 행 합계 불일치",
    footer_missing: "부하 표 끝 Total 행 누락",
    table_missing: "클러스터 표 제목 누락 또는 중복",
    header_invalid: "클러스터 표 머리글/열 형식 미지원",
    member_ambiguous: "클러스터 self/peer 구성 또는 중복 IP 모호",
    row_invalid: "클러스터 데이터 행 형식 오류",
    member_set_mismatch: "부하 표와 멤버십 표의 WLC 구성 불일치",
    membership_missing: "멤버십 관측 미수집 (30초 정합 기준 없음)",
    membership_not_connected: "대표 WLC 자체 멤버십 미연결(CONNECTED 아님)",
    not_representative: "비대표 WLC (대표 WLC만 클러스터 부하 수집)",
    stale_or_expired: "부하 관측 유효기간(150초) 경과",
    not_connected: "SSH 미연결",
    filter_not_supported_for_cluster_load: "대역·검색·Radio 상태 필터에서는 클러스터 전체 AP/단말 부하를 분리 집계할 수 없음",
    verified_active_ap_owner_only: "검증된 Active 소유 AP만 중복 없이 보조 집계",
    incomplete_coverage: "일부 WLC의 최신 활성 AP 관측 누락으로 합계 보류",
    time_unaligned_sources: "WLC 간 활성 AP 관측 시각차 30초 초과로 합계 보류",
    single_controller_filter: "선택 WLC 필터 적용 (전체 합계 아님)",
    no_fresh_active_ap_observations: "유효한 show ap active details 관측 없음",
    publication_unavailable: "게시 갱신 지연 또는 중단",
    service_raw_ssid_bssid_not_published: "서비스 공개 관측에는 원시 SSID/BSSID가 게시되지 않음",
    no_cached_bss_observations: "로컬 캐시된 SSID/BSSID 관측 없음",
    no_cached_bss_for_ap: "이 AP의 캐시된 SSID/BSSID 관측 없음",
    stored_radio_without_verified_physical_ap_id: "저장된 Radio에 검증된 물리 AP 식별자(Wired MAC) 없음",
    desktop_cached_ap_without_verified_physical_mapping: "로컬 캐시 출처 AP 관측 (물리 AP 매핑 미확정)",
  };
  const crossCheckLabels = {
    confirmed: "상호 확인",
    peer_disagreement: "Peer 관측 상충",
    time_unaligned: "시각 불일치 (>30초)",
    self_only: "자체 관측만",
    peer_only: "Peer 관측만",
    issue_observed: "상태 이상 관측",
    not_observed: "미관측",
  };
  const obsAttentionLabels = {
    danger: "기준선 위험 참고",
    watch: "기준선 주의 참고",
    normal_reference: "기준선 이내 (참고)",
    incomplete: "일부 지표 누락 (정상 간주 안 함)",
    unmeasured: "지표 미측정",
    unavailable: "현재 관측 불가",
  };
  const metricFieldLabels = {utilization: "사용률", interference: "간섭률", noise: "NF"};
  function formatMissingMetrics(fields) {
    return (fields || []).map(f => metricFieldLabels[f] || f).join(", ");
  }
  function observationAttentionText(obsAtt) {
    if (!obsAtt || typeof obsAtt !== "object") return "관측 참고 미확인";
    const base = obsAttentionLabels[obsAtt.status] || "확인 불가";
    const triggers = (obsAtt.triggers || []).map(t => t.summary).join(" · ");
    const missing = formatMissingMetrics(obsAtt.missing_fields);
    const parts = [base];
    if (triggers) parts.push(triggers);
    if (missing) parts.push("누락: " + missing + " (정상 간주 안 함)");
    if (!triggers && !missing && obsAtt.reason && obsAtt.status !== "normal_reference") {
      parts.push(radioReasonLabel(obsAtt.reason));
    }
    return parts.join(" · ");
  }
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
    box.classList.add("wlc-cluster-panel");
    const topo = data.topology || {};
    const filterActive = Boolean(topo.filter_active);
    const allCtrls = data.controllers || [];
    if (allCtrls.length) {
      const noteText = filterActive
        ? "등록 WLC " + measure(data.controller_count ?? allCtrls.length) + "대 고정 표시 · 선택 범위 일치 " + measure((topo.matching_controllers || []).length) + "대 (관측 신선도·필터로 등록 카드를 숨기지 않습니다. 미확인·연결 끊김은 실제 장비 장애 판정이 아닙니다.)"
        : "등록 WLC " + measure(data.controller_count ?? allCtrls.length) + "대 고정 표시 (미확인·연결 끊김은 실제 장비 장애 판정이 아닙니다.)";
      box.append(node("p", noteText, "obs-note"));
      if (filterActive && !(topo.matching_controllers || []).length) {
        box.append(node("p", "이 범위에서 관측한 WLC가 없습니다. 아래 등록 WLC 카드는 고정 표시됩니다.", "obs-note"));
      }
    }
    for (const row of allCtrls) {
      const card=node("article",null,"controller-card");
      card.dataset.controller = row.id;
      card.dataset.filterMatch = row.matches_filter === false ? "false" : "true";
      const name=button(row.id,() => onSelect(row.id),"wlc-"+row.id);
      name.setAttribute("aria-label",row.id + " 관측 조회");
      const heading=node("h4"); heading.append(name);
      if (filterActive) {
        heading.append(node("span", row.matches_filter === false ? "범위 외" : "선택 범위", "card-scope-badge"));
      }
      card.append(heading);
      const idParts = [];
      if (row.hostname) idParts.push(row.hostname);
      if (row.management_ip) idParts.push(row.management_ip);
      if (idParts.length) card.append(node("p", idParts.join(" · "), "card-identity"));
      card.append(stateMark(row.status));
      const details=node("dl");
      if (row.ssh_connection?.label) definition(details,"SSH 연결",row.ssh_connection.label);
      definition(details,"CPU",measure(row.cpu,"%"));
      definition(details,"메모리",row.resource_collection?.memory_status==="not_collected" ? "미수집 (로컬)" : measure(row.memory,"%"));
      if (row.membership) {
        const roleText = row.membership.role ? " (" + row.membership.role + ")" : "";
        definition(details,"멤버십",stateLabel(row.membership.state || "unknown") + roleText);
      }
      if (row.cross_check) {
        definition(details,"교차 확인",crossCheckLabels[row.cross_check.status] || "미관측");
      }
      definition(details,"최근 수집 오류",row.recent_error || "보고 없음");
      definition(details,"마지막 성공",time(row.last_success_at));
      definition(details,"다음 예정",time(row.next_due_at));
      card.append(details); grid.append(card);
    }
    if (!grid.childElementCount) grid.append(node("p","이 범위에서 관측한 WLC가 없습니다."));
    if(data.controllers_truncated)grid.append(node("p","전체 "+data.controller_count+"대 중 "+data.controllers.length+"대를 표시합니다."));
    box.append(grid,node("h4","논리 멤버십"));

    const links = topo.links || [];
    const linked = node("ul",null,"logical-links");
    for (const edge of links) {
      if(edge.state === "connected_observed" && typeof edge.from==="string" && typeof edge.to==="string" && Number.isFinite(edge.observed_at)) {
        const link=node("li");
        link.append(node("span",edge.from,"member"),node("span","↔"),node("span",edge.to,"member"),node("small","현재 상호 확인 · "+time(edge.observed_at)));
        linked.append(link);
      }
    }
    const withheld = topo.withheld_links || [];
    const lastConfirmed = topo.last_confirmed_links || [];
    if (linked.childElementCount) box.append(linked);
    if (withheld.length) {
      box.append(node("h5","정합성 보류 / 상충 링크 (현재 연결 미확정)","link-subheading"));
      const list = node("ul",null,"logical-links logical-links-withheld");
      for (const edge of withheld) {
        const li = node("li");
        const suffix = Number.isFinite(edge.last_confirmed_at) ? " · 마지막 확인 " + time(edge.last_confirmed_at) : "";
        li.append(node("span",edge.from,"member"),node("span","↔"),node("span",edge.to,"member"),
          node("small",radioReasonLabel(edge.reason) + suffix));
        list.append(li);
      }
      box.append(list);
    }
    if (lastConfirmed.length) {
      box.append(node("h5","최근 확인 링크 (마지막 확인 / 현재 미확인)","link-subheading"));
      const list = node("ul",null,"logical-links logical-links-stale");
      for (const edge of lastConfirmed) {
        const li = node("li");
        li.append(node("span",edge.from,"member"),node("span","↔"),node("span",edge.to,"member"),
          node("small","마지막 확인 " + time(edge.last_confirmed_at) + " · 현재 미확인 (" + radioReasonLabel(edge.reason) + ")"));
        list.append(li);
      }
      box.append(list);
    }
    if (!linked.childElementCount && !withheld.length && !lastConfirmed.length) {
      box.append(node("p","현재 범위와 시각에서 확인된 WLC 간 연결이 없습니다."));
    }
    if (Number.isFinite(topo.unknown_member_observations) && topo.unknown_member_observations > 0) {
      box.append(node("p","미등록 Peer 관측 " + measure(topo.unknown_member_observations) + "건 감지됨 (임의 등록하지 않음).","obs-note"));
    }
    return box;
  }
  function pct(value) {
    return typeof value === "number" && Number.isFinite(value) ? number.format(value) + "%" : "미확인";
  }
  function countOrUnknown(value) {
    return typeof value === "number" && Number.isFinite(value) ? number.format(value) : "미확인";
  }
  function spreadText(spread, label) {
    if (!spread || !Number.isFinite(spread.spread)) return label + " 최대·최소 편차: 미확인";
    const hi = (spread.max_controllers || []).join(", ");
    const lo = (spread.min_controllers || []).join(", ");
    return label + " 편차 " + number.format(spread.spread) + " (최대 " + number.format(spread.max) +
      (hi ? " · " + hi : "") + " / 최소 " + number.format(spread.min) + (lo ? " · " + lo : "") + ")";
  }
  function loadTable(rows, {isFallback = false} = {}) {
    const wrap = node("div", null, "table-wrap"), t = node("table"), head = t.createTHead().insertRow();
    const cols = isFallback
      ? ["WLC", "Active 소유 AP", "비율", "Standby", "관측 시각 KST"]
      : ["WLC", "Active", "Active 비율", "Standby", "Standby 비율"];
    for (const h of cols) {
      const th = node("th", h); th.scope = "col"; head.append(th);
    }
    const body = t.createTBody();
    for (const row of rows || []) {
      const tr = body.insertRow();
      tr.insertCell().textContent = row.controller || "미확인";
      tr.insertCell().textContent = countOrUnknown(row.active);
      tr.insertCell().textContent = pct(row.active_share_percent);
      if (isFallback) {
        tr.insertCell().textContent = "미확인 (미추정)";
        tr.insertCell().textContent = time(row.observed_at);
      } else {
        tr.insertCell().textContent = countOrUnknown(row.standby);
        tr.insertCell().textContent = pct(row.standby_share_percent);
      }
    }
    wrap.append(t);
    return wrap;
  }
  function loadBlockMeta(entry, unitLabel) {
    const scopeLabels = {
      complete: "단일 클러스터 전체",
      partial_cluster_registration: "부분 등록 (미등록 Peer 포함)",
      multi_cluster: "다중 클러스터 분리",
      filtered_unsupported: "필터 범위 미지원",
      unknown: "범위 미확인",
    };
    const parts = [];
    if (entry.registration_scope) parts.push("범위: " + (scopeLabels[entry.registration_scope] || entry.registration_scope));
    if (entry.filter_scope === "single_controller" && entry.filter_controller) {
      parts.push("필터: " + entry.filter_controller + " (전체 클러스터 기준 비율)");
    }
    if (entry.source) parts.push("출처 WLC: " + entry.source);
    if (Number.isFinite(entry.observed_at)) parts.push("부하 관측: " + time(entry.observed_at));
    if (Number.isFinite(entry.membership_at)) parts.push("멤버십 정합: " + time(entry.membership_at));
    const totals = [];
    if (entry.registration_scope === "partial_cluster_registration") {
      totals.push("등록 WLC 소계 Active " + countOrUnknown(entry.registered_active_subtotal) + " / Standby " + countOrUnknown(entry.registered_standby_subtotal));
      totals.push("클러스터 표 전체 Total Active " + countOrUnknown(entry.cluster_total_active) + " / Standby " + countOrUnknown(entry.cluster_total_standby) +
        " (미등록 Peer " + number.format(entry.unregistered_member_count || 0) + "대 포함)");
    } else if (entry.filter_scope === "single_controller") {
      totals.push("선택 WLC Active " + countOrUnknown(entry.registered_active_subtotal) + " / Standby " + countOrUnknown(entry.registered_standby_subtotal));
      totals.push("클러스터 기준 합계 Active " + countOrUnknown(entry.cluster_total_active) + " / Standby " + countOrUnknown(entry.cluster_total_standby));
    } else if (entry.active_total != null || entry.standby_total != null) {
      totals.push("공식 Cluster Total (" + unitLabel + "): Active " + countOrUnknown(entry.active_total) + " / Standby " + countOrUnknown(entry.standby_total));
    }
    return {metaLine: parts.join(" · "), totalLine: totals.join(" | ")};
  }
  function loadDiagnosticsDetails(diags, unitLabel) {
    if (!Array.isArray(diags) || !diags.length) return null;
    const details = node("details", null, "load-diag-details");
    details.append(node("summary", unitLabel + " 클러스터 수집 진단 및 재시도 계획 (" + diags.length + "대)"));
    const wrap = node("div", null, "table-wrap"), t = node("table"), head = t.createTHead().insertRow();
    const cols = desktop ? ["WLC", "역할", "상태", "사유", "마지막 성공", "다음 예정", "원문"] : ["WLC", "역할", "상태", "사유", "마지막 성공", "다음 예정"];
    for (const h of cols) {
      const th = node("th", h); th.scope = "col"; head.append(th);
    }
    const body = t.createTBody();
    for (const d of diags) {
      const tr = body.insertRow();
      tr.insertCell().textContent = d.controller || "미확인";
      tr.insertCell().textContent = d.representative ? "대표" : "일반";
      tr.insertCell().append(stateMark(d.status === "success" ? "observed" : (d.status || "not_run")));
      tr.insertCell().textContent = radioReasonLabel(d.reason);
      tr.insertCell().textContent = time(d.last_success_at);
      tr.insertCell().textContent = time(d.next_due_at);
      if (desktop) {
        const cell = tr.insertCell();
        const cap = d.capture;
        if (cap && cap.availability === "available" && cap.snapshot_id && cap.run_id && Number.isSafeInteger(cap.captured_at)) {
          const btn = button("원문 보기", () => {
            window.localCapture?.openRecentCapture({
              owner: d.controller,
              command: d.command,
              label: unitLabel + " 클러스터 부하",
              snapshot_id: cap.snapshot_id,
              run_id: cap.run_id,
              captured_at: cap.captured_at,
            });
          });
          btn.className = "load-raw-open";
          cell.append(btn);
        } else {
          cell.textContent = cap?.availability === "revoked" ? "폐기됨" : cap?.availability === "evicted" ? "보관 한도" : "미보관";
        }
      }
    }
    wrap.append(t);
    details.append(wrap);
    return details;
  }
  function loads(data) {
    const box = panel("WLC별 부하 분포");
    box.classList.add("load-panel");
    const states = {
      unknown: "미확인",
      paused: "수집 일시 중지",
      time_unaligned: "시각 불일치 (>30초)",
      single_source: "단일 출처 (공식)",
      crosschecked: "교차 확인 (공식)",
      multi_cluster: "다중 클러스터 분리 (공식)",
      conflicting_observations: "출처 간 상충 (보류)",
      scope_unsupported: "선택 필터 미지원",
    };
    const categories = [["ap", "AP"], ["client", "단말"]];
    for (const [key, label] of categories) {
      const sec = node("div", null, "load-section");
      sec.dataset.loadKind = key;
      const load = data.load?.[key];
      const statusText = states[load?.status] || "미관측";
      sec.append(node("h4", label + " 부하 분포 · " + statusText));
      if (!load) {
        sec.append(node("p", "이 범위에 연결된 " + label + " 부하 자료가 없습니다."));
        box.append(sec);
        continue;
      }
      if (load.data_source === "cluster_load" && load.status === "multi_cluster") {
        sec.append(node("p", "다중 클러스터는 각 그룹별로 분리 표시하며 하나의 클러스터 합계로 강제 합산하지 않습니다.", "obs-note"));
        for (const g of load.groups || []) {
          const gBox = node("div", null, "load-group");
          gBox.dataset.groupId = g.group_id || "";
          gBox.append(node("h5", "클러스터 그룹 " + (g.group_id || "") + " (" + (g.controllers || []).join(", ") + ") · " + (states[g.status] || "미확인")));
          if ((g.rows || []).length) {
            const {metaLine, totalLine} = loadBlockMeta({...g, filter_scope: load.filter_scope, filter_controller: load.filter_controller}, label);
            if (totalLine) gBox.append(node("p", totalLine, "load-total"));
            gBox.append(loadTable(g.rows));
            if (g.registration_scope === "complete" && !g.is_filtered_slice) {
              gBox.append(node("p", spreadText(g.active_spread, "Active") + " · " + spreadText(g.standby_spread, "Standby"), "load-spread"));
            }
            if (metaLine) gBox.append(node("small", metaLine, "load-meta"));
          } else {
            gBox.append(node("p", "그룹 부하 미확인 · " + radioReasonLabel(g.reason), "obs-note"));
          }
          sec.append(gBox);
        }
      } else if (load.data_source === "cluster_load" && (load.rows || []).length) {
        const {metaLine, totalLine} = loadBlockMeta(load, label);
        if (totalLine) sec.append(node("p", totalLine, "load-total"));
        sec.append(loadTable(load.rows));
        if (load.registration_scope === "complete" && load.filter_scope !== "single_controller") {
          sec.append(node("p", spreadText(load.active_spread, "Active") + " · " + spreadText(load.standby_spread, "Standby"), "load-spread"));
        }
        if (metaLine) sec.append(node("small", metaLine, "load-meta"));
      } else {
        sec.append(node("p", "공식 cluster load 미확인 · 사유: " + radioReasonLabel(load.reason), "obs-note"));
        if (key === "ap" && load.fallback?.available && (load.fallback.rows || []).length) {
          const fb = load.fallback;
          const fbBox = node("div", null, "load-fallback");
          fbBox.append(
            node("h5", "보조 집계 · 검증된 Active 소유 AP (show ap active details)"),
            node("p", "공식 Cluster Total이 아니며 Standby AP 및 단말 수는 추정하지 않습니다. 서로 다른 출처·시각(30초 초과)이나 일부 WLC 누락 시 합계를 임의 산출하지 않습니다.", "obs-note")
          );
          if (fb.verified_active_total != null) {
            fbBox.append(node("p", "검증 Active 소유 AP 보조 합계: " + number.format(fb.verified_active_total) + "대 (" +
              number.format(fb.coverage) + "/" + number.format(fb.expected_controllers) + " WLC · 시각차 " +
              number.format(fb.time_span_seconds || 0) + "초 · 공식 Cluster Total 아님)", "load-total"));
          } else {
            fbBox.append(node("p", "보조 합계 보류 · " + radioReasonLabel(fb.total_withheld_reason) +
              " (" + number.format(fb.coverage) + "/" + number.format(fb.expected_controllers) + " WLC)", "load-total"));
          }
          fbBox.append(loadTable(fb.rows, {isFallback: true}));
          if (fb.aligned && fb.active_spread?.spread != null) {
            fbBox.append(node("p", spreadText(fb.active_spread, "Active 소유 AP (보조)") + " · Standby 편차: 미확인", "load-spread"));
          }
          if (fb.excluded_ambiguous_or_conflicting > 0) {
            fbBox.append(node("small", "소유권 충돌·식별 불가로 보조 집계에서 제외된 AP: " + number.format(fb.excluded_ambiguous_or_conflicting) + "건", "load-meta"));
          }
          sec.append(fbBox);
        }
        if (load.last_valid?.stale) {
          const lv = load.last_valid;
          const lvBox = node("div", null, "load-last-valid");
          lvBox.append(
            node("h5", "마지막 유효 공식 집계 · 갱신 지연 (이전 값 · 현재 확인 아님)"),
            node("p", "이전 유효 시점의 cluster load 기록입니다. 현재 시점 확정값으로 표시하지 않습니다.", "obs-note")
          );
          if (lv.registration_scope === "multi_cluster" && (lv.groups || []).length) {
            for (const g of lv.groups) {
              if (!(g.rows || []).length) continue;
              const {metaLine, totalLine} = loadBlockMeta(g, label);
              lvBox.append(node("p", "그룹 " + (g.group_id || "") + ": " + (totalLine || ""), "load-total"));
              lvBox.append(loadTable(g.rows));
              if (metaLine) lvBox.append(node("small", metaLine, "load-meta"));
            }
          } else if ((lv.rows || []).length) {
            const {metaLine, totalLine} = loadBlockMeta(lv, label);
            if (totalLine) lvBox.append(node("p", totalLine, "load-total"));
            lvBox.append(loadTable(lv.rows));
            if (metaLine) lvBox.append(node("small", metaLine, "load-meta"));
          }
          sec.append(lvBox);
        }
      }
      const diagNode = loadDiagnosticsDetails(load.command_diagnostics, label);
      if (diagNode) sec.append(diagNode);
      box.append(sec);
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
  const risks={WATCH:"주의 관측",DETECTED:"최초 위험",PERSISTENT:"지속 위험",RECOVERING:"회복 관측 중",
    UNKNOWN:"미검증",NORMAL:"정책 정상 범위",RESOLVED:"RF 정책 정상화"};
  function attentionKpi(k, ra) {
    const obs = ra?.observation_candidates;
    const att = ra?.attested_policy;
    if (!obs && !att) {
      return kpi("확인 대상", k.attention, "정책 주의·위험", k.attention > 0 ? "warn" : "");
    }
    if (att && att.assessed_rows > 0) {
      let caption = "현장 승인 정식 평가 (" + measure(att.assessed_rows) + "/" + measure(att.scope_rows) + " 평가)";
      if (obs && obs.candidate_total != null) {
        caption += " · 관측 참고 후보 " + measure(obs.candidate_total) + "건";
      }
      return kpi("확인 대상", att.candidate_total, caption, (att.candidate_total || 0) > 0 ? "warn" : "");
    }
    if (obs && obs.candidate_total != null) {
      let caption = "현장 미승인 · 기준선 참고 (" + measure(obs.evaluated_rows) + "/" + measure(obs.scope_rows) + " 평가";
      if (obs.candidate_total > 0) {
        caption += " · 위험 " + measure(obs.danger_count) + "/주의 " + measure(obs.watch_count);
      } else {
        caption += " · 임계치 초과 없음";
      }
      if (obs.coverage_status === "partial") caption += " · 부분 범위";
      caption += ") · 정식 평가 미승인";
      return kpi("확인 대상 (관측 참고)", "참고 " + measure(obs.candidate_total), caption, obs.candidate_total > 0 ? "warn" : "", true);
    }
    const reasonText = obs?.reason ? radioReasonLabel(obs.reason) : "정책 주의·위험";
    return kpi("확인 대상", null, reasonText);
  }
  function riskTable(rows, actions, ra) {
    const box = panel("우선 확인 대상");
    box.classList.add("radio-attention-panel");
    const obs = ra?.observation_candidates;
    const att = ra?.attested_policy;

    if (obs) {
      const obsSec = node("div", null, "attention-section attention-observation");
      obsSec.append(
        node("h4", "관측 기반 확인 후보 (현장 미검증 기준선 참고)"),
        node("p", "기준선 사용률 50/75% · 간섭률 10/30% · NF >-90/>-80 dBm 기준 참고 지표입니다. 정식 품질 점수·장애 이력(Incident)·원인 확정·자동 정밀 조회를 생성하지 않으며, 누락된 필드는 정상으로 간주하지 않습니다.", "obs-note")
      );
      let summaryText;
      if (obs.candidate_total == null) {
        summaryText = "확인 후보: 미측정 · " + radioReasonLabel(obs.reason) + " (범위 " + measure(obs.scope_rows) + "개 중 평가 " + measure(obs.evaluated_rows) + " · 완전 " + measure(obs.complete_metric_rows) + " · 부분 " + measure(obs.partial_metric_rows) + " · 미측정 " + measure(obs.unmeasured_rows) + " · 미확인 " + measure(obs.unavailable_rows) + ")";
      } else {
        summaryText = "확인 후보 합계: " + measure(obs.candidate_total) + "건" +
          (obs.truncated ? " (최대 " + measure(obs.display_limit) + "건 표시)" : "") +
          " · 위험 참고 " + measure(obs.danger_count) + " / 주의 참고 " + measure(obs.watch_count) +
          " · 평가 범위 " + measure(obs.evaluated_rows) + "/" + measure(obs.scope_rows) +
          " (완전 " + measure(obs.complete_metric_rows) + " · 부분 " + measure(obs.partial_metric_rows) +
          (obs.unmeasured_rows ? " · 미측정 " + measure(obs.unmeasured_rows) : "") +
          (obs.unavailable_rows ? " · 미확인 " + measure(obs.unavailable_rows) : "") + ")";
      }
      obsSec.append(node("p", summaryText, "attention-summary"));

      if ((obs.items || []).length) {
        const wrap = node("div", null, "table-wrap"), t = node("table"), head = t.createTHead().insertRow();
        for (const x of ["AP / Radio", "WLC", "대역", "참고 등급", "근거 지표", "관측 시각 KST", "정식 평가"]) {
          const th = node("th", x); th.scope = "col"; head.append(th);
        }
        const body = t.createTBody();
        for (const r of obs.items) {
          const tr = body.insertRow();
          tr.insertCell().append(button(r.ap_name || "Radio", () => actions.radio(r.id), "obs-radio-" + r.id));
          tr.insertCell().textContent = r.controller ?? "미확인";
          tr.insertCell().textContent = r.band ?? "미확인";
          const badge = node("span", obsAttentionLabels[r.status] || r.status, "attention-badge");
          badge.dataset.level = r.status;
          tr.insertCell().append(badge);
          const triggerText = (r.triggers || []).map(x => x.summary).join(" · ");
          const missingText = r.partial_metrics ? " · 누락(" + formatMissingMetrics(r.missing_fields) + ", 정상 간주 안 함)" : "";
          tr.insertCell().textContent = (triggerText || "미확인") + missingText;
          tr.insertCell().textContent = time(r.observed_at);
          tr.insertCell().textContent = r.attestation_status === "attested"
            ? ("현장 승인 · " + (risks[r.risk_status] || r.risk_status))
            : "현장 미승인";
        }
        wrap.append(t);
        obsSec.append(wrap);
      } else if (obs.candidate_total === 0) {
        obsSec.append(node("p", "완전 평가된 " + measure(obs.complete_metric_rows) + "개 Radio 모두 기준선 임계치 이내입니다 (확인 후보 0건 · 현장 미검증 참고)." + (obs.coverage_status === "partial" ? " 일부 Radio는 미확인 또는 지표 누락 상태입니다." : "")));
      } else {
        obsSec.append(node("p", "현재 범위에서 기준선 참고 확인 후보를 산출할 수 없습니다 (" + radioReasonLabel(obs.reason) + ")."));
      }
      box.append(obsSec);
    }

    const attSec = node("div", null, "attention-section attention-attested");
    if (att) {
      attSec.append(node("h4", "현장 승인 정식 확인 대상 (정책 평가)"));
      const attSummary = att.assessed_rows > 0
        ? ("정식 확인 대상 합계: " + measure(att.candidate_total) + "건" +
            (att.truncated ? " (최대 " + measure(att.display_limit) + "건 표시)" : "") +
            " · 승인 평가 " + measure(att.assessed_rows) + "/" + measure(att.scope_rows) +
            (att.unattested_rows ? " · 미승인 " + measure(att.unattested_rows) : ""))
        : ("정식 평가 대상 없음 · " + radioReasonLabel(att.reason) + " (범위 " + measure(att.scope_rows) + "개 · 승인 평가 0개)");
      attSec.append(node("p", attSummary, "attention-summary"));
    }
    const attestedRows = (att?.items && att.items.length) ? att.items : (rows || []);
    if (!attestedRows.length) {
      attSec.append(node("p", "이 범위에서 우선 확인할 현장 승인 정책 관측이 없습니다."));
    } else {
      const wrap = node("div", null, "table-wrap"), t = node("table"), head = t.createTHead().insertRow();
      for (const x of ["AP / Radio", "WLC", "대역", "정책 관측", "관측 시각 KST", "이력"]) {
        const th = node("th", x); th.scope = "col"; head.append(th);
      }
      const body = t.createTBody();
      for (const r of attestedRows) {
        const tr = body.insertRow();
        tr.insertCell().append(button(r.ap_name || "Radio", () => actions.radio(r.id), "radio-" + r.id));
        for (const x of [r.controller, r.band, risks[r.risk_status] || "미확인", time(r.observed_at)]) tr.insertCell().textContent = x ?? "미확인";
        const last = tr.insertCell();
        if (r.incident_id) last.append(button("장애 근거", () => actions.incident(r.incident_id), "incident-" + r.incident_id));
        else last.textContent = "연결 이력 없음";
      }
      wrap.append(t);
      attSec.append(wrap);
    }
    box.append(attSec);
    return box;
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
    } else {
      if (actions.diagnostics) right.append(button("수집 진단", () => actions.diagnostics(), "open-diagnostics"));
      right.append(button("NOC 상황판 열기",()=>actions.navigate("noc"),"noc"));
    }
    parent.append(header);
    const kpis=node("div",null,"kpis ui-kpis");
    const wlcCaption=actions.limited?"선택 범위의 출처":"동시 관측 "+measure(data.coherent_controllers)+" / 등록 "+measure(data.expected_controllers);
    const pubStatus=data.radio_observation?.publication?.status;
    const radioCaption=k.radios==null && pubStatus && pubStatus!=="ok" ? (radioObsLabels[pubStatus] || "확인 불가") : "필터 범위";
    kpis.append(kpi(actions.limited?"조건 일치 WLC":"등록 WLC",k.wlcs,wlcCaption),kpi("AP 인벤토리",k.aps,"확인된 물리 AP"),kpi("Radio",k.radios,radioCaption),
      clientCountKpi(k, data.client_count),attentionKpi(k, data.radio_attention));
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
    parent.append(grid,riskTable(data.attention,actions,data.radio_attention));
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
    return {
      desktop, localResponse, detailHref, reportLink, renderView, storage, captureEvidence, time,
      measure, countOrUnknown, pct, node, button, stateMark, stateLabel, loads,
      radioObservationPanel, clientCountPanel, radioObservationText, radioAttestationText,
      observationAttentionText, radioReasonLabel, radioObsLabels, crossCheckLabels,
    };
})();
