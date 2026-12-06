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
  function kpi(label, value, caption, tone) {
    const item = node("div",null,"ui-kpi");
    item.dataset.tone = tone || "";
    item.append(node("small",label),node("strong",measure(value)),node("div",caption,"basis"));
    return item;
  }
  function stateLabel(state) {
    const local=["수집 대기","연결 중","조회 중","연결 성공","정상 관측","점검 중지","미연결","조회 실패","SSH 연결 실패","SSH 알고리즘 불일치","SSH 종료 확인 실패","부분 관측"];
    if(local.includes(state))return state;
    return ({self_only:"자체 관측",peer_only:"Peer 관측",peer_disagreement:"Peer 관측 상충",time_unaligned:"시각 불일치",peer_issue_observed:"Peer 상태 확인 필요",self_issue_observed:"자체 상태 확인 필요",connected_observed:"멤버십 관측",running:"점검 중",observed:"최근 관측",fresh:"최근 관측",stale:"갱신 지연",partial:"부분 관측",error:"수집 오류",offline:"연결 중단",
      unavailable:"미관측",unknown:"미확인",pending:"첫 수집 대기",stopped:"점검 중지",collecting:"갱신 중",
      unobserved:"미관측",unverified:"미검증",stale_or_unconfirmed:"오래됨 / 확인 불가"})[state] || "확인 불가";
  }
  function stateMark(state) {
    const span=node("span",stateLabel(state),"observation-state");
    span.dataset.tone=["observed","fresh","connected_observed","연결 성공","정상 관측"].includes(state) ? "good" : ["partial","error","stale","offline","조회 실패","SSH 연결 실패","SSH 알고리즘 불일치","SSH 종료 확인 실패","부분 관측"].includes(state) ? "warn":"";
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
    kpis.append(kpi(actions.limited?"조건 일치 WLC":"등록 WLC",k.wlcs,wlcCaption),kpi("AP 인벤토리",k.aps,"확인된 물리 AP"),kpi("Radio",k.radios,"필터 범위"),
      kpi("활성 단말",k.clients,"확인한 수집 범위"),kpi("확인 대상",k.attention,"정책 주의·위험",k.attention>0?"warn":""));
    parent.append(kpis);
    if(!data.available) parent.append(node("p","최근 게시를 확인할 수 없습니다. 표시된 이력의 관측 시각을 확인하세요.","notice"));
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
  return {desktop,localResponse,detailHref,reportLink,renderView,storage,captureEvidence,time};
})();
