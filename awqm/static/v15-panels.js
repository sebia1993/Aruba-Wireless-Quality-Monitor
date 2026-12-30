"use strict";

// Pure-DOM v1.5 UI panels (UI-002/FIX-05, UI-006, UI-007, UI-017, UI-018, UI-019).
// Strict invariants: pure DOM builders only, zero external CDN, zero extra SSH calls on read/export.
window.AwqmV15Panels = (() => {
  const desktopHost = document.body?.dataset?.host === "desktop";
  const kstFmt = new Intl.DateTimeFormat("ko-KR", {
    timeZone: "Asia/Seoul",
    hour12: false,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });

  function el(tag, text, cls) {
    const n = document.createElement(tag);
    if (text !== undefined && text !== null) n.textContent = String(text);
    if (cls) n.className = cls;
    return n;
  }

  function btn(label, onClick, cls) {
    const b = el("button", label, cls);
    b.type = "button";
    if (onClick) b.addEventListener("click", onClick);
    return b;
  }

  function kstTime(ts) {
    if (!Number.isFinite(ts) || ts <= 0) return "미확인";
    return kstFmt.format(ts * 1000) + " KST";
  }

  function kstDateInputValue(ts) {
    const d = new Date(((ts || Math.floor(Date.now() / 1000)) + 32400) * 1000);
    return d.toISOString().slice(0, 10);
  }

  function kstDayStartFromDateInput(dateStr) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(dateStr || "")) return null;
    const ms = Date.parse(dateStr + "T00:00:00+09:00");
    return Number.isFinite(ms) ? Math.floor(ms / 1000) : null;
  }

  function desktopToken() {
    const frag = new URLSearchParams(location.hash.slice(1));
    return desktopHost && !frag.has("share") ? frag.get("settings") : null;
  }

  function sessionHeaders() {
    const h = {};
    const viewId = document.body?.dataset?.sessionView;
    if (viewId) h["X-AWQM-View"] = viewId;
    return h;
  }

  async function v15Get(path) {
    if (desktopHost) {
      const token = desktopToken();
      if (!token) throw new Error("desktop_token_missing");
      const res = await fetch("/api/desktop/analysis", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-AWQM-Settings": token },
        body: JSON.stringify({ source: path }),
      });
      if (!res.ok) throw new Error("v15_get_" + res.status);
      return await res.json();
    }
    const res = await fetch(path, { headers: sessionHeaders(), credentials: "same-origin" });
    if (!res.ok) throw new Error("v15_get_" + res.status);
    return await res.json();
  }

  async function v15Post(path, payload) {
    if (desktopHost) {
      const token = desktopToken();
      if (!token) throw new Error("desktop_token_missing");
      const res = await fetch("/api/desktop/analysis", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-AWQM-Settings": token },
        body: JSON.stringify({ source: path, fields: { payload: JSON.stringify(payload) } }),
      });
      if (!res.ok) throw new Error("v15_post_" + res.status);
      return await res.json();
    }
    const csrf = document.querySelector("input[name=csrf]")?.value || "";
    const body = new URLSearchParams({ csrf, payload: JSON.stringify(payload) });
    const res = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded", ...sessionHeaders() },
      credentials: "same-origin",
      body,
    });
    if (!res.ok) throw new Error("v15_post_" + res.status);
    return await res.json();
  }

  async function postPolicyFile(path, {raw, ...metadata}) {
    const headers = {"Content-Type":"application/json", "X-AWQM-Restore":JSON.stringify(metadata)};
    if (desktopHost) {
      const token = desktopToken();
      if (!token) throw new Error("desktop_token_missing");
      headers["X-AWQM-Settings"] = token;
    } else {
      Object.assign(headers, sessionHeaders());
      headers["X-AWQM-Restore-CSRF"] = document.querySelector("input[name=csrf]")?.value || "";
    }
    const res = await fetch(path, {method:"POST", headers, body:raw, credentials:"same-origin"});
    if (!res.ok) throw new Error("policy_file_post_" + res.status);
    return await res.json();
  }

  async function v15Download(path, fallbackFilename) {
    let res;
    if (desktopHost) {
      const token = desktopToken();
      if (!token) throw new Error("desktop_token_missing");
      res = await fetch("/api/desktop/analysis", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-AWQM-Settings": token },
        body: JSON.stringify({ source: path }),
      });
    } else {
      res = await fetch(path, { headers: sessionHeaders(), credentials: "same-origin" });
    }
    if (!res.ok) throw new Error("v15_download_" + res.status);
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = fallbackFilename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  }

  // UI-019: Planned Maintenance status badge (text + symbol, never negative).
  function maintenanceStatusBadge(ms, row) {
    let state = ms?.state;
    let label = ms?.label;
    if (!state && row) {
      const sec = row.planned_maintenance_seconds;
      if (Number.isFinite(sec) && sec > 0) {
        state = "active";
        const mins = Math.floor(sec / 60);
        label = mins < 1 ? "계획 점검 · 1분 미만" : `계획 점검 · ${mins}분 남음`;
      } else {
        state = "normal";
        label = "정상 운영";
      }
    }
    const symbolMap = {
      normal: "●",
      active: "⏸",
      expiring: "◌",
      unavailable: "⚠",
    };
    const toneMap = {
      normal: "ok",
      active: "warn",
      expiring: "warn",
      unavailable: "bad",
    };
    const st = state || "unavailable";
    const span = el("span", `${symbolMap[st] || "◌"} ${label || "점검 상태 확인 불가"}`, "v15-maint-badge");
    span.dataset.tone = toneMap[st] || "warn";
    span.dataset.maintState = st;
    return span;
  }

  // UI-017: 6-state freshness badge (text + symbol).
  function freshnessBadge(info) {
    if (!info) {
      const s = el("span", "○ 수집 상태 미확인", "v15-freshness-badge");
      s.dataset.tone = "muted";
      return s;
    }
    const sym = {
      normal: "●",
      delayed: "◐",
      stale: "▲",
      waiting: "○",
      uncollected: "×",
      withheld: "⏸",
      approval_required: "🔒",
      unsupported: "⊘",
      clock_check_needed: "⚠",
    }[info.state] || "○";
    const tone = {
      normal: "ok",
      delayed: "warn",
      stale: "bad",
      waiting: "muted",
      uncollected: "bad",
      withheld: "warn",
      approval_required: "muted",
      unsupported: "muted",
      clock_check_needed: "warn",
    }[info.state] || "muted";
    const span = el("span", `${sym} ${info.short_label || info.label || "미확인"}`, "v15-freshness-badge");
    span.dataset.tone = tone;
    if (info.detail) span.title = info.detail;
    return span;
  }

  // UI-002 / FIX-05: Execution success rate + schedule fulfillment rate + 20 clickable 3-minute bins.
  function scheduleSummaryWidget(summary, bins, wlcId) {
    const wrap = el("div", null, "v15-schedule-widget");
    if (!summary) return wrap;
    const execText = summary.execution_success_rate != null
      ? `${summary.execution_success_rate}%`
      : (summary.maintenance_excluded > 0 ? "— · 점검 제외" : "—");
    const fulfText = summary.schedule_fulfillment_rate != null
      ? `${summary.schedule_fulfillment_rate}%`
      : (summary.maintenance_excluded > 0 ? "— · 점검 제외" : "—");
    const line = el("div", null, "v15-schedule-line");
    line.append(
      el("span", `실행 성공률 ${execText}`, "v15-metric-pill"),
      el("span", `예정 이행률 ${fulfText}`, "v15-metric-pill"),
    );
    if (summary.unexecuted > 0) line.append(el("span", `미실행 ${summary.unexecuted}건`, "v15-metric-pill warn"));
    if (summary.withheld > 0) line.append(el("span", `보류 ${summary.withheld}건`, "v15-metric-pill warn"));
    if (summary.pending > 0) line.append(el("span", `대기·진행 ${summary.pending}건`, "v15-metric-pill"));
    if (summary.publish_failed > 0) line.append(el("span", `게시 실패 ${summary.publish_failed}건`, "v15-metric-pill bad"));
    wrap.append(line);

    if (Array.isArray(bins) && bins.length) {
      const bars = el("div", null, "v15-schedule-bars");
      bars.setAttribute("role", "group");
      bars.setAttribute("aria-label", `${wlcId || "WLC"} 최근 1시간 20칸 수집 추이`);
      const detailBox = el("div", null, "v15-schedule-drilldown");
      detailBox.hidden = true;
      bins.forEach((b, idx) => {
        const cell = el("button", "", "v15-schedule-bar");
        cell.type = "button";
        cell.dataset.state = b.state || "unrecorded";
        cell.dataset.binIndex = String(idx);
        const startLabel = kstTime(b.start).slice(11, 16);
        const endLabel = kstTime(b.end).slice(11, 16);
        cell.title = `${startLabel}~${endLabel} · 예정 ${b.scheduled} / 시도 ${b.attempted} / 성공 ${b.succeeded} / 실패 ${b.failed} / 보류 ${b.withheld}`;
        cell.setAttribute("aria-label", cell.title);
        cell.addEventListener("click", (ev) => {
          ev.stopPropagation();
          detailBox.hidden = false;
          const parts = [
            `${startLabel}~${endLabel} KST`,
            `예정 ${b.scheduled}건`,
            `시도 ${b.attempted}건`,
            `성공 ${b.succeeded}건`,
            `실패 ${b.failed}건`,
            `보류 ${b.withheld}건`,
            `미실행 ${b.unexecuted}건`,
          ];
          if (b.maintenance_excluded) parts.push(`점검 제외 ${b.maintenance_excluded}건`);
          if (b.publish_failed) parts.push(`게시 실패 ${b.publish_failed}건`);
          detailBox.replaceChildren(
            el("strong", parts[0]),
            el("span", " · " + parts.slice(1).join(" · ")),
            btn("닫기", (e) => { e.stopPropagation(); detailBox.hidden = true; }, "v15-inline-close")
          );
        });
        bars.append(cell);
      });
      wrap.append(bars, detailBox);
    }
    return wrap;
  }

  // UI-006: 24-hour Hourly RF Quality Panel.
  function appendRfScope(qs, opts) {
    if (opts.controller) qs.set("controller", opts.controller);
    const scope = opts.observationScope;
    if (!scope) return;
    qs.set("service_scope", scope.service_scope || "all");
    if (scope.cluster_group) qs.set("cluster_group", scope.cluster_group);
    if (scope.rf_group) qs.set("rf_group", scope.rf_group);
    if (scope.management_area) qs.set("management_area", scope.management_area);
  }

  function membershipNotice(data) {
    if (data?.reason === "target_unavailable") return "AP 식별 만료 또는 담당 변경 · 대상을 다시 확인하세요.";
    const scope = data?.observation_scope;
    if (!scope) return "";
    if (scope.problem) return "선택 범위를 확인할 수 없습니다. WLC 소속과 필터를 확인하세요.";
    if (scope.history_basis === "membership_unconfirmed") return "당시 WLC 소속 미확인 · 선택한 기간의 소속 근거가 없습니다.";
    if (scope.history_basis === "confirmed_intervals") return "당시 WLC 소속이 확인된 구간만 집계했습니다.";
    return "";
  }

  function hourlyRfPanel(opts = {}) {
    const box = el("section", null, "panel v15-hourly-panel");
    box.id = "v15-hourly-rf-panel";
    box.append(el("h4", "시간대별 RF 품질 집계 (1시간 · UI-006)"));
    box.append(el("p", "1시간 유효 평균 등급(B안)과 일시·지속·누적·동시 최대 위험을 분리 표시합니다. 5GHz 기본, 업무시간 평일 08:00~17:00 KST.", "obs-note"));

    const controls = el("div", null, "panel-tools v15-controls");
    const dateInput = el("input");
    dateInput.type = "date";
    dateInput.value = kstDateInputValue(opts.dayStart);
    dateInput.setAttribute("aria-label", "조회 날짜 (KST)");
    const dateLbl = el("label", "날짜(KST) ");
    dateLbl.append(dateInput);

    const bandSel = el("select");
    bandSel.setAttribute("aria-label", "RF 대역");
    for (const [v, l] of [["5GHz", "5 GHz (기본)"], ["2.4GHz", "2.4 GHz"], ["6GHz", "6 GHz"], ["all", "전체 대역(참고)"]]) {
      bandSel.append(new Option(l, v));
    }
    bandSel.value = opts.band || "5GHz";
    const bandLbl = el("label", "대역 ");
    bandLbl.append(bandSel);

    const bizCheck = el("input");
    bizCheck.type = "checkbox";
    bizCheck.checked = Boolean(opts.businessHours);
    const bizLbl = el("label", " 업무시간만 (평일 08:00~17:00 KST)");
    bizLbl.prepend(bizCheck);

    const modeSel = el("select");
    modeSel.setAttribute("aria-label", "표시 지표");
    modeSel.append(new Option("위험·주의 비율(%)", "ratio"), new Option("절대 위험 AP 수(대)", "count"));

    const reloadBtn = btn("조회", () => void load());
    controls.append(dateLbl, bandLbl, bizLbl, modeSel, reloadBtn);

    const status = el("p", "시간대별 RF 집계를 불러오는 중…", "obs-note");
    status.setAttribute("role", "status");
    const grid = el("div", null, "v15-hour-grid");
    const drill = el("div", null, "v15-hour-drill");
    drill.hidden = true;
    box.append(controls, status, grid, drill);

    let lastData = null;

    function renderGrid(data) {
      lastData = data;
      grid.replaceChildren();
      const mode = modeSel.value;
      const hours = Array.isArray(data?.hours) ? data.hours : [];
      if (!hours.length) {
        status.textContent = membershipNotice(data) || "선택한 조건의 시간대별 RF 집계 기록이 없습니다.";
        return;
      }
      status.textContent = `정책 ${data.policy_version || "v1.5"} · 대역 ${data.band} · 24시간 KST` + (data.business_hours ? " · 업무시간(08:00~17:00)" : "");
      if (membershipNotice(data)) status.textContent += " · " + membershipNotice(data);
      for (const h of hours) {
        const z = h.zone || {};
        const state = h.state || "unmeasured";
        const cell = el("button", null, "v15-hour-cell");
        cell.type = "button";
        cell.dataset.state = state;
        cell.dataset.hour = String(h.hour);
        const hStr = String(h.hour).padStart(2, "0") + "시";
        const nTotal = z.N ?? z.total_aps;
        const vValid = z.V ?? z.valid_aps;
        const dCnt = z.D ?? z.danger_aps ?? 0;
        let valText = "—";
        if (state === "future") valText = "미래";
        else if (state === "excluded") valText = "제외";
        else if (state === "unmeasured" || (state === "in_progress" && !h.zone)) valText = "미측정";
        else if (state === "held" || state === "withheld" || (state === "in_progress" && z.grade === "held")) valText = `보류(${dCnt})`;
        else if (state === "maintenance_excluded" || (state === "in_progress" && z.grade === "maintenance_excluded")) valText = "점검";
        else if (mode === "count") valText = `위험 ${dCnt}대`;
        else valText = z.danger_pct != null ? `위험 ${Math.round(z.danger_pct * 10) / 10}%` : "양호";
        cell.append(
          el("span", hStr + (h.in_progress ? "·진행" : ""), "v15-hour-label"),
          el("strong", valText, "v15-hour-val"),
          el("small", vValid != null ? `유효 ${vValid}/${nTotal}` : "", "v15-hour-sub")
        );
        cell.addEventListener("click", () => showDrill(h));
        grid.append(cell);
      }
    }

    function showDrill(h) {
      drill.hidden = false;
      const z = h.zone || {};
      const m = z.reference_averages || h.metrics || {};
      const title = `${String(h.hour).padStart(2, "0")}:00~${String(h.hour + 1).padStart(2, "0")}:00 KST` + (h.in_progress ? " (진행 중·잠정)" : "");
      const fmtR = v => v == null ? "미측정" : String(Math.round(v * 10) / 10);
      const rows = [
        ["구역 등급 / 상태", h.state || "미확인"],
        ["대상 / 유효 / 위험 / 주의 AP", h.zone ? `${z.N ?? 0} / ${z.V ?? 0} / ${z.D ?? 0} / ${z.W ?? 0} (점검 제외 ${z.maintenance_excluded_aps ?? 0}대)` : "미측정"],
        ["평균 사용률 / 간섭률", `${fmtR(m.util_mean)}% / ${fmtR(m.interf_mean)}%`],
        ["등급용 NF / 원본 NF (FIX-01)", `${fmtR(m.grade_nf_mean)} dBm / ${fmtR(m.raw_nf_mean)} dBm (측정확인 필요 ${z.measurement_check_count ?? 0}대)`],
        ["일시 / 지속 / 누적 위험 AP", h.zone ? `일시 ${z.transient_risk_aps ?? 0}대 · 지속 ${z.sustained_risk_aps ?? 0}대 · 누적 위험률 ${h.cumulative_risk_ratio != null ? Math.round(h.cumulative_risk_ratio * 10) / 10 + "%" : "—"}` : "미측정"],
        ["동시 최대 위험 비율", h.simultaneous_peak?.status === "ok" && h.simultaneous_peak.ratio_pct != null ? `${Math.round(h.simultaneous_peak.ratio_pct * 10) / 10}% (프레임 유효율 ${Math.round(h.simultaneous_peak.frame_coverage_pct * 10) / 10}%)` : "산출 불가"],
      ];
      const tbl = el("table", null, "v15-mini-table");
      const tb = tbl.createTBody();
      for (const [k, v] of rows) {
        const tr = tb.insertRow();
        const th = el("th", k); th.scope = "row";
        tr.append(th, el("td", v));
      }
      const actions = el("div", null, "panel-tools");
      if (opts.onOpenComparison && bandSel.value !== "all") {
        actions.append(btn("이 시각 전후 비교 열기", () => opts.onOpenComparison({
          scope: opts.physicalApId ? "ap" : "zone",
          physical_ap_id: opts.physicalApId || "",
          area_id: opts.areaId || "",
          band: bandSel.value,
          t_utc: h.start,
          t_source: "manual",
        })));
      }
      actions.append(btn("닫기", () => { drill.hidden = true; }));
      const wrap = el("div", null, "table-wrap");
      wrap.append(tbl);
      drill.replaceChildren(el("h5", title), wrap, actions);
    }

    let hourlyEpoch=0;
    async function load() {
      const ticket=++hourlyEpoch;
      grid.replaceChildren();drill.hidden=true;lastData=null;
      status.textContent = "시간대별 RF 집계를 조회하는 중…";
      const qs = new URLSearchParams({ band: bandSel.value });
      const ds = kstDayStartFromDateInput(dateInput.value);
      if (ds != null) qs.set("day_start", String(ds));
      if (bizCheck.checked) qs.set("business_hours", "1");
      appendRfScope(qs, opts);
      if (opts.areaId) qs.set("area_id", opts.areaId);
      if (opts.physicalApId) qs.set("physical_ap_id", opts.physicalApId);
      try {
        const data = await v15Get("/api/v15/hourly-rf?" + qs);
        if(ticket===hourlyEpoch&&box.isConnected)renderGrid(data);
      } catch {
        if(ticket!==hourlyEpoch||!box.isConnected)return;
        status.textContent = "시간대별 RF 집계를 조회하지 못했습니다.";
      }
    }

    modeSel.addEventListener("change", () => { if (lastData) renderGrid(lastData); });
    bandSel.addEventListener("change", () => void load());
    dateInput.addEventListener("change", () => void load());
    bizCheck.addEventListener("change", () => void load());
    void load();
    return box;
  }

  function heatmapGrade(state) {
    const grades = {
      danger:["위","위험"], watch:["주","주의"], normal_reference:["양","양호 참고"], normal:["양","양호 참고"],
      held:["보","판정 보류"], withheld:["보","판정 보류"], maintenance_excluded:["점","점검 제외"],
      maintenance:["점","점검 제외"], excluded:["제","업무시간 제외"], future:["·","미래 시간"]
    };
    return grades[state] || ["—","미측정"];
  }

  // UI-007: Area x 24h Heatmap + AP x 24h Drilldown Heatmap (site-scoped, no 120 cap).
  function areaHeatmapPanel(opts = {}) {
    const box = el("section", null, "panel v15-heatmap-panel");
    box.id = "v15-area-heatmap-panel";
    box.append(el("h4", "구역별·AP별 24시간 RF 품질 히트맵 (UI-007)"));
    box.append(el("p", "site/클러스터 독립 안정 구역 키로 집계하며 구역 수 상한 없이 전체 검색·페이지 이동을 지원합니다. 미배정 AP는 '구역 미확인'으로 표시됩니다.", "obs-note"));

    const controls = el("div", null, "panel-tools v15-controls");
    const dateInput = el("input");
    dateInput.type = "date";
    dateInput.value = kstDateInputValue(opts.dayStart);
    const bandSel = el("select");
    for (const [v, l] of [["5GHz", "5 GHz (기본)"], ["2.4GHz", "2.4 GHz"], ["6GHz", "6 GHz"]]) bandSel.append(new Option(l, v));
    bandSel.value = opts.band || "5GHz";
    const searchInput = el("input");
    searchInput.type = "search";
    searchInput.placeholder = "구역명 검색";
    searchInput.maxLength = 64;
    const bizCheck = el("input");
    bizCheck.type = "checkbox";
    const bizLbl = el("label", " 업무시간만 (평일 08:00~17:00 KST)");
    bizLbl.prepend(bizCheck);
    const searchBtn = btn("조회", () => { curPage = 1; void loadAreas(); });
    controls.append(dateInput, bandSel, searchInput, bizLbl, searchBtn);

    const status = el("p", "구역 히트맵 조회 중…", "obs-note");
    const areaHost = el("div", null, "table-wrap");
    const pager = el("div", null, "panel-tools");
    const apHost = el("div", null, "v15-ap-heatmap-host");
    box.append(controls, status, areaHost, pager, apHost);

    let curPage = 1;

    function activateCell(td){
      td.tabIndex=0;
      td.setAttribute("aria-label",td.title);
      td.onkeydown=event=>{
        if(event.key==="Enter"||event.key===" "){event.preventDefault();td.click();}
      };
    }
    let areaEpoch=0, apEpoch=0;
    async function loadAreas() {
      const ticket=++areaEpoch;
      apEpoch++; apHost.replaceChildren();areaHost.replaceChildren();pager.replaceChildren();
      status.textContent = "구역 히트맵 조회 중…";
      const qs = new URLSearchParams({
        band: bandSel.value,
        page: String(curPage),
        size: "25",
      });
      const ds = kstDayStartFromDateInput(dateInput.value);
      if (ds != null) qs.set("day_start", String(ds));
      if (bizCheck.checked) qs.set("business_hours", "1");
      if (searchInput.value.trim()) qs.set("search", searchInput.value.trim());
      appendRfScope(qs, opts);
      try {
        const data = await v15Get("/api/v15/area-heatmap?" + qs);
        if(ticket===areaEpoch&&box.isConnected)renderAreas(data);
      } catch {
        if(ticket!==areaEpoch||!box.isConnected)return;
        status.textContent = "구역 히트맵을 조회하지 못했습니다.";
      }
    }

    function renderAreas(data) {
      areaHost.replaceChildren();
      pager.replaceChildren();
      if (data?.available === false) {
        status.textContent = membershipNotice(data) || "선택한 구역을 조회할 수 없습니다.";
        return;
      }
      const areas = data?.areas || [];
      status.textContent = `총 ${data?.total_areas || 0}개 구역 · ${curPage}페이지 · 정책 ${data?.policy_version || "v1.5"}`;
      if (membershipNotice(data)) status.textContent += " · " + membershipNotice(data);
      if (!areas.length) {
        areaHost.append(el("p", "표시할 구역 관측 데이터가 없습니다.", "obs-note"));
        return;
      }
      const tbl = el("table", null, "v15-heatmap-table");
      const head = tbl.createTHead().insertRow();
      head.append(el("th", "구역"), el("th", "위험/주의 시간"));
      for (let h = 0; h < 24; h++) head.append(el("th", String(h).padStart(2, "0")));
      const tb = tbl.createTBody();
      for (const a of areas) {
        const tr = tb.insertRow();
        const th = el("th"); th.scope = "row";
        const openBtn = btn(a.label || "구역 미확인", () => void loadApHeatmap(a.area_id, a.label || "구역 미확인"));
        th.append(openBtn);
        if (a.reclassified_by_current_area) th.append(el("small", " (현재 구역 기준 재분류)", "obs-note"));
        tr.append(th, el("td", `${a.danger_hours} / ${a.watch_hours}`));
        for (const c of a.hours || []) {
          const td = tr.insertCell();
          td.className = "v15-hm-cell";
          td.dataset.state = c.state || "unmeasured";
          const z = c.zone || {};
          const [symbol, grade] = heatmapGrade(c.state);
          td.textContent = c.state === "danger" && Number.isFinite(z.danger_pct)
            ? `${Math.round(z.danger_pct*10)/10}%` : symbol;
          const counts = c.zone ? ` · 대상 ${z.N ?? z.total_aps ?? "—"} / 유효 ${z.V ?? z.valid_aps ?? "—"} / 위험 ${z.D ?? z.danger_aps ?? "—"}` : "";
          td.title = `${a.label} ${String(c.hour).padStart(2, "0")}시 · ${grade}${counts}`;
          activateCell(td);
          td.addEventListener("click", () => void loadApHeatmap(a.area_id, a.label || "구역 미확인", c.start));
        }
      }
      const wrap = el("div", null, "table-wrap");
      wrap.append(tbl);
      areaHost.append(wrap);
      const totalPages = Math.max(1, Math.ceil((data.total_areas || 0) / (data.size || 25)));
      if (totalPages > 1) {
        const prev = btn("이전", () => { if (curPage > 1) { curPage--; void loadAreas(); } });
        prev.disabled = curPage <= 1;
        const next = btn("다음", () => { if (curPage < totalPages) { curPage++; void loadAreas(); } });
        next.disabled = curPage >= totalPages;
        pager.append(prev, el("span", `${curPage} / ${totalPages}`), next);
      }
    }

    async function loadApHeatmap(areaId, areaLabel, anchorUtc, page=1) {
      const ticket=++apEpoch;
      apHost.replaceChildren(el("p", `${areaLabel} AP×24시간 히트맵 조회 중…`, "obs-note"));
      const qs = new URLSearchParams({ area_id: areaId, band: bandSel.value, page: String(page), size: "100" });
      const ds = kstDayStartFromDateInput(dateInput.value);
      if (ds != null) qs.set("day_start", String(ds));
      if (bizCheck.checked) qs.set("business_hours", "1");
      appendRfScope(qs, opts);
      try {
        const data = await v15Get("/api/v15/ap-heatmap?" + qs);
        if(ticket!==apEpoch||!box.isConnected)return;
        if (data?.available === false) {
          apHost.replaceChildren(el("p", membershipNotice(data) || "선택한 AP를 조회할 수 없습니다.", "obs-note"));
          return;
        }
        const header = el("div", null, "panel-tools");
        header.append(el("h5", `${areaLabel} · AP×24시간 (${data.total_aps || 0}대)`));
        if (opts.onOpenComparison) {
          header.append(btn("구역 전후 비교 열기", () => opts.onOpenComparison({
            scope: "zone",
            area_id: areaId,
            area_label: areaLabel,
            target_label: areaLabel,
            band: bandSel.value,
            t_utc: anchorUtc || Math.floor(Date.now() / 1000) - 600,
          })));
        }
        const pages=Math.ceil((data.total_aps||0)/(data.size||100));
        if(pages>1){
          const select=n=>loadApHeatmap(areaId,areaLabel,anchorUtc,n);
          const prev=btn("이전 AP",()=>select(page-1)),next=btn("다음 AP",()=>select(page+1));
          prev.disabled=page<=1;next.disabled=page>=pages;
          header.append(prev,el("span",page+" / "+pages),next);
        }
        header.append(btn("닫기", () => {apEpoch++;apHost.replaceChildren();}));
        const wrap = el("div", null, "table-wrap");
        const tbl = el("table", null, "v15-heatmap-table");
        const hr = tbl.createTHead().insertRow();
        hr.append(el("th", "AP"), el("th", "WLC"));
        for (let h = 0; h < 24; h++) hr.append(el("th", String(h).padStart(2, "0")));
        const tb = tbl.createTBody();
        for (const ap of data.aps || []) {
          const tr = tb.insertRow();
          const th = el("th", ap.ap_name || ap.physical_ap_id); th.scope = "row";
          tr.append(th, el("td", ap.owner_wlc_id || "—"));
          for (const c of ap.hours || []) {
            const td = tr.insertCell();
            td.className = "v15-hm-cell";
            td.dataset.state = c.state || "unmeasured";
            const [symbol, grade] = heatmapGrade(c.state);
            td.textContent = symbol;
            td.title = `${ap.ap_name} ${String(c.hour).padStart(2, "0")}시 · ${grade}`;
            if (opts.onOpenComparison && c.start) {
              activateCell(td);
              td.addEventListener("click", () => opts.onOpenComparison({
                scope: "ap",
                physical_ap_id: ap.physical_ap_id,
                target_label: ap.ap_name || ap.physical_ap_id,
                band: bandSel.value,
                t_utc: c.start,
              }));
            }
          }
        }
        wrap.append(tbl);
        apHost.replaceChildren(header, wrap);
      } catch {
        if(ticket!==apEpoch||!box.isConnected)return;
        apHost.replaceChildren(el("p", "AP×24시간 히트맵을 조회하지 못했습니다.", "obs-note"));
      }
    }

    bandSel.addEventListener("change", () => { curPage = 1; void loadAreas(); });
    dateInput.addEventListener("change", () => { curPage = 1; void loadAreas(); });
    bizCheck.addEventListener("change", () => { curPage = 1; void loadAreas(); });
    void loadAreas();
    return box;
  }

  // UI-018: Before/After Incident Comparison Panel with 5m snap, <4 sample guidance, XLSX/HTML export (0 SSH).
  function comparisonPanel(opts = {}) {
    const box = el("section", null, "panel v15-comparison-panel");
    box.id = "v15-comparison-panel";
    const heading = el("div", null, "panel-heading");
    heading.append(el("h4", `장애 발생 전후 비교 · ${opts.target_label || opts.area_label || opts.physical_ap_id || "대상 선택"}`));
    if (opts.onBack) {
      heading.append(btn("이전 화면으로 돌아가기", () => opts.onBack()));
    }
    box.append(heading);
    box.append(el("p", "기준 시각 앞뒤로 같은 길이의 기록을 비교합니다. 기준 시각의 기록은 이후 구간에 포함합니다. 조회하거나 내보낼 때 장비에 추가로 접속하지 않습니다.", "obs-note"));

    let width = [300, 600, 1800].includes(Number(opts.width_seconds)) ? Number(opts.width_seconds) : 600;
    let currentT = opts.t_utc || opts.actual_report_at || opts.first_valid_anomaly_at || opts.auto_candidate_at || Math.floor(Date.now() / 1000) - 600;
    let tSource = opts.t_source || "";

    const controls = el("div", null, "panel-tools v15-controls");
    const tInput = el("input");
    tInput.type = "datetime-local";
    tInput.setAttribute("aria-label", "기준 시각 (KST)");
    function setTInput(ts) {
      if (!Number.isFinite(ts)) return;
      const d = new Date((ts + 32400) * 1000);
      tInput.value = d.toISOString().slice(0, 16);
    }
    setTInput(currentT);

    const bandSel = el("select");
    bandSel.setAttribute("aria-label", "비교 대역");
    for (const b of ["5GHz", "2.4GHz", "6GHz"]) bandSel.append(new Option(b, b));
    bandSel.value = ["2.4GHz", "5GHz", "6GHz"].includes(opts.band) ? opts.band : "5GHz";

    const widthWrap = el("div", null, "panel-tools");
    const widthBtns = new Map();
    for (const [w, lbl] of [[300, "5분"], [600, "10분"], [1800, "30분"]]) {
      const b = btn(lbl, () => { width = w; syncWidthBtns(); void runQuery(); });
      b.dataset.width = String(w);
      widthBtns.set(w, b);
      widthWrap.append(b);
    }
    function syncWidthBtns() {
      for (const [w, b] of widthBtns) b.setAttribute("aria-pressed", String(w === width));
    }
    syncWidthBtns();

    const applyBtn = btn("비교 조회", () => {
      if (tInput.value) {
        const ms = Date.parse(tInput.value + ":00+09:00");
        if (Number.isFinite(ms)) {
          currentT = Math.floor(ms / 1000);
          tSource = "manual";
        }
      }
      void runQuery();
    });
    const exportXlsxBtn = btn("XLSX 내보내기", () => void exportFile("xlsx"));
    const exportHtmlBtn = btn("HTML 내보내기", () => void exportFile("html"));

    controls.append(el("label", "기준 시각 (KST) "), tInput, bandSel, widthWrap, applyBtn, exportXlsxBtn, exportHtmlBtn);
    const body = el("div", null, "v15-comparison-body");
    box.append(controls, body);

    function buildQuery() {
      const qs = new URLSearchParams({
        scope: opts.scope || "ap",
        band: bandSel.value,
        width: String(width),
        t_utc: String(currentT),
      });
      appendRfScope(qs, opts);
      if (tSource) qs.set("t_source", tSource);
      if (opts.physical_ap_id) qs.set("physical_ap_id", opts.physical_ap_id);
      if (opts.radio_id) qs.set("radio_id", opts.radio_id);
      if (opts.area_id) qs.set("area_id", opts.area_id);
      if (opts.area_label) qs.set("area_label", opts.area_label);
      if (opts.target_label) qs.set("target_label", opts.target_label);
      if (opts.actual_report_at) qs.set("actual_report_at", String(opts.actual_report_at));
      if (opts.first_valid_anomaly_at) qs.set("first_valid_anomaly_at", String(opts.first_valid_anomaly_at));
      if (opts.auto_candidate_at) qs.set("auto_candidate_at", String(opts.auto_candidate_at));
      return qs;
    }

    async function exportFile(fmt) {
      const qs = buildQuery();
      try {
        await v15Download(`/api/v15/comparison/export.${fmt}?` + qs, `awqm-incident-comparison.${fmt}`);
      } catch {
        body.prepend(el("p", `${fmt.toUpperCase()} 내보내기에 실패했습니다.`, "warn"));
      }
    }

    let comparisonEpoch = 0;
    async function runQuery() {
      const ticket = ++comparisonEpoch;
      exportXlsxBtn.disabled = exportHtmlBtn.disabled = true;
      body.replaceChildren(el("p", "전후 비교를 계산하는 중…", "obs-note"));
      try {
        const data = await v15Get("/api/v15/comparison?" + buildQuery());
        if (ticket === comparisonEpoch && box.isConnected) renderResult(data);
      } catch {
        if (ticket !== comparisonEpoch || !box.isConnected) return;
        body.replaceChildren(el("p", "전후 비교를 조회하지 못했습니다.", "warn"));
      }
    }

    function renderResult(data) {
      body.replaceChildren();
      exportXlsxBtn.disabled = exportHtmlBtn.disabled = data.available === false;
      if (membershipNotice(data)) body.append(el("p", membershipNotice(data), "obs-note"));
      if (data.available === false) return;
      const ref = data.reference || {};
      const meta = el("p", `기준 시각: ${ref.t_kst || "미확인"} (${ref.source_label || "미확인"}) · 자료 출처: ${data.data_source || "raw"} · 정책 ${data.policy_version || ""}`, "obs-note");
      body.append(meta);
      if (ref.disclaimer) body.append(el("p", ref.disclaimer, "obs-note"));

      if (data.status === "snap_5m_required") {
        const warn = el("div", null, "notice");
        warn.append(el("p", data.reason || "원시 표본 만료(5분 경계 정렬 필요)"));
        warn.append(el("p", data.note || "임의 보간 없이 가장 가까운 5분 경계로 정렬하여 재조회할 수 있습니다."));
        const snapBar = el("div", null, "panel-tools");
        for (const opt of data.snap_options || []) {
          snapBar.append(btn(`${opt.t_kst} 경계로 재조회`, () => {
            currentT = opt.t_utc;
            tSource = "manual";
            setTInput(currentT);
            void runQuery();
          }));
        }
        warn.append(snapBar);
        body.append(warn);
        return;
      }

      if (data.ap_counts) {
        const ac = data.ap_counts;
        body.append(el("p", `구역 대상 AP: 전체 ${ac.total_target}대 · 공통 비교 ${ac.common}대 · 추가 ${ac.added}대 · 이탈 ${ac.departed}대 · 미평가 ${ac.ungraded}대` + (ac.reclassified_by_current_area ? " · 현재 구역 기준 재분류" : ""), "obs-note"));
      }

      const tbl = el("table", null, "v15-comparison-table");
      const hr = tbl.createTHead().insertRow();
      for (const h of ["지표", "이전 평균 (최대)", "이전 유효/예정", "이후 평균 (최대)", "이후 유효/예정", "변화량", "판정 · 참고"]) {
        hr.append(el("th", h));
      }
      const tb = tbl.createTBody();
      const expandSet = new Set();
      for (const key of ["utilization", "interference", "clients", "noise"]) {
        const m = data.metrics?.[key];
        if (!m) continue;
        const tr = tb.insertRow();
        tr.append(
          el("td", m.label),
          el("td", `${m.before.mean_text} (최대 ${m.before.max_text})`),
          el("td", `${m.before.valid_count}/${m.before.expected_count} (${m.before.valid_pct ?? "—"}%)`),
          el("td", `${m.after.mean_text} (최대 ${m.after.max_text})`),
          el("td", `${m.after.valid_count}/${m.after.expected_count} (${m.after.valid_pct ?? "—"}%)`),
          el("td", m.delta_text),
        );
        const noteParts = [m.reason, m.guidance].filter(Boolean);
        if (key === "noise" && (m.before_zero_zero_excluded > 0 || m.after_zero_zero_excluded > 0)) {
          noteParts.push(`원본 NF ${m.raw_nf_before_mean ?? "—"}→${m.raw_nf_after_mean ?? "—"} dBm · 동시 0% 제외 ${m.before_zero_zero_excluded}/${m.after_zero_zero_excluded}건`);
        }
        tr.append(el("td", noteParts.join(" · ") || "정상 비교"));
        for (const w of m.suggest_expand_widths || []) expandSet.add(w);
      }
      const wrap = el("div", null, "table-wrap");
      wrap.append(tbl);
      body.append(wrap);

      if (expandSet.size) {
        const expBar = el("div", null, "panel-tools");
        expBar.append(el("span", "표본 수 부족 — 구간 확장: "));
        for (const w of [...expandSet].sort((a, b) => a - b)) {
          expBar.append(btn(`${w / 60}분으로 확장`, () => { width = w; syncWidthBtns(); void runQuery(); }));
        }
        body.append(expBar);
      }

      if (data.nearest_sample) {
        const ns = data.nearest_sample;
        body.append(el("p", `기준 시각과 가장 가까운 측정값 (${ns.observed_kst}, 기준 시각 대비 ${ns.offset_seconds >= 0 ? "+" : ""}${ns.offset_seconds}초): 사용률 ${ns.utilization ?? "미측정"}% · 간섭률 ${ns.interference ?? "미측정"}% · NF ${ns.noise ?? "미측정"} dBm · 단말 ${ns.clients ?? "미측정"}대`, "obs-note"));
      }
      if (data.transitions?.length) {
        body.append(el("p", "문맥 전환 경계: " + data.transitions.map(t => t.label).join(" · "), "obs-note"));
      }
      body.append(el("p", data.note || "변화량만으로 장애 원인을 확정하지 않습니다.", "obs-note"));
    }

    bandSel.addEventListener("change", () => void runQuery());
    void runQuery();
    return box;
  }

  function displaySettings(container, opts) {
    const state = opts.getState();
    function choices(id, label, options, value, change) {
      const group = el("fieldset", null, "settings-choice-buttons");
      group.id = id;
      group.append(el("legend", label));
      const controls = [];
      for (const [key, title] of options) {
        const control = btn(title, () => {
          if (control.getAttribute("aria-pressed") === "true") return;
          change?.(key);
          for (const [k, b] of controls) b.setAttribute("aria-pressed", String(k === key));
        });
        control.setAttribute("aria-pressed", String(key === value));
        control.dataset.settingValue = String(key);
        controls.push([key, control]);
        group.append(control);
      }
      return group;
    }
    const onOff = [[true, "켜기"], [false, "끄기"]];
    const theme = choices("v15-display-theme", "테마",
      [["dark","다크"],["light","라이트"],["system","시스템"]], state.theme || "dark", opts.onTheme);
    const font = choices("v15-display-font", "글자 크기",
      [["sm","작게"],["md","보통"],["lg","크게"]], state.font || "md", opts.onFont);
    const density = choices("v15-display-density", "표 행 간격",
      [["compact","촘촘하게"],["roomy","넉넉하게"]], state.density || "compact", opts.onDensity);
    const contrast = choices("v15-display-contrast", "고대비 및 상태 기호",
      onOff, Boolean(state.highContrast), opts.onContrast);
    const shortcuts = choices("v15-display-shortcuts", "문자 단축키 사용",
      onOff, state.shortcuts !== false, opts.onShortcuts);
    const count = choices("v15-display-ap-size", "AP 표시 개수",
      [25,50,100,200].map(n => [n,n+"개"]), state.apPageSize || 25, opts.onApPageSize);

    const actions = el("div", null, "panel-tools");
    if (opts.onKiosk) actions.append(btn("관제실 키오스크 열기", () => opts.onKiosk()));
    if (opts.onShortcutHelp) actions.append(btn("단축키 도움말", () => opts.onShortcutHelp()));
    const resetWrap = el("details", null, "v15-reset-details");
    const resetBody = el("div", null, "panel-tools");
    resetWrap.append(el("summary", "범위별 초기화"), resetBody);
    resetBody.append(
      btn("전역 표시 초기화", () => opts.onResetScope?.("display")),
      btn("전체 표 기본 열 복원", () => opts.onResetScope?.("columns")),
      el("small", "장비·계정·관측 이력·메모·관심 장비·저장 프리셋은 유지됩니다.", "obs-note")
    );

    container.replaceChildren(theme, font, density, contrast, shortcuts, count, actions, resetWrap);
    container.append(el("small", "표시 변경은 바로 적용됩니다. 화면을 초기화해도 장비와 이력은 유지됩니다.", "obs-note"));
  }

  // UI-022: Common Top Header Direct Collection Start/Stop Control (A-plan).
  let headerPop = null;
  let headerPopOutside = null;
  let headerPopKey = null;
  function closeHeaderPopover(focusEl) {
    if (headerPop) { headerPop.remove(); headerPop = null; }
    if (headerPopOutside) { document.removeEventListener("pointerdown", headerPopOutside, true); headerPopOutside = null; }
    if (headerPopKey) { document.removeEventListener("keydown", headerPopKey, true); headerPopKey = null; }
    if (focusEl && focusEl.isConnected) focusEl.focus({ preventScroll: true });
  }

  const controlKeys = new WeakMap();
  let headerPending = false;
  async function sendHeaderAction(hc, data) {
    if (headerPending) throw Error("요청 처리 중입니다.");
    headerPending = true;
    try {
      if(JSON.stringify(hc.scope||null)!==JSON.stringify(window.awqmCollectionScope?.()||null))
        throw Error("조회 범위가 변경되었습니다. 장비를 다시 확인하세요.");
      if(hc.scope)data={...data,collection_scope:hc.scope};
      const result=await window.awqmDeviceApi({...data, header_revision:hc.revision,selection_token:hc.selectionToken});
      return result;
    } finally {
      try { await window.awqmRefreshDevices();void pollStartup(true); }
      catch { /* keep the original action result; refresh never repeats the command */ }
      finally { headerPending = false; }
    }
  }

  window.awqmShowStartReceipt = receipt => {
    selectedAttempt=receipt.id;
    ++startupEpoch;
    startupReceipt=receipt;
    paintStartup();
    void pollStartup(true);
  };

  const startupPhases={checking:"저장소와 로컬 수집 상태 확인 중",ready:"정기 수집 준비 완료",preflight:"사전 확인 중",ownership:"수집 권한 확인 중",
    database:"DB 검사 중",recovering:"자동 복구 중",authentication:"장비 인증 중",first_collection:"첫 수집 진행 중",waiting_result:"첫 수집 결과 확인 대기",
    cancelling:"시작 취소 처리 중",cancelled:"정기 수집 시작 취소",blocked:"정기 수집 시작 보류",complete:"첫 수집 결과 확인",unchanged:"기존 수집 상태 유지"};
  const startupReason={storage_locked:"진단 DB가 잠겨 있습니다.",
    owner_active:"다른 수집기가 동작 중입니다. 기존 수집기 상태를 확인하세요.",owner_unavailable:"수집 권한 확인 불가",service_active:"Windows 서비스가 동작 중입니다.",service_unknown:"이 PC의 구버전 설치 상태를 관리자에게 확인하세요.",
    close_unconfirmed:"기존 SSH 연결 종료를 확인할 수 없습니다.",handoff_pending:"수집 연결 종료 중입니다.",storage_check_timeout:"DB 검사 미완료. 손상으로 확인된 것은 아닙니다.",
    database_integrity_failed:"DB 무결성 검사 실패. 원본을 보존하고 복구 절차를 확인하세요.",disk_protection:"저장 공간 부족. 필요한 공간을 확보하세요. 이력은 자동 삭제하지 않습니다.",
    partial_collection:"일부 장비의 첫 수집이 완료되지 않았습니다. 각 장비의 원인을 확인하세요.",first_result_unconfirmed:"현재 첫 명령 결과를 확인하지 못했습니다. 기존 수집 주기에 따라 다음 정상 관측을 기다리거나 시작을 취소할 수 있습니다.",collection_reconnect:"첫 결과는 확인했으나 일부 연결을 다시 확인 중입니다.",
    all_paused:"모든 대상 장비가 일시정지 상태입니다.",already_running:"이미 수집 중인 장비입니다.",already_starting:"기존 순차 시작이 진행 중입니다.",storage_permission_denied:"저장소 접근 권한을 확인하세요. 원본 파일을 보존하세요.",storage_open_failed:"저장 경로와 접근 권한을 확인하세요.",storage_io_error:"저장 장치 상태를 확인하고 기존 파일을 보존하세요.",
    storage_path_rejected:"지정된 저장 경로를 확인하세요.",storage_config_invalid:"저장소 설정을 확인하세요.",storage_recovery_conflict:"이전 저장 대기 관측 복구가 필요합니다. 기존 DB를 보존하세요.",future_database_schema:"현재 DB와 호환되는 최신 앱으로 실행하세요.",dpapi_unavailable:"Windows 사용자 보호 저장소 접근을 확인하세요.",
    storage_sqlite_error:"저장소 오류를 확인하세요. 기존 DB를 자동 초기화하지 않습니다.",storage_cluster_aliases_invalid:"등록된 장비와 클러스터 별칭 설정을 확인하세요.",
    profile_db_unavailable:"장비 설정 DB 접근을 확인하세요.",registration_review_pending:"등록 장비의 연결 및 장비 유형 확인을 먼저 진행하세요.",start_unavailable:"등록 정보와 수집 권한, 저장소 상태를 확인하세요."};
  const startupRows={waiting:"연결 대기",authenticating:"인증 중",collecting:"첫 수집 중",waiting_result:"첫 결과 미확인 · 다음 관측 대기",complete:"수집 완료",reconnecting:"첫 결과 확인 · 재접속 대기",failed:"실패",held:"보류"};
  const startupRowReasons={auth_failed:"공통 계정 인증 거부 · 계정 확인",auth_blocked:"공통 계정 확인 대기",key_changed:"SSH 키 불일치 · 관리자 확인",role_held:"장비 역할 확인 필요",skipped:"앞선 연결 결과에 따라 보류",user_stopped:"사용자가 중지한 장비",close_failed:"SSH 종료 확인 필요",storage_error:"저장소 확인 필요",first_result_unconfirmed:"첫 명령 결과 미확인 · 기존 수집 주기에 따라 다음 관측 확인",unreachable:"연결 실패",failed:"수집 실패"};
  let startupReceipt=null,startupHost=null,startupOpts=null,startupTimer=null,startupPolling=false,startupPaintKey="",startupEpoch=0,startupPollAt=-Infinity;
  let selectedAttempt=null;
  window.awqmSelectedAttempt=id=>{
    selectedAttempt=id;
    ++startupEpoch;
    void pollStartup(true);
  };
  function startupActive(){return startupReceipt&&!["checking","ready","blocked","complete","cancelled","unchanged"].includes(startupReceipt.phase);}
  function startupUnavailable(opts){
    return !opts||opts.expired||opts.hidden||opts.kioskActive||opts.view==="noc";
  }
  function syncStartup(host,opts){
    const wasUnavailable=startupUnavailable(startupOpts);
    startupOpts=opts;
    if(!startupHost){startupHost=el("section",null,"startup-recovery-panel");startupHost.id="startup-recovery-panel";startupHost.setAttribute("aria-label","정기 수집 시작 상태");host.closest(".workspace-heading")?.after(startupHost);}
    startupHost.hidden=startupUnavailable(opts);
    if(!startupTimer){
      startupTimer=setInterval(pollStartup,700);
      document.addEventListener("visibilitychange",()=>{if(!document.hidden)void pollStartup(true);});
      void pollStartup(true);
    }else if(wasUnavailable&&!startupUnavailable(opts))void pollStartup(true);
    paintStartup();
  }
  async function pollStartup(force=false){
    if(force===true)startupPollAt=-Infinity;
    if(startupPolling||!startupHost||startupUnavailable(startupOpts)||document.hidden||!window.awqmDeviceApi)return;
    const now=performance.now(),fast=!startupReceipt||startupReceipt.phase==="checking"||startupActive();
    // One timer, fast updates only during a real startup/check. Ordinary
    // readiness and terminal receipts remain discoverable across tabs, but
    // need at most one background read in roughly three timer ticks.
    if(!fast&&now-startupPollAt<2000)return;
    startupPolling=true;startupPollAt=now;const epoch=startupEpoch;
    try{const result=await window.awqmDeviceApi({action:"startup_status"});if(epoch===startupEpoch){startupReceipt=result.startup;paintStartup();}}
    catch{/* existing capability/session handling; no repeated mutation */}
    finally{startupPolling=false;}
  }
  function paintStartup(){
    if(!startupHost||!startupReceipt)return;
    const p=startupReceipt.preflight||{},phase=startupReceipt.phase;
    const storageFailure=phase==="blocked"&&(startupReceipt.reason==="disk_protection"||startupReceipt.reason?.startsWith("storage_"));
    const scope=startupOpts?.headerControl?.scope;
    const outside=scope&&startupReceipt.targets?.some(row=>!scope.members.includes(row.id)||(scope.controller&&scope.controller!==row.id));
    // Disk protection is shared across scopes. Never offer another scope's
    // device list or retry controls when checking the shared drive.
    const r=outside&&storageFailure?{...startupReceipt,targets:[],selected:false,events:[]}:startupReceipt;
    const action=document.getElementById("header-collection-action");
    if(action?.dataset.collectionAction==="start")action.disabled=headerPending||Boolean(startupActive());
    if(outside&&!storageFailure){
      window.awqmStorageStartBlocked?.(false);
      // A previous or concurrent request can cover other clusters. Neither
      // cancel it nor suggest a broader retry inside the current scope.
      startupHost.hidden=!startupActive()||startupUnavailable(startupOpts);
      if(!startupHost.hidden&&startupPaintKey!=="other-scope"){
        startupHost.replaceChildren(el("p","다른 범위에서 수집을 시작하고 있습니다. 전체 요약에서 진행 상태를 확인하세요."));
        startupPaintKey="other-scope";
      }
      return;
    }
    startupHost.hidden=Boolean(startupOpts?.expired||startupOpts?.hidden||startupOpts?.kioskActive||startupOpts?.view==="noc"||
      (startupOpts?.view!=="overview"&&!startupActive()&&phase!=="blocked"));
    if(startupHost.hidden)return;
    const otherRequest=Boolean(selectedAttempt&&r.id&&selectedAttempt!==r.id);
    const showSpace=["ready","preflight"].includes(phase)||storageFailure;
    const measured=Number.isFinite(p.free_bytes)&&["normal","warning","limited","critical"].includes(p.disk);
    const spaceUnknown=p.storage!=="accessible"||!measured;
    const cannotStart=showSpace&&(spaceUnknown||p.disk==="critical");
    if(phase!=="checking"&&phase!=="preflight"&&!p.checking)window.awqmStorageStartBlocked?.(cannotStart);
    const storageHold=cannotStart||p.write_pending;
    const readinessWarning=storageHold||!["available","active"].includes(p.local);
    const gb=p.free_bytes/1e9;
    const rounded=Number(gb.toFixed(1));
    const remaining=measured?(gb>rounded&&[5,10,20].includes(rounded)?rounded+" GB 초과":gb.toFixed(1)+" GB"):"미확인";
    let diskWarning="";
    if(showSpace&&!p.checking){
      if(spaceUnknown)diskWarning="저장 경로나 여유 공간을 확인할 수 없습니다. 드라이브 연결과 쓰기 권한을 확인하세요.";
      else if(p.disk==="critical")diskWarning="여유 공간 "+remaining+" · "+
        (p.protected?"수집 보호 중지 상태입니다. 10 GB를 초과하도록 공간을 확보하세요. 여유 공간은 자동으로 갱신됩니다.":
          "5 GB 이하로 수집을 시작할 수 없습니다. 5 GB를 초과하도록 공간을 확보하세요. 여유 공간은 자동으로 갱신됩니다.");
      else if(["warning","limited"].includes(p.disk))diskWarning="여유 공간 "+remaining+" · 20 GB 이하 주의 · 5 GB 이하에서 수집을 중지합니다.";
    }
    const key=JSON.stringify([r.id,phase,r.reason,r.retry,r.targets,r.events,{...p,free_bytes:remaining},startupOpts?.headerControl?.state,otherRequest]);
    const elapsed=startupHost.querySelector('[data-startup-elapsed]');if(elapsed)elapsed.textContent=`경과 ${r.elapsed||0}초`;
    if(key===startupPaintKey)return;
    startupPaintKey=key;
    const oldDetails=new Set([...startupHost.querySelectorAll("details[open]")].map(d=>d.dataset.startupDetails));
    const previousFocus=startupHost.contains(document.activeElement)?document.activeElement.textContent:null;
    const title=el("strong",phase==="ready"&&readinessWarning?"정기 수집 준비 확인 필요":startupPhases[phase]||"확인 중");
    if(otherRequest)title.textContent="다른 정기 수집 요청 · "+title.textContent;
    startupHost.dataset.phase=phase;
    const headline=el("div",null,"startup-header");title.setAttribute("role","status");headline.append(title);
    const children=[headline];
    if(showSpace){
      if(p.checking)children.push(el("p","저장 상태 확인 중"));
      else if(!spaceUnknown&&p.disk!=="critical"){
        const writeCheck=p.write_pending||storageFailure?"여유 공간이 시작 기준을 충족합니다. 수집을 다시 시작할 때 저장소 쓰기 상태를 확인합니다.":"수집 시작 시 저장소 쓰기 상태를 확인합니다.";
        children.push(el("p",(diskWarning?"":"여유 공간 "+remaining+" · ")+writeCheck));
      }
      if(!["available","active"].includes(p.local))children.push(el("p","로컬 수집 확인 필요"));
      if(phase!=="preflight"){
        const recheck=btn("저장 상태 다시 확인",async()=>{
          recheck.disabled=true;
          const epoch=++startupEpoch;
          try{
            const result=await window.awqmDeviceApi({action:"startup_recheck"});
            if(epoch===startupEpoch){startupReceipt=result.startup;paintStartup();}
          }finally{if(recheck.isConnected)recheck.disabled=false;}
        });
        recheck.disabled=Boolean(p.checking);
        children.push(recheck);
      }
    }
    if(startupActive()){
      const cancel=btn(phase==="recovering"?"자동 복구 취소":"시작 취소",async()=>{cancel.disabled=true;++startupEpoch;const result=await window.awqmDeviceApi({action:"startup_cancel",request_id:r.id});startupReceipt=result.startup;paintStartup();await pollStartup(true);});cancel.disabled=phase==="cancelling";headline.append(cancel);
      const e=el("span",`경과 ${r.elapsed||0}초`);e.dataset.startupElapsed="";headline.append(e);
      const phases=["preflight","ownership","database","authentication","first_collection"];
      const labels=["사전 확인","수집 권한","DB 무결성 검사","장비 인증","첫 수집"];
      const steps=el("ol",null,"startup-steps");phases.forEach((x,i)=>{const item=el("li",labels[i]);if(x===phase||(x==="database"&&phase==="recovering")||(x==="first_collection"&&phase==="waiting_result"))item.setAttribute("aria-current","step");steps.append(item);});children.push(steps);
      if(phase==="database")children.push(el("p","기존 이력 DB를 검사하고 있습니다. 검사가 끝나면 장비 인증을 시작합니다."));
      if(phase==="recovering")children.push(el("p",`${r.retry} / ${r.max_retries}회 재시도 중 · 잠금 해제 후 DB와 권한을 다시 확인합니다.`));
    }
    if(r.reason&&r.reason!=="disk_protection"&&!(storageFailure&&r.reason==="storage_locked"))
      children.push(el("p",startupReason[r.reason]||"현재 단계와 오류 코드, 저장소 및 수집 상태를 확인하세요."));
    if(phase==="blocked"){
      // Capacity checks do not clear a prior DB error or prove that the lock is gone.
      const reason=r.reason==="disk_protection"?(p.protected?"저장 공간 보호 중지":"시작 시 저장 공간 부족"):
        r.reason==="storage_locked"?"마지막 시작 시 진단 DB 잠금":storageFailure?"저장소 확인 필요":r.reason;
      children.push(el("p",`${reason} · 발생 시각 ${kstTime(r.failure_at||r.at)} · 중단 단계 ${startupPhases[r.blocked_stage]||"확인 필요"} · 재시도 ${r.retry}/${r.max_retries}`));
      const recoverable={storage_locked:"다시 시작할 대상 확인",storage_check_timeout:"다시 시작할 대상 확인",owner_active:"상태 다시 확인",owner_unavailable:"상태 다시 확인",service_active:"상태 다시 확인",service_unknown:"상태 다시 확인",close_unconfirmed:"상태 다시 확인"};
      if(r.selected&&!cannotStart&&!p.checking){
        // A blocked selection must be checked against its original target set.
        children.push(btn(otherRequest?"다른 요청의 장비 확인":"선택한 장비 다시 확인",()=>window.awqmPreviewSelectedRetry?.(r.id)));
      }else if(!r.selected&&!outside&&!cannotStart&&!p.checking&&recoverable[r.reason])children.push(btn(recoverable[r.reason],async()=>{
        if(recoverable[r.reason]==="상태 다시 확인"){
          ++startupEpoch;const result=await window.awqmDeviceApi({action:"startup_recheck"});startupReceipt=result.startup;paintStartup();
        }else document.getElementById("header-collection-action")?.click();
      }));
    }
    if(r.targets?.length&&["authentication","first_collection","waiting_result","complete","blocked","cancelling"].includes(phase)){
      children.push(el("p",`인증 완료 ${r.authenticated}대 · 첫 수집 완료 ${r.first_results}/${r.targets.length}대${r.last_result_at?" · 마지막 첫 결과 "+kstTime(r.last_result_at):""}`));
      const details=el("details");details.dataset.startupDetails="devices";details.open=oldDetails.has("devices")||startupActive();details.append(el("summary","장비별 수집 결과"));
      const grid=el("div",null,"startup-targets");for(const row of r.targets){const tile=el("div",null,"startup-target");tile.dataset.state=row.state;const name=row.label||row.id,role=row.role==="mm"?"MM":"WLC";tile.append(el("b",name.startsWith(role+"-")?name:`${role} · ${name}`),el("span",startupRows[row.state]||"미확인","startup-target-status"));if(row.reason)tile.append(el("small",startupRowReasons[row.reason]||"확인 필요"));if(row.command)tile.append(el("small",row.command+" · 수집 중"));grid.append(tile);}details.append(grid);children.push(details);
    }
    if(r.events?.length&&["blocked","complete","cancelled"].includes(phase)){
      const d=el("details");d.dataset.startupDetails="diagnostics";d.open=oldDetails.has("diagnostics");d.append(el("summary","진단 내역 보기"));const list=el("ol");for(const event of r.events)list.append(el("li",`${kstTime(event.at)} · ${startupPhases[event.phase]||event.phase}${event.reason?" · "+event.reason:""}`));d.append(list);children.push(d);
    }
    // Never collapse a failure, incomplete result, pending check or another
    // tab's receipt. Keep the successful result and diagnostics accessible.
    const compact=!otherRequest&&!r.reason&&((phase==="ready"&&!readinessWarning)||
      (phase==="complete"&&r.targets?.length&&r.first_results===r.targets.length));
    startupHost.dataset.compact=String(Boolean(compact));
    if(compact){
      const details=el("details");
      details.dataset.startupDetails=phase;
      details.open=oldDetails.has(phase);
      const summary=el("summary",phase==="ready"?"수집 준비 상태와 저장 공간":"첫 수집 결과와 진단 내역");
      details.append(summary,...children);
      startupHost.replaceChildren(details);
    }else startupHost.replaceChildren(...children);
    if(diskWarning){
      const warning=el("p",diskWarning,"operator-collection-alert");
      warning.setAttribute("role","status");
      startupHost.prepend(warning);
    }
    if(previousFocus){const next=[...startupHost.querySelectorAll("button,summary")].find(n=>n.textContent===previousFocus);next?.focus({preventScroll:true});}
  }

  function renderHeaderCollectionControl(host, opts = {}) {
    if (!host) return;
    if (opts.hidden || opts.view === "noc" || opts.kioskActive || opts.expired || (!desktopHost && !opts.isAdmin)) {
      host.hidden = true;
      startupOpts=opts;++startupEpoch;if(startupHost)startupHost.hidden=true;
      controlKeys.delete(host);
      if (host.firstChild) host.replaceChildren();
      closeHeaderPopover();
      return;
    }
    if (opts.inSettings) {
      if (controlKeys.get(host) === "settings") return;
      closeHeaderPopover();
      startupOpts = {...opts, hidden:true};
      ++startupEpoch;
      if (startupHost) startupHost.hidden = true;
      const overview = btn("현황에서 수집 관리", opts.onOpenOverview, "v15-header-btn");
      overview.id = "settings-open-overview";
      host.hidden = false;
      host.replaceChildren(overview);
      controlKeys.set(host, "settings");
      return;
    }
    const hc = opts.headerControl;
    // The header state comes from the authenticated device snapshot. A bare
    // desktop URL has never had a grant: do not turn its reopening guidance
    // into a manufactured session expiry by polling the startup endpoint.
    if(desktopHost&&hc)syncStartup(host,opts);
    else if(desktopHost){startupOpts={...opts,hidden:true};++startupEpoch;if(startupHost)startupHost.hidden=true;}
    const state = hc?.state;
    const key = desktopHost ? JSON.stringify([hc,opts.allowStopAll]) : "service-admin";
    host.hidden = false;
    if (controlKeys.get(host) === key && host.firstElementChild) return;
    closeHeaderPopover();
    controlKeys.set(host, key);
    if (!desktopHost) {
      const control = btn("수집 제어 ▾", opts.onOpenServiceCollection, "v15-header-btn");
      control.id = "header-collection-action";
      host.replaceChildren(control);
      return;
    }
    if (!hc) {
      const wait = btn("상태 확인 중", null, "v15-header-btn");
      wait.id = "header-collection-action";
      wait.disabled = true;
      host.replaceChildren(wait);
      return;
    }

    if (state === "no_devices") {
      const regBtn = btn("장비 등록", () => opts.onOpenDevices?.(), "v15-header-btn primary");
      regBtn.id = "header-collection-action";
      host.replaceChildren(regBtn);
      return;
    }

    if(state==="unavailable"){
      const wait=btn("소속 확인 필요",null,"v15-header-btn");
      wait.id="header-collection-action";
      wait.disabled=true;
      wait.title="선택한 범위의 장비를 확인할 수 없습니다. 전체 요약에서 수집 대상을 확인하세요.";
      host.replaceChildren(wait);
      return;
    }
    if (state === "handoff") {
      const waitBtn = btn("수집 연결 종료 중", null, "v15-header-btn");
      waitBtn.id = "header-collection-action";
      waitBtn.disabled = true;
      waitBtn.title = "이전 연결이 종료된 뒤 정기 수집을 시작하세요.";
      host.replaceChildren(waitBtn);
      return;
    }

    const manageButton = label => {
      const manage = btn(label, () => openStopPopover(manage, hc, opts), "v15-header-btn");
      manage.setAttribute("aria-haspopup","dialog");
      return manage;
    };
    if (hc.accountRequired) {
      const account=btn("계정 설정",()=>{
        opts.onOpenDevices?.();
        window.awqmOpenAccountReview?.(hc.accountId);
      },"v15-header-btn primary");
      account.id="header-collection-action";
      host.replaceChildren(account);
      // Account protection does not stop collectors using another credential.
      if(state==="running")host.append(manageButton("장비별 관리"));
      return;
    }
    if (hc.individuallyPaused) {
      const resume=btn("재개할 장비 확인",()=>window.awqmOpenPausedDevice?.(),"v15-header-btn primary");
      resume.id="header-collection-action";
      host.replaceChildren(resume);
      return;
    }
    if (state === "running") {
      const manage=manageButton(hc.paused?"장비별 관리":"일시정지");
      manage.id="header-collection-action";
      host.replaceChildren(manage);
      if(hc.tray_paused)host.append(btn("수집 재개",()=>window.awqmOpenCollectionTargets?.(),"v15-header-btn primary"));
      return;
    }

    // Every new start and every password-assisted resume goes through the
    // same reviewed roster. Opening the panel never sends a collection action.
    const startBtn = btn(hc.tray_paused ? "수집 재개" : "수집 대상 선택", () => {
      if (headerPending || startupActive()) return;
      if (window.awqmHasUnsavedDeviceDraft?.()) {
        opts.onNotify?.("장비 및 계정에서 작성한 내용을 저장하거나 취소한 뒤 수집 대상을 선택하세요.");
        opts.onOpenDevices?.();
        return;
      }
      window.awqmOpenCollectionTargets?.();
    }, "v15-header-btn primary");
    startBtn.id = "header-collection-action";
    startBtn.dataset.collectionAction="start";
    startBtn.disabled=headerPending||Boolean(startupActive());
    host.replaceChildren(startBtn);
    if(hc.tray_paused&&opts.allowStopAll)host.append(manageButton("장비별 관리"));
  }

  function openStopPopover(anchorBtn, hc, opts) {
    if (headerPop) { closeHeaderPopover(anchorBtn); return; }
    const pop = el("section", null, "v15-popover v15-stop-popover");
    pop.id = "header-stop-confirm-popover";
    pop.setAttribute("role", "dialog");
    pop.setAttribute("aria-label", "장비별 수집 관리");

    pop.append(
      el("h4", "장비별 수집 관리"),
      el("p", "일시정지한 장비는 직접 재개할 때까지 수집하지 않습니다. 정기 수집을 중지하면 연결을 끊고 예약된 재시도도 취소합니다.", "obs-note")
    );
    const maintLink = btn("계획 점검 설정 열기 (수집 주기)", () => {
      closeHeaderPopover();
      opts.onOpenCollection?.();
    });
    maintLink.title="계획 점검 중에도 수집은 계속하고 알림과 성공률 집계에서 제외합니다.";

    let rebootConfirm = null;
    if (hc?.reboot_observation_active) {
      const warn = el("div", null, "notice");
      warn.append(el("strong", "수동 재부팅 AP 복구 관찰 진행 중"));
      warn.append(el("p", "현재 수동 재부팅 AP의 복구 관찰이 진행 중입니다. 지금 수집을 중지하면 자동 복구 확인이 '결과 미확인'(전역 재부팅 잠금 유지)으로 남을 수 있습니다."));
      rebootConfirm = el("input");
      rebootConfirm.type = "checkbox";
      const lbl = el("label", " 복구 관찰이 중단될 수 있음을 확인했습니다.");
      lbl.prepend(rebootConfirm);
      warn.append(lbl);
      pop.append(warn);
    }

    const status = el("p", "", "obs-note");
    const stopAllBtn = btn("전체 WLC 정기 수집 중지", async () => {
      if (rebootConfirm && !rebootConfirm.checked) {
        status.textContent = "재부팅 관찰 경고 확인란에 체크하세요.";
        return;
      }
      stopAllBtn.disabled = true;
      try {
        const res = await sendHeaderAction(hc, {
          action: "stop_all",
          confirm_reboot_observation: Boolean(rebootConfirm?.checked),
        });
        if (res?.requires_reboot_confirmation) {
          status.textContent = res.warning || "재부팅 관찰 확인이 필요합니다.";
          stopAllBtn.disabled = false;
          return;
        }
        closeHeaderPopover(anchorBtn);
        opts.onNotify?.("전체 WLC 정기 수집을 중지하고 예약된 재시도를 취소했습니다.");
      } catch (err) {
        status.textContent = err?.message || "정기 수집 중지에 실패했습니다.";
        stopAllBtn.disabled = false;
      }
    }, "v15-header-btn warn");
    stopAllBtn.id = "header-stop-all-confirm";

    const ctrlList = el("ul", null, "v15-header-wlc-list");
    for (const c of hc?.controllers || []) {
      const li = el("li");
      li.dataset.controller = c.id;
      li.append(el("span", `${c.hostname || c.id} (${c.paused||c.trayPaused ? "일시정지" : c.running ? "수집 중" : "대기"}) `));
      if(!c.running&&!c.paused){
        if(c.trayPaused)li.append(btn("재개 대상 선택",()=>{
          closeHeaderPopover(anchorBtn);
          window.awqmOpenCollectionTargets?.();
        }));
        ctrlList.append(li);
        continue;
      }
      const actBtn = btn(c.paused ? (c.review?"일시정지 해제":"재개") : "일시정지", async () => {
        if (!c.paused && rebootConfirm && !rebootConfirm.checked) {
          status.textContent = "재부팅 관찰 경고 확인란에 체크하세요.";
          return;
        }
        actBtn.disabled = true;
        try {
          const payload = c.paused
            ? { action: "resume_wlc", id: c.id }
            : { action: "pause_wlc", id: c.id, confirm_reboot_observation: Boolean(rebootConfirm?.checked) };
          const res = await sendHeaderAction(hc, {...payload,selection_token:hc.selectionToken});
          if (res?.requires_reboot_confirmation) {
            status.textContent = res.warning || "재부팅 관찰 확인이 필요합니다.";
            actBtn.disabled = false;
            return;
          }
          closeHeaderPopover(anchorBtn);
        } catch (err) {
          status.textContent = err?.message || "개별 WLC 제어에 실패했습니다.";
          actBtn.disabled = false;
        }
      });
      if(c.paused&&(c.protected||hc.tray_paused||hc.resumeBlocked)){
        actBtn.disabled=true;
        li.append(el("span",c.protected?"계정 확인 필요":"트레이에서 일시정지한 장비를 먼저 재개하세요."));
      }
      li.append(actBtn);
      if (c.running) {
        const stop = btn("정기 수집 중지", async () => {
          if (rebootConfirm && !rebootConfirm.checked) {
            status.textContent = "재부팅 관찰 경고 확인란에 체크하세요.";
            return;
          }
          stop.disabled = true;
          try {
            const result = await sendHeaderAction(hc, {
              action:"header_stop_one", id:c.id, confirm_reboot_observation:Boolean(rebootConfirm?.checked)
            });
            if (result.requires_reboot_confirmation) {
              status.textContent = "복구 관찰 경고를 확인해 주세요.";
              return;
            }
            closeHeaderPopover(anchorBtn);
            opts.onNotify?.(c.id + " 정기 수집을 중지했습니다.");
          } catch (err) {
            status.textContent = err.message || "정기 수집 중지에 실패했습니다.";
          } finally { stop.disabled = false; }
        }, "v15-header-btn warn");
        stop.setAttribute("aria-label", c.id + " 정기 수집 중지");
        li.append(stop);
      }
      ctrlList.append(li);
    }

    const footer = el("div", null, "panel-tools");
    if(opts.allowStopAll&&!hc.scope)footer.append(stopAllBtn);
    footer.append(btn("닫기", () => closeHeaderPopover(anchorBtn)));
    pop.append(status, ctrlList, footer, maintLink);

    const rect = anchorBtn.getBoundingClientRect();
    document.body.appendChild(pop);
    pop.style.top = Math.max(12, Math.min(window.innerHeight - pop.offsetHeight - 12, rect.bottom + 6)) + "px";
    pop.style.left = Math.max(12, Math.min(rect.left, window.innerWidth - pop.offsetWidth - 12)) + "px";
    headerPop = pop;
    const heading=pop.querySelector("h4");
    heading.tabIndex=-1;
    heading.focus({ preventScroll: true });

    headerPopOutside = (ev) => {
      if (headerPop && !headerPop.contains(ev.target) && !anchorBtn.contains(ev.target)) closeHeaderPopover();
    };
    headerPopKey = (ev) => {
      if (ev.key === "Escape") { ev.preventDefault(); closeHeaderPopover(anchorBtn); }
    };
    document.addEventListener("pointerdown", headerPopOutside, true);
    document.addEventListener("keydown", headerPopKey, true);
  }

  // UI-007: Area Management Panel (for 그룹·구역 관리 tab).
  function areaManagementPanel() {
    const box = el("section", null, "panel v15-area-mgmt");
    box.id = "v15-area-management-panel";
    box.append(
      el("h3", "AP 구역 관리 (수동 지정 · 엑셀/CSV 일괄 등록)"),
      el("p", "우선순위: 수동 지정 > 엑셀/CSV 일괄 > AP 이름 자동 분류 > 구역 미확인. 장비 및 수집 설정은 변경하지 않습니다.", "obs-note")
    );
    const status = el("p", "구역 배정 목록을 불러오는 중…", "obs-note");
    const listHost = el("div", null, "table-wrap");

    // Manual assign form
    const form = el("form", null, "panel-tools v15-controls");
    const apIn = el("input"); apIn.placeholder = "물리 AP ID (예: default:aa:bb:cc:dd:ee:01)"; apIn.required = true;
    const bldgIn = el("input"); bldgIn.placeholder = "건물 (예: 본관)";
    const flIn = el("input"); flIn.placeholder = "층 (예: 3F)";
    const zIn = el("input"); zIn.placeholder = "구역 (예: 동관)";
    const saveBtn = el("button", "구역 수동 지정"); saveBtn.type = "submit";
    form.append(apIn, bldgIn, flIn, zIn, saveBtn);
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      try {
        await v15Post("/api/v15/areas/assign", {
          physical_ap_id: apIn.value.trim(),
          site: "default",
          building: bldgIn.value.trim(),
          floor: flIn.value.trim(),
          zone: zIn.value.trim(),
        });
        status.textContent = "AP 구역을 저장했습니다.";
        apIn.value = "";
        void loadList();
      } catch { status.textContent = "AP 구역 저장에 실패했습니다."; }
    });

    // CSV/XLSX bulk upload
    const importBar = el("div", null, "panel-tools v15-controls");
    const fileIn = el("input"); fileIn.type = "file"; fileIn.accept = ".csv,.xlsx";
    const previewBox = el("div");
    let pendingPayload = null;
    fileIn.addEventListener("change", async () => {
      const f = fileIn.files?.[0];
      if (!f) return;
      try {
        if (f.name.toLowerCase().endsWith(".xlsx")) {
          const buf = await f.arrayBuffer();
          const b64 = btoa(String.fromCharCode(...new Uint8Array(buf)));
          pendingPayload = { xlsx_base64: b64, mode: "merge" };
        } else {
          pendingPayload = { csv: await f.text(), mode: "merge" };
        }
        const res = await v15Post("/api/v15/areas/import-preview", pendingPayload);
        const c = res.preview?.counts || {};
        previewBox.replaceChildren(
          el("p", `미리보기: 유효 ${c.valid || 0} · 중복 ${c.duplicate || 0} · 충돌 ${c.conflict || 0} · 미등록 ${c.unregistered || 0} · 오류 ${c.error || 0}`, "obs-note"),
          btn("일괄 적용 확인", async () => {
            try {
              await v15Post("/api/v15/areas/import-apply", pendingPayload);
              previewBox.replaceChildren(el("p", "AP 구역 일괄 등록을 완료했습니다."));
              void loadList();
            } catch { previewBox.append(el("p", "적용에 실패했습니다.", "warn")); }
          })
        );
      } catch {
        previewBox.replaceChildren(el("p", "엑셀/CSV 파일 검증에 실패했습니다.", "warn"));
      }
    });
    const exportBtn = btn("구역 목록 CSV 내보내기", async () => {
      try {
        const res = await v15Get("/api/v15/areas/export.csv");
        const csvText = res.csv || "";
        const blob = new Blob([csvText], { type: "text/csv;charset=utf-8" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a"); a.href = url; a.download = res.filename || "awqm-ap-areas.csv";
        document.body.appendChild(a); a.click(); a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 5000);
      } catch { status.textContent = "CSV 내보내기에 실패했습니다."; }
    });
    importBar.append(el("label", "엑셀/CSV 일괄 등록 "), fileIn, exportBtn);

    async function loadList() {
      try {
        const data = await v15Get("/api/v15/areas");
        const rows = data.assignments || [];
        status.textContent = `등록된 AP 구역 매핑 ${rows.length}건`;
        if (!rows.length) {
          listHost.replaceChildren(el("p", "수동·엑셀로 지정된 구역 매핑이 없습니다. 미지정 AP는 이름 자동 규칙 또는 '구역 미확인'으로 표시됩니다.", "obs-note"));
          return;
        }
        const tbl = el("table");
        const hr = tbl.createTHead().insertRow();
        for (const h of ["물리 AP ID", "AP명", "구역 라벨", "출처", "작업"]) hr.append(el("th", h));
        const tb = tbl.createTBody();
        for (const r of rows.slice(0, 100)) {
          const tr = tb.insertRow();
          tr.append(el("td", r.physical_ap_id), el("td", r.ap_name || "—"), el("td", r.label), el("td", r.source));
          const actTd = tr.insertCell();
          actTd.append(btn("해제", async () => {
            await v15Post("/api/v15/areas/remove", { physical_ap_id: r.physical_ap_id });
            void loadList();
          }));
        }
        const wrap = el("div", null, "table-wrap");
        wrap.append(tbl);
        listHost.replaceChildren(wrap);
      } catch { status.textContent = "AP 구역 목록을 불러오지 못했습니다."; }
    }

    box.append(form, importBar, previewBox, status, listHost);
    void loadList();
    return box;
  }

  // UI-021: AWQM Self-Diagnostics Panel (inside 수집 관리 / 수집 진단).
  function selfDiagnosticsPanel() {
    const box = el("section", null, "panel v15-self-diag-panel");
    box.id = "v15-self-diagnostics-panel";
    const head = el("div", null, "panel-heading");
    head.append(el("h4", "AWQM 자체 상태"), btn("새로 고침", () => void load()));
    const body = el("div", "AWQM 자체 상태를 확인하는 중…");
    box.append(head, body);

    async function load() {
      try {
        const d = await v15Get("/api/v15/self-diagnostics");
        const st = d.storage || {};
        const fc = st.forecast || {};
        const q = d.queues || {};
        const sf = d.storage_failures || {};
        const sup = d.internal_suppressed_exceptions || {};
        const rssMb = d.process?.rss_bytes != null ? (d.process.rss_bytes / (1024 * 1024)).toFixed(1) + " MiB" : "미확인";
        const cpuTxt = d.process?.cpu_percent != null ? `${d.process.cpu_percent}%` : "측정 대기";
        const dbMb = st.total_db_bytes != null ? (st.total_db_bytes / (1024 * 1024)).toFixed(2) + " MiB" : "미확인";
        const freeGb = st.disk_free_bytes != null ? (st.disk_free_bytes / (1024 ** 3)).toFixed(2) + " GiB" : "미확인";
        const daysLeft = fc.estimated_remaining_days != null ? `약 ${fc.estimated_remaining_days}일` : (fc.label || fc.status || "산출 불가");
        const tbl = el("table");
        const tb = tbl.createTBody();
        for (const [k, v] of [
          ["수집 소유 프로세스", d.owner_label || d.owner || "미확인"],
          ["기준 시각 (KST)", kstTime(d.observed_at)],
          ["프로세스 CPU / 메모리 (RSS)", `${cpuTxt} / ${rssMb}`],
          ["관측 DB 합계 (중복 제거)", dbMb],
          ["사용 가능 디스크 공간", freeGb],
          ["예상 잔여 보관 기간", `${daysLeft} (${fc.label || fc.status || "—"})`],
          ["최근 24시간 DB 쓰기 실패", `${sf.count_24h ?? 0}건`],
          ["대기열 (정기/조사) · 억제 예외", `${q.routine_pending ?? 0}/${q.investigation_pending ?? 0} · ${sup.total ?? 0}건`],
        ]) {
          const tr = tb.insertRow();
          const th = el("th", k); th.scope = "row";
          tr.append(th, el("td", v));
        }
        const wrap = el("div", null, "table-wrap");
        wrap.append(tbl);
        body.replaceChildren(
          el("p", "로컬 계측 정보입니다. 조회만으로 삭제·압축·서비스 재시작·추가 SSH를 수행하지 않습니다.", "obs-note"),
          wrap
        );
      } catch {
        body.replaceChildren(el("p", "AWQM 자체 상태를 불러오지 못했습니다.", "warn"));
      }
    }
    void load();
    return box;
  }

  // UI-013: Collection Policy Editor + UI-021 Self-Diagnostics + Diagnostics shortcut (for 수집 관리).
  // Keep only non-secret form values in the current document.
  let collectionDraft=null, abandonCollectionPanel=null;
  function clearCollectionDraft(){
    collectionDraft=null;
    abandonCollectionPanel?.();
    abandonCollectionPanel=null;
  }
  function collectionPolicyPanel(opts = {}) {
    const box = el("section", null, "panel v15-collection-policy-panel");
    box.id = "v15-collection-policy-panel";
    const effectiveNote=el("h3","현재 기본 주기 확인 중…");
    effectiveNote.dataset.cadenceEffective="true";
    const status = el("p", "수집 정책을 불러오는 중…", "obs-note");
    status.setAttribute("role","status");
    const form = el("form", null, "settings-cadence-form");
    form.noValidate=true;
    const differentiated=el("input");
    differentiated.type="checkbox";
    differentiated.id="quiet-collection";
    const schedule=el("label");
    schedule.append(differentiated," 업무시간과 그 외 시간의 주기 구분");
    const startSel = el("select");
    const endSel = el("select");
    for (let h = 0; h <= 24; h++) {
      if (h < 24) startSel.append(new Option(String(h).padStart(2, "0") + ":00", String(h)));
      if (h > 0) endSel.append(new Option(String(h).padStart(2, "0") + ":00", String(h)));
    }
    function secondsInput(max){
      const field=el("input");
      field.type="number";field.min="60";field.max=String(max);field.required=true;
      return field;
    }
    const bizInt=secondsInput(600),offInt=secondsInput(1200);
    const holidaysIn = el("input");
    holidaysIn.placeholder = "예) 2026-01-01, 2026-05-05";
    holidaysIn.size = 32;
    const saveBtn = el("button", "수집 정책 저장"); saveBtn.type = "submit";
    saveBtn.disabled=true;

    const l1 = el("label", "업무 시작 "); l1.append(startSel);
    const l2 = el("label", "업무 종료 "); l2.append(endSel);
    const l3 = el("label", "업무 주기 "); l3.append(bizInt," 초");
    const l4 = el("label", "비업무 주기 "); l4.append(offInt," 초");
    const l5 = el("label", "휴무일 "); l5.append(holidaysIn);
    for(const [field,label] of [[startSel,"업무 시작"],[endSel,"업무 종료"],[bizInt,"업무 주기"],
      [offInt,"비업무 주기"],[holidaysIn,"휴무일"]])field.setAttribute("aria-label",label);
    const manual=el("details");
    manual.id="settings-manual-cadence";
    const manualOptions=el("div",null,"settings-cadence-options");
    manualOptions.append(l1,l2,l3,l4,l5);
    manual.append(el("summary","수집 상세 설정"),schedule,
      el("p","한국 시간 기준입니다. 구분을 끄면 업무 주기로 하루 종일 수집합니다. 휴무일은 연도-월-일 형식으로 쉼표로 구분해 입력하세요.","obs-note"),
      manualOptions,el("p","업무 주기는 60~600초, 비업무 주기는 업무 주기 이상 1,200초 이하입니다. 장비 보호를 위한 명령별 최소 간격은 유지됩니다.","obs-note"));
    const presets=[
      {label:"표준 (권장)",business:60,offhours:120,hint:"등록한 업무시간과 휴무일은 그대로 둡니다."},
      ...[1,2,3,5].map(minutes=>({label:"항상 "+minutes+"분",business:60*minutes,offhours:60*minutes,
        hint:"야간·주말·휴무일에도 같은 간격을 사용합니다."})),
    ];
    const presetBar=el("div",null,"panel-tools settings-cadence-presets");
    presetBar.setAttribute("role","group");
    presetBar.setAttribute("aria-label","수집 주기 빠른 선택");
    const persisted=el("p",null,"obs-note");
    persisted.dataset.cadencePersisted="true";
    const plan=el("div",null,"settings-cadence-preview");
    plan.dataset.cadencePreview="true";
    plan.hidden=true;
    const projection=el("p");
    let pendingPreset=null, previewOpener=null;
    function closePreview(focus=false){
      plan.hidden=true;
      pendingPreset=null;
      saveBtn.disabled=pending||!opts.canEdit||!ready||conflicted||!!invalidInput();
      if(focus)previewOpener?.focus();
    }
    const applyPreview=btn("입력에 반영",()=>{
      if(!pendingPreset||!interactive()||!opts.canEdit||!ready||pending)return;
      bizInt.value=String(pendingPreset.business);
      offInt.value=String(pendingPreset.offhours);
      closePreview();
      rememberDraft();
      if(!saveBtn.disabled)status.textContent="입력에 반영했습니다. 수집 정책 저장을 누르면 변경됩니다.";
      saveBtn.focus();
    });
    const cancelPreview=btn("미리보기 취소",()=>closePreview(true));
    plan.append(projection,applyPreview,cancelPreview);
    const presetButtons=presets.map(preset=>{
      const button=btn(preset.label,()=>{
        if(!interactive()||!opts.canEdit||!ready||pending||conflicted)return;
        pendingPreset=preset;
        previewOpener=button;
        const days=canonicalDays(holidaysIn.value.split(",").map(s=>s.trim()).filter(Boolean));
        projection.textContent=`미리보기 · 업무/비업무 ${preset.business}초 / ${preset.offhours}초 · ${preset.hint}`;
        if(preset.business!==preset.offhours){
          projection.textContent+=` 평일 ${startSel.selectedOptions[0].textContent}~${endSel.selectedOptions[0].textContent} KST · 휴무일 ${days?days.split(",").length:0}일.`;
          if(!differentiated.checked)
            projection.textContent+=" 시간대별 주기 구분이 꺼져 있어 저장 후 예상 기본 주기는 상시 60초입니다. 두 주기를 사용하려면 수집 상세 설정에서 구분을 켜세요.";
        }
        plan.hidden=false;
        saveBtn.disabled=true;
        applyPreview.focus();
      });
      button.setAttribute("aria-pressed","false");
      presetBar.append(button);
      return button;
    });
    const draftNote=el("p",null,"obs-note");
    draftNote.dataset.cadenceDraft="true";
    draftNote.setAttribute("aria-live","polite");
    const discardDraft=btn("수집 정책 입력 버리기",()=>{
      if(!interactive()||pending||!ready)return;
      closePreview();
      collectionDraft=null;
      delete box.dataset.settingsDirty;delete box.dataset.edited;
      conflicted=false;
      loadInputs(ready.policy);
      draftNote.textContent="저장하지 않은 입력을 버렸습니다.";
      displayStatus(ready);
      discardDraft.hidden=true;
      lock(false);
    });
    discardDraft.hidden=true;
    const trackDraft=()=>{closePreview();rememberDraft();};
    form.addEventListener("change",trackDraft);
    form.addEventListener("input",trackDraft);
    const inputs=[startSel,endSel,bizInt,offInt,holidaysIn,differentiated];
    form.append(manual,draftNote,saveBtn,discardDraft);
    const path="/api/v15/collection-policy";
    const scope=()=>desktopHost?desktopToken():document.body?.dataset?.sessionView;
    const panelScope=scope();
    const callerGeneration=opts.cadenceOwner?.();
    const ownerMatches=()=>Boolean(panelScope)&&panelScope===scope()&&callerGeneration!=null&&
      opts.cadenceOwner?.()===callerGeneration;
    const active=()=>box.isConnected&&ownerMatches();
    const interactive=()=>active()&&!document.body?.dataset?.sessionPending;
    let ready=null,pending=false,conflicted=false;
    const readForm=()=>inputs.map(field=>field===differentiated?field.checked:field.value);
    function invalidInput(){
      if(Number(startSel.value)>=Number(endSel.value))return "업무 종료는 시작보다 늦어야 합니다.";
      if(!bizInt.validity.valid)return "업무 주기를 60~600초 사이의 정수로 입력하세요.";
      if(!offInt.validity.valid||Number(offInt.value)<Number(bizInt.value))
        return "비업무 주기는 업무 주기 이상 1,200초 이하의 정수로 입력하세요.";
      const days=new Set(holidaysIn.value.split(",").map(day=>day.trim()).filter(Boolean));
      if(days.size>3660)return "휴무일은 3,660일까지 등록할 수 있습니다.";
      for(const day of days){
        const date=new Date(day+"T00:00:00Z");
        if(!/^\d{4}-\d{2}-\d{2}$/.test(day)||day.startsWith("0000")||!Number.isFinite(date.valueOf())||
            date.toISOString().slice(0,10)!==day)return "휴무일에 실제 날짜를 입력하세요. 예) 2026-12-25";
      }
      return "";
    }
    let loadedForm=[];
    const binding=d=>d?.readback&&((fileAndPrefs(d)&&Number.isSafeInteger(d.readback.file_updated_at))||
      (d.readback.file_version===null&&d.readback.file_updated_at===null))?
      JSON.stringify([d.policy.policy_version,d.readback.file_version,d.readback.file_updated_at]):null;
    const currentDraft=()=>Boolean(collectionDraft&&collectionDraft.scope===panelScope&&collectionDraft.generation===callerGeneration);
    function rememberDraft(){
      if(!interactive()||!opts.canEdit||pending||!ready||conflicted)return;
      const values=readForm();
      const dirty=values.some((value,index)=>loadedForm[index]!==value);
      const basis=binding(ready);
      collectionDraft=dirty&&basis&&values[4].length<=44000?
        {scope:panelScope,generation:callerGeneration,basis,values}:null;
      if(dirty)box.dataset.edited="1";
      else delete box.dataset.edited;
      if(dirty&&!collectionDraft)box.dataset.settingsDirty="true";
      else delete box.dataset.settingsDirty;
      const error=invalidInput();
      draftNote.textContent=error||(dirty?`저장하지 않은 입력 · ${differentiated.checked?
        "업무 "+bizInt.value+"초 / 비업무 "+offInt.value+"초":"항상 "+bizInt.value+"초"}`:"");
      saveBtn.disabled=!!error;
      discardDraft.hidden=!dirty;
    }
    function restoreDraft(d){
      if(!opts.canEdit||!currentDraft()) { collectionDraft=null;return; }
      discardDraft.hidden=false;
      box.dataset.edited="1";
      if(collectionDraft.basis!==binding(d)){
        conflicted=true;
        draftNote.textContent="다른 화면에서 저장한 정책이 바뀌어 이전 입력을 적용하지 않았습니다. 이전 입력을 버린 뒤 새 값으로 편집하세요.";
        return;
      }
      inputs.forEach((field,index)=>{
        if(field===differentiated)field.checked=collectionDraft.values[index];
        else field.value=collectionDraft.values[index];
      });
      manual.open=true;
      draftNote.textContent=invalidInput()||"저장하지 않은 입력 · 이 탭의 임시 입력을 복원했습니다.";
    }
    abandonCollectionPanel=()=>{
      if(!box.isConnected)return;
      if(ready)loadInputs(ready.policy);
      delete box.dataset.settingsDirty;delete box.dataset.edited;
      ready=null;conflicted=false;closePreview();lock(true);
      discardDraft.hidden=true;
      draftNote.textContent="인증 또는 수집 소유권이 바뀌어 임시 입력을 지웠습니다. 화면을 다시 열어 확인하세요.";
    };
    const lock=value=>{
      for(const element of inputs)element.disabled=value||!opts.canEdit||!ready||conflicted;
      const locked=value||!opts.canEdit||!ready||conflicted;
      saveBtn.disabled=locked||!!invalidInput();
      discardDraft.disabled=value||!ready;
      for(const element of presetButtons)element.disabled=locked;
    };
    function seconds(value){return Number.isSafeInteger(value)&&value>0?value:null;}
    function displayStatus(d,label){
      const c=d.cadence||{};
      const effective=seconds(c.effective_seconds)||seconds(c.effective_base_seconds);
      const transition=d.policy?.business_interval===d.policy?.offhours_interval?null:seconds(c.next_transition_at);
      effectiveNote.textContent=effective?
        (desktopHost?"현재 기본 주기 · ":"설정 기준 예상 기본 주기 ")+effective+"초":"현재 기본 주기 확인 불가";
      label=label||(fileAndPrefs(d)?"저장된 수집 정책":d.readback?.file_version?"일부 저장 상태만 확인":"별도 저장 파일 미확인");
      const receipt=d.worker_receipt;
      let evidence=desktopHost?" 실행 중인 장비에 적용됐는지는 아직 확인되지 않았습니다.":
        " · 실행 중 수집기 적용은 확인되지 않았습니다.";
      if(receipt&&receipt.checked>0){
        evidence=` · 서비스 수집 일정과 저장 버전 일치 ${receipt.matching_loaded}/${receipt.registered}대`+
          ` · 다른 버전 ${receipt.other_loaded}대 · 일정 미확인 ${receipt.registered-receipt.checked}대`;
        evidence+=receipt.execution_checked>0?
          ` · 저장 이후 최근 1시간 정기 Radio 성공 기록 ${receipt.matching_executed}/${receipt.execution_checked}대`+
            (receipt.last_execution_at?" · 최근 성공 "+kstTime(receipt.last_execution_at):""):
          " · 저장 이후 정기 Radio 실행 기록 미확인";
        if(receipt.execution_checked>0&&receipt.matching_loaded>receipt.execution_checked)
          evidence+=` · 실행 증거 미확인 ${receipt.matching_loaded-receipt.execution_checked}대`;
      }
      status.textContent=label+evidence+(transition?" · 다음 전환 "+kstTime(transition):"");
    }
    function loadInputs(p){
      startSel.value=String(p.business_start_hour);
      endSel.value=String(p.business_end_hour);
      bizInt.value=String(p.business_interval);
      offInt.value=String(p.offhours_interval);
      differentiated.checked=p.differentiated;
      holidaysIn.value=(p.holidays||[]).join(", ");
      loadedForm=readForm();
      const selected=presets.findIndex(preset=>preset.business===p.business_interval&&preset.offhours===p.offhours_interval&&
        (p.differentiated||preset.business===preset.offhours));
      presetButtons.forEach((button,i)=>button.setAttribute("aria-pressed",String(i===selected)));
      const label=presets[selected]?.label||"사용자 지정";
      persisted.textContent=!p.differentiated?`${label} · 상시 ${p.business_interval}초 · 시간대별 주기 구분 꺼짐`:
        `${label} · 업무 ${p.business_interval}초 / 비업무 ${p.offhours_interval}초`+
        ` · 평일 ${startSel.selectedOptions[0].textContent}~${endSel.selectedOptions[0].textContent} (한국 시간)`;
    }
    const canonicalDays=value=>Array.from(new Set(value||[])).sort().join(",");
    const sameEdit=(policy,draft)=>["business_start_hour","business_end_hour","business_interval","offhours_interval",
      "differentiated","cadence_profile"].every(key=>policy?.[key]===draft[key])&&
      canonicalDays(policy?.holidays)===canonicalDays(draft.holidays);
    function fileAndPrefs(d){
      return d.readback?.file_version===d.policy?.policy_version&&(!desktopHost||d.readback?.preferences_match===true);
    }


    form.addEventListener("submit", async ev=>{
      ev.preventDefault();
      if(!interactive()||!opts.canEdit||pending||!ready||pendingPreset||conflicted||invalidInput())return;
      const draft={
        business_start_hour:Number(startSel.value),business_end_hour:Number(endSel.value),
        business_interval:Number(bizInt.value),offhours_interval:Number(offInt.value),
        holidays:holidaysIn.value.split(",").map(s=>s.trim()).filter(Boolean),
        differentiated:differentiated.checked,cadence_profile:ready.policy.cadence_profile,
      };
      pending=true;box.dataset.settingsSaving="true";lock(true);status.textContent="저장 상태를 확인하는 중입니다.";
      try{
        const fresh=await v15Get(path);
        if(!active())return;
        if(fresh.policy?.policy_version!==ready.policy.policy_version||
           fresh.readback?.file_version!==ready.readback?.file_version||
           fresh.readback?.file_updated_at!==ready.readback?.file_updated_at){
          ready=fresh;
          loadInputs(ready.policy);
          if(currentDraft())restoreDraft(ready);
          else{
            conflicted=true;
            discardDraft.hidden=false;
            draftNote.textContent="다른 화면에서 저장한 정책이 바뀌어 이전 입력을 적용하지 않았습니다.";
          }
          displayStatus(ready,"다른 화면에서 수집 정책이 바뀌었습니다. 새 값을 확인하세요.");
          return;
        }
        if(!interactive())return;
        let reply=null;
        try{reply=await v15Post(path,draft);}catch{/* Partial writes must be read back independently. */}
        if(!active())return;
        const checked=await v15Get(path);
        if(!active())return;
        const fileMatch=checked.readback?.file_version===checked.policy?.policy_version;
        const receipt=reply?.ok===true&&reply.policy?.policy_version===checked.policy?.policy_version;
        if(receipt&&sameEdit(checked.policy,draft)&&fileAndPrefs(checked)){
          ready=checked;loadInputs(checked.policy);
          collectionDraft=null;discardDraft.hidden=true;draftNote.textContent="";
          delete box.dataset.settingsDirty;delete box.dataset.edited;
          displayStatus(checked,"수집 주기를 저장했습니다.");
          if(desktopHost)void window.awqmRefreshDevices?.();
        }else{
          ready=null;
          const display=fileMatch&&desktopHost&&checked.readback?.preferences_match===false?
            "정책 파일은 확인했지만 Desktop 설정 저장소와 값이 다릅니다.":"저장 결과를 확정할 수 없습니다.";
          displayStatus(checked,display+" 화면을 다시 열어 확인하세요.");
        }
      }catch{
        if(active()){
          ready=null;
          effectiveNote.textContent="현재 기본 주기 확인 불가";
          status.textContent="저장 결과를 다시 확인하지 못했습니다. 실행 중 수집기 적용도 확인되지 않았습니다.";
        }
      }finally{pending=false;delete box.dataset.settingsSaving;if(active())lock(false);}
    });

    async function load(){
      lock(true);
      try{
        const incoming=await v15Get(path);
        if(!active())return;
        if(!incoming.policy||!incoming.policy.policy_version)throw Error("missing_policy");
        ready=incoming;loadInputs(ready.policy);restoreDraft(ready);
        displayStatus(ready);
      }catch{
        if(active()){
          effectiveNote.textContent="현재 기본 주기 확인 불가";
          status.textContent="수집 정책을 불러오지 못했습니다.";
        }
      }finally{if(active())lock(false);}
    }

    const advanced=el("details");advanced.id="settings-self-diagnostics";
    advanced.append(el("summary","AWQM 자체 상태 확인"),selfDiagnosticsPanel());
    box.append(effectiveNote,persisted,status,
      el("p","권장 주기 · 한국 시간 평일 08시부터 17시 전까지 1분, 그 외 시간과 등록한 휴무일 2분","obs-note"));
    if(!opts.canEdit)box.append(el("p","수집 주기는 관리자만 변경할 수 있습니다.","obs-note"));
    box.append(presetBar,plan,form,advanced);
    void load();
    return box;
  }

  // UI-008: RF Quality Policy Settings Panel (for 품질 판단 설정 tab).
  function qualityPolicyPanel(opts = {}) {
    const box = el("section", null, "panel v15-quality-policy-panel");
    box.id = "v15-quality-policy-panel";
    box.append(
      el("h3", "공통 품질 기준"),
      el("p", "AP·구역의 1시간 유효 평균에 적용합니다. 현재 관측값과 1시간 등급은 다를 수 있으며, 장비 장애를 확정하지 않습니다.", "obs-note"),
    );
    const status = el("p", "품질 평가 정책을 불러오는 중…", "obs-note");
    status.setAttribute("role", "status");
    const form = el("form", null, "v15-controls");
    const advanced = el("details");
    advanced.append(el("summary", "구역 기준 및 최소 유효율"));
    const fields = {};
    for (const [key, label, container, min, max] of [
      ["util_watch", "채널 사용률 주의(% 이상)", form, 0, 100],
      ["util_danger", "채널 사용률 위험(% 이상)", form, 0, 100],
      ["interf_watch", "간섭률 주의(% 이상)", form, 0, 100],
      ["interf_danger", "간섭률 위험(% 이상)", form, 0, 100],
      ["noise_watch", "NF 주의(dBm 초과)", form, -130, 0],
      ["noise_danger", "NF 위험(dBm 초과)", form, -130, 0],
      ["zone_watch_pct", "구역 위험비율 주의(%)", advanced, 0, 100],
      ["zone_danger_pct", "구역 위험비율 위험(%)", advanced, 0, 100],
      ["zone_combined_watch_pct", "구역 주의+위험 합계(%)", advanced, 0, 100],
      ["ap_min_valid_pct", "AP 최소 유효율(%)", advanced, 0, 100],
      ["zone_min_valid_pct", "구역 최소 유효율(%)", advanced, 0, 100],
    ]) {
      const inp = el("input");
      inp.type = "number";
      inp.name = key;
      inp.min = String(min);
      inp.max = String(max);
      inp.step = "any";
      inp.required = true;
      inp.disabled = true;
      inp.style.width = "5.5rem";
      fields[key] = inp;
      const lbl = el("label", label + " ");
      lbl.append(inp);
      container.append(lbl);
    }
    form.append(advanced);
    let state = null, busy = false;
    const saveBtn = el("button", "품질 평가 정책 저장"); saveBtn.type = "submit";
    const preview = el("section", null, "obs-note");
    preview.hidden = true;
    const values = el("ul");
    const resetBtn = btn("공통 기본값 미리보기", () => {
      values.replaceChildren();
      for (const [key, value] of Object.entries(state.standard_thresholds)) {
        const input = fields[key];
        values.append(el("li", input.parentNode.firstChild.textContent + input.value + " → " + value));
      }
      preview.hidden = false;
      stage.focus();
    });
    const stage = btn("입력에만 반영", () => {
      for (const [key, value] of Object.entries(state.standard_thresholds)) fields[key].value = String(value);
      preview.hidden = true;
      toggle();
      status.textContent = "공통 기본값을 입력에만 반영했습니다. 저장 전에는 운영 기준이 바뀌지 않습니다.";
      saveBtn.focus();
    });
    const cancel = btn("기본값 미리보기 취소", () => { preview.hidden = true; resetBtn.focus(); });
    preview.append(el("h4", "공통 품질 기준만 변경"), el("p", "구역 및 지속·반복 기준은 그대로 유지합니다."), values, stage, cancel);
    const reloadBtn = btn("저장된 정책 다시 읽기", () => load());
    reloadBtn.hidden = true;
    const discardBtn = btn("편집 취소", () => {
      if (!state || busy || !opts.canEdit || !dirty()) return;
      preview.hidden = true;
      accept(state, "저장하지 않은 입력을 취소했습니다. 마지막 확인 기준 · ");
      toggle();
      fields.util_watch.focus();
    });
    form.append(resetBtn, preview, discardBtn, saveBtn, reloadBtn);
    form.addEventListener("input", () => { preview.hidden = true; toggle(); });
    function dirty() {
      return Boolean(state) && Object.entries(fields).some(([key, input]) =>
        input.value === "" || input.valueAsNumber !== state.policy[key]);
    }
    function toggle() {
      const disabled = !opts.canEdit || busy || !state;
      for (const input of Object.values(fields)) input.disabled = disabled;
      saveBtn.disabled = resetBtn.disabled = disabled;
      discardBtn.disabled = disabled || !dirty();
      // Loading a saved policy may fail without creating a draft. Only an
      // actual write must block navigation, including its read-back.
      if (state) box.dataset.settingsDirty = String(dirty());
      box.dataset.settingsSaving = String(busy && box.dataset.settingsDirty === "true");
    }
    toggle();
    function accept(d, label) {
      state = d;
      for (const [key, input] of Object.entries(fields)) input.value = String(d.policy[key]);
      const standard = Object.entries(d.standard_thresholds).every(([key, value]) => d.policy[key] === value);
      status.textContent = label + (standard ? "표준" : "사용자 지정") +
        " · 정책 버전 " + d.policy.policy_version + " · 변경 이력 " + d.policy.history.length + "건";
    }
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (!state || busy || !opts.canEdit || !preview.hidden) return;
      const changes = {};
      for (const [key, input] of Object.entries(fields)) {
        if (!input.value || !Number.isFinite(input.valueAsNumber)) return;
        if (state.policy[key] !== input.valueAsNumber) changes[key] = input.valueAsNumber;
      }
      if (!Object.keys(changes).length) { status.textContent = "저장할 변경 사항이 없습니다."; return; }
      const scope = desktopHost ? desktopToken() : document.body?.dataset?.sessionView;
      const current = () => box.isConnected && scope === (desktopHost ? desktopToken() : document.body?.dataset?.sessionView);
      busy = true;
      toggle();
      try {
        const res = await v15Post("/api/v15/rf-policy", {expected_revision:state.revision, threshold_changes:changes});
        if (!current()) return;
        if (!res.ok) {
          state = null;
          reloadBtn.hidden = false;
          status.textContent = res.error === "stale_rf_policy" ?
            "다른 화면에서 품질 기준이 변경되었습니다. 저장하지 않았습니다." :
            "저장 결과를 확인하지 못했습니다. 저장된 정책을 다시 읽어주세요.";
          return;
        }
        const verified = await v15Get("/api/v15/rf-policy");
        if (!current()) return;
        if (verified.revision !== res.revision || !Object.entries(changes).every(([key,value]) => verified.policy[key] === value)) {
          state = null;
          reloadBtn.hidden = false;
          status.textContent = "저장 결과가 다시 읽은 정책과 다릅니다. 저장된 정책을 다시 읽어주세요.";
          return;
        }
        accept(verified, "품질 기준 저장 확인 · ");
      } catch {
        if (current()) status.textContent = "저장을 확인하지 못했습니다. 주의 < 위험 및 범위 0~100 / NF −130~0을 확인하세요.";
      } finally { busy = false; toggle(); }
    });

    async function load() {
      reloadBtn.hidden = true;
      preview.hidden = true;
      busy = true;
      toggle();
      try { accept(await v15Get("/api/v15/rf-policy"), "저장된 공통 기준 · "); }
      catch {
        status.textContent = "품질 평가 정책을 불러오지 못했습니다.";
        state = null;
        reloadBtn.hidden = false;
      } finally { busy = false; toggle(); }
    }
    box.append(status, form);
    void load();
    return box;
  }

  // Individual settings files. Observation backups have a separate workflow.
  function unifiedDataBackupPanel(opts = {}) {
    const box = el("section", null, "panel v15-backup-hub");
    box.id = "v15-unified-backup-panel";
    box.append(el("h3","항목별 설정 파일"));
    const grid = el("div", null, "v15-backup-cards");
    box.append(grid);
    const c1 = el("section", null, "panel v15-backup-card");
    c1.dataset.backupCategory = "user_settings";
    c1.append(el("h4", "내 화면과 관심 장비"));
    if (opts.userSettingsLegacyHost) c1.append(opts.userSettingsLegacyHost);
    grid.append(c1);
    if (opts.canPolicy === false) return box;

    const c2 = el("section", null, "panel v15-backup-card");
    c2.dataset.backupCategory = "device_policy";
    c2.append(
      el("h4", "장비 및 운영 정책"),
      el("p", "수집 주기, 품질 기준, AP 구역을 선택해 복원할 수 있습니다. 장비 이름과 표시 그룹은 별도 장비 설정에서 복원하세요.", "obs-note")
    );
    const pStatus = el("p", "", "obs-note");
    const pActions = el("div", null, "panel-tools");
    pActions.append(btn("장비·운영 정책 백업 다운로드", () => void v15Download("/api/v15/backup/policy-export", "AWQM-device-policy-backup.json")));
    const pFile = el("input"); pFile.type = "file"; pFile.accept = ".json";
    const pPreview = el("div");
    const pMode = el("select");
    pMode.append(new Option("없는 항목만 추가", "merge"), new Option("선택한 값 덮어쓰기", "replace"));
    const pModeLabel = el("label", "적용 방식 ");
    pModeLabel.append(pMode);
    let generation = 0, raw = "", confirmed = null, checks = new Map();
    const pList = el("div"), pSummary = el("p", "", "obs-note");
    pStatus.setAttribute("role", "status");
    const labels = {add:"추가", update:"변경", conflict:"충돌 · 현재 값 유지", excluded:"선택 안 함",
      unchanged:"같음", unsupported:"별도 WLC 설정 복원에서만 가능"};
    function invalidate() {
      generation++;
      confirmed = null;
      applyBtn.disabled = true;
      pSummary.textContent = "선택한 항목과 적용 방식을 다시 미리보세요.";
    }
    const previewBtn = btn("복원 내용 미리보기", () => void previewPolicy(false));
    const applyBtn = btn("미리 본 내용 적용", async () => {
      if (!confirmed) return;
      const approval = confirmed;
      const revision = ++generation;
      confirmed = null;
      applyBtn.disabled = true;
      pFile.disabled = pMode.disabled = previewBtn.disabled = true;
      for (const cb of checks.values()) cb.disabled = true;
      try {
        const result = await postPolicyFile("/api/v15/backup/policy-apply", approval);
        if (revision === generation) {
          const applied = result.applied || [];
          const names = {collection_policy:"수집 관리 정책", rf_policy:"품질 판단 설정", areas:"AP 구역 배정"};
          const outcomes = {applied:"적용됨", kept:"유지", failed:"실패", not_attempted:"미실행",
            rolled_back:"복구됨", rollback_unverified:"복구 확인 필요"};
          const checked = Object.entries(result.sections || {}).flatMap(([key,item]) =>
            names[key] && outcomes[item.status] ? [names[key]+": "+outcomes[item.status]] : []);
          if (result.ok !== true) {
            pStatus.textContent = result.outcome === "rollback_verified" ? "복원에 실패했지만 이전 설정으로 돌아왔습니다." :
              result.outcome === "rollback_unverified" ? "복원에 실패했습니다. 이전 설정 복구 여부를 확인해 주세요." :
              "복원에 실패했습니다.";
          } else {
            pStatus.textContent = applied.length ? "복원 완료: " + applied.map(key => names[key] || key).join(", ") : "변경된 설정이 없습니다.";
          }
          if (checked.length) pSummary.textContent = checked.join(" · ");
        }
      } catch (error) {
        if (revision === generation) pStatus.textContent = error.message === "policy_file_post_413" ?
          "8 MiB를 넘는 정책 파일은 적용하지 않았습니다." :
          "복원을 확인하지 못했습니다. 현재 설정을 확인한 뒤 다시 미리보세요.";
      } finally {
        pFile.disabled = pMode.disabled = previewBtn.disabled = false;
        for (const cb of checks.values()) cb.disabled = cb.dataset.unsupported === "true";
      }
    });
    applyBtn.disabled = true;
    previewBtn.disabled = true;
    async function previewPolicy(initial) {
      if (!raw) return;
      const revision = ++generation, mode = pMode.value;
      const selected = initial ? null : [...checks].filter(([, cb]) => cb.checked).map(([section]) => section);
      confirmed = null;
      applyBtn.disabled = true;
      pStatus.textContent = "선택한 설정과 현재 값을 비교하는 중입니다.";
      try {
        const prev = await postPolicyFile("/api/v15/backup/policy-preview", {raw, mode, selected_sections:selected});
        if (revision !== generation || !pPreview.isConnected) return;
        const next = new Map(), list = el("ul");
        for (const item of prev.checklist || []) {
          const li = el("li"), label = el("label"), cb = el("input");
          cb.type = "checkbox";
          cb.checked = item.selected === true;
          cb.disabled = item.section === "wlc_metadata";
          cb.dataset.unsupported = String(cb.disabled);
          cb.onchange = invalidate;
          next.set(item.section, cb);
          label.append(cb, document.createTextNode(` ${item.label} (${labels[item.action] || "확인 필요"})`));
          li.append(label);
          list.append(li);
        }
        checks = next;
        pList.replaceChildren(list);
        const sections = prev.confirmed_sections;
        if (typeof prev.preview_token === "string" && Array.isArray(sections) && sections.length) {
          confirmed = {raw, mode, selected_sections: sections, preview_token: prev.preview_token};
          applyBtn.disabled = false;
        }
        pSummary.textContent = `추가 ${prev.counts?.add || 0} · 변경 ${prev.counts?.update || 0} · 충돌 ${prev.counts?.conflict || 0} · 제외 ${prev.counts?.excluded || 0}`;
        pStatus.textContent = confirmed ? "선택과 적용 방식을 확인한 뒤 적용하세요." : "선택한 복원 가능 항목이 없습니다.";
      } catch (error) {
        if (revision === generation) pStatus.textContent = error.message === "policy_file_post_413" ?
          "8 MiB를 넘는 정책 파일은 미리볼 수 없습니다." :
          "이 파일을 미리볼 수 없습니다. 파일 형식·전송 크기·접근 권한을 확인하세요.";
      }
    }
    pFile.addEventListener("change", async () => {
      invalidate();
      const revision = generation, file = pFile.files?.[0];
      raw = "";
      pMode.disabled = false;
      checks = new Map();
      pList.replaceChildren();
      previewBtn.disabled = true;
      if (!file) return;
      if (file.size > 8 * 1024 * 1024) {
        pStatus.textContent = "파일이 정책 백업 읽기 한도(8 MiB)를 넘습니다.";
        return;
      }
      pMode.disabled = true;
      try {
        const content = await file.arrayBuffer();
        if (revision !== generation) return;
        pMode.disabled = false;
        raw = content.byteLength ? content : null;
        previewBtn.disabled = !raw;
        if (raw) await previewPolicy(true);
      } catch {
        if (revision === generation) {
          pMode.disabled = false;
          pStatus.textContent = "파일을 읽지 못했습니다.";
        }
      }
    });
    pMode.addEventListener("change", () => { invalidate(); if (raw && !checks.size) void previewPolicy(true); });
    pPreview.append(pModeLabel, pSummary, pList, previewBtn, applyBtn);
    const pRestoreLbl = el("label", "정책 복원 파일 선택 "); pRestoreLbl.append(pFile);
    c2.append(pActions, pRestoreLbl, pStatus, pPreview);

    grid.append(c2);
    return box;
  }

  const symptoms = new Map([
    ["comm_stall", "통신 정지 의심"],
    ["join_fail", "신규 단말 접속 실패"],
    ["ap_drop", "AP 관측 끊김"],
    ["radio_bss_loss", "Radio 또는 BSSID 관측 끊김"],
    ["client_drop", "단말 활동 급감"],
    ["other", "기타 증상"],
  ]);
  const reportStates = new Map([
    ["OPEN_MANUAL", "신고 접수"], ["OPEN", "자동 감지"],
    ["RECOVERED_CONFIRMED", "복구 확인 후 종료"],
  ]);
  function reportSymptom(value) {
    return value==="radio_error"?"Radio 오류 증가":symptoms.get(value)||"증상 미확인";
  }
  function reportState(value) {
    return reportStates.get(value)||"처리 상태 미확인";
  }

  // UI-014 §15.5.1 (FIX-03): Manual VOC/Operator Hang Report & Approved Single-AP Investigation Panel (AP Detail).
  function manualHangReportPanel(opts = {}) {
    const box = el("details", null, "obs-detail-section v15-hang-manual-panel field-record");
    box.id = "v15-manual-hang-panel";
    const summary = el("summary", "현장 기록");
    const body = el("div");
    box.append(summary, body);

    body.append(el("p", "신고를 기록할 때는 장비에 추가로 접속하지 않습니다. 단말 정보가 필요하면 아래 기록에서 이 AP의 추가 조회를 승인하세요.", "obs-note"));

    const form = el("form", null, "v15-controls");
    const symSel = el("select");
    for (const [value, label] of symptoms) symSel.append(new Option(label, value));
    const chSel = el("select");
    chSel.append(new Option("사용자 신고", "voc"), new Option("운영자 관찰", "operator"));
    const noteIn = el("input");
    noteIn.placeholder = "증상 메모 (선택)";
    noteIn.maxLength = 200;
    const regBtn = el("button", "신고만 기록");
    regBtn.type = "submit";
    symSel.setAttribute("aria-label","신고 증상");
    chSel.setAttribute("aria-label","접수 경로");
    const received=el("input");received.type="datetime-local";
    const receipt=el("label","실제 신고 시각 (KST, 모르면 비움)");
    receipt.append(received);
    form.append(symSel, chSel, receipt, noteIn, regBtn);

    const status = el("p", "", "obs-note");
    const listHost = el("div");
    body.append(form, status, listHost);

    const scope = {physical_ap_id:opts.physical_ap_id, owner_wlc_id:opts.owner_wlc_id, anchor:opts.anchor};
    let sequence = 0;
    async function loadIncidents(offset = 0) {
      const request = ++sequence;
      const current = () => box.isConnected && box.open && !box.inert && request === sequence;
      listHost.replaceChildren();
      try {
        if (!scope.anchor || !scope.owner_wlc_id) throw Error("missing_owner");
        const res = await v15Get("/api/v15/hang/incidents?" + new URLSearchParams({...scope, offset}));
        if (!current()) return;
        const rows = res.rows;
        if (!Array.isArray(rows) || res.offset !== offset) throw Error("invalid_page");
        if (!rows.length) {
          listHost.append(el("p", "신고 또는 자동 감지 기록이 없습니다.", "obs-note"));
          return;
        }
        const ul = el("ul", null, "v15-header-wlc-list");
        for (const inc of rows.slice(0, 8)) {
          const li = el("li");
          const symptom = reportSymptom(inc.symptom_type);
          const state = reportState(inc.state);
          li.append(el("span", `${symptom} · ${state} (${kstTime(inc.recorded_at)})`),
                    el("small", "사건 ID " + inc.incident_id));
          const tools = el("div", null, "panel-tools");
          if (inc.state !== "RECOVERED_CONFIRMED") {
            tools.append(btn("이 AP의 단말 정보 추가 조회 승인", async () => {
              try {
                const j = await v15Post("/api/v15/hang/investigate", {
                  incident_id: inc.incident_id,
                  ...scope, ap_name: opts.ap_name,
                  commands: ["show ap debug client-table"],
                });
                status.textContent = `단말 정보 추가 조회 대기 중 (${j.job?.job_id || ""})`;
              } catch {
                status.textContent = "단말 정보 추가 조회를 승인하지 못했습니다. AP와 담당 WLC를 다시 확인하세요.";
              }
            }));
            tools.append(btn("복구 확인 후 사건 종료", async () => {
              if(!confirm("복구를 확인하고 이 사건을 종료할까요? 이 사건의 대기 중인 추가 조사도 취소됩니다."))return;
              try {
                const r = await v15Post("/api/v15/hang/recovery", {
                  ...scope, incident_id: inc.incident_id,
                  source: "operator_confirmed",
                });
                status.textContent = `복구를 확인하고 사건을 종료했습니다. (대기 조사 취소 ${(r.incident?.cancelled_jobs || []).length}건)`;
                void loadIncidents();
              } catch {
                status.textContent = "복구를 기록하지 못했습니다. AP와 담당 WLC를 다시 확인하세요.";
              }
            }));
          }
          li.append(tools);
          ul.append(li);
        }
        listHost.append(ul);
        if (offset) listHost.append(btn("이전 신고", () => loadIncidents(offset-8)));
        if (res.has_next) listHost.append(btn("다음 신고", () => loadIncidents(offset+8)));
      } catch {
        if (current()) listHost.replaceChildren(el("p", "현재 AP와 담당 WLC의 신고 기록을 확인할 수 없습니다. AP 상세를 다시 조회하세요.", "obs-note"));
      }
    }

    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (!opts.physical_ap_id) { status.textContent = "물리 AP ID를 확인할 수 없습니다."; return; }
      const actual=received.value?Date.parse(received.value+"+09:00")/1000:null;
      if(actual!==null&&(!Number.isInteger(actual)||actual<=0||actual>Date.now()/1000)){
        status.textContent="신고 시각은 현재 시각보다 늦을 수 없습니다.";return;
      }
      regBtn.disabled = true;
      try {
        const res = await v15Post("/api/v15/hang/manual-report", {
          physical_ap_id: opts.physical_ap_id,
          ap_name: opts.ap_name || opts.physical_ap_id,
          owner_wlc_id: opts.owner_wlc_id || "",
          ...(actual===null?{}:{actual_report_utc:actual}),
          symptom_type: symSel.value,
          channel: chSel.value,
          note: noteIn.value.trim(),
        });
        status.textContent = res.incident?.linked_existing
          ? `기존 진행 중 사건(${res.incident.incident_id})에 신고를 연결했습니다.`
          : `신고를 기록했습니다. 장비에 추가로 접속하지 않았습니다. 사건 ID ${res.incident?.incident_id || ""}`;
        noteIn.value = "";received.value="";
        void loadIncidents();
      } catch {
        status.textContent = "신고를 기록하지 못했습니다.";
      } finally {
        regBtn.disabled = false;
      }
    });

    box.addEventListener("toggle", () => { if (box.open) void loadIncidents(); });
    return box;
  }

  // UI-020: Multi-AP Common-Cause Analysis Panel (장애 관리 → 공통 원인 분석, 0 SSH).
  function commonCausePanel(opts = {}) {
    const box = el("section", null, "panel v15-common-cause-panel");
    box.id = "v15-common-cause-panel";
    const head = el("div", null, "panel-heading");
    head.append(el("h3", "다수 AP 공통 원인 분석 (UI-020)"), btn("다시 분석", () => void load()));
    box.append(
      head,
      el("p", "같은 증상군(단절군 · 접속·Hang군 · RF 품질군)의 최초 유효 근거 기준 5분 고정 창에서 고유 서비스 AP 2대 이상·공통 차원(WLC·구역·다중 WLC 접속 실패 집중)을 조사용으로 묶습니다. 추가 SSH·일괄 조사·일괄 재부팅을 실행하지 않습니다.", "obs-note")
    );
    const body = el("div", "공통 원인 후보를 분석하는 중…");
    box.append(body);

    async function load() {
      try {
        const qs = new URLSearchParams();
        appendRfScope(qs, opts);
        const d = await v15Get("/api/v15/common-cause" + (qs.toString() ? "?" + qs : ""));
        body.replaceChildren();
        if (d.available === false) {
          body.append(el("p", membershipNotice(d), "notice"));
          return;
        }
        if (d.complete === false) body.append(el("p", "일부 사건 출처 조회 불가 · 공통 원인 전체 건수 미확인", "notice"));
        if (d.unverified_targets) body.append(el("p", "서비스 AP 식별·소속 근거 부족으로 제외한 기록 "+d.unverified_targets+"건", "obs-note"));
        const clusters = d.clusters || [];
        const gaps = d.collection_path_notices || [];
        const indiv = d.individual_incidents || [];

        if (gaps.length) {
          const warn = el("div", null, "notice");
          warn.append(el("strong", `수집 경로 확인 필요 (${gaps.length}건)`));
          for (const g of gaps) {
            warn.append(el("p", `${g.dimension_label} · ${g.symptom_label} · ${g.affected_ap_count}대 (${kstTime(g.first_evidence_utc)}) — 수집 공백·지연만 확인되어 장비 장애로 단정하지 않습니다.`));
          }
          body.append(warn);
        }

        if (!clusters.length) {
          body.append(el("p", `공통 원인 묶음 후보가 없습니다. (개별 조사 대상 AP ${indiv.length}건 · AM/WIPS 제외 ${d.excluded_non_service_aps || 0}대)`, "obs-note"));
        } else {
          const tbl = el("table");
          const hr = tbl.createTHead().insertRow();
          for (const h of ["증상군", "공통 범위", "우선 확인 후보", "대상 AP", "최초·최근 시각", "근거 · 한계", "연계"]) hr.append(el("th", h));
          const tb = tbl.createTBody();
          for (const cl of clusters) {
            const tr = tb.insertRow();
            const apTxt = cl.target_ap_count != null
              ? `${cl.affected_ap_count} / ${cl.target_ap_count}대 (${cl.affected_ratio_pct}%)`
              : `${cl.affected_ap_count}대 (전체 인벤토리 미확정)`;
            const notes = [
              ...(cl.supporting_evidence || []),
              ...(cl.conflicting_evidence || []),
              ...(cl.unconfirmed_items || []),
            ].join(" · ");
            tr.append(
              el("td", cl.symptom_label),
              el("td", cl.dimension_label),
              el("td", cl.primary_candidate),
              el("td", apTxt),
              el("td", `${kstTime(cl.first_evidence_utc)} ~ ${kstTime(cl.latest_evidence_utc)}`),
              el("td", notes),
            );
            const actTd = tr.insertCell();
            if (opts.onOpenIncident && cl.incident_ids?.length) {
              const links = el("details");
              links.append(el("summary", "개별 사건 "+cl.incident_ids.length+"건"));
              for (const id of cl.incident_ids) {
                links.append(btn(String(id), () => opts.onOpenIncident(id)));
              }
              actTd.append(links);
            }
            if (opts.onOpenComparison && cl.comparison_anchor_utc) {
              actTd.append(btn("전후 비교 열기", () => opts.onOpenComparison({
                scope: cl.dimension === "same_area" ? "zone" : "ap",
                area_id: cl.dimension === "same_area" ? cl.dimension_key : undefined,
                physical_ap_id: cl.dimension !== "same_area" ? cl.ap_ids?.[0] : undefined,
                target_label: cl.dimension_label,
                t_utc: cl.comparison_anchor_utc,
              })));
            }
          }
          const wrap = el("div", null, "table-wrap");
          wrap.append(tbl);
          body.append(wrap);
        }
        body.append(el("p", d.note || "", "obs-note"));
      } catch {
        body.replaceChildren(el("p", "공통 원인 분석을 불러오지 못했습니다.", "warn"));
      }
    }

    void load();
    return box;
  }

  // Stage 6 (Owner Decision 1 + V141-10): Separated Control Account & Field Attestation Panel (장비 및 계정).
  function controlAccountPanel(opts = {}) {
    const box = el("section", null, "panel v15-control-account-panel");
    box.id = "v15-control-account-slot";
    box.append(
      el("h3", "단일 AP 수동 재부팅 제어 전용 계정 (조회 계정과 분리)"),
      el("p", "일반 읽기 전용 WLC 조회 계정·세션과 완전히 분리됩니다. 별도 enable 비밀번호 없이 로그인 즉시 #(Privileged EXEC) 프롬프트로 진입하는 권한 계정만 등록할 수 있으며, 미등록 상태에서도 일반 수집은 정상 동작합니다.", "obs-note")
    );
    const status = el("p", "제어 계정 상태를 확인하는 중…", "obs-note");
    const form = el("form", null, "v15-controls");
    const userIn = el("input"); userIn.placeholder = "제어 전용 계정명"; userIn.maxLength = 128; userIn.required = true;
    const pwIn = el("input"); pwIn.type = "password"; pwIn.placeholder = "제어 비밀번호 (세션 기본)"; pwIn.maxLength = 1024; pwIn.required = true;
    const remIn = el("input"); remIn.type = "checkbox";
    const remLbl = el("label", " 보호 저장소에 저장 (Desktop DPAPI / Service ACL)"); remLbl.prepend(remIn);
    const saveBtn = el("button", "제어 계정 저장"); saveBtn.type = "submit";
    const clearBtn = btn("제어 계정 삭제", async () => {
      try {
        await v15Post("/api/v15/control/account", { clear: true });
        userIn.value = ""; pwIn.value = "";
        status.textContent = "제어 전용 계정을 삭제했습니다.";
        void load();
      } catch { status.textContent = "제어 계정 삭제에 실패했습니다."; }
    });
    if (!opts.canEdit) { saveBtn.disabled = true; clearBtn.disabled = true; }
    form.append(userIn, pwIn, remLbl, saveBtn, clearBtn);

    const lockHost = el("div");
    box.append(status, form, lockHost);

    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      try {
        await v15Post("/api/v15/control/account", {
          username: userIn.value.trim(),
          password: pwIn.value,
          remember: remIn.checked,
        });
        pwIn.value = "";
        status.textContent = "제어 전용 계정을 저장했습니다.";
        void load();
      } catch {
        status.textContent = "제어 계정 저장에 실패했습니다. 입력값·권한·보호 저장소를 확인하세요.";
      }
    });

    async function load() {
      try {
        const d = await v15Get("/api/v15/control/status");
        const acc = d.account || {};
        userIn.value = acc.username || "";
        remIn.checked = Boolean(acc.remember);
        const holdTxt = acc.auth_held ? ` · [인증 보류: ${acc.auth_held_reason || "재확인 필요"}]` : "";
        status.textContent = `${acc.configured ? "등록됨" : "미등록"} · 보관: ${acc.storage_scope || "세션 메모리"} · 현장 증빙 WLC ${(d.attestations || []).length}대${holdTxt}`;
        lockHost.replaceChildren();
        if (d.active_lock) {
          const lk = d.active_lock;
          const warn = el("div", null, "notice");
          warn.append(el("strong", `전역 수동 AP 재부팅 잠금 활성 (${lk.request_id} · ${lk.state})`));
          warn.append(el("p", `대상 MAC ${lk.ap_mac} · owner ${lk.owner_wlc_id} · 원장 연속성 ${d.continuity?.ok ? "정상" : "점검 필요"}`));
          if (lk.state === "OUTCOME_UNCONFIRMED" && opts.canEdit) {
            const noteIn = el("input"); noteIn.placeholder = "현장 확인 및 잠금 해제 사유";
            warn.append(noteIn, btn("현장 확인 후 잠금 해제", async () => {
              if (!noteIn.value.trim()) return;
              try {
                await v15Post("/api/v15/control/resolve", { request_id: lk.request_id, confirmation_note: noteIn.value.trim() });
                void load();
              } catch { status.textContent = "잠금 해제에 실패했습니다."; }
            }));
          }
          lockHost.append(warn);
        }
      } catch {
        status.textContent = "제어 계정 상태를 확인하지 못했습니다.";
      }
    }
    void load();
    return box;
  }

  // Stage 6 (UI-014 §15.6): AP Detail Manual Single-AP Reboot Entry (strictly manual, gated, zero auto-trigger).
  function manualApRebootPanel(opts = {}) {
    const box = el("details", null, "obs-detail-section v15-ap-reboot-panel");
    box.id = "v15-manual-ap-reboot-panel";
    box.append(el("summary", "단일 AP 수동 재부팅 (현장 증빙·제어 권한 필요)"));
    const body = el("div");
    box.append(body);
    body.append(
      el("p", "단일 서비스 AP에 대한 수동 조치입니다. Hang 탐지·알림·상세 조사·스케줄러는 재부팅을 자동 실행하지 않으며, 운영자가 별도 SSH로 apboot wired-mac 지원 및 #(Privileged EXEC) 권한을 확인·증빙한 MD WLC에서만 활성화됩니다.", "obs-note")
    );
    const status = el("p", "제어 준비 상태를 확인하는 중…", "obs-note");
    const info = el("p", `대상 AP: ${opts.ap_name || "미확인"} · 소속 WLC: ${opts.owner_wlc_id || "미확인"} · 최근 단말: ${opts.clients_count != null ? opts.clients_count + "대" : "미확인"} (실제 서비스 영향 전체와 다를 수 있음)`, "obs-note");
    const actionBtn = btn("단일 AP 수동 재부팅 요청 (최종 확인 필요)", null, "v15-header-btn warn");
    actionBtn.disabled = true;
    body.append(info, status, actionBtn);

    if (opts.readinessOnly) {
      status.textContent = "비활성: 확인된 실행 경로와 대상·권한 검증이 완료되기 전에는 재부팅을 요청할 수 없습니다.";
      return box;
    }
    box.addEventListener("toggle", async () => {
      if (!box.open) return;
      try {
        const d = await v15Get("/api/v15/control/status");
        const acc = d.account || {};
        const att = (d.attestations || []).find(a => a.wlc_id === opts.owner_wlc_id && a.apboot_wired_mac_supported && a.privileged_exec_verified);
        if (d.active_lock) {
          status.textContent = `차단됨: 전역 재부팅 잠금 활성(${d.active_lock.request_id} · ${d.active_lock.state}). 동시 재부팅은 금지됩니다.`;
          actionBtn.disabled = true;
        } else if (!acc.configured || acc.auth_held) {
          status.textContent = acc.auth_held
            ? "차단됨: 제어 계정 인증 보류 상태입니다. 장비 및 계정에서 제어 계정을 재확인하세요."
            : "비활성: 장비 및 계정 탭에서 별도의 제어 전용 계정(# 직접 진입)을 등록해야 합니다.";
          actionBtn.disabled = true;
        } else if (!att) {
          status.textContent = "비활성: 이 WLC에 대한 운영자 현장 SSH 확인 증빙(apboot wired-mac 지원 및 # 권한)이 등록되지 않았습니다(자동 apboot ? 프로브 금지).";
          actionBtn.disabled = true;
        } else if (!opts.canControl) {
          status.textContent = "비활성: 현재 계정에 제어 실행 권한이 없습니다.";
          actionBtn.disabled = true;
        } else {
          status.textContent = `준비됨: 증빙 WLC ${att.wlc_id} (${att.management_ip}) · 명령 템플릿 apboot wired-mac <검증된 MAC>`;
          actionBtn.disabled = false;
        }
      } catch {
        status.textContent = "제어 준비 상태를 확인하지 못했습니다.";
        actionBtn.disabled = true;
      }
    });
    return box;
  }

  return {
    v15Get,
    v15Post,
    v15Download,
    postPolicyFile,
    maintenanceStatusBadge,
    freshnessBadge,
    scheduleSummaryWidget,
    hourlyRfPanel,
    areaHeatmapPanel,
    comparisonPanel,
    displaySettings,
    renderHeaderCollectionControl,
    areaManagementPanel,
    selfDiagnosticsPanel,
    collectionPolicyPanel, clearCollectionDraft,
    qualityPolicyPanel,
    unifiedDataBackupPanel,
    manualHangReportPanel, reportSymptom, reportState,
    commonCausePanel,
    controlAccountPanel,
    manualApRebootPanel,
    kstTime,
  };
})();

