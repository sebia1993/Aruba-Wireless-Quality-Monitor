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
  const readRequests = new Map();
  // Guard the body as well as the headers. Callers retain their own stale-view check.
  function guardRead(key, read) {
    const pending = readRequests.get(key);
    if (pending) return pending;
    if (readRequests.size >= 32) return Promise.reject(Error("조회가 많습니다. 잠시 후 다시 시도하세요."));
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 10000);
    const result = Promise.resolve().then(() => read(controller.signal)).finally(() => {
      clearTimeout(timer);
      readRequests.delete(key);
    });
    readRequests.set(key, result);
    return result;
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
    const item = node("button",null,"ui-kpi");
    item.type = "button";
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
    attested: "현장 검증 평가",
    aos8_observed: "자동 평가 · 현장 미검증",
    unattested: "현장 미검증",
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
    database_integrity_failed: "진단 DB 무결성 검사 실패. 기존 DB를 보존하고 복구 절차를 확인하세요.",
    future_database_schema: "더 최신 버전의 AWQM으로 생성된 데이터베이스입니다. 최신 AWQM.exe로 실행하세요.",
    db_commit_failed: "진단 DB 커밋 실패",
    publication_expired: "대시보드 게시 주기(20초) 초과",
    never_published: "초기 게시 대기",
    candidate_period_unconfirmed: "해당 관측의 실효 수집 주기 미확인",
    candidate_period_elapsed: "해당 관측의 수집 주기 3회 경과",
    stale_or_unconfirmed: "이전 저장 관측 (현재 갱신 미확인)",
    field_approval_missing: "현재 품질 평가 근거 없음",
    field_approval_expired: "현장 검증 유효기간 만료",
    strict_window_elapsed: "엄격 분석 시간창 경과",
    approved: "현장 검증 유효",
    aos8_observed: "현재 AOS 8 관측값 기반 자동 평가 · 현장 미검증",
    TABLE_SHADOW_MISMATCH:"두 파서의 표 해석이 다름", TABLE_ROW_COUNT_MISMATCH: "합계와 수신 행 수 불일치",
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
    field_approval_missing_or_expired: "현재 평가 가능한 Radio 없음",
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
    membership_stale: "멤버십 유효기간 만료 (기존 확인 이력만 읽기 전용 유지)",
    unregistered_cluster_peers: "미등록 클러스터 Peer 존재 (등록 WLC만 집계)",
    self_address_mismatch: "클러스터 자체 IP와 등록 IP 불일치 (alias 미구성)",
    duplicate_address_alias: "중복 관리 IP 또는 alias 충돌",
    peer_address_conflict: "Peer 주소 매핑 충돌",
    one_way_peer: "단방향 Peer 보고 (상호 확인 보류)",
    single_report_only: "단독 WLC 보고 (2대 이상 클러스터 미확인)",
    peer_unresponsive: "동료 WLC 응답 미수신 (상호 확인 대기)",
    peer_unconfirmed: "동료 WLC 멤버십 미확정",
    self_not_connected: "자체 클러스터 상태 CONNECTED 아님",
    membership_unconfirmed: "클러스터 멤버십 미확정",
    raw_retired_hourly_boundary_required: "원본 7일 만료 구간 포함 (1시간/1일 집계 경계 기준 조회 권장)",
    RESPONSE_EMPTY: "장비 응답이 비어 있음",
    RESPONSE_INVALID: "응답 크기 또는 자료형 오류",
    CLI_ERROR_RESPONSE: "CLI 오류 응답",
    PAGING_INCOMPLETE: "페이지 표시 또는 제어문자가 남음",
    TABLE_TITLE_MISSING: "예상 표 제목 없음",
    TABLE_TITLE_AMBIGUOUS: "반복 표의 연속성 미확인",
    TABLE_HEADER_MISMATCH: "반복 머리글의 열 구조 불일치",
    TABLE_ROW_LAYOUT: "데이터 행 줄바꿈 또는 예상 밖의 구분선",
    TABLE_FOOTER_AMBIGUOUS: "표 끝의 합계가 여러 번 나타남",
    MULTIPLE_TABLE_BLOCKS: "여러 표 구획 감지",
    UNEXPECTED_TRAILING_DATA: "알려진 범례·부가 통계 외의 데이터 감지",
    TABLE_LEGEND_UNSUPPORTED: "미지원 범례 구조 감지",
    CLI_BOUNDARY_UNCONFIRMED: "명령 응답 경계 미확인",
    FIELD_INVALID: "필드 값 또는 단위를 해석할 수 없음",
    AMBIGUOUS_COLUMN_BOUNDARY: "열 경계 불명확",
    SCHEMA_VALIDATION_FAILED: "표에서 유효한 레코드를 변환할 수 없음",
    PROMPT_TRUNCATION_SUSPECTED: "명령 응답이 프롬프트 경계에서 끊긴 것으로 추정",
    observed: "관측 성공",
    delayed: "갱신 지연",
    failed: "수집 실패",
    protection_withheld: "보호 보류",
    not_run: "미실행",
    unidentified: "식별 불가",
    storage_failed: "저장 실패",
    publication_delayed: "게시 지연",
    parsed: "조회 성공",
    success: "조회 성공",
    disabled: "수집 비활성화",
    configuration_unavailable: "설정 확인 불가",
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
    if (typeof code !== "string" || !code) return "세부 사유 미확인";
    if (Object.hasOwn(radioReasonLabels,code)) return radioReasonLabels[code];
    return /^[A-Za-z][A-Za-z0-9_]{0,63}$/.test(code) ? "세부 사유 미확인 ("+code+")" : "세부 사유 미확인";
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
  function clientQualityText(row) {
    if (row?.scope === "aos8_observed_client_table") return "자동 관측 · 현장 미검증";
    if (row?.scope === "locally_attested_client_table") return "현장 검증 관측";
    return "검증 상태 미확인";
  }
  function radioAttestationText(row) {
    const status = row?.attestation_status || (row?.quality === "local_operator_attested" ? "attested" : row?.quality === "aos8_observed" ? "aos8_observed" : "unattested");
    const base = radioAttestLabels[status] || "현장 미검증";
    const reason = row?.attestation_reason;
    if (status === "unattested" && reason === "field_approval_expired") return base + " · 검증 기간 만료";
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
    box.append(node("p", "관측 성공과 품질 평가는 별도 집계입니다. 자동 평가는 현장 미검증 상태입니다. 화면 표시·수집·게시 지연은 실제 무선 또는 장비 장애 판정이 아닙니다.", "obs-note"));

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
      "자동 평가 " + measure(rAttCounts.aos8_observed || 0) + " · 현장 검증 평가 " + measure(rAttCounts.attested || 0) + " · 평가 근거 없음 " + measure(rAttCounts.unattested || 0) + " · 평가 보류 " + measure(rAttCounts.not_evaluated || 0)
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
      window.AwqmDiagnosticDom?.configureTable?.(t,"overview-radio");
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
      window.AwqmDiagnosticDom?.configureTable?.(t,"overview-unidentified");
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
      window.AwqmDiagnosticDom?.configureTable?.(t,"overview-clients");
      box.append(wrap);
    }
    return box;
  }
  function stateLabel(state) {
    const local=["수집 대기","연결 중","조회 중","연결 성공","정상 관측","점검 중지","미연결","조회 실패","SSH 연결 실패","SSH 알고리즘 불일치","SSH 종료 확인 실패","부분 관측"];
    if(local.includes(state))return state;
    if(radioObsLabels[state])return radioObsLabels[state];
    return ({self_only:"자체 관측",peer_only:"Peer 관측",peer_disagreement:"Peer 관측 상충",time_unaligned:"시각 불일치",peer_issue_observed:"Peer 상태 확인 필요",self_issue_observed:"자체 상태 확인 필요",connected_observed:"멤버십 관측",running:"점검 중",observed:"최근 관측",fresh:"최근 관측",stale:"갱신 지연",partial:"부분 관측",error:"수집 오류",offline:"연결 중단",
      unavailable:"미관측",unknown:"미확인",pending:"첫 수집 대기",stopped:"점검 중지",collecting:"갱신 중",
      unobserved:"미관측",unverified:"미검증",stale_or_unconfirmed:"오래됨 / 확인 불가"})[state] || "확인 불가";
  }
  function stateMark(state) {
    const span=node("span",stateLabel(state),"observation-state");
    span.dataset.tone=["observed","fresh","connected_observed","연결 성공","정상 관측"].includes(state) ? "good" : ["partial","error","stale","offline","delayed","failed","protection_withheld","permission_denied","unidentified","storage_failed","publication_delayed","조회 실패","SSH 연결 실패","SSH 알고리즘 불일치","SSH 종료 확인 실패","부분 관측"].includes(state) ? "warn":"";
    return span;
  }
  function panel(title) {
    const box=node("section",null,"ui-panel"); box.append(node("h3",title)); return box;
  }
  function definition(parent,label,value) {parent.append(node("dt",label),node("dd",value));}
  // A peer is current only after the server's reciprocal, 30-second check.
  // Keep historical and withheld evidence disjoint from confirmed components.
  function topologyIndex(data) {
    const topo = data.topology || {}, rows = new Map(), pairs = new Map();
    for (const row of data.controllers || topo.nodes || []) {
      if (typeof row?.id === "string" && row.id.trim() && !rows.has(row.id)) rows.set(row.id, row);
    }
    const add = (edges, kind) => {
      for (const edge of edges || []) {
        if (!rows.has(edge?.from) || !rows.has(edge?.to) || edge.from === edge.to) continue;
        if (kind === "current" && (data.available !== true || data.paused || edge.current_confirmed === false ||
            edge.state !== "connected_observed" || !Number.isFinite(edge.observed_at))) continue;
        const key = JSON.stringify([edge.from, edge.to].sort());
        if (!pairs.has(key)) pairs.set(key, {...edge, kind});
      }
    };
    add(topo.links, "current");
    add(topo.withheld_links, "held");
    add(topo.last_confirmed_links, "previous");
    return {rows, edges: [...pairs.values()]};
  }
  const byId = (a,b) => a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
  function observedRole(row, fallback="역할 미확인") {
    return row.membership?.role_conflicts?.length ? "역할 상충" : roleOf(row) || fallback;
  }
  function roleOf(row) {
    return roleLabel(row.membership?.role);
  }
  function roleLabel(value) {
    const role = String(value || "").toLowerCase();
    return role === "leader" ? "Leader" : role === "member" ? "Member" : "";
  }
  function controllerGroups(data, index=topologyIndex(data)) {
    const {rows, edges} = index, groups = [], assigned = new Map(), configs = new Map();
    const graph = new Map([...rows.keys()].map(id => [id, []]));
    for (const row of rows.values()) {
      const cfg = row.display_group;
      if (!cfg?.id) continue;
      const key = cfg.type + "/" + cfg.id;
      if (!configs.has(key)) configs.set(key, []);
      configs.get(key).push(row);
    }
    function group(type, members) {
      members.sort(byId);
      const g = {type, rows:members, id:members[0].id, confirmed:0, held:0, conflicts:0, internalHeld:0};
      groups.push(g);
      for (const row of members) assigned.set(row.id,g);
    }
    function components(kind, type) {
      for (const adjacent of graph.values()) adjacent.length = 0;
      for (const edge of edges) {
        if (edge.kind !== kind || assigned.has(edge.from) || assigned.has(edge.to)) continue;
        graph.get(edge.from).push(edge.to);
        graph.get(edge.to).push(edge.from);
      }
      for (const [id, adjacent] of graph) {
        if (!adjacent.length || assigned.has(id)) continue;
        const ids = new Set([id]);
        for (const member of ids) for (const peer of graph.get(member)) ids.add(peer);
        group(type, [...ids].map(key => rows.get(key)));
      }
    }
    components("current", "cluster");
    // Retained evidence is for card membership only, not connected-link counts.
    // Never bridge established groups on a historical edge or hide observed conflicts.
    if (data.available === true && !data.paused) {
      const choices = new Map(), bad = new Set();
      for (const edge of edges) {
        if (["peer_disagreement","membership_issue_observed"].includes(edge.reason)) {
          bad.add(edge.from); bad.add(edge.to);
        }
        if (edge.kind === "current" || !["time_unaligned","unidirectional_only","membership_stale_or_unconfirmed"].includes(edge.reason)) continue;
        for (const [id, peer] of [[edge.from,edge.to],[edge.to,edge.from]]) {
          const g = assigned.get(peer), row = rows.get(id), target = rows.get(peer);
          if (!g || assigned.has(id) || g.type !== "cluster") continue;
          const a = row.display_group, b = target.display_group;
          const configured = a?.type === "cluster" && b?.type === "cluster" && a.id === b.id;
          if ((a || b) && !configured) continue;
          if (!edge.retain_display_membership && !(configured && edge.kind === "held")) continue;
          if (["peer_disagreement","self_issue_observed","peer_issue_observed"].includes(row.membership?.state)) continue;
          const entries = choices.get(id) || new Map();
          const label = edge.reason === "time_unaligned" ? "시각 재정렬 중" : "교차 확인 대기";
          if (label === "시각 재정렬 중" || !entries.has(g)) entries.set(g,label);
          choices.set(id,entries);
        }
      }
      for (const [id, candidates] of choices) {
        if (candidates.size !== 1 || bad.has(id)) continue;
        const [[g, label]] = candidates;
        g.rows.push(rows.get(id)); g.rows.sort(byId);
        (g.retained ||= new Map()).set(id,label);
        assigned.set(id,g);
      }
    }
    for (const members of configs.values()) {
      if (members[0].display_group.type !== "ha") continue;
      const remaining = members.filter(r => !assigned.has(r.id));
      if (remaining.length) group("ha", remaining);
    }
    // A held edge may describe a candidate, never a bridge into either type above.
    components("held", "candidate");
    for (const row of rows.values()) if (!assigned.has(row.id)) group("single", [row]);
    for (const edge of edges) {
      const a = assigned.get(edge.from), b = assigned.get(edge.to);
      if (edge.kind === "current") a.confirmed++;
      if (edge.kind !== "held") continue;
      for (const g of new Set([a,b])) {
        if (edge.reason === "peer_disagreement") g.conflicts++;
        else g.held++;
        if (a === b) g.internalHeld++;
      }
    }
    for (const g of groups) {
      const members = g.rows, n = members.length, cfg = members[0].display_group;
      const cluster = g.type === "cluster", ha = g.type === "ha";
      const aligned = cfg && cfg.type === g.type && configs.get(cfg.type + "/" + cfg.id)?.length === n &&
        members.every(r => r.display_group?.id === cfg.id && r.display_group.type === cfg.type && r.display_group.name === cfg.name);
      g.name = aligned ? (cfg.name || cfg.id) : ({cluster:"클러스터", candidate:"구성 후보", single:"미소속", ha:"HA"})[g.type] + " · " + g.id;
      g.configIssue = Boolean(members.some(r => r.display_group) && !aligned);
      g.possible = cluster || g.type === "candidate" ? n * (n-1) / 2 : 0;
      g.missing = Math.max(0, g.possible - g.confirmed - g.internalHeld);
      if (ha) {
        const roles = members.map(r => r.display_group.role);
        if (n !== 2 || !roles.includes("Active") || !roles.includes("Standby")) g.configIssue = true;
        if (!g.configIssue) members.sort((a,b) => Number(b.display_group.role === "Active") - Number(a.display_group.role === "Active"));
      }
      const conflicting = members.some(r => r.membership?.role_conflicts?.length);
      if (conflicting) g.roleIssue = "역할 상충";
      if (cluster) {
        const leaders = members.filter(r => roleOf(r) === "Leader");
        g.multipleLeaders = leaders.length > 1;
        if (g.multipleLeaders) g.roleIssue = "역할 상충";
        else if (!conflicting) g.roleIssue = leaders.length !== 1 || members.some(r => !roleOf(r)) ? "역할 미확인" : "";
        if (leaders.length === 1 && !leaders[0].membership?.role_conflicts?.length)
          members.sort((a,b) => Number(b === leaders[0]) - Number(a === leaders[0]));
      }
      g.review = Boolean(g.configIssue || g.roleIssue || g.missing || g.held || g.conflicts ||
        members.some(r => r.recent_error || r.membership?.unknown_peer_count || cardState(r,data).tone === "warn"));
      g.rank = g.review ? 0 : cluster ? 1 : ha ? 2 : 3;
    }
    return groups.sort((a,b) => a.rank - b.rank || byId(a,b));
  }
  function cardState(row, data) {
    const ssh = row.ssh_connection?.status;
    if (data.paused || ssh === "paused") return {text:"일시 중지",tone:"warn"};
    if (ssh === "auth_blocked") return {text:"인증 보류",tone:"warn"};
    if (ssh === "reconnecting") return {text:"재연결 중",tone:"warn"};
    if (ssh === "disconnected") return {text:"SSH 중단",tone:"warn"};
    if (row.radio_db_status === "commit_failed") return {text:"저장 실패",tone:"warn"};
    if (data.available === false) return {text:data.published_at ? "게시 지연" : "수집 대기",tone:"warn"};
    if (row.resource_collection?.cpu_status === "stale" || row.resource_collection?.memory_status === "stale")
      return {text:"자원 지연",tone:"warn"};
    if (row.membership?.state === "peer_disagreement") return {text:"피어 상충",tone:"warn"};
    if (row.status === "조회 완료") return {text:"조회 완료",tone:"good"};
    if (row.status === "일부 조회 · 명령 결과 확인") return {text:"일부 조회",tone:"warn"};
    if (row.status === "조회 완료 · 관측 행 없음") return {text:"관측 없음",tone:""};
    if (row.status?.startsWith("CPU 보호")) return {text:"CPU 보호",tone:"warn"};
    if (row.recent_error) return {text:"오류 기록",tone:"warn"};
    if (["observed","fresh","정상 관측"].includes(row.status)) return {text:"관측",tone:"good"};
    if (row.status === "connected_observed") return {text:"멤버십",tone:"good"};
    if (ssh === "connected" && row.status === "unknown") return {text:"SSH 연결",tone:""};
    return {text:stateLabel(row.status), tone:["unknown","pending","수집 대기"].includes(row.status) ? "" : "warn"};
  }
  function groupSummary(g) {
    const parts = [];
    if (g.type === "cluster" || g.type === "candidate") parts.push("피어 확인 " + g.confirmed + "/" + g.possible);
    if (g.type === "ha") parts.push("실제 역할·전환 미확인");
    if (g.type === "single") parts.push("소속 미확인");
    if (g.held) parts.push("보류 " + g.held);
    if (g.conflicts) parts.push("상충 " + g.conflicts);
    if (g.missing) parts.push("미관측 " + g.missing);
    if (g.roleIssue) parts.push(g.roleIssue);
    if (g.configIssue) parts.push(g.type === "ha" ? "설정 검토" : "설정 상충");
    return parts.join(" · ");
  }
  function controllerSnapshot(row, data) {
    const find = items => items?.find(item => item.controller === row.id);
    function load(kind) {
      const block = data.load?.[kind];
      if (block?.data_source === "cluster_load") {
        for (const section of block.status === "multi_cluster" ? block.groups || [] : [block]) {
          const item = find(section.rows);
          if (item) return {...item, official:true, data_source:"cluster_load", observed_at:section.observed_at};
        }
      }
      const active = block?.fallback?.available && find(block.fallback.rows);
      if (active) return {...active, standby:null, official:false, data_source:"active_ap_fallback"};
      return {data_source:"unavailable",reason:block?.reason || "not_run"};
    }
    return {...row, radio_observation:find(data.radio_observation?.controllers?.items),
      client_count:find(data.client_count?.controllers), ap_load:load("ap"), client_load:load("client")};
  }
  function controllerDetail(row, data) {
    const box = node("div",null,"wlc-peer-detail");
    if (!data) return box;
    const index = topologyIndex(data), current = index.rows.get(row.id);
    if (!current) return box;
    const g = controllerGroups(data,index).find(group => group.rows.some(r => r.id === row.id));
    const cfg = current.display_group;
    box.append(node("h4","논리 멤버십 · " + g.name),node("p",groupSummary(g)));
    if (cfg) box.append(node("p","사용자 설정 · " + (cfg.name || cfg.id) + (cfg.type === "ha"
      ? " · 설정상 " + (cfg.role || "역할 미지정") + " · 실제 HA 역할 및 전환 미확인" : " · 클러스터 표시명")));
    box.append(node("p","게시 시각 " + time(data.published_at) + " · 멤버십 마지막 성공 " + time(current.membership?.last_success_at)));
    for (const target of index.rows.values()) {
      for (const evidence of target.membership?.role_conflicts || []) {
        if (target.id !== row.id && evidence.observer !== row.id) continue;
        box.append(node("p", "역할 상충 · " + target.id + " 자체 보고 " + roleOf(target) +
          " (" + time(target.membership.observed_at) + ") · " + evidence.observer + " 보고 " +
          roleLabel(evidence.role) + " (" + time(evidence.observed_at) + ") · 연결 상태와 별도", "warn"));
      }
    }
    const stale = ["cpu","memory"].filter(key => current.resource_collection?.[key + "_status"] === "stale");
    if (stale.length) box.append(node("p",stale.map(k => k === "cpu" ? "CPU" : "메모리").join(" · ") +
      " 갱신 지연 · 이전 관측은 현재값으로 사용할 수 없습니다.","warn"));
    const peers = new Map();
    if (["cluster","candidate"].includes(g.type)) {
      for (const peer of g.rows) if (peer.id !== row.id) peers.set(peer.id,null);
    }
    for (const edge of index.edges) {
      if (edge.from === row.id || edge.to === row.id) peers.set(edge.from === row.id ? edge.to : edge.from,edge);
    }
    if (!peers.size) { box.append(node("p","현재 확인할 수 있는 피어 근거가 없습니다.")); return box; }
    const wrap = node("div",null,"table-wrap"), t = node("table"), head = t.createTHead().insertRow();
    for (const label of ["상대 WLC","피어 상태","관측 / 마지막 확인 시각","사유"]) {
      const th = node("th",label); th.scope="col"; head.append(th);
    }
    const body = t.createTBody();
    for (const [id,edge] of peers) {
      const status = !edge ? "미관측" : edge.kind === "current" ? "상호 확인" : edge.kind === "previous" ? "과거 확인 · 현재 미확인" :
        edge.reason === "peer_disagreement" ? "상충" : "보류";
      const tr = body.insertRow();
      for (const value of [id,status,time(edge?.observed_at ?? edge?.last_confirmed_at),
          edge?.reason ? radioReasonLabel(edge.reason) : "—"]) tr.insertCell().textContent=value;
    }
    wrap.append(t);
    window.AwqmDiagnosticDom?.configureTable?.(t,"overview-peers");
    box.append(wrap);
    return box;
  }
  function groupLoadEvidence(load, slots, fallback = false) {
    const set = new Set(slots);
    if (!load || !set.size) return null;
    const exact = rows => rows?.length === set.size &&
      new Set(rows.map(r => r.controller)).size === set.size &&
      rows.every(r => set.has(r.controller));
    const options = load.groups?.length ? load.groups : [load];
    const block = load.data_source === "cluster_load" && options.find(g =>
      g.registration_scope === "complete" && !g.is_filtered_slice &&
      load.filter_scope !== "single_controller" && Number.isSafeInteger(g.observed_at) && exact(g.rows));
    if (block) return {rows:block.rows, at:block.observed_at, membership:block.membership_at,
      source:block.source, active:block.cluster_total_active ?? block.active_total,
      standby:block.cluster_total_standby ?? block.standby_total, fallback:false};
    const b=load.fallback;
    // An AP-only fallback is usable only when its peer coverage proves this exact group.
    if (fallback && b?.available && exact(b.rows) && b.coverage===set.size &&
        b.expected_controllers===set.size && Number.isSafeInteger(b.verified_active_total) &&
        b.rows.every(r=>Number.isSafeInteger(r.observed_at))){
      return {rows:b.rows,at:Math.max(...b.rows.map(r=>r.observed_at)),active:b.verified_active_total,
        standby:null,fallback:true};
    }
    return null;
  }
  function groupLoadLeader(evidence){
    if (!evidence) return "미측정";
    const values=evidence.rows.map(r=>r.active);
    if (!Number.isSafeInteger(evidence.active) || values.some(v=>!Number.isSafeInteger(v)||v<0) ||
        values.reduce((a,b)=>a+b,0)!==evidence.active) return "합계 미확인";
    if (evidence.active===0) return "0대 · 비율 없음";
    const highest=Math.max(...values);
    const peers=evidence.rows.filter(r=>r.active===highest).map(r=>r.controller);
    return (peers.length>1?"공동 최다 ":"")+peers.join(", ")+" "+number.format(highest)+"대 ("+
      pct(Math.round(highest*1000/evidence.active)/10)+")";
  }
  function loadSummaryModel(data,slots){
    const ap=groupLoadEvidence(data.load?.ap,slots,true);
    const client=groupLoadEvidence(data.load?.client,slots);
    // Keep complete evidence for each metric, without implying a shared round.
    const sameRound=ap&&client&&!ap.fallback&&ap.source&&ap.source===client.source&&
      Number.isSafeInteger(ap.membership)&&ap.membership===client.membership&&Math.abs(ap.at-client.at)<=30;
    const last = (load) => {
      const saved=load?.last_valid;
      if(!saved)return null;
      return groupLoadEvidence({...saved,data_source:"cluster_load",filter_scope:load.filter_scope},slots)?.at??null;
    };
    return {ap,client,differentRounds:Boolean(ap&&client&&!sameRound),apLeader:groupLoadLeader(ap),clientLeader:groupLoadLeader(client),
      apLast:last(data.load?.ap),clientLast:last(data.load?.client)};
  }
  function renderGroupLoad(data,slots,noc,expanded,key){
    const model=loadSummaryModel(data,slots), box=node("section",null,"group-load-summary");
    const summary=node("p","Active AP 최다: "+model.apLeader+" · Active 단말 최다: "+model.clientLeader);
    if(model.ap?.fallback)summary.append(document.createTextNode(" · AP 인벤토리 근거 (Standby 미측정)"));
    if(model.differentRounds)summary.append(document.createTextNode(
      " · 단말 부하 시각 차이 있음 (AP "+time(model.ap.at)+" / 단말 "+time(model.client.at)+")"));
    const missing=[];
    if(!model.ap&&model.apLast!=null)missing.push("AP 마지막 완전 표본 "+time(model.apLast));
    if(!model.client&&model.clientLast!=null)missing.push("단말 마지막 완전 표본 "+time(model.clientLast));
    box.append(summary);
    if(missing.length&&!noc)box.append(node("small",missing.join(" · ")));
    if(noc)return box;
    const details=node("details",null,"group-load-details");
    const opener=node("summary","부하 상세");
    opener.dataset.focusKey="group-load-"+key;
    details.open=expanded?.has(key)??false;
    details.addEventListener("toggle",()=>{if(details.isConnected&&expanded){
      if(details.open)expanded.add(key);else expanded.delete(key);
    }});
    details.append(opener);
    const note=(a,kind)=>a?kind+" Active 분모 "+countOrUnknown(a.active)+"대 / Standby 분모 "+
      countOrUnknown(a.standby)+"대 · "+time(a.at):kind+" 동일 그룹·회차 표본 미측정";
    details.append(node("small",note(model.ap,"AP")+" · "+note(model.client,"단말")));
    const wrap=node("div",null,"table-wrap"), t=node("table"), head=t.createTHead().insertRow();
    for(const label of ["WLC","AP Active","AP Standby","단말 Active","단말 Standby"]){
      const th=node("th",label);th.scope="col";head.append(th);
    }
    const body=t.createTBody();
    const maps=[model.ap,model.client].map(e=>new Map((e?.rows||[]).map(r=>[r.controller,r])));
    const format=(r,k)=>Number.isSafeInteger(r?.[k])?number.format(r[k])+"대"+
      (Number.isFinite(r[k+"_share_percent"])?" ("+pct(r[k+"_share_percent"])+")":""):"미측정";
    for(const slot of slots){
      const tr=body.insertRow(), th=node("th",slot);th.scope="row";tr.append(th);
      for(const map of maps)for(const k of ["active","standby"])tr.insertCell().textContent=format(map.get(slot),k);
    }
    wrap.append(t);details.append(wrap);box.append(details);
    return box;
  }
  function controllers(data, onSelect, navigate, loadOptions=null) {
    const box = panel("WLC 구성 현황"), grid = node("div",null,"controller-grid");
    box.classList.add("wlc-cluster-panel");
    const topo = data.topology || {}, index = topologyIndex(data);
    if (!index.rows.size) {
      box.append(node("p","이 범위에서 관측한 WLC가 없습니다. 환경 설정에서 장비 등록을 확인하세요."));
      if (desktop) box.append(button("장비 등록 열기",()=>navigate("settings"),"register-wlc"));
      return box;
    }
    const total = measure(data.controller_count ?? index.rows.size);
    const scope = topo.filter_active ? " · 집계 범위 " + measure(topo.matching_controllers?.length) + "대" : "";
    box.append(node("p","등록 WLC " + total + "대 고정 표시" + scope +
      " · 실선은 논리 멤버십, 점선은 보류 또는 HA 설정입니다. 물리 연결과 장비 장애는 판정하지 않습니다.","obs-note"));
    if (data.controllers_truncated) box.append(node("p","조회 상한으로 전체 " + total + "대 중 " + index.rows.size + "대를 표시합니다.","warn"));
    if (Array.from(index.rows.values()).some(r => r.display_group_error))
      box.append(node("p","설정 검토 · 서비스 그룹 파일을 읽을 수 없어 관측 정보만 표시합니다.","warn"));
    if (topo.unknown_member_observations > 0) box.append(node("p","미등록 Peer 관측 " + measure(topo.unknown_member_observations) + "건 · 자동 등록 안 함","warn"));
    for (const g of controllerGroups(data,index)) {
      const group = node("div",null,"wlc-group"), nodes = node("div",null,"wlc-nodes");
      group.dataset.type = g.type;
      group.dataset.review = String(g.review);
      group.dataset.size = g.rows.length;
      const heading = node("h4"), name = node("span",g.name), summary = node("p",groupSummary(g),"wlc-summary");
      name.title = g.name;
      summary.title = summary.textContent;
      heading.append(name,node("small",g.rows.length + "대" + (g.type === "ha" ? " HA" : "")));
      group.append(heading,summary,nodes);
      const diagnostics=node("div",null,"panel-tools collection-links");
      if(loadOptions&&g.rows.length){
        const slots=g.rows.map(r=>r.id);
        group.append(renderGroupLoad(data,slots,loadOptions.noc,loadOptions.expanded,JSON.stringify(slots.slice().sort())));
      }
      for (const row of g.rows) {
        const card = button("",()=>onSelect(row.id,controllerSnapshot(row,data),data),"wlc-"+row.id);
        card.className = "controller-card";
        card.dataset.controller = row.id;
        card.dataset.filterMatch = String(row.matches_filter !== false);
        card.setAttribute("aria-label",row.id + " 관측 조회");
        const host = row.hostname && (!row.hostname_status || row.hostname_status === "confirmed") ? row.hostname : row.id;
        const role = g.type === "ha" ? "설정 " + (row.display_group.role || "미정") :
          g.multipleLeaders && roleOf(row) === "Leader" ? "역할 상충" : observedRole(row,"미확인");
        const state = cardState(row,data), mark = node("span",state.text,"observation-state");
        mark.dataset.tone = state.tone;
        const first = node("span",null,"wlc-line");
        first.append(node("strong",host),node("span",role,"wlc-role"),mark);
        if(g.retained?.has(row.id))first.append(node("span",g.retained.get(row.id),"card-scope-badge"));
        const resources = row.resource_collection || {};
        const value = key => !data.available || data.paused || ["stale","not_collected","unavailable"].includes(resources[key+"_status"]) || !Number.isFinite(row[key]) ? "—" : pct(row[key]);
        const staleCpu = resources.cpu_status === "stale" && Number.isFinite(row.cpu);
        const second = node("span", "CPU " + (staleCpu ? pct(row.cpu)+" (지연)" : value("cpu")) + " · MEM " + value("memory"),"wlc-values");
        if (staleCpu && Number.isFinite(resources.cpu_observed_at)) second.title = "CPU 마지막 측정 "+time(resources.cpu_observed_at);
        if (topo.filter_active) second.append(node("span",row.matches_filter === false ? "범위 외" : "선택 범위","card-scope-badge"));
        card.title = [host,role,state.text,second.textContent,summary.textContent].join(" · ");
        card.setAttribute("aria-description",card.title);
        card.append(first,second);
        const radio=row.radio_observation_status;
        const needsCheck=["auth_blocked","disconnected","reconnecting"].includes(row.ssh_connection?.status) ||
          ["delayed","failed","protection_withheld","permission_denied","unidentified","storage_failed","publication_delayed"].includes(radio);
        if(needsCheck&&loadOptions?.diagnostics){
          diagnostics.append(button(host+(row.ssh_connection?.status==="reconnecting"?" · 재연결 상태 보기":" · 수집 확인 필요"),()=>loadOptions.diagnostics(row.id),"wlc-diag-"+row.id));
        }
        nodes.append(card);
      }
      if(diagnostics.children.length)group.append(diagnostics);
      grid.append(group);
    }
    box.append(grid);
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
    window.AwqmDiagnosticDom?.configureTable?.(t,isFallback ? "overview-fallback" : "overview-load");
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
    window.AwqmDiagnosticDom?.configureTable?.(t,"overview-diagnostics");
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
  function attentionKpi(k, ra, current) {
    if (current) {
      const caption = current.candidate_total == null ? radioReasonLabel(current.reason)
        : "5 GHz·2.4 GHz 서비스 Radio · 현장 미검증" + (current.coverage_status === "partial" ? " · 부분 범위" : "");
      return kpi("RF 확인 후보",current.candidate_total,caption,current.candidate_total > 0 ? "warn" : "");
    }
    const obs = ra?.observation_candidates;
    const att = ra?.attested_policy;
    if (!obs && !att) {
      return kpi("확인 대상", k.attention, "정책 주의·위험", k.attention > 0 ? "warn" : "");
    }
    if (att && att.assessed_rows > 0) {
      let caption = "정책 평가 (" + measure(att.assessed_rows) + "/" + measure(att.scope_rows) + " 평가)";
      if (att.observed_rows) caption += " · 자동 평가 " + measure(att.observed_rows) + "개 (현장 미검증)";
      if (obs && obs.candidate_total != null) {
        caption += " · 관측 참고 후보 " + measure(obs.candidate_total) + "건";
      }
      if (!att.truncated && Array.isArray(att.items) && att.items.length === att.candidate_total)
        caption += " · 지속 위험 " + measure(att.items.filter(r => r.risk_status === "PERSISTENT").length);
      return kpi("확인 대상", att.candidate_total, caption, (att.candidate_total || 0) > 0 ? "warn" : "");
    }
    if (obs && obs.candidate_total != null) {
      let caption = "현장 미검증 · 기준선 참고 (" + measure(obs.evaluated_rows) + "/" + measure(obs.scope_rows) + " 평가";
      if (obs.candidate_total > 0) {
        caption += " · 위험 " + measure(obs.danger_count) + "/주의 " + measure(obs.watch_count);
      } else {
        caption += " · 임계치 초과 없음";
      }
      if (obs.coverage_status === "partial") caption += " · 부분 범위";
      caption += ") · 정책 평가 보류";
      return kpi("확인 대상 (관측 참고)", "참고 " + measure(obs.candidate_total), caption, obs.candidate_total > 0 ? "warn" : "", true);
    }
    const reasonText = obs?.reason ? radioReasonLabel(obs.reason) : "정책 주의·위험";
    return kpi("확인 대상", null, reasonText);
  }
  function riskTable(rows, actions, ra, current) {
    const box = panel("우선 확인 대상");
    box.classList.add("radio-attention-panel");
    const obs = current || ra?.observation_candidates;
    const att = ra?.attested_policy;

    if (obs) {
      const obsSec = node("div", null, "attention-section attention-observation");
      obsSec.append(
        node("h4", "관측 기반 확인 후보 (현장 미검증 기준선 참고)"),
        node("p", "기준선 사용률 50/75% · 간섭률 10/30% · NF >-90/>-80 dBm 기준 참고 지표입니다. 정책 품질 점수·장애 이력(Incident)·원인 확정·자동 정밀 조회를 생성하지 않으며, 누락된 필드는 정상으로 간주하지 않습니다.", "obs-note")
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
        for (const x of ["AP / Radio", "WLC", "대역", "참고 등급", "근거 지표", "관측 시각 KST", "정책 평가"]) {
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
          tr.insertCell().textContent = radioAttestationText(r) +
            (r.risk_status && r.risk_status !== "UNKNOWN" ? " · " + (risks[r.risk_status] || r.risk_status) : "");
        }
        wrap.append(t);
        window.AwqmDiagnosticDom?.configureTable?.(t,"overview-reference");
        obsSec.append(wrap);
      } else if (obs.candidate_total === 0) {
        obsSec.append(node("p", "완전 평가된 " + measure(obs.complete_metric_rows) + "개 Radio 모두 기준선 임계치 이내입니다 (확인 후보 0건 · 현장 미검증 참고)." + (obs.coverage_status === "partial" ? " 일부 Radio는 미확인 또는 지표 누락 상태입니다." : "")));
      } else {
        obsSec.append(node("p", "현재 범위에서 기준선 참고 확인 후보를 산출할 수 없습니다 (" + radioReasonLabel(obs.reason) + ")."));
      }
      if (current) obsSec.append(button("RF 확인 후보 전체", () => actions.kpi("incidents"), "open-rf-candidates"));
      box.append(obsSec);
    }

    const attSec = node("div", null, "attention-section attention-attested");
    if (att) {
      attSec.append(node("h4", "정책 평가 확인 대상"));
      const attSummary = att.assessed_rows > 0
        ? ("확인 대상 합계: " + measure(att.candidate_total) + "건" +
            (att.truncated ? " (최대 " + measure(att.display_limit) + "건 표시)" : "") +
            " · 평가 " + measure(att.assessed_rows) + "/" + measure(att.scope_rows) +
            (att.observed_rows ? " · 자동 평가 " + measure(att.observed_rows) + "개 (현장 미검증)" : "") +
            (att.unattested_rows ? " · 미평가 " + measure(att.unattested_rows) : ""))
        : ("정책 평가 대상 없음 · " + radioReasonLabel(att.reason) + " (범위 " + measure(att.scope_rows) + "개 · 평가 0개)");
      attSec.append(node("p", attSummary, "attention-summary"));
    }
    const attestedRows = (att?.items && att.items.length) ? att.items : (rows || []);
    if (!attestedRows.length) {
      attSec.append(node("p", "이 범위에서 우선 확인할 정책 관측이 없습니다."));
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
      window.AwqmDiagnosticDom?.configureTable?.(t,"overview-policy");
      attSec.append(wrap);
    }
    box.append(attSec);
    return box;
  }
  function storage(info, dl=document.getElementById("desktop-storage")) {
    if(!dl) return;
    dl.replaceChildren();const bytes=v=>Number.isFinite(v)?number.format(Math.round(v/1048576))+" MiB":"미측정";
    definition(dl,"진단 이력 저장 위치",info?.path || info?.root || "확인 불가");
    definition(dl,"현재 파일 사용량",bytes(info?.used_bytes));
    definition(dl,"남은 디스크",bytes(info?.free_bytes));
    definition(dl,"예상 Radio 이력 용량",bytes(info?.estimated_bytes));
    definition(dl,"산정 기준",info?.estimate_basis || "현재 범위에 적용할 용량 자료가 없습니다.");
  }
  function rfReasonText(code) {
    return radioReasonLabels[code] || code || "미확인";
  }
  function rfClusterSummaryPanel(rfClusters, v, actions) {
    if (!rfClusters || typeof rfClusters !== "object") return null;
    const groups = Array.isArray(rfClusters.groups) ? rfClusters.groups : [];
    const unconfirmed = Array.isArray(rfClusters.unconfirmed_controllers) ? rfClusters.unconfirmed_controllers : [];
    if (!groups.length && !unconfirmed.length) return null;
    const box = node("section", null, "rf-overview-panel");
    box.dataset.rfOverview = "true";
    const head = node("div", null, "rf-overview-head");
    head.append(node("h3", v === "noc" ? "NOC 클러스터별 RF 요약" : "클러스터별 RF 요약"));
    const headTools = node("div", null, "panel-tools");
    const pinnedId = typeof actions.nocRfGroup === "function" ? actions.nocRfGroup() : "";
    const band=actions.overviewBand||"5GHz";
    const bandLabel=band.replace("GHz"," GHz");
    const bandSelect=node("select");
    bandSelect.setAttribute("aria-label","클러스터 RF 요약 대역");
    bandSelect.dataset.focusKey="rf-overview-band";
    bandSelect.append(new Option("5 GHz","5GHz"),new Option("2.4 GHz","2.4GHz"));
    bandSelect.value=band;
    bandSelect.addEventListener("change",()=>actions.setOverviewBand?.(bandSelect.value));
    headTools.append(bandSelect);

    if (v === "noc" && groups.length > 0 && typeof actions.setNocRfGroup === "function") {
      const lbl = node("label", "고정 클러스터 ");
      const sel = node("select");
      sel.setAttribute("aria-label", "NOC 고정 RF 클러스터");
      sel.append(new Option("전체 카드 표시", ""));
      for (const g of groups) sel.append(new Option(g.label || g.confirmed_label, g.group));
      if (pinnedId && !groups.some(g => g.group === pinnedId)) {
        sel.append(new Option("고정 그룹 (현재 미확인 · " + pinnedId.slice(0, 8) + ")", pinnedId));
      }
      sel.value = pinnedId || "";
      sel.addEventListener("change", () => actions.setNocRfGroup(sel.value));
      lbl.append(sel);
      headTools.append(lbl);
    }
    headTools.append(node("small",  "최근 24시간 · " + bandLabel + " 기준 · 게시 " + time(rfClusters.published_at)));
    head.append(headTools);
    box.append(head);
    if (rfClusters.display_group_error) {
      box.append(node("p", "표시 그룹 설정 오류로 확인된 클러스터 기본 이름을 표시합니다.", "rf-note"));
    }
    if (v === "noc" && pinnedId && !groups.some(g => g.group === pinnedId)) {
      box.append(node("p", "고정된 클러스터(" + pinnedId.slice(0, 8) + ")를 현재 확인할 수 없습니다. 다른 클러스터로 자동 전환하지 않습니다.", "notice"));
    }
    if (groups.length) {
      const ordered = (v === "noc" && pinnedId)
        ? [...groups].sort((a, b) => (a.group === pinnedId ? -1 : b.group === pinnedId ? 1 : 0))
        : groups;
      const cards = node("div", null, "rf-cluster-cards");
      for (const g of ordered) {
        const isPinned = v === "noc" && pinnedId === g.group;
        const card = node("article", null, "rf-cluster-card");
        card.dataset.rfGroup = g.group;
        card.dataset.pinned = String(isPinned);
        card.dataset.stale = String(Boolean(g.stale));
        const titleRow = node("div", null, "rf-card-title");
        titleRow.append(node("strong", g.label || g.confirmed_label));
        const covBadge = node("span", "확인 " + g.confirmed_members + "대 · 수집 " + g.observed_members + "/" + g.confirmed_members + " (전체 등록 " + g.registered_controllers + "대)", "rf-badge");
        covBadge.dataset.tone = g.stale || g.observed_members < g.confirmed_members ? "warn" : "ok";
        titleRow.append(covBadge);
        if (isPinned) {
          const pb = node("span", "NOC 고정", "rf-badge");
          pb.dataset.tone = "ok";
          titleRow.append(pb);
        }
        if (g.stale) {
          const sb = node("span", "멤버십 갱신 지연", "rf-badge");
          sb.dataset.tone = "warn";
          titleRow.append(sb);
        }
        if (g.unregistered_peers > 0) {
          const ub = node("span", "미등록 Peer " + g.unregistered_peers + "대", "rf-badge");
          ub.dataset.tone = "warn";
          titleRow.append(ub);
        }
        card.append(titleRow);
        const metrics = node("div", null, "table-wrap rf-board-metrics");
        const t = node("table"), header = t.createTHead().insertRow();
        for (const label of ["측정 지표", "현재", "최근 24시간 최대"]) {
          const th=node("th",label);th.scope="col";header.append(th);
        }
        const rows = t.createTBody(), current=g.current||{}, peakGroup=g.group_client_peak||{};
        const legacyPeak = obj => obj ? {...obj,value:obj.max} : null;
        const completePeak = peakGroup.status==="complete" && peakGroup.max!=null
          ? {value:peakGroup.max,at:peakGroup.at,members:peakGroup.observed_members} : null;
        for (const [label,unit,cur,peak,key] of [
          [bandLabel+" 최대 사용률","%",current.utilization,legacyPeak(g.top_utilization),"util"],
          [bandLabel+" 최대 간섭률","%",current.interference,g.top_interference,"interference"],
          [bandLabel+" 최대 Radio 단말","대",current.clients,legacyPeak(g.top_clients),"clients"],
          ["그룹 동시 단말","대",current.group_clients,completePeak,"group-clients"],
        ]) {
          const tr=rows.insertRow(), th=node("th",label);th.scope="row";tr.append(th);
          for(const [phase,point] of [["current",cur],["peak",peak]]){
            const td=tr.insertCell();
            if(point?.value==null){td.append(node("span","미측정"));continue;}
            td.append(node("strong",measure(point.value)+unit));
            if(point.radio_token && actions.openRfRadio){
              td.append(button(point.display_name||"Radio",()=>actions.openRfRadio(g.group,point.radio_token,band),"rf-"+g.group+"-"+key+"-"+phase));
            }
            const extra=point.channel!=null?" · Ch "+point.channel:
              point.members!=null?" · "+point.members+" WLC":"";
            td.append(node("small",time(point.at)+extra));
          }
        }
        metrics.append(t);card.append(metrics);
        const metaLine = "멤버: " + (g.member_slots || []).join(", ") + " · 최근 확인 " + (g.last_confirmed_kst ? g.last_confirmed_kst + " KST" : "미확인");
        card.append(node("p", metaLine, "rf-note"));
        if (g.withhold_reasons?.length) {
          card.append(node("p", "보류·주의 사유: " + g.withhold_reasons.map(rfReasonText).join(" · "), "rf-note"));
        }
        const actRow = node("div", null, "rf-card-actions");
        if (typeof actions.openRfGroup === "function") {
          actRow.append(button("Radio 탭에서 분석 열기", () => actions.openRfGroup(g.group, "24h", band), "rf-open-" + g.group));
        }
        if (v === "noc" && typeof actions.setNocRfGroup === "function") {
          actRow.append(button(isPinned ? "NOC 고정 해제" : "이 클러스터 고정", () => actions.setNocRfGroup(isPinned ? "" : g.group), "rf-pin-" + g.group));
        }
        card.append(actRow);
        cards.append(card);
      }
      box.append(cards);
    } else {
      box.append(node("p", "확인된 RF 클러스터 그룹이 아직 없습니다. 2대 이상 WLC가 상호 CONNECTED 멤버십을 보고하면 자동으로 분리 생성됩니다.", "rf-note"));
    }
    if (unconfirmed.length) {
      const ubox = node("div", null, "rf-unconfirmed-box");
      ubox.append(node("strong", "미확정 / 단독 WLC (" + unconfirmed.length + "대 · 장비 장애 확정 아님): "));
      ubox.append(document.createTextNode(unconfirmed.map(u => u.slot + " (" + rfReasonText(u.reason) + ")").join(" · ")));
      box.append(ubox);
    }
    return box;
  }
  function renderView(parent,v,data,actions) {
    parent.replaceChildren();
    const k=data.kpis || {};
    const header = node("div",null,"panel-heading"), right=node("div",null,"panel-tools");
    header.append(node("h3",v==="noc"?"수집 및 무선 관측":"관측 요약"),right);
    if(v==="noc") {
      const b=button(document.fullscreenElement?"전체 화면 종료":"전체 화면", async()=>{
        try {
          if(document.fullscreenElement) await document.exitFullscreen();
          else await document.querySelector(".workspace-body").requestFullscreen();
        } catch {actions.notify("이 창에서는 전체 화면을 사용할 수 없습니다.");}
      },"fullscreen");
      right.append(button(actions.paused()?"화면 갱신 재개":"화면 갱신 일시 중지",actions.togglePause,"pause"),b);
    }
    parent.append(header);
    const kpis=node("div",null,"kpis ui-kpis");
    const wlcCaption=actions.limited?"선택 범위의 출처":"동시 관측 "+measure(data.coherent_controllers)+" / 등록 "+measure(data.expected_controllers);
    const pubStatus=data.radio_observation?.publication?.status;
    const radioCaption=k.radios==null && pubStatus && pubStatus!=="ok" ? (radioObsLabels[pubStatus] || "확인 불가") : "필터 범위";
    kpis.append(kpi(actions.limited?"조건 일치 WLC":"등록 WLC",k.wlcs,wlcCaption),kpi("서비스 AP",k.aps,"확인된 서비스 물리 AP"),kpi("서비스 Radio",k.radios,radioCaption),
      clientCountKpi(k, data.client_count),attentionKpi(k, data.radio_attention, data.rf_candidates));
    const routes = ["wlc","ap","radios","client","incidents"];
    Array.from(kpis.children).forEach((item,i) => {
      item.dataset.focusKey = "kpi-" + routes[i];
      item.addEventListener("click",()=>actions.kpi(routes[i]));
    });
    parent.append(kpis);
    if(!data.available) {
      const reason = data.radio_observation?.publication?.reason;
      const statusText = pubStatus === "storage_failed"
        ? "진단 DB 저장 실패로 최신 게시를 제공할 수 없습니다. 이전 저장 이력의 관측 시각을 확인하세요. (실제 무선·장비 장애 판정 아님)"
        : "최근 게시를 확인할 수 없습니다" + (reason ? " (" + radioReasonLabel(reason) + ")" : "") + ". 표시된 이력의 관측 시각을 확인하세요. (실제 무선·장비 장애 판정 아님)";
      parent.append(node("p",statusText,"notice"));
    }
    parent.append(controllers(data,actions.controller,actions.navigate,{noc:v==="noc",expanded:actions.expandedLoad,diagnostics:actions.diagnosticsFor}));
    const rfBox = rfClusterSummaryPanel(data.rf_clusters, v, actions);
    if (rfBox) parent.append(rfBox);
    parent.append(riskTable(data.attention,actions,data.radio_attention,data.rf_candidates));
    const radioObsBox = radioObservationPanel(data.radio_observation);
    const clientBox = clientCountPanel(data.client_count);
    const grid=node("div",null,"ui-panels");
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
    grid.append(distribution("대역별 Radio 분포",data.rf?.bands,r=>r.band || "대역 미확인"));
    const channels=distribution("채널별 Radio 분포",data.rf?.channels,r=>(r.band || "대역 미확인")+" · "+(r.channel??"채널 미확인"));
    if(data.rf?.channels_truncated)channels.append(node("small","관측 수가 많은 채널부터 조회 상한까지 표시합니다."));
    grid.append(channels);
    parent.append(grid);
    if (radioObsBox) {
      const d = node("details", null, "ui-collapsible-panel");
      d.append(node("summary", "Radio 관측 및 검증 상태 상세 보기"), radioObsBox);
      parent.append(d);
    }
    if (clientBox) {
      const d = node("details", null, "ui-collapsible-panel");
      d.append(node("summary", "단말 집계 상태 상세 보기"), clientBox);
      parent.append(d);
    }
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
      controllerGroups, controllerDetail, controllerSnapshot, controllers, observedRole,
      desktop, localResponse, guardRead, detailHref, reportLink, renderView, storage, captureEvidence, time,
      measure, countOrUnknown, pct, node, button, stateMark, stateLabel, loads, loadSummaryModel,
      radioObservationPanel, clientCountPanel, radioObservationText, radioAttestationText, clientQualityText,
      observationAttentionText, radioReasonLabel, radioObsLabels, crossCheckLabels,
    };
})();
