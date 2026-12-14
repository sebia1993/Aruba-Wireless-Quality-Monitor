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
        body: JSON.stringify({ path }),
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
        body: JSON.stringify({ path, json: payload }),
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

  async function v15Download(path, fallbackFilename) {
    let res;
    if (desktopHost) {
      const token = desktopToken();
      if (!token) throw new Error("desktop_token_missing");
      res = await fetch("/api/desktop/analysis", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-AWQM-Settings": token },
        body: JSON.stringify({ path }),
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
        status.textContent = "선택한 조건의 시간대별 RF 집계 기록이 없습니다.";
        return;
      }
      status.textContent = `정책 ${data.policy_version || "v1.5"} · 대역 ${data.band} · 24시간 KST` + (data.business_hours ? " · 업무시간(08:00~17:00)" : "");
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
        else if (state === "unmeasured") valText = "미측정";
        else if (state === "held" || state === "withheld") valText = `보류(${dCnt})`;
        else if (state === "maintenance_excluded") valText = "점검";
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
        ["대상 / 유효 / 위험 / 주의 AP", `${z.N ?? 0} / ${z.V ?? 0} / ${z.D ?? 0} / ${z.W ?? 0} (점검 제외 ${z.maintenance_excluded_aps ?? 0}대)`],
        ["평균 사용률 / 간섭률", `${fmtR(m.util_mean)}% / ${fmtR(m.interf_mean)}%`],
        ["등급용 NF / 원본 NF (FIX-01)", `${fmtR(m.grade_nf_mean)} dBm / ${fmtR(m.raw_nf_mean)} dBm (측정확인 필요 ${z.measurement_check_count ?? 0}대)`],
        ["일시 / 지속 / 누적 위험 AP", `일시 ${z.transient_risk_aps ?? 0}대 · 지속 ${z.sustained_risk_aps ?? 0}대 · 누적 위험률 ${h.cumulative_risk_pct != null ? Math.round(h.cumulative_risk_pct * 10) / 10 + "%" : "—"}`],
        ["동시 최대 위험 비율", h.simultaneous_peak?.calculable ? `${Math.round(h.simultaneous_peak.peak_risk_pct * 10) / 10}% (프레임 유효율 ${Math.round(h.simultaneous_peak.frame_coverage_pct * 10) / 10}%)` : "산출 불가"],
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
      drill.replaceChildren(el("h5", title), tbl, actions);
    }

    async function load() {
      status.textContent = "시간대별 RF 집계를 조회하는 중…";
      const qs = new URLSearchParams({ band: bandSel.value });
      const ds = kstDayStartFromDateInput(dateInput.value);
      if (ds != null) qs.set("day_start", String(ds));
      if (bizCheck.checked) qs.set("business_hours", "1");
      if (opts.controller) qs.set("controller", opts.controller);
      if (opts.areaId) qs.set("area_id", opts.areaId);
      if (opts.physicalApId) qs.set("physical_ap_id", opts.physicalApId);
      try {
        const data = await v15Get("/api/v15/hourly-rf?" + qs);
        renderGrid(data);
      } catch {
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

    async function loadAreas() {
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
      if (opts.controller) qs.set("controller", opts.controller);
      try {
        const data = await v15Get("/api/v15/area-heatmap?" + qs);
        renderAreas(data);
      } catch {
        status.textContent = "구역 히트맵을 조회하지 못했습니다.";
      }
    }

    function renderAreas(data) {
      areaHost.replaceChildren();
      pager.replaceChildren();
      const areas = data?.areas || [];
      status.textContent = `총 ${data?.total_areas || 0}개 구역 · ${curPage}페이지 · 정책 ${data?.policy_version || "v1.5"}`;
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
          td.textContent = c.state === "danger" ? `${z.danger_pct ?? ""}%` : c.state === "watch" ? "주" : c.state === "normal" ? "양" : c.state === "withheld" ? "보" : c.state === "maintenance" ? "점" : "";
          td.title = `${a.label} ${String(c.hour).padStart(2, "0")}시 · 상태 ${c.state} · 대상 ${z.total_aps ?? 0} / 유효 ${z.valid_aps ?? 0} / 위험 ${z.danger_aps ?? 0}`;
          td.addEventListener("click", () => void loadApHeatmap(a.area_id, a.label || "구역 미확인", c.start));
        }
      }
      areaHost.append(tbl);
      const totalPages = Math.max(1, Math.ceil((data.total_areas || 0) / (data.size || 25)));
      if (totalPages > 1) {
        const prev = btn("이전", () => { if (curPage > 1) { curPage--; void loadAreas(); } });
        prev.disabled = curPage <= 1;
        const next = btn("다음", () => { if (curPage < totalPages) { curPage++; void loadAreas(); } });
        next.disabled = curPage >= totalPages;
        pager.append(prev, el("span", `${curPage} / ${totalPages}`), next);
      }
    }

    async function loadApHeatmap(areaId, areaLabel, anchorUtc) {
      apHost.replaceChildren(el("p", `${areaLabel} AP×24시간 히트맵 조회 중…`, "obs-note"));
      const qs = new URLSearchParams({ area_id: areaId, band: bandSel.value, page: "1", size: "100" });
      const ds = kstDayStartFromDateInput(dateInput.value);
      if (ds != null) qs.set("day_start", String(ds));
      if (bizCheck.checked) qs.set("business_hours", "1");
      if (opts.controller) qs.set("controller", opts.controller);
      try {
        const data = await v15Get("/api/v15/ap-heatmap?" + qs);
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
        header.append(btn("닫기", () => apHost.replaceChildren()));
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
            td.textContent = c.state === "danger" ? "위" : c.state === "watch" ? "주" : c.state === "normal" ? "양" : c.state === "withheld" ? "보" : "";
            td.title = `${ap.ap_name} ${String(c.hour).padStart(2, "0")}시 · ${c.state}`;
            if (opts.onOpenComparison && c.start) {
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
    box.append(el("p", "기준 시각 T를 중심으로 이전 [T−W, T)와 이후 [T, T+W)를 비교합니다. 조회 및 내보내기는 추가 SSH를 실행하지 않습니다.", "obs-note"));

    let width = [300, 600, 1800].includes(Number(opts.width_seconds)) ? Number(opts.width_seconds) : 600;
    let currentT = opts.t_utc || opts.actual_report_at || opts.first_valid_anomaly_at || opts.auto_candidate_at || Math.floor(Date.now() / 1000) - 600;
    let tSource = opts.t_source || "";

    const controls = el("div", null, "panel-tools v15-controls");
    const tInput = el("input");
    tInput.type = "datetime-local";
    tInput.setAttribute("aria-label", "기준 시각 T (KST)");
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

    controls.append(el("label", "기준 T(KST) "), tInput, bandSel, widthWrap, applyBtn, exportXlsxBtn, exportHtmlBtn);
    const body = el("div", null, "v15-comparison-body");
    box.append(controls, body);

    function buildQuery() {
      const qs = new URLSearchParams({
        scope: opts.scope || "ap",
        band: bandSel.value,
        width: String(width),
        t_utc: String(currentT),
      });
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

    async function runQuery() {
      body.replaceChildren(el("p", "전후 비교를 계산하는 중…", "obs-note"));
      try {
        const data = await v15Get("/api/v15/comparison?" + buildQuery());
        renderResult(data);
      } catch {
        body.replaceChildren(el("p", "전후 비교를 조회하지 못했습니다.", "warn"));
      }
    }

    function renderResult(data) {
      body.replaceChildren();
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
        body.append(el("p", `기준 시각 T 근접 관측 (${ns.observed_kst}, T${ns.offset_seconds >= 0 ? "+" : ""}${ns.offset_seconds}초): 사용률 ${ns.utilization ?? "미측정"}% · 간섭률 ${ns.interference ?? "미측정"}% · NF ${ns.noise ?? "미측정"} dBm · 단말 ${ns.clients ?? "미측정"}대`, "obs-note"));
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

  return {
    v15Get,
    v15Post,
    v15Download,
    maintenanceStatusBadge,
    freshnessBadge,
    scheduleSummaryWidget,
    hourlyRfPanel,
    areaHeatmapPanel,
    comparisonPanel,
    kstTime,
  };
})();
