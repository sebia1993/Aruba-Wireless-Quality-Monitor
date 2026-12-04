"use strict";

window.AwqmIncidentWorkbench = (() => {
  function node(tag, text, style) {
    const element = document.createElement(tag);
    if (text != null) element.textContent = text;
    if (style) element.className = style;
    return element;
  }

  function action(label, callback) {
    const button = node("button", label);
    button.type = "button";
    button.addEventListener("click", callback);
    return button;
  }

  function tone(state) {
    return ({PERSISTENT:"risk", DETECTED:"risk", RECOVERING:"watch", RESOLVED:"resolved"})[state] || "muted";
  }

  function badge(state, labels) {
    const item = node("span", labels[state] || state || "미확인", "case-badge");
    item.dataset.tone = tone(state);
    return item;
  }

  function mount(root, filters) {
    const grid = node("div", null, "case-grid");
    grid.id = "incident-workbench";
    const index = node("section", null, "case-panel case-index");
    const heading = node("div", null, "case-heading");
    const total = node("span", "", "case-meta");
    heading.append(node("h3", "위험 관측 목록"), total);
    const list = node("div", null, "case-list"), pages = node("div");
    list.setAttribute("aria-label", "저장된 위험 관측");
    const detail = node("section", null, "case-panel case-detail");
    detail.setAttribute("aria-label", "선택한 위험 관측");
    index.append(heading, filters, list, pages);
    grid.append(index, detail);
    root.replaceChildren(grid);
    function state(message, emptyDetail) {
      list.replaceChildren(node("p", message, "case-empty"));
      total.textContent = "";
      pages.replaceChildren();
      detail.replaceChildren(node("p", emptyDetail, "case-empty"));
    }
    function select(id) {
      for (const entry of list.querySelectorAll("button[data-case]")) {
        entry.setAttribute("aria-pressed", String(entry.dataset.case === id));
      }
    }
    function show(data, pager, choose, labels, kst) {
      if (data.scope === "ledger_unavailable") {
        state("장애 이력 저장소를 조회할 수 없습니다.", "선택할 수 있는 관측이 없습니다.");
        return;
      }
      total.textContent = data.total + "건";
      list.replaceChildren();
      for (const item of data.rows) {
        const button = action(null, () => choose(item.incident_id));
        button.dataset.case = item.incident_id;
        button.setAttribute("aria-pressed", "false");
        const title = node("span", null, "case-row-title");
        title.append(node("strong", item.ap_name), badge(item.display_state, labels));
        button.append(title, node("span", item.controller + " · " + item.band, "case-meta"),
          node("span", "마지막 관측 " + kst(item.last_at), "case-meta"));
        list.append(button);
      }
      if (!data.rows.length) {
        list.append(node("p", "조회 범위에 저장된 위험 관측이 없습니다.", "case-empty"));
      }
      pages.replaceChildren(pager);
    }
    state("저장 이력 조회 중", "관측 상세 조회 대기");
    grid.workbench = {detail, state, select, show};
    return grid.workbench;
  }

  function showDetail(root, data, {labels, kst, chart, selectRevision}) {
    const meta = node("div", null, "case-status");
    meta.append(badge(data.display_state, labels), node("span", "서비스 영향 미검증", "case-badge"));
    const head = node("header", null, "case-heading-block");
    head.append(node("h3", data.ap_name + " · " + data.band),
      node("p", data.controller + " · " + data.incident_id, "case-meta"), meta);
    const tools = node("div", null, "case-tools");
    const metrics = node("div", null, "case-metrics");
    const controls = node("div", null, "case-revision");
    const tabs = node("div", null, "case-tabs");
    tabs.setAttribute("role", "group");
    tabs.setAttribute("aria-label", "장애 분석 근거");
    const timeline = node("section"), causes = node("section"), cli = node("section");
    const panels = [timeline, causes, cli];
    const names = ["타임라인", "원인 후보 / 근거", "CLI 원문"];
    const buttons = names.map((label, i) => action(label, () => activate(i)));
    function activate(index) {
      panels.forEach((panel, i) => {
        panel.hidden = i !== index;
        buttons[i].setAttribute("aria-pressed", String(i === index));
      });
    }
    for (const [i, panel] of panels.entries()) {
      panel.setAttribute("aria-label", names[i]);
      panel.className = "case-tab-content";
      tabs.append(buttons[i]);
    }
    const events = node("ol", null, "case-timeline");
    const revisions = new Map();
    timeline.append(node("h4", "저장된 관측 타임라인"));
    for (const item of data.timeline) {
      const entry = node("li");
      const choose = action("근거 #" + item.revision, () => selectRevision(item.revision));
      revisions.set(item.revision, choose);
      entry.append(node("strong", labels[item.state] || item.state),
        node("span", kst(item.at), "case-meta"), choose);
      events.append(entry);
    }
    timeline.append(events);
    const trend=node("section",null,"case-trend");
    trend.setAttribute("aria-label","관련 Radio 추세");
    trend.append(node("h4","관련 Radio 추세"),node("p","이 건의 근거 버전에 저장된 관측 시각 기준","case-meta"));
    const samples=new Map();
    for(const event of data.timeline){
      const row=event.evidence;
      if(Number.isFinite(row.observed_at))samples.set(row.observed_at,row);
    }
    const series=[...samples.values()].sort((a,b)=>a.observed_at-b.observed_at);
    if(series.some(row=>Number.isFinite(row.utilization)||Number.isFinite(row.interference))){
      const start=series[0].observed_at, end=series[series.length-1].observed_at;
      trend.append(chart({rows:series,resolution:"raw",start:start===end?start-30:start,end:start===end?end+30:end}));
    }else trend.append(node("p","이 건에 저장된 사용률·간섭률 표본이 없습니다."));
    timeline.append(trend);
    const facts = node("p"), basis = node("div"), limitations = node("div"), related = node("div");
    causes.append(node("h4", "관측 사실"), facts, node("h4", "가능 원인 / 확인 후보"), basis,
      node("h4", "반대 근거 · 판단 제한"), limitations, related);
    const review = node("details", null, "case-review");
    review.append(node("summary", "운영자 검증 및 검증 이력"));
    root.replaceChildren(head, tools, controls, metrics, tabs, ...panels, review);
    activate(0);
    function setEvidence(event, withheld) {
      const ev = event.evidence;
      for (const [revision, button] of revisions) button.setAttribute("aria-pressed", String(event.revision === revision));
      metrics.replaceChildren();
      for (const [label, key, suffix] of [["채널 사용률","utilization","%"], ["간섭률","interference","%"],
                                          ["Noise Floor","noise"," dBm"], ["품질 점수","quality_score"," / 100"]]) {
        const cell = node("div");
        cell.append(node("span", label, "case-meta"), node("strong", Number.isFinite(ev[key]) ? ev[key] + suffix : "미측정"));
        metrics.append(cell);
      }
      facts.textContent = "Radio 관측 " + kst(ev.observed_at) + " · 근거 #" + event.revision +
        " · " + (labels[event.state] || event.state);
      limitations.replaceChildren();
      for (const text of withheld) limitations.append(node("p", text));
      limitations.append(node("p", "서비스 영향과 실제 원인은 현장 검증이 필요합니다."));
    }
    return {tools, controls, timeline, basis, related, cli, review, setEvidence};
  }
  return {mount, showDetail};
})();
