"use strict";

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

  function table(headers, rows) {
    const wrap = el("div", null, "table-wrap"), t = el("table"), head = el("thead"), tr = el("tr");
    for (const h of headers) tr.append(el("th", h));
    head.append(tr);
    t.append(head);
    const b = el("tbody");
    for (const row of rows) {
      const r = el("tr");
      for (const value of row) {
        const c = el("td");
        if (value instanceof Node) c.append(value);
        else c.textContent = value ?? "미확인";
        r.append(c);
      }
      b.append(r);
    }
    t.append(b);
    wrap.append(t);
    return wrap;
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
    return async function request(path) {
      const r = await hostFetch(path, {cache: "no-store"});
      if (r.status === 401) {
        onUnauthorized();
        throw Error("expired");
      }
      if (!r.ok) throw Object.assign(Error("unavailable"), {status: r.status});
      return r.json();
    };
  }

  return {
    kst,
    scopeParams,
    el,
    table,
    metric,
    radioBoundaryLabel,
    portBoundaryLabel,
    createRequest
  };
})();
